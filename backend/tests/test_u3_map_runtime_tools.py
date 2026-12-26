"""Tests for U2/U3 map runtime tools (`backend/gas/agent/runtime/map_tools.py`)."""

from __future__ import annotations

import asyncio
import json
import re
import tempfile
import unittest
from pathlib import Path

from gas.agent.creator_workbench_tools import workbench_service
from gas.agent.runtime import map_tools
from gas.engines.asset_vfx_workbench import AssetWorkbenchManager
from gas.engines.map_editor import MapEditorEngine


class _FakeStudioBridge:
    def __init__(self, *, mode: str = "Edit", region_reply: dict | None = None, object_reply: dict | None = None) -> None:
        self.mode = mode
        self.region_reply = region_reply
        self.object_reply = object_reply
        self.executed_scripts: list[str] = []

    async def get_studio_state(self, *, studio_id: str = "") -> dict:
        return {"id": studio_id, "mode": self.mode, "isEditMode": self.mode == "Edit", "isPlaying": self.mode == "Play"}

    async def execute_luau(self, script: str, *, studio_id: str = "", datamodel_type: str = "Edit", timeout: float = 20.0) -> dict:
        self.executed_scripts.append(script)
        # Extract request hash from JSONDecode([==[...]==])
        m = re.search(r"JSONDecode\(\[=*\[\s*(\{.*?\})\s*\]=*\]\)", script, re.DOTALL)
        req_hash = ""
        if m:
            try:
                req_hash = str(json.loads(m.group(1)).get("request") or "")
            except Exception:
                pass
        if "Raycast" in script:
            base = dict(self.region_reply or {})
            base.setdefault("ok", True)
            base["request"] = req_hash
            return base
        base = dict(self.object_reply or {})
        base.setdefault("ok", True)
        base["request"] = req_hash
        return base


class TestMapRuntimeTools(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="gc_map_tools_")
        self.data_dir = Path(self._tmp.name) / "data"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.eng = MapEditorEngine(self.data_dir)
        # Seed a locked object, a road corridor, and a foreign-project locked entry
        self.eng.register_locked_object("lock_a", pos=[0.0, 0.0, 0.0], radius=10.0, name="TowerA")
        self.eng.register_road_corridor("road_main", [[-50.0, 0.0], [50.0, 0.0]], width=10.0)
        # Inject project-scoped & foreign locks directly to verify strict project isolation
        st = self.eng._load()
        st["lockedObjects"]["lock_a"]["projectId"] = "proj_a"
        st["lockedObjects"]["lock_b"] = {
            "objectId": "lock_b",
            "name": "ForeignObj",
            "pos": [25.0, 0.0, 25.0],
            "radius": 6.0,
            "projectId": "proj_b",
        }
        st["roadCorridors"].append(
            {"id": "road_b", "points": [[0.0, -40.0], [0.0, 40.0]], "width": 8.0, "projectId": "proj_b"}
        )
        self.eng._state = st
        self.eng._save()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_contract_exports(self) -> None:
        names = [n for n, _ in map_tools.TOOLS]
        self.assertEqual(names, ["map.layers", "map.scatter_preview", "map.inspect_region", "map.extract_to_workbench"])
        self.assertEqual(set(map_tools.SCHEMAS.keys()), set(names))
        self.assertEqual(set(map_tools.LABELS.keys()), set(names))
        self.assertEqual(set(map_tools.EFFECTS.keys()), set(names))
        self.assertEqual(map_tools.READS, frozenset({"map.layers", "map.scatter_preview", "map.inspect_region"}))
        self.assertEqual(map_tools.ROBLOX_EDIT_ONLY, frozenset({"map.inspect_region", "map.extract_to_workbench"}))

    def test_map_layers_project_isolation(self) -> None:
        ctx_a = {"projectId": "proj_a", "engineKind": "web", "dataDir": str(self.data_dir)}
        res_a = asyncio.run(map_tools.invoke(None, "map.layers", {}, ctx_a))
        self.assertTrue(res_a["ok"])
        self.assertFalse(res_a["mutated"])
        self.assertIn("lock_a", res_a["lockedObjects"])
        self.assertNotIn("lock_b", res_a["lockedObjects"])
        road_ids = {r["id"] for r in res_a["roadCorridors"]}
        self.assertIn("road_main", road_ids)
        self.assertNotIn("road_b", road_ids)

    def test_map_scatter_preview_determinism_and_constraints(self) -> None:
        ctx = {"projectId": "proj_a", "engineKind": "mini_wx", "dataDir": str(self.data_dir)}
        args = {
            "seed": 12345,
            "region": [-40, -40, 40, 40],
            "assetId": "camp_pine_tree",
            "spacing": 8.0,
            "density": 0.015,
            "maxItems": 20,
        }
        r1 = asyncio.run(map_tools.invoke(None, "map.scatter_preview", args, ctx))
        r2 = asyncio.run(map_tools.invoke(None, "map.scatter_preview", args, ctx))
        self.assertTrue(r1["ok"], r1)
        self.assertFalse(r1["mutated"])
        self.assertFalse(r1["studioApplied"])
        self.assertEqual(r1["planId"], r2["planId"])
        self.assertEqual(r1["candidates"], r2["candidates"])
        self.assertGreater(r1["candidateCount"], 0)
        # Ensure road corridor (z=0, width=10 + half footprint 2 = 7) and locked object (0,0 r=10+2=12) avoided
        for c in r1["candidates"]:
            px, _, pz = c["pos"]
            dist_lock = (px ** 2 + pz ** 2) ** 0.5
            self.assertGreaterEqual(dist_lock, 11.99)
            if -50.0 <= px <= 50.0:
                self.assertGreaterEqual(abs(pz), 6.99)

        # Optional slope filtering rejects steep points without mutating disk state
        steep_samples = [{"x": c["pos"][0], "z": c["pos"][2], "slopeDeg": 45.0 if i == 0 else 5.0} for i, c in enumerate(r1["candidates"])]
        r_slope = asyncio.run(
            map_tools.invoke(None, "map.scatter_preview", {**args, "maxSlopeDeg": 25.0, "slopeSamples": steep_samples}, ctx)
        )
        self.assertTrue(r_slope["ok"])
        self.assertTrue(r_slope["slopeChecked"])
        self.assertGreaterEqual(r_slope["skippedBySlope"], 1)

        # Unknown asset or invalid region rejected
        bad_asset = asyncio.run(map_tools.invoke(None, "map.scatter_preview", {**args, "assetId": "no_such_asset"}, ctx))
        self.assertFalse(bad_asset["ok"])
        bad_region = asyncio.run(map_tools.invoke(None, "map.scatter_preview", {**args, "region": [5, 5, 5, 5]}, ctx))
        self.assertFalse(bad_region["ok"])

    def test_map_inspect_region_online_and_offline_rejects(self) -> None:
        # Non-Roblox rejected
        r_web = asyncio.run(
            map_tools.invoke(None, "map.inspect_region", {"center": [0, 0], "radius": 20}, {"projectId": "p", "engineKind": "web"})
        )
        self.assertFalse(r_web["ok"])
        self.assertEqual(r_web["code"], "ENGINE_MISMATCH")

        # Offline rejected
        r_off = asyncio.run(
            map_tools.invoke(
                None,
                "map.inspect_region",
                {"center": [0, 0], "radius": 20},
                {"projectId": "p", "engineKind": "roblox", "allowStudio": True, "studioMode": "Edit"},
            )
        )
        self.assertFalse(r_off["ok"])
        self.assertEqual(r_off["code"], "STUDIO_OFFLINE")

        # Play mode rejected
        bridge_play = _FakeStudioBridge(mode="Play")
        r_play = asyncio.run(
            map_tools.invoke(
                None,
                "map.inspect_region",
                {"center": [0, 0], "radius": 20},
                {"projectId": "p", "engineKind": "roblox", "allowStudio": True, "studioId": "st_1", "studioMode": "Play", "bridge": bridge_play},
            )
        )
        self.assertFalse(r_play["ok"])
        self.assertEqual(r_play["code"], "STUDIO_NOT_IN_EDIT_MODE")

        # Online Edit mode returns structured terrain metrics
        bridge_ok = _FakeStudioBridge(
            mode="Edit",
            region_reply={
                "ok": True,
                "region": [-20, -20, 20, 20],
                "totalCells": 16,
                "validCells": 16,
                "buildableCells": 12,
                "buildableRatio": 0.75,
                "minHeight": 1.2,
                "maxHeight": 18.4,
                "avgHeight": 6.5,
                "maxSlopeDeg": 34.2,
                "meanSlopeDeg": 12.1,
                "samples": [{"x": 0.0, "y": 4.0, "z": 0.0, "slopeDeg": 5.0, "buildable": True}],
            },
        )
        r_ok = asyncio.run(
            map_tools.invoke(
                None,
                "map.inspect_region",
                {"center": [0, 0], "radius": 20, "samples": 4},
                {"projectId": "p", "engineKind": "roblox", "allowStudio": True, "studioId": "st_1", "studioMode": "Edit", "bridge": bridge_ok},
            )
        )
        self.assertTrue(r_ok["ok"], r_ok)
        self.assertFalse(r_ok["mutated"])
        self.assertEqual(r_ok["buildableRatio"], 0.75)
        self.assertEqual(r_ok["maxSlopeDeg"], 34.2)

    def test_map_extract_to_workbench_saves_pivot_and_respects_boundaries(self) -> None:
        bridge = _FakeStudioBridge(
            mode="Edit",
            object_reply={
                "ok": True,
                "objectId": "obj_lantern_01",
                "name": "CampLantern",
                "fullName": "Workspace.Props.CampLantern",
                "className": "Model",
                "pivot": [12.5, 4.0, -8.25],
                "pivotRotation": [0.0, 45.0, 0.0],
                "dimensions": [2.0, 6.0, 2.0],
                "parts": [
                    {
                        "name": "Pole",
                        "shape": "cylinder",
                        "pos": [0.0, 3.0, 0.0],
                        "rot": [0.0, 0.0, 0.0],
                        "size": [0.5, 6.0, 0.5],
                        "color": "#3d444c",
                        "material": "Metal",
                        "transparency": 0.0,
                        "canCollide": True,
                    }
                ],
            },
        )
        # Boundary rejection stops write cleanly
        r_blocked = asyncio.run(
            map_tools.invoke(
                None,
                "map.extract_to_workbench",
                {"objectId": "obj_lantern_01"},
                {
                    "projectId": "proj_a",
                    "engineKind": "roblox",
                    "allowStudio": True,
                    "studioId": "st_1",
                    "studioMode": "Edit",
                    "bridge": bridge,
                    "dataDir": str(self.data_dir),
                    "context_ok": lambda: False,
                },
            )
        )
        self.assertFalse(r_blocked["ok"])
        self.assertEqual(r_blocked["code"], "SCOPE_CHANGED")

        # Valid extract saves project-bound local draft with exact sourceObjectId & sourcePivot
        r_ok = asyncio.run(
            map_tools.invoke(
                None,
                "map.extract_to_workbench",
                {"objectId": "obj_lantern_01"},
                {
                    "projectId": "proj_a",
                    "engineKind": "roblox",
                    "allowStudio": True,
                    "studioId": "st_1",
                    "studioMode": "Edit",
                    "bridge": bridge,
                    "dataDir": str(self.data_dir),
                    "context_ok": lambda: True,
                    "_checkCommitBoundary": lambda: True,
                },
            )
        )
        self.assertTrue(r_ok["ok"], r_ok)
        self.assertTrue(r_ok["mutated"])
        self.assertTrue(r_ok["localSaved"])
        self.assertFalse(r_ok["studioApplied"])
        self.assertEqual(r_ok["sourceObjectId"], "obj_lantern_01")
        self.assertEqual(r_ok["sourcePivot"], [12.5, 4.0, -8.25])

        store = workbench_service(AssetWorkbenchManager, self.data_dir)
        draft = store.get_draft(r_ok["draftId"])
        self.assertIsNotNone(draft)
        self.assertEqual(draft["projectId"], "proj_a")
        self.assertEqual(draft["sourceObjectId"], "obj_lantern_01")
        self.assertEqual(draft["sourcePivot"], [12.5, 4.0, -8.25])
        self.assertEqual(len(draft["parts"]), 1)

        # Foreign project must NOT see the extracted draft
        self.assertEqual(store.list_drafts(project_id="proj_b"), [])


if __name__ == "__main__":
    unittest.main()
