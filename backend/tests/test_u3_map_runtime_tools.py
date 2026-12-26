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

    def test_p1_04_ambiguous_same_name_and_handle_disambiguation(self) -> None:
        # Verify Luau source contains exact priority matching, no 128 silent cut, and zero Studio writes
        luau = map_tools._EXTRACT_OBJECT_LUAU
        self.assertNotIn(">= 128", luau)
        self.assertIn("GetDebugId", luau)
        self.assertIn("GameCraftObjectId", luau)
        self.assertIn("gc_id", luau)
        self.assertIn("GAS_ObjectId", luau)
        self.assertIn("AMBIGUOUS_TARGET", luau)
        self.assertIn("PART_LIMIT_EXCEEDED", luau)
        self.assertNotIn(":Destroy(", luau)
        self.assertNotIn(".Parent =", luau)

        ctx = {
            "projectId": "proj_a",
            "engineKind": "roblox",
            "allowStudio": True,
            "studioId": "st_1",
            "studioMode": "Edit",
            "dataDir": str(self.data_dir),
            "context_ok": lambda: True,
        }

        # Two buildings with identical fullName/parent return AMBIGUOUS_TARGET with full candidates
        amb_bridge = _FakeStudioBridge(
            mode="Edit",
            object_reply={
                "ok": False,
                "error": "AMBIGUOUS_TARGET",
                "message": "存在 2 个同名/同路径对象",
                "matchCount": 2,
                "candidates": [
                    {"debugId": "dbg_L", "handle": "debug:dbg_L", "gcId": "b_left", "fullName": "Workspace.City.QA_Building", "name": "QA_Building", "pivot": [0, 2, 0], "partCount": 4},
                    {"debugId": "dbg_R", "handle": "debug:dbg_R", "gcId": "b_right", "fullName": "Workspace.City.QA_Building", "name": "QA_Building", "pivot": [20, 2, 0], "partCount": 6},
                ],
            },
        )
        r_amb = asyncio.run(
            map_tools.invoke(None, "map.extract_to_workbench", {"objectId": "Workspace.City.QA_Building"}, {**ctx, "bridge": amb_bridge})
        )
        self.assertFalse(r_amb["ok"])
        self.assertEqual(r_amb["code"], "AMBIGUOUS_TARGET")
        self.assertEqual(len(r_amb["candidates"]), 2)
        self.assertEqual(r_amb["candidates"][0]["debugId"], "dbg_L")
        self.assertEqual(r_amb["candidates"][1]["debugId"], "dbg_R")

        # Extracting each building by exact debug handle succeeds independently with exact identity
        for dbg, pivot, n_parts in (("dbg_L", [0.0, 2.0, 0.0], 4), ("dbg_R", [20.0, 2.0, 0.0], 6)):
            b = _FakeStudioBridge(
                mode="Edit",
                object_reply={
                    "ok": True,
                    "debugId": dbg,
                    "handle": f"debug:{dbg}",
                    "name": "QA_Building",
                    "fullName": "Workspace.City.QA_Building",
                    "className": "Model",
                    "pivot": pivot,
                    "pivotRotation": [0.0, 0.0, 0.0],
                    "dimensions": [10.0, 6.0, 10.0],
                    "totalParts": n_parts,
                    "extractedParts": n_parts,
                    "truncated": False,
                    "omittedCount": 0,
                    "parts": [
                        {"name": f"Wall_{i}", "debugId": f"{dbg}_p{i}", "className": "Part", "shape": "block", "pos": [i, 0, 0], "rot": [0, 0, 0], "size": [1, 1, 1], "color": "#8899aa", "material": "Concrete", "transparency": 0.0, "canCollide": True}
                        for i in range(n_parts)
                    ],
                },
            )
            r = asyncio.run(
                map_tools.invoke(None, "map.extract_to_workbench", {"objectId": f"debug:{dbg}"}, {**ctx, "bridge": b})
            )
            self.assertTrue(r["ok"], r)
            self.assertEqual(r["sourceIdentity"]["debugId"], dbg)
            self.assertEqual(r["sourceIdentity"]["worldPivot"], pivot)
            self.assertEqual(r["partCount"], n_parts)
            self.assertFalse(r["studioApplied"])

    def test_p1_04_large_parts_129_500_limit_and_explicit_truncate(self) -> None:
        ctx = {
            "projectId": "proj_a",
            "engineKind": "roblox",
            "allowStudio": True,
            "studioId": "st_1",
            "studioMode": "Edit",
            "dataDir": str(self.data_dir),
            "context_ok": lambda: True,
        }

        def _make_parts(count: int) -> list[dict]:
            return [
                {"name": f"P_{i}", "debugId": f"pd_{i}", "className": "Part", "shape": "block", "pos": [0, i, 0], "rot": [0, 0, 0], "size": [1, 1, 1], "color": "#445566", "material": "Plastic", "transparency": 0.0, "canCollide": True}
                for i in range(count)
            ]

        # 129 parts: MUST NOT silently truncate at 128
        b_129 = _FakeStudioBridge(
            mode="Edit",
            object_reply={
                "ok": True,
                "debugId": "dbg_129",
                "name": "Hall129",
                "fullName": "Workspace.Hall129",
                "className": "Model",
                "pivot": [0, 0, 0],
                "dimensions": [10, 10, 10],
                "totalParts": 129,
                "extractedParts": 129,
                "truncated": False,
                "omittedCount": 0,
                "parts": _make_parts(129),
            },
        )
        r_129 = asyncio.run(map_tools.invoke(None, "map.extract_to_workbench", {"objectId": "debug:dbg_129"}, {**ctx, "bridge": b_129}))
        self.assertTrue(r_129["ok"], r_129)
        self.assertEqual(r_129["totalParts"], 129)
        self.assertEqual(r_129["extractedParts"], 129)
        self.assertFalse(r_129["truncated"])
        self.assertEqual(r_129["omittedCount"], 0)

        # 500 parts: fits within default maxParts=512
        b_500 = _FakeStudioBridge(
            mode="Edit",
            object_reply={
                "ok": True,
                "debugId": "dbg_500",
                "name": "Tower500",
                "fullName": "Workspace.Tower500",
                "className": "Model",
                "pivot": [0, 0, 0],
                "dimensions": [20, 40, 20],
                "totalParts": 500,
                "extractedParts": 500,
                "truncated": False,
                "omittedCount": 0,
                "parts": _make_parts(500),
            },
        )
        r_500 = asyncio.run(map_tools.invoke(None, "map.extract_to_workbench", {"objectId": "debug:dbg_500"}, {**ctx, "bridge": b_500}))
        self.assertTrue(r_500["ok"], r_500)
        self.assertEqual(r_500["totalParts"], 500)
        self.assertEqual(r_500["extractedParts"], 500)
        self.assertFalse(r_500["truncated"])

        # 520 parts without allowTruncate -> PART_LIMIT_EXCEEDED
        b_520 = _FakeStudioBridge(
            mode="Edit",
            object_reply={
                "ok": True,
                "debugId": "dbg_520",
                "name": "Huge520",
                "fullName": "Workspace.Huge520",
                "className": "Model",
                "pivot": [0, 0, 0],
                "dimensions": [20, 40, 20],
                "totalParts": 520,
                "parts": _make_parts(520),
            },
        )
        r_lim = asyncio.run(map_tools.invoke(None, "map.extract_to_workbench", {"objectId": "debug:dbg_520"}, {**ctx, "bridge": b_520}))
        self.assertFalse(r_lim["ok"])
        self.assertEqual(r_lim["code"], "PART_LIMIT_EXCEEDED")
        self.assertEqual(r_lim["totalParts"], 520)
        self.assertEqual(r_lim["maxParts"], 512)

        # 520 parts with explicit allowTruncate=True -> honestly reports truncation
        r_tr = asyncio.run(
            map_tools.invoke(None, "map.extract_to_workbench", {"objectId": "debug:dbg_520", "maxParts": 512, "allowTruncate": True}, {**ctx, "bridge": b_520})
        )
        self.assertTrue(r_tr["ok"], r_tr)
        self.assertTrue(r_tr["truncated"])
        self.assertEqual(r_tr["totalParts"], 520)
        self.assertEqual(r_tr["extractedParts"], 512)
        self.assertEqual(r_tr["omittedCount"], 8)

    def test_p1_04_lossy_parts_constraints_locks_and_no_terrain_samples(self) -> None:
        ctx = {
            "projectId": "proj_a",
            "engineKind": "roblox",
            "allowStudio": True,
            "studioId": "st_1",
            "studioMode": "Edit",
            "dataDir": str(self.data_dir),
            "context_ok": lambda: True,
        }
        bridge_lossy = _FakeStudioBridge(
            mode="Edit",
            object_reply={
                "ok": True,
                "debugId": "dbg_mesh",
                "name": "StatueModel",
                "fullName": "Workspace.StatueModel",
                "className": "Model",
                "pivot": [5.0, 3.0, 2.0],
                "dimensions": [4.0, 8.0, 4.0],
                "targetLocked": True,
                "lockedParts": [{"name": "Pedestal", "debugId": "p_ped"}],
                "constraints": [{"name": "MainWeld", "className": "WeldConstraint", "part0": "Pedestal", "part1": "HeroMesh", "enabled": True}],
                "totalParts": 2,
                "parts": [
                    {"name": "HeroMesh", "debugId": "p_mesh", "className": "MeshPart", "shape": "block", "pos": [0, 4, 0], "rot": [0, 0, 0], "size": [2, 4, 2], "color": "#cccccc", "material": "Marble", "transparency": 0.0, "canCollide": True, "locked": False},
                    {"name": "Pedestal", "debugId": "p_ped", "className": "Part", "shape": "block", "pos": [0, 1, 0], "rot": [0, 0, 0], "size": [4, 2, 4], "color": "#555555", "material": "Slate", "transparency": 0.0, "canCollide": True, "locked": True},
                ],
            },
        )
        r = asyncio.run(map_tools.invoke(None, "map.extract_to_workbench", {"objectId": "debug:dbg_mesh"}, {**ctx, "bridge": bridge_lossy}))
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["fidelity"], "approximate")
        self.assertEqual(len(r["lossyParts"]), 1)
        self.assertEqual(r["lossyParts"][0]["className"], "MeshPart")
        self.assertEqual(len(r["constraints"]), 1)
        self.assertEqual(r["constraints"][0]["className"], "WeldConstraint")
        self.assertTrue(r["targetLocked"])
        self.assertEqual(len(r["lockedParts"]), 1)

        # Persisted draft keeps fidelity, lossyParts, constraints, lockedParts, sourceIdentity
        store = workbench_service(AssetWorkbenchManager, self.data_dir)
        saved = store.get_draft(r["draftId"])
        self.assertEqual(saved["fidelity"], "approximate")
        self.assertEqual(len(saved["lossyParts"]), 1)
        self.assertEqual(len(saved["constraints"]), 1)
        self.assertTrue(saved["targetLocked"])
        self.assertEqual(saved["sourceIdentity"]["debugId"], "dbg_mesh")

        # Terrain zero hits -> no_terrain_samples (NOT unbuildable!)
        b_empty_terrain = _FakeStudioBridge(
            mode="Edit",
            region_reply={"ok": True, "region": [-10, -10, 10, 10], "totalCells": 9, "validCells": 0, "buildableCells": 0, "buildableRatio": 0, "samples": []},
        )
        rt_empty = asyncio.run(map_tools.invoke(None, "map.inspect_region", {"region": [-10, -10, 10, 10], "samples": 3}, {**ctx, "bridge": b_empty_terrain}))
        self.assertTrue(rt_empty["ok"])
        self.assertEqual(rt_empty["terrainStatus"], "no_terrain_samples")
        self.assertEqual(rt_empty["validTerrainHits"], 0)
        self.assertIsNone(rt_empty["buildableRatio"])

        # Real terrain hits but all too steep -> unbuildable
        b_steep = _FakeStudioBridge(
            mode="Edit",
            region_reply={"ok": True, "region": [-10, -10, 10, 10], "totalCells": 9, "validCells": 9, "buildableCells": 0, "buildableRatio": 0.0, "maxSlopeDeg": 68.0, "samples": []},
        )
        rt_steep = asyncio.run(map_tools.invoke(None, "map.inspect_region", {"region": [-10, -10, 10, 10], "samples": 3}, {**ctx, "bridge": b_steep}))
        self.assertTrue(rt_steep["ok"])
        self.assertEqual(rt_steep["terrainStatus"], "unbuildable")
        self.assertEqual(rt_steep["validTerrainHits"], 9)
        self.assertEqual(rt_steep["buildableRatio"], 0.0)

    def test_gc7_studio_bridge_attr_json_encode_and_numeric_key_arrays(self) -> None:
        # Verify Luau sources wrap ALL return branches with HttpService:JSONEncode
        self.assertIn("HttpService:JSONEncode", map_tools._INSPECT_REGION_LUAU)
        self.assertIn("HttpService:JSONEncode", map_tools._EXTRACT_OBJECT_LUAU)
        self.assertIn("return reply(", map_tools._EXTRACT_OBJECT_LUAU)
        self.assertNotIn("return {ok =", map_tools._EXTRACT_OBJECT_LUAU)
        self.assertNotIn("return {ok =", map_tools._INSPECT_REGION_LUAU)

        # (a) agent.studio_bridge ONLY (no ctx["bridge"], no agent.bridge)
        class _AgentWithStudioBridge:
            def __init__(self, b: object) -> None:
                self.studio_bridge = b

        def _keyed(v):
            if isinstance(v, list):
                return {str(i + 1): _keyed(v[i]) for i in reversed(range(len(v)))}
            return v

        bridge_num = _FakeStudioBridge(
            mode="Edit",
            object_reply={
                "ok": True,
                "name": "QA",
                "debugId": "a",
                "fullName": "Workspace.QA",
                "dimensions": _keyed([1, 1, 1]),
                "pivot": _keyed([3, 4, 5]),
                "pivotRotation": _keyed([0, 90, 0]),
                "totalParts": 1,
                "extractedParts": 1,
                "parts": _keyed(
                    [
                        {
                            "name": "P0",
                            "debugId": "p0",
                            "className": "Part",
                            "shape": "block",
                            "pos": _keyed([0, 1, 2]),
                            "size": _keyed([1, 1, 1]),
                            "rot": _keyed([0, 0, 0]),
                            "color": "#334455",
                            "material": "Plastic",
                            "transparency": 0.0,
                            "canCollide": True,
                        }
                    ]
                ),
            },
            region_reply={
                "ok": True,
                "totalCells": 9,
                "validCells": 0,
                "region": _keyed([-28, -16, 4, 16]),
            },
        )
        agent = _AgentWithStudioBridge(bridge_num)
        ctx = {
            "projectId": "proj_a",
            "engineKind": "roblox",
            "allowStudio": True,
            "studioId": "valid-test-id",
            "studioMode": "Edit",
            "dataDir": str(self.data_dir),
            "context_ok": lambda: True,
        }

        # (b) Out-of-order numeric-key dicts restored accurately
        r_ext = asyncio.run(map_tools.invoke(agent, "map.extract_to_workbench", {"objectId": "debug:a"}, ctx))
        self.assertTrue(r_ext["ok"], r_ext)
        self.assertEqual(r_ext["partCount"], 1)
        self.assertEqual(r_ext["dimensions"], [1.0, 1.0, 1.0])
        self.assertEqual(r_ext["sourcePivot"], [3.0, 4.0, 5.0])
        store = workbench_service(AssetWorkbenchManager, self.data_dir)
        saved = store.get_draft(r_ext["draftId"])
        self.assertEqual(saved["parts"][0]["pos"], [0.0, 1.0, 2.0])
        self.assertEqual(saved["parts"][0]["size"], [1.0, 1.0, 1.0])

        r_reg = asyncio.run(map_tools.invoke(agent, "map.inspect_region", {"center": [-12, 0], "radius": 16, "samples": 3}, ctx))
        self.assertTrue(r_reg["ok"], r_reg)
        self.assertEqual(r_reg["region"], [-28.0, -16.0, 4.0, 16.0])
        self.assertEqual(r_reg["terrainStatus"], "no_terrain_samples")

        # (c) Gapped numeric keys and mixed keys MUST be hard-rejected
        b_gap = _FakeStudioBridge(mode="Edit", region_reply={"ok": True, "totalCells": 9, "validCells": 0, "region": {"1": 1, "3": 3}})
        r_gap = asyncio.run(map_tools.invoke(_AgentWithStudioBridge(b_gap), "map.inspect_region", {"center": [0, 0], "radius": 10}, ctx))
        self.assertFalse(r_gap["ok"])
        self.assertEqual(r_gap["code"], "INVALID_LUAU_PAYLOAD")

        b_mix = _FakeStudioBridge(mode="Edit", region_reply={"ok": True, "totalCells": 9, "validCells": 0, "region": {"1": 1, "foo": 2}})
        r_mix = asyncio.run(map_tools.invoke(_AgentWithStudioBridge(b_mix), "map.inspect_region", {"center": [0, 0], "radius": 10}, ctx))
        self.assertFalse(r_mix["ok"])
        self.assertEqual(r_mix["code"], "INVALID_LUAU_PAYLOAD")

        # (d) JSON string reply (both @@GAS_JSON@@-wrapped and raw JSON) parsed cleanly
        class _JsonStrBridge(_FakeStudioBridge):
            async def execute_luau(self, script: str, *, studio_id: str = "", datamodel_type: str = "Edit", timeout: float = 20.0):
                d = await super().execute_luau(script, studio_id=studio_id, datamodel_type=datamodel_type, timeout=timeout)
                return "@@GAS_JSON@@" + json.dumps(d) + "@@END_GAS_JSON@@"

        b_str = _JsonStrBridge(mode="Edit", region_reply={"ok": True, "totalCells": 9, "validCells": 0, "region": [-10, -10, 10, 10]})
        r_str = asyncio.run(map_tools.invoke(_AgentWithStudioBridge(b_str), "map.inspect_region", {"center": [0, 0], "radius": 10}, ctx))
        self.assertTrue(r_str["ok"], r_str)
        self.assertEqual(r_str["region"], [-10.0, -10.0, 10.0, 10.0])


if __name__ == "__main__":
    unittest.main()
