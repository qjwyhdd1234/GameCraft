"""Regression suite for GameCraft v0.10.8 engine safety & versioning fixes.

Covers:
- P0-02: Shared ResolveTarget -> ValidateTarget -> Execute guard for VFX & writeback;
         0 Studio writes and 0 draft mutations when switching from project A to clone B;
         mid-batch studio switch halts immediately and reports completed/remaining IDs.
- P0-03: 3-way terrain voxel undo (before + after + current) protecting manual Studio edits
         on interior cells, bbox-edge cells, and intersecting brushes, plus post-undo readback.
- P1-05 & P2-11: Immutable assetVersionId revisions, strict draftVersionId verification on
         promote/writeback/save_version, frozen scatter plan execution without expectedPlacements,
         lightweight {planId, projectId} scatter commit, and non-empty instanceRefs.assetVersionId.
- P1-07: instanceRefs lifecycle status (active / removed / restored) across partial undo, failed redo,
         verified redo, and full undo tracking live vs active refs 2 -> 1 -> 2 -> 0.
"""
from __future__ import annotations

import json
import math
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any

from gas.engines.asset_vfx_workbench import AssetWorkbenchManager, VfxWorkbenchManager
from gas.engines.creation_flow import CreationFlowManager, link_placed_map_objects
from gas.engines.map_editor import (
    MapEditorEngine,
    build_write_terrain_voxels_luau,
    compute_three_way_voxel_merge,
    scatter_request,
)


def _encode_rle(grid: list[list[list[tuple[str, int]]]], rmin: list[int], rmax: list[int]) -> dict[str, Any]:
    sx, sy, sz = len(grid), len(grid[0]), len(grid[0][0])
    palette: list[str] = []
    pmap: dict[str, int] = {}
    runs: list[list[int]] = []
    cur_m = cur_o = None
    cur_c = 0
    for x in range(sx):
        for y in range(sy):
            for z in range(sz):
                mn, oi = grid[x][y][z]
                mid = pmap.get(mn)
                if mid is None:
                    palette.append(mn)
                    mid = len(palette)
                    pmap[mn] = mid
                if mid == cur_m and oi == cur_o:
                    cur_c += 1
                else:
                    if cur_c > 0 and cur_m is not None and cur_o is not None:
                        runs.append([cur_m, cur_o, cur_c])
                    cur_m, cur_o, cur_c = mid, oi, 1
    if cur_c > 0 and cur_m is not None and cur_o is not None:
        runs.append([cur_m, cur_o, cur_c])
    return {
        "ok": True,
        "min": list(rmin),
        "max": list(rmax),
        "size": [sx, sy, sz],
        "resolution": 4,
        "palette": palette,
        "runs": runs,
    }


def _decode_rle(snap: dict[str, Any]) -> list[list[list[tuple[str, int]]]]:
    sx, sy, sz = [int(v) for v in snap["size"]]
    pal = list(snap["palette"])
    flat: list[tuple[str, int]] = []
    for mi, oi, cnt in snap["runs"]:
        flat.extend([(str(pal[int(mi) - 1]), int(oi))] * int(cnt))
    idx = 0
    grid: list[list[list[tuple[str, int]]]] = []
    for _x in range(sx):
        plane: list[list[tuple[str, int]]] = []
        for _y in range(sy):
            row: list[tuple[str, int]] = []
            for _z in range(sz):
                row.append(flat[idx])
                idx += 1
            plane.append(row)
        grid.append(plane)
    return grid


class _VoxelWorldStudioDouble:
    """In-memory 3D voxel terrain double executing real ReadVoxels, FillBall, and 3-way WriteVoxels."""

    def __init__(self, studio_id: str = "studio-A") -> None:
        self.studio_id = studio_id
        self.voxels: dict[tuple[int, int, int], tuple[str, int]] = {}
        self.scripts: list[str] = []

    def has_live_connection(self) -> bool:
        return bool(self.studio_id)

    async def list_studios(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return [{"id": self.studio_id, "name": self.studio_id, "mode": "Edit"}] if self.studio_id else []

    def get_voxel(self, wx: int, wy: int, wz: int) -> tuple[str, int]:
        return self.voxels.get((wx, wy, wz), ("Grass", 1000) if wy < 0 else ("Air", 0))

    def set_voxel(self, wx: int, wy: int, wz: int, mat: str, occ_i: int = 1000) -> None:
        self.voxels[(wx, wy, wz)] = (mat, int(occ_i))

    def _read_region(self, rmin: list[int], rmax: list[int]) -> dict[str, Any]:
        sx = max(1, (rmax[0] - rmin[0]) // 4)
        sy = max(1, (rmax[1] - rmin[1]) // 4)
        sz = max(1, (rmax[2] - rmin[2]) // 4)
        grid = [
            [
                [self.get_voxel(rmin[0] + x * 4, rmin[1] + y * 4, rmin[2] + z * 4) for z in range(sz)]
                for y in range(sy)
            ]
            for x in range(sx)
        ]
        return _encode_rle(grid, rmin, rmax)

    def _write_region(self, rmin: list[int], snap: dict[str, Any]) -> None:
        grid = _decode_rle(snap)
        for x, plane in enumerate(grid):
            for y, row in enumerate(plane):
                for z, cell in enumerate(row):
                    self.set_voxel(rmin[0] + x * 4, rmin[1] + y * 4, rmin[2] + z * 4, cell[0], cell[1])

    async def execute_luau(self, script: str, studio_id: str = "", timeout: float = 10.0) -> dict[str, Any]:
        self.scripts.append(script)
        # 1. ReadVoxels snapshot
        if "Terrain:ReadVoxels(r, 4)" in script and "palette = palette" in script:
            m_mm = re.search(r"min\s*=\s*\{([^}]+)\},\s*max\s*=\s*\{([^}]+)\}", script)
            if not m_mm:
                return {"ok": False, "error": "bad_region"}
            rmin = [int(float(x.strip())) for x in m_mm.group(1).split(",")]
            rmax = [int(float(x.strip())) for x in m_mm.group(2).split(",")]
            return self._read_region(rmin, rmax)

        # 2. 3-way WriteVoxels undo
        m_bef = re.search(r'local beforeSnap = HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script)
        m_aft = re.search(r'local afterSnap = HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script)
        if m_bef and m_aft:
            before_snap = json.loads(json.loads(m_bef.group(1)))
            after_snap = json.loads(json.loads(m_aft.group(1)))
            current_snap = self._read_region(before_snap["min"], before_snap["max"])
            res = compute_three_way_voxel_merge(before_snap, after_snap, current_snap)
            if res["restoredCount"] > 0:
                self._write_region(before_snap["min"], res["mergedSnapshot"])
            return {
                "ok": res["ok"],
                "restored": res["conflictCount"] == 0,
                "partial": res["conflictCount"] > 0 and res["restoredCount"] > 0,
                "status": res["status"],
                "restoredCount": res["restoredCount"],
                "alreadyRestoredCount": res["alreadyRestoredCount"],
                "skippedUntouchedCount": res["skippedUntouchedCount"],
                "conflictCount": res["conflictCount"],
                "conflicts": res["conflicts"],
                "conflictBounds": res["conflictBounds"],
                "size": before_snap["size"],
            }

        # 3. FillBall sculpt
        m_ball = re.search(
            r"Terrain:FillBall\(Vector3\.new\(([-\d.]+),\s*([-\d.]+),\s*([-\d.]+)\),\s*([-\d.]+),\s*Enum\.Material\.(\w+)\)",
            script,
        )
        if m_ball:
            cx, cy, cz, rad = [float(m_ball.group(i)) for i in range(1, 5)]
            mat = m_ball.group(5)
            occ = 0 if mat == "Air" else 1000
            x0, x1 = int(math.floor((cx - rad) / 4) * 4), int(math.ceil((cx + rad) / 4) * 4)
            y0, y1 = int(math.floor((cy - rad) / 4) * 4), int(math.ceil((cy + rad) / 4) * 4)
            z0, z1 = int(math.floor((cz - rad) / 4) * 4), int(math.ceil((cz + rad) / 4) * 4)
            for wx in range(x0, x1 + 1, 4):
                for wy in range(y0, y1 + 1, 4):
                    for wz in range(z0, z1 + 1, 4):
                        if math.sqrt((wx + 2 - cx) ** 2 + (wy + 2 - cy) ** 2 + (wz + 2 - cz) ** 2) <= rad:
                            self.set_voxel(wx, wy, wz, mat, occ)
            return {"ok": True, "op": "raise", "material": mat}
        return {"ok": True}


class _SwitchableObjectStudio:
    """Switchable Roblox Studio double supporting place, read, delete, replace, and VFX attach."""

    def __init__(self, studio_id: str | None = "studio-A") -> None:
        self.studio_id = studio_id
        self.world: dict[str, dict[str, Any]] = {}
        self.destinations: list[tuple[str, str]] = []
        self.last_placed_items: list[dict[str, Any]] = []
        self.fail_next_readback = False
        self.switch_after_vfx_count: int | None = None
        self.switch_to: str = "studio-B"
        self._vfx_writes = 0

    def has_live_connection(self) -> bool:
        return bool(self.studio_id)

    async def list_studios(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        if not self.studio_id:
            return []
        return [{"id": self.studio_id, "name": self.studio_id, "mode": "Edit"}]

    async def execute_luau(self, script: str, studio_id: str = "", timeout: float = 10.0) -> dict[str, Any]:
        sid = studio_id or self.studio_id or ""
        # Place batch
        m_defs = re.search(r'local assetDefs = HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script)
        m_inst = re.search(r'local instances = HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script)
        if m_defs and m_inst:
            self.destinations.append((sid, "place"))
            defs = json.loads(json.loads(m_defs.group(1)))
            insts = json.loads(json.loads(m_inst.group(1)))
            self.last_placed_items = []
            placed = []
            for inst in insts:
                oid = str(inst["objectId"])
                if oid in self.world:
                    return {"ok": False, "error": "object_exists"}
                merged = dict(defs.get(str(inst.get("defKey") or "")) or {})
                merged.update(inst)
                self.last_placed_items.append(merged)
                rec = {
                    "objectId": oid,
                    "assetId": str(merged.get("assetId") or ""),
                    "assetVersionId": str(merged.get("assetVersionId") or ""),
                    "name": str(merged.get("name") or oid),
                    "path": f"Workspace.__GAS_MAP_WORLD__.{oid}",
                    "pos": list(merged.get("pos") or [0, 0, 0]),
                    "rotY": float(merged.get("rotY") or 0.0),
                    "scale": float(merged.get("scale") or 1.0),
                    "layer": str(merged.get("layer") or "default"),
                    "locked": bool(merged.get("locked", False)),
                    "fingerprint": f"fp_{oid}",
                }
                self.world[oid] = rec
                placed.append(rec)
            return {"ok": True, "placed": placed, "blocked": 0}

        # Delete objects
        if "d:Destroy()" in script:
            self.destinations.append((sid, "delete"))
            m_exp = re.search(r'local expected = HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script)
            removed = []
            if m_exp:
                exp_map = json.loads(json.loads(m_exp.group(1)))
                for oid in list(exp_map.keys()):
                    if oid in self.world:
                        self.world.pop(oid, None)
                        removed.append(oid)
            return {"ok": True, "removed": removed}

        # Read objects
        if "objects=found" in script:
            self.destinations.append((sid, "read"))
            if self.fail_next_readback:
                self.fail_next_readback = False
                return {"ok": True, "objects": {}}
            m_ids = re.search(r'HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script)
            wanted = json.loads(json.loads(m_ids.group(1))) if m_ids else []
            return {"ok": True, "objects": {oid: dict(self.world[oid]) for oid in wanted if oid in self.world}}

        # Replace in place
        if "local edit = HttpService:JSONDecode" in script:
            self.destinations.append((sid, "writeback"))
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

        # VFX attach
        m_vfx = re.search(r'local layers = HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script)
        if m_vfx:
            self.destinations.append((sid, "vfx_write"))
            self._vfx_writes += 1
            if self.switch_after_vfx_count is not None and self._vfx_writes >= self.switch_after_vfx_count:
                self.studio_id = self.switch_to
                self.switch_after_vfx_count = None
            layers = json.loads(json.loads(m_vfx.group(1)))
            oid_v = json.loads(re.search(r'targetObjectId=("[^"]*")', script).group(1))
            sk_v = json.loads(re.search(r'socketName=("[^"]*")', script).group(1))
            vid_v = json.loads(re.search(r'vfxId=("[^"]*")', script).group(1))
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
        return {"ok": True}


class TestAudit0108EngineSafety(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # ------------------------------------------------------------------
    # P0-02: Shared target guard blocks A -> clone B writes & draft edits
    # ------------------------------------------------------------------
    async def test_p0_02_vfx_cross_project_switch_zero_writes_and_midbatch_halt(self) -> None:
        studio = _SwitchableObjectStudio("studio-A")
        awb = AssetWorkbenchManager(self.data_dir)
        vwb = VfxWorkbenchManager(self.data_dir)
        me = MapEditorEngine(self.data_dir)
        cf = CreationFlowManager(self.data_dir)

        tree = awb.configure_parametric_tree(species="maple", name="红枫_P002")
        did = tree["draftId"]
        promo = await cf.promote_asset_to_map(
            draft_id=did, map_editor=me, asset_wb=awb, bridge=studio,
            mode="scatter", region=[-40, -40, 40, 40], max_items=3, min_spacing=8, seed=42,
        )
        self.assertTrue(promo["ok"])
        oids = promo["placedObjectIds"]
        self.assertEqual(len(oids), 3)

        # Switch to clone B (same objectIds exist in world!)
        studio.studio_id = "studio-B"
        studio.destinations.clear()
        before_sockets = list(awb.get_draft(did).get("vfxSockets") or [])

        # 1. attach_vfx_and_sync must refuse with 0 writes and 0 draft mutations
        res_vfx = await cf.attach_vfx_and_sync(
            vfx_id="wind_lantern_flame", draft_id=did, socket_name="Socket_Canopy",
            propagate_to_map=True, vfx_wb=vwb, asset_wb=awb, map_editor=me, bridge=studio,
        )
        self.assertFalse(res_vfx["ok"])
        self.assertEqual(res_vfx["errorCode"], "cross_project_target_mismatch")
        self.assertEqual(studio.destinations, [])
        self.assertEqual(awb.get_draft(did).get("vfxSockets") or [], before_sockets)

        # 2. writeback_draft_to_map also blocked with 0 writes
        res_wb = await cf.writeback_draft_to_map(
            draft_id=did, map_editor=me, asset_wb=awb, bridge=studio, scope="all",
        )
        self.assertFalse(res_wb["ok"])
        self.assertIn("跨工程", res_wb["error"])
        self.assertEqual(studio.destinations, [])

        # 3. Direct batch_attach_vfx blocked with 0 writes
        res_batch_block = await vwb.batch_attach_vfx(
            "wind_lantern_flame",
            [{"objectId": oid, "socketName": "Socket_Canopy"} for oid in oids],
            studio=studio,
            library=me.library,
            instance_refs=cf._state["instanceRefs"],
        )
        self.assertFalse(res_batch_block["ok"])
        self.assertEqual(res_batch_block["status"], "blocked_cross_project")
        self.assertEqual(studio.destinations, [])

        # 4. Direct attach_vfx_to_socket blocked with 0 writes
        res_single_block = await vwb.attach_vfx_to_socket(
            studio, vfx_id="wind_lantern_flame", target_object_id=oids[0],
            socket_name="Socket_Canopy", expected_studio_id="studio-A",
        )
        self.assertFalse(res_single_block["ok"])
        self.assertEqual(res_single_block["error"], "studio_mismatch")
        self.assertEqual(studio.destinations, [])

        # 5. Mid-batch switch A -> B after 1st target halts immediately and reports completed/remaining IDs
        studio.studio_id = "studio-A"
        studio.destinations.clear()
        studio.switch_after_vfx_count = 1
        studio.switch_to = "studio-B"
        res_mid = await vwb.batch_attach_vfx(
            "wind_lantern_flame",
            [{"objectId": oid, "socketName": "Socket_Canopy"} for oid in oids],
            studio=studio,
            library=me.library,
            instance_refs=cf._state["instanceRefs"],
        )
        self.assertFalse(res_mid["ok"])
        self.assertTrue(res_mid["halted"])
        self.assertEqual(res_mid["status"], "halted_studio_mismatch")
        self.assertEqual(res_mid["completedObjectIds"], [oids[0]])
        self.assertEqual(res_mid["remainingObjectIds"], [oids[1], oids[2]])
        # Ensure ZERO writes ever hit studio-B
        self.assertFalse(any(sid == "studio-B" for sid, kind in studio.destinations if kind == "vfx_write"))

    # ------------------------------------------------------------------
    # P0-03: 3-way terrain voxel undo protects manual edits
    # ------------------------------------------------------------------
    async def test_p0_03_three_way_terrain_undo_interior_edge_and_intersecting(self) -> None:
        studio = _VoxelWorldStudioDouble("studio-A")
        me = MapEditorEngine(self.data_dir)

        # Case 1: Interior manual edit preserved; untouched sculpted cells restored
        sc1 = await me.sculpt_terrain(studio, op="raise", center=[0, 0, 0], radius=8, height=4, material="Rock")
        self.assertTrue(sc1["ok"])
        self.assertTrue(sc1["terrainOp"]["reversible"])
        self.assertNotIn("voxelSnapshot", sc1["terrainOp"])
        self.assertNotIn("afterVoxelSnapshot", sc1["terrainOp"])
        rmin = sc1["terrainOp"]["regionMin"]
        rmax = sc1["terrainOp"]["regionMax"]

        # Verify emitted Luau contains both beforeSnap and afterSnap
        raw_rec = [t for t in me._load()["terrainHistory"] if t["opId"] == sc1["terrainOp"]["opId"]][0]
        undo_luau = build_write_terrain_voxels_luau(raw_rec["voxelSnapshot"], raw_rec["afterVoxelSnapshot"])
        self.assertIn("beforeSnap", undo_luau)
        self.assertIn("afterSnap", undo_luau)

        # Pick an interior Rock cell modified by the brush AND an untouched bbox corner cell
        interior_cell = None
        edge_cell = None
        before_grid = _decode_rle(raw_rec["voxelSnapshot"])
        after_grid = _decode_rle(raw_rec["afterVoxelSnapshot"])
        for x in range(len(before_grid)):
            for y in range(len(before_grid[0])):
                for z in range(len(before_grid[0][0])):
                    coord = (rmin[0] + x * 4, rmin[1] + y * 4, rmin[2] + z * 4)
                    if before_grid[x][y][z] != after_grid[x][y][z] and interior_cell is None:
                        interior_cell = (coord, before_grid[x][y][z])
                    elif before_grid[x][y][z] == after_grid[x][y][z] and edge_cell is None:
                        edge_cell = coord
        self.assertIsNotNone(interior_cell)
        self.assertIsNotNone(edge_cell)

        int_coord, _int_before = interior_cell
        # Simulate manual Studio edits: one inside the brush, one at untouched bbox edge
        studio.set_voxel(*int_coord, "Sand", 750)
        studio.set_voxel(*edge_cell, "Snow", 1000)

        undo1 = await me.undo_terrain_op(studio, sc1["terrainOp"]["opId"])
        self.assertTrue(undo1["ok"])
        self.assertEqual(undo1["status"], "partially_undone")
        self.assertEqual(undo1["conflictCount"], 1)
        self.assertGreater(undo1["restoredCount"], 0)
        self.assertGreater(undo1["skippedUntouchedCount"], 0)
        self.assertTrue(undo1["readbackVerified"])
        # Manual interior edit preserved, manual bbox-edge edit preserved!
        self.assertEqual(studio.get_voxel(*int_coord), ("Sand", 750))
        self.assertEqual(studio.get_voxel(*edge_cell), ("Snow", 1000))
        # Conflict details include worldPos and current/before/after
        self.assertEqual(undo1["conflicts"][0]["worldPos"], list(int_coord))
        self.assertEqual(undo1["conflicts"][0]["current"], ["Sand", 750])

        # Case 2: Intersecting brushes (out-of-order blocked; LIFO preserves manual edit)
        studio2 = _VoxelWorldStudioDouble("studio-A")
        me2 = MapEditorEngine(self.data_dir / "intersect")
        b1 = await me2.sculpt_terrain(studio2, op="raise", center=[0, 0, 0], radius=12, height=4, material="Rock")
        b2 = await me2.sculpt_terrain(studio2, op="raise", center=[8, 0, 0], radius=12, height=4, material="Basalt")
        self.assertTrue(b1["ok"] and b2["ok"])

        ooo = await me2.undo_terrain_op(studio2, b1["terrainOp"]["opId"])
        self.assertFalse(ooo["ok"])
        self.assertEqual(ooo["error"], "overlap_conflict")

        # Edit a cell inside the overlap zone (modified by both brushes)
        studio2.set_voxel(4, 0, 0, "Ice", 900)
        u2 = await me2.undo_terrain_op(studio2, b2["terrainOp"]["opId"])
        self.assertTrue(u2["ok"])
        self.assertEqual(u2["status"], "partially_undone")
        self.assertEqual(studio2.get_voxel(4, 0, 0), ("Ice", 900))
        # Note: partially_undone b2 does not block undoing b1; b1 must still preserve Ice at (4,0,0)!
        u1 = await me2.undo_terrain_op(studio2, b1["terrainOp"]["opId"])
        self.assertTrue(u1["ok"])
        self.assertEqual(studio2.get_voxel(4, 0, 0), ("Ice", 900))

        # Case 3: Missing afterVoxelSnapshot refuses blind overwrite
        me3 = MapEditorEngine(self.data_dir / "legacy")
        sc_leg = await me3.sculpt_terrain(studio2, op="raise", center=[64, 0, 64], radius=8, height=4, material="Rock")
        self.assertTrue(sc_leg["ok"])
        st = me3._load()
        st["terrainHistory"][-1].pop("afterVoxelSnapshot", None)
        me3._state = st
        me3._save()
        u_leg = await me3.undo_terrain_op(studio2, sc_leg["terrainOp"]["opId"])
        self.assertFalse(u_leg["ok"])
        self.assertEqual(u_leg["error"], "missing_after_voxel_snapshot")

    # ------------------------------------------------------------------
    # P1-05 & P2-11: Immutable assetVersionId + frozen planId execution
    # ------------------------------------------------------------------
    async def test_p1_05_immutable_asset_version_and_frozen_plan_commit(self) -> None:
        studio = _SwitchableObjectStudio("studio-A")
        awb = AssetWorkbenchManager(self.data_dir)
        me = MapEditorEngine(self.data_dir)
        cf = CreationFlowManager(self.data_dir)

        tree = awb.configure_parametric_tree(species="maple", name="红枫_v1", lod_level=0)
        did = tree["draftId"]
        old_draft_ver = tree["draft"]["versionId"]
        orig_parts = len(tree["parts"])
        self.assertGreaterEqual(orig_parts, 20)

        # Register v1 (LOD0, 31 parts)
        reg1 = await cf.promote_asset_to_map(
            draft_id=did, map_editor=me, asset_wb=awb, bridge=studio,
            mode="register", draft_version_id=old_draft_ver,
        )
        self.assertTrue(reg1["ok"])
        aid = reg1["assetId"]
        av1 = reg1["assetVersionId"]
        self.assertTrue(av1.startswith("av_"))

        # Preview scatter with planId (Agent path, no expectedPlacements!)
        params = {
            "assetIds": [aid],
            "region": [-40, -40, 40, 40],
            "maxItems": 2,
            "seed": 54,
            "density": 0.02,
            "minSpacing": 6,
            "projectId": "project-A",
        }
        pre = await scatter_request(me, params, apply=False, bridge=studio)
        self.assertTrue(pre["ok"])
        self.assertEqual(pre["assetVersions"][aid], av1)
        plan_id = pre["planId"]

        # Mutate draft to LOD4 (2 parts) and try registering with STALE draftVersionId -> REJECTED!
        changed = awb.configure_parametric_tree(draft_id=did, species="winter_dead", lod_level=4)
        new_draft_ver = changed["draft"]["versionId"]
        self.assertNotEqual(old_draft_ver, new_draft_ver)

        stale_reg = await cf.promote_asset_to_map(
            draft_id=did, map_editor=me, asset_wb=awb, bridge=studio,
            mode="register", draft_version_id=old_draft_ver,
        )
        self.assertFalse(stale_reg["ok"])
        self.assertEqual(stale_reg["error"], "stale_draft_version")

        # Register new version with current draftVersionId -> NEW immutable assetVersionId
        reg2 = await cf.promote_asset_to_map(
            draft_id=did, map_editor=me, asset_wb=awb, bridge=studio,
            mode="register", draft_version_id=new_draft_ver,
        )
        self.assertTrue(reg2["ok"])
        av2 = reg2["assetVersionId"]
        self.assertNotEqual(av1, av2)
        # Historical revision av1 MUST remain immutable (still 31 parts!)
        self.assertEqual(len(me.library.get_asset_version(av1)["parts"]), orig_parts)
        self.assertEqual(len(me.library.get_asset_version(av2)["parts"]), 2)

        # Lightweight P2-11 commit using ONLY {planId, projectId} (no region/assetIds/expectedPlacements)
        # MUST place frozen 31-part av1 geometry, NOT mutated 2-part av2!
        applied = await scatter_request(
            me,
            {"planId": plan_id, "projectId": "project-A"},
            apply=True,
            bridge=studio,
        )
        self.assertTrue(applied["ok"], applied)
        self.assertEqual(len(studio.last_placed_items), 2)
        self.assertEqual(len(studio.last_placed_items[0]["parts"]), orig_parts)
        self.assertEqual(studio.last_placed_items[0]["assetVersionId"], av1)

        linked = link_placed_map_objects(cf, me, applied, project_id="project-A")
        self.assertEqual(linked, 2)
        oid0 = applied["objects"][0]["objectId"]
        ref0 = cf._state["instanceRefs"][oid0]
        self.assertEqual(ref0["assetVersionId"], av1)
        self.assertEqual(ref0["status"], "active")

        # Stale assetVersions mismatch on commit rejected
        bad_ver = await scatter_request(
            me,
            {"planId": plan_id, "projectId": "project-A", "assetVersions": {aid: av2}},
            apply=True,
            bridge=studio,
        )
        self.assertFalse(bad_ver["ok"])
        self.assertIn("版本", bad_ver["error"])

        # Stale draftVersionId rejected on writeback
        stale_wb = await cf.writeback_draft_to_map(
            draft_id=did, map_editor=me, asset_wb=awb, bridge=studio,
            scope="single", draft_version_id=old_draft_ver,
        )
        self.assertFalse(stale_wb["ok"])
        self.assertEqual(stale_wb["error"], "stale_draft_version")

    # ------------------------------------------------------------------
    # P1-06 backend: save_version persists manual parts on existing draftId
    # ------------------------------------------------------------------
    def test_p1_06_save_version_persists_manual_parts_and_checks_version(self) -> None:
        awb = AssetWorkbenchManager(self.data_dir)
        tree = awb.configure_parametric_tree(species="maple", name="手动加部件测试", lod_level=4)
        did = tree["draftId"]
        v1 = tree["draft"]["versionId"]
        manual_parts = list(tree["parts"]) + [
            {"name": "ManualLantern", "shape": "block", "size": [1, 1, 1], "pos": [0, 3, 2], "color": "#ffaa33"}
        ]
        # Stale version rejected
        bad = awb.save_version(did, parts=manual_parts, expected_version_id="v_stale")
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["error"], "stale_draft_version")

        # Valid save updates parts in-place keeping same draftId
        saved = awb.save_version(did, parts=manual_parts, scale_xyz=[1.2, 1.0, 1.2], expected_version_id=v1, label="manual_edit")
        self.assertTrue(saved["ok"])
        self.assertEqual(saved["draftId"], did)
        self.assertNotEqual(saved["versionId"], v1)
        reloaded = AssetWorkbenchManager(self.data_dir).get_draft(did)
        self.assertTrue(any(p.get("name") == "ManualLantern" for p in reloaded["parts"]))
        self.assertEqual(reloaded["scaleXYZ"], [1.2, 1.0, 1.2])

    # ------------------------------------------------------------------
    # P1-07: instanceRef lifecycle sync 2 -> 1 -> 2 -> 0 across undo/redo
    # ------------------------------------------------------------------
    async def test_p1_07_instance_ref_lifecycle_tracks_2_1_2_0(self) -> None:
        studio = _SwitchableObjectStudio("studio-A")
        awb = AssetWorkbenchManager(self.data_dir)
        vwb = VfxWorkbenchManager(self.data_dir)
        me = MapEditorEngine(self.data_dir)
        cf = CreationFlowManager(self.data_dir)

        tree = awb.configure_parametric_tree(species="maple", name="生命周期测试树")
        did = tree["draftId"]
        promo = await cf.promote_asset_to_map(
            draft_id=did, map_editor=me, asset_wb=awb, bridge=studio,
            mode="scatter", region=[-40, -40, 40, 40], max_items=2, min_spacing=8, seed=77,
        )
        self.assertTrue(promo["ok"])
        batch_id = promo["mapResult"]["batchId"]
        oid1, oid2 = promo["placedObjectIds"]

        trajectory: list[tuple[int, int]] = []
        trajectory.append((len(studio.world), len(cf.active_instance_refs(did))))
        self.assertEqual(trajectory[-1], (2, 2))

        # Lock oid1 and partially undo (removes oid2)
        studio.world[oid1]["locked"] = True
        p_undo = await me.undo_batches(studio, batch_ids=[batch_id], skip_conflicts=True)
        self.assertTrue(p_undo["ok"])
        trajectory.append((len(studio.world), len(cf.active_instance_refs(did))))
        self.assertEqual(trajectory[-1], (1, 1))
        # History preserved!
        self.assertEqual(len(cf._state["instanceRefs"]), 2)
        self.assertEqual(cf._state["instanceRefs"][oid1]["status"], "active")
        self.assertEqual(cf._state["instanceRefs"][oid2]["status"], "removed")

        # VFX sync during partial undo touches ONLY active oid1
        studio.destinations.clear()
        vfx_mid = await cf.attach_vfx_and_sync(
            vfx_id="wind_lantern_flame", draft_id=did, socket_name="Socket_Canopy",
            propagate_to_map=True, vfx_wb=vwb, asset_wb=awb, map_editor=me, bridge=studio,
        )
        self.assertTrue(vfx_mid["ok"])
        self.assertEqual(vfx_mid["syncedMapObjectIds"], [oid1])
        self.assertEqual(vfx_mid["skippedInactiveObjectIds"], [oid2])

        # Failed redo readback must NOT reactivate oid2
        studio.fail_next_readback = True
        bad_redo = await me.redo_last_batch(studio)
        self.assertFalse(bad_redo["ok"])
        self.assertEqual(len(cf.active_instance_refs(did)), 1)
        self.assertEqual(cf._state["instanceRefs"][oid2]["status"], "removed")

        # Remove oid2 left behind by failed readback simulation before valid redo retry
        studio.world.pop(oid2, None)
        ok_redo = await me.redo_last_batch(studio)
        self.assertTrue(ok_redo["ok"], ok_redo)
        trajectory.append((len(studio.world), len(cf.active_instance_refs(did))))
        self.assertEqual(trajectory[-1], (2, 2))
        self.assertEqual(cf._state["instanceRefs"][oid2]["status"], "restored")

        # Unlock oid1 and full undo
        studio.world[oid1]["locked"] = False
        f_undo = await me.undo_batches(studio, batch_ids=[batch_id])
        self.assertTrue(f_undo["ok"])
        trajectory.append((len(studio.world), len(cf.active_instance_refs(did))))
        self.assertEqual(trajectory, [(2, 2), (1, 1), (2, 2), (0, 0)])

        # VFX sync after full undo executes 0 Studio writes
        studio.destinations.clear()
        vfx_zero = await cf.attach_vfx_and_sync(
            vfx_id="wind_lantern_flame", draft_id=did, socket_name="Socket_Canopy",
            propagate_to_map=True, vfx_wb=vwb, asset_wb=awb, map_editor=me, bridge=studio,
        )
        self.assertTrue(vfx_zero["ok"])
        self.assertEqual(vfx_zero["syncedMapObjectIds"], [])
        self.assertEqual(len(vfx_zero["skippedInactiveObjectIds"]), 2)
        self.assertEqual(studio.destinations, [])

        # Explicit writeback targeting a removed instance is rejected
        wb_removed = await cf.writeback_draft_to_map(
            draft_id=did, map_editor=me, asset_wb=awb, bridge=studio, target_object_ids=[oid1],
        )
        self.assertFalse(wb_removed["ok"])
        self.assertEqual(wb_removed["error"], "target_instance_removed")


if __name__ == "__main__":
    unittest.main()
