from __future__ import annotations

import asyncio
import copy
import json
import math
from pathlib import Path
import re
import tempfile
import unittest

from backend.gas.engines.map_editor import (
    MapEditorEngine,
    build_camp_fixture_luau,
)


class _FakeRobloxCampStudioBridge:
    """Stateful fake StudioBridge evaluating map_editor Luau batch placement, readback, lock & delete."""

    def __init__(self, studio_id: str = "studio-camp-1") -> None:
        self.studio_id = studio_id
        self.connected_studios = [{"id": studio_id, "name": "RainyCampPlace"}]
        self.objects: dict[str, dict] = {
            "gc_camp_cabin_1": {
                "objectId": "gc_camp_cabin_1",
                "assetId": "camp_cabin",
                "name": "Cabin",
                "path": "Workspace.__GAS_RAINY_CAMP_TEST__.Cabin",
                "pos": [-16.0, 0.0, -8.0],
                "rotY": 0.0,
                "layer": "structures",
                "locked": True,
            },
        }

    async def list_studios(self, poll_attempts: int = 1, poll_delay: float = 0.06) -> list[dict[str, str]]:
        return list(self.connected_studios)

    async def execute_luau(self, luau: str, studio_id: str | None = None, timeout: float = 16.0) -> dict:
        if "local assetDefs = HttpService:JSONDecode(" in luau and "local instances = HttpService:JSONDecode(" in luau:
            m_defs = re.search(r'local assetDefs = HttpService:JSONDecode\(("(?:[^"\\]|\\.)*")\)', luau)
            m_inst = re.search(r'local instances = HttpService:JSONDecode\(("(?:[^"\\]|\\.)*")\)', luau)
            defs = json.loads(json.loads(m_defs.group(1))) if m_defs else {}
            insts = json.loads(json.loads(m_inst.group(1))) if m_inst else []
            items = []
            for inst in insts:
                merged = dict(defs.get(str(inst.get("defKey") or "")) or {})
                merged.update(inst)
                items.append(merged)
            m = True
        elif "local items = HttpService:JSONDecode(" in luau:
            m = re.search(r'local items = HttpService:JSONDecode\(("(?:[^"\\]|\\.)*")\)', luau)
            items = json.loads(json.loads(m.group(1))) if m else []
        else:
            m = None
        if m:
            placed = []
            for it in items:
                oid = str(it["objectId"])
                rec = {
                    "objectId": oid,
                    "assetId": str(it.get("assetId") or ""),
                    "name": str(it.get("name") or oid),
                    "path": f"Workspace.__GAS_MAP_WORLD__.{it.get('layer','default')}.{it.get('name', oid)}",
                    "pos": [round(float(v), 2) for v in (it.get("pos") or [0, 0, 0])],
                    "rotY": round(float(it.get("rotY") or 0.0), 2),
                    "layer": str(it.get("layer") or "default"),
                    "locked": bool(it.get("locked", False)),
                }
                self.objects[oid] = rec
                placed.append(copy.deepcopy(rec))
            return {"ok": True, "placed": placed}

        if 'd:SetAttribute("GameCraftLocked",' in luau:
            m = re.search(r'HttpService:JSONDecode\(("(?:[^"\\]|\\.)*")\)', luau)
            oids = json.loads(json.loads(m.group(1))) if m else []
            locked = 'GameCraftLocked", true' in luau
            updated = []
            for oid in oids:
                if oid in self.objects:
                    self.objects[oid]["locked"] = locked
                    updated.append(oid)
            return {"ok": True, "updated": updated, "locked": locked}

        if "d:Destroy()" in luau and "local removed = {}" in luau:
            m = re.search(r'HttpService:JSONDecode\(("(?:[^"\\]|\\.)*")\)', luau)
            oids = json.loads(json.loads(m.group(1))) if m else []
            removed = []
            for oid in oids:
                if oid in self.objects:
                    del self.objects[oid]
                    removed.append(oid)
            return {"ok": True, "removed": removed}

        if "local found = {}" in luau:
            m = re.search(r'HttpService:JSONDecode\(("(?:[^"\\]|\\.)*")\)', luau)
            oids = json.loads(json.loads(m.group(1))) if m else []
            return {"ok": True, "objects": {oid: copy.deepcopy(self.objects[oid]) for oid in oids if oid in self.objects}}

        return {"ok": False, "error": "Unknown Luau command"}


class TestBatch2MapEditorAndAssetLibrary(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self.bridge = _FakeRobloxCampStudioBridge()
        self.editor = MapEditorEngine(self.data_dir)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_01_unified_asset_library_search_and_dedup(self) -> None:
        lamps = self.editor.library.search_assets(query="路灯")
        self.assertEqual(len(lamps), 1)
        self.assertEqual(lamps[0]["assetId"], "camp_street_lamp")

        r1 = self.editor.library.register_asset({
            "name": "CustomLantern",
            "category": "lighting",
            "sha256": "abc123deadbeef",
            "cloudAssetId": "rbxassetid://99887766",
            "triangles": 420,
        })
        self.assertTrue(r1["ok"] and not r1["deduplicated"])
        r2 = self.editor.library.register_asset({
            "name": "CustomLanternDuplicate",
            "sha256": "abc123deadbeef",
        })
        self.assertTrue(r2["ok"] and r2["deduplicated"])
        self.assertEqual(r2["asset"]["assetId"], r1["asset"]["assetId"])

    def test_02_place_tent_and_lamp_lock_cabin_and_scatter_respects_locks_and_roads(self) -> None:
        # Place Tent & StreetLamp into camp
        tent = asyncio.run(self.editor.place_asset(self.bridge, asset_id="camp_tent", pos=[14, 0, -6], rot_y=30, layer="structures"))
        lamp = asyncio.run(self.editor.place_asset(self.bridge, asset_id="camp_street_lamp", pos=[8, 0, -4], layer="lighting"))
        self.assertTrue(tent["ok"] and lamp["ok"])

        # Lock Cabin & Tent + register main walking road along x=0 (width 8 -> x in [-4, 4])
        asyncio.run(self.editor.set_locks(self.bridge, "studio-camp-1", [
            {"objectId": "gc_camp_cabin_1", "pos": [-16, 0, -8], "radius": 9.0, "name": "Cabin"},
            {"objectId": tent["objects"][0]["objectId"], "pos": [14, 0, -6], "radius": 5.0, "name": "Tent"},
        ], locked=True))
        self.editor.register_road_corridor("gc_camp_road_main", [[0, -50], [0, 50]], width=8.0)

        # Deterministic scatter estimate & reproducibility
        est1 = self.editor.estimate_scatter(region=[-35, -35, 35, 35], asset_ids=["camp_pine_tree"], density=0.008, min_spacing=7.0, seed=2026)
        est2 = self.editor.estimate_scatter(region=[-35, -35, 35, 35], asset_ids=["camp_pine_tree"], density=0.008, min_spacing=7.0, seed=2026)
        self.assertTrue(est1["ok"] and est1["estimatedCount"] >= 8)
        self.assertEqual(est1["placements"], est2["placements"])
        self.assertIn(est1["performanceTier"], ("low", "medium", "high"))

        # Apply scatter and verify ZERO trees invade locked Cabin, locked Tent, or Road Corridor
        applied = asyncio.run(self.editor.scatter_region(self.bridge, region=[-35, -35, 35, 35], asset_ids=["camp_pine_tree"], density=0.008, min_spacing=7.0, seed=2026))
        self.assertTrue(applied["ok"])
        for tree in applied["objects"]:
            tx, _, tz = tree["pos"]
            self.assertGreaterEqual(math.hypot(tx - (-16.0), tz - (-8.0)), 11.0 - 0.05)  # cabin radius 9 + tree rad 2
            self.assertGreaterEqual(math.hypot(tx - 14.0, tz - (-6.0)), 7.0 - 0.05)      # tent radius 5 + tree rad 2
            self.assertGreaterEqual(abs(tx), 6.0 - 0.05)                                  # road half-width 4 + tree rad 2

    def test_03_reload_persistence_and_conflict_aware_batch_undo(self) -> None:
        applied = asyncio.run(self.editor.scatter_region(
            self.bridge, region=[12, -20, 36, 20], asset_ids=["camp_pine_tree"], density=0.01, min_spacing=6.5, seed=77,
        ))
        self.assertTrue(applied["ok"] and applied["count"] >= 4)
        batch_id = applied["batchId"]
        moved_oid = applied["objects"][0]["objectId"]

        # Simulate user manually moving 1 tree + app restart (reload MapEditorEngine from disk)
        self.bridge.objects[moved_oid]["pos"] = [25.0, 0.0, 18.0]
        reloaded = MapEditorEngine(self.data_dir)

        # Default undo refuses to overwrite user's manual move
        blocked = asyncio.run(reloaded.undo_last_batch(self.bridge, batch_id))
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["status"], "conflict")
        self.assertIn(moved_oid, self.bridge.objects)

        # skip_conflicts=True deletes only untouched trees and preserves user-moved tree!
        partial = asyncio.run(reloaded.undo_last_batch(self.bridge, batch_id, skip_conflicts=True))
        self.assertTrue(partial["ok"])
        self.assertEqual(partial["status"], "partially_undone")
        self.assertIn(moved_oid, self.bridge.objects)
        self.assertEqual(self.bridge.objects[moved_oid]["pos"], [25.0, 0.0, 18.0])
        self.assertEqual(len(partial["removedIds"]), applied["count"] - 1)

    def test_04_save_and_place_personal_camp_preset_with_relative_offsets(self) -> None:
        saved = self.editor.library.save_preset(
            "雨夜营地组合",
            [
                {"assetId": "camp_tent", "name": "CampTent", "pos": [10.0, 0.0, 0.0], "rotY": 0.0, "scale": 1.0, "layer": "structures"},
                {"assetId": "camp_street_lamp", "name": "CampLamp", "pos": [16.0, 0.0, 4.0], "rotY": 90.0, "scale": 1.0, "layer": "lighting"},
            ],
            tags=["camp", "night"],
        )
        self.assertTrue(saved["ok"])
        pid = saved["preset"]["presetId"]

        placed = asyncio.run(self.editor.place_preset(self.bridge, preset_id=pid, anchor_pos=[40.0, 0.0, 20.0]))
        self.assertTrue(placed["ok"] and placed["count"] == 2)
        p0, p1 = placed["objects"][0]["pos"], placed["objects"][1]["pos"]
        self.assertAlmostEqual(p1[0] - p0[0], 6.0, places=2)
        self.assertAlmostEqual(p1[2] - p0[2], 4.0, places=2)

        # Undo preset batch cleanly removes both items
        undone = asyncio.run(self.editor.undo_last_batch(self.bridge, placed["batchId"]))
        self.assertTrue(undone["ok"] and len(undone["removedIds"]) == 2)

    def test_05_camp_fixture_luau_and_api_routes(self) -> None:
        luau = build_camp_fixture_luau()
        for token in ("__GAS_RAINY_CAMP_TEST__", "gc_camp_cabin_1", "gc_camp_road_main", "GameCraftLocked"):
            self.assertIn(token, luau)


if __name__ == "__main__":
    unittest.main()
