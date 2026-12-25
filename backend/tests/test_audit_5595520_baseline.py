"""Behavioral regression baseline for GameCraft 5595520 (v0.10.3-fix) re-audit findings.

Covers every backend, Agent tool, and Three.js geometry finding in audit.md:
- P0-02: Map scatter preview bound to Studio project/session (no cross-project write A -> B)
- P0-03: Same-project terrain undo requires pre-write voxel snapshot & bridge refusal fails outer ok
- P1-01: Two-step register -> map preview -> scatter apply preserves draft link for writeback & extract
- P1-02: Geometry consistency across preview (cone), placement, and writeback (full parts)
- P1-03: Map redo freezes original asset version & scale (unaffected by later library LOD edits)
- P1-04: Agent LocalToolExecutor vfx_workbench_action(batch_attach) awaits coroutine & passes studio
- P1-05: Locked draft attach_vfx_and_sync fails truthfully (no ok=True / no history / no propagation)
- P1-06: LOD triangle counts match actual Three.js RenderStage3D preview geometry & separate export status
- P1-07: Contrastive voice negation ("换成橡树而不是红枫") selects target and excludes negated species
- P1-08: Monotonic v0.10.4 version & updater compatibility across old and new comparators
- P2-02: Map batch Luau deduplicates repeated asset definitions instead of serializing parts per instance
"""
from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
import tempfile
import unittest
import warnings
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from gas.agent.tools import LocalToolExecutor
from gas.app import create_app
from gas.config import ConfigStore
from gas.db import StudioDB
from gas.engines.asset_vfx_workbench import AssetWorkbenchManager, VfxWorkbenchManager
from gas.engines.creation_flow import CreationFlowManager
from gas.engines.map_editor import MapEditorEngine, build_place_map_batch_luau
from backend.tests.legacy_tree_fixture import generate_tree_parts, normalize_tree_recipe, parse_tree_voice_patch
from gas.engines.updater import is_newer_version


REPO_ROOT = Path(__file__).resolve().parents[2]


class SwitchableStudioDouble:
    """Switchable recording Roblox Studio bridge double (studio-A <-> studio-B)."""

    def __init__(self, studio_id: str | None = "studio-A") -> None:
        self.studio_id = studio_id
        self.calls: list[dict[str, Any]] = []
        self.destinations: list[tuple[str, str]] = []
        self.reject_next_write = False
        self.world: dict[str, dict[str, Any]] = {}
        self.last_replace_edit: dict[str, Any] | None = None
        self.last_placed_items: list[dict[str, Any]] = []

    def switch_studio(self, studio_id: str | None) -> None:
        self.studio_id = studio_id

    def has_live_connection(self) -> bool:
        return bool(self.studio_id)

    async def list_studios(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        if not self.studio_id:
            return []
        return [{"id": self.studio_id, "name": f"Studio-{self.studio_id}", "mode": "Edit"}]

    async def execute_luau(self, script: str, studio_id: str = "", timeout: float = 10.0) -> dict[str, Any]:
        effective_studio = studio_id or self.studio_id or ""
        is_read = "objects=found" in script or ("Terrain:ReadVoxels(r, 4)" in script and "palette = palette" in script)
        kind = "read" if is_read else "write"
        self.calls.append({"studio_id": effective_studio, "kind": kind, "script": script})
        self.destinations.append((effective_studio, kind))

        if self.reject_next_write and not is_read:
            self.reject_next_write = False
            return {"ok": False, "error": "studio_rejected_write"}

        # 1. Placement script (supports both inline items and shared assetDefs + instances)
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
            self.last_placed_items = raw_items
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
                    "scale": float(it.get("scale") or 1.0),
                    "partCount": len(it.get("parts") or []),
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
        if is_read:
            if "Terrain:ReadVoxels(r, 4)" in script and "palette = palette" in script:
                if getattr(self, "fail_voxel_snapshot", False):
                    return {"ok": False, "error": "simulated_snapshot_failure"}
                m_mm = re.search(r"min\s*=\s*\{([^}]+)\},\s*max\s*=\s*\{([^}]+)\}", script)
                if m_mm:
                    rmin = [int(float(x.strip())) for x in m_mm.group(1).split(",")]
                    rmax = [int(float(x.strip())) for x in m_mm.group(2).split(",")]
                    sz = [max(1, (rmax[i] - rmin[i]) // 4) for i in range(3)]
                    return {"ok": True, "min": rmin, "max": rmax, "size": sz, "resolution": 4, "palette": ["Air"], "runs": [[1, 0, sz[0] * sz[1] * sz[2]]]}
            m_ids = re.search(r'HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script)
            wanted = json.loads(json.loads(m_ids.group(1))) if m_ids else []
            found = {
                oid: {
                    "objectId": self.world[oid]["objectId"],
                    "assetId": self.world[oid]["assetId"],
                    "name": self.world[oid]["name"],
                    "path": self.world[oid]["path"],
                    "pos": self.world[oid]["pos"],
                    "rotY": self.world[oid]["rotY"],
                    "layer": self.world[oid]["layer"],
                    "locked": self.world[oid]["locked"],
                    "fingerprint": self.world[oid]["fingerprint"],
                }
                for oid in wanted
                if oid in self.world
            }
            return {"ok": True, "objects": found}

        # 4. Asset replace_in_place command
        m_edit = re.search(r'local edit = HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script)
        if m_edit:
            edit = json.loads(json.loads(m_edit.group(1)))
            self.last_replace_edit = edit
            draft = edit.get("draft") or {}
            replaced = []
            for oid in edit.get("ids") or []:
                snap = {
                    "objectId": oid,
                    "versionId": draft.get("versionId"),
                    "assetName": draft.get("assetName"),
                    "pos": [0, 0, 0],
                }
                replaced.append({
                    "objectId": oid,
                    "assetName": draft.get("assetName"),
                    "versionId": draft.get("versionId"),
                    "pos": [0, 0, 0],
                    "layer": "foliage",
                    "previous": {"objectId": oid},
                    "after": snap,
                })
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
            return {
                "ok": True,
                "targetObjectId": oid_v,
                "socketName": sk_v,
                "socketPath": f"Workspace.{oid_v}.{sk_v}",
                "vfxId": vid_v,
                "mountedLayers": mounted,
            }

        payload = {"ok": True, "applied": True}
        return {"ok": True, "output": f"GC_BRIDGE_JSON:{json.dumps(payload)}", **payload}

    async def close(self) -> None:
        return None


class TestAudit5595520Baseline(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _make_app_client(self, studio: SwitchableStudioDouble) -> TestClient:
        cfg_store = ConfigStore(self.data_dir / "config.json")
        db = StudioDB(self.data_dir / "studio.db")
        app = create_app(config_store=cfg_store, db=db, studio_bridge=studio)
        return TestClient(app)

    # ------------------------------------------------------------------
    # P0-02: Preview in studio-A must NEVER apply into studio-B
    # ------------------------------------------------------------------
    def test_p0_02_map_scatter_preview_bound_to_studio_project(self) -> None:
        studio = SwitchableStudioDouble(studio_id="studio-A")
        client = self._make_app_client(studio)

        est = client.post(
            "/api/map-editor/scatter/estimate",
            json={
                "projectId": "project-A",
                "assetIds": ["camp_pine_tree"],
                "region": [-20, -20, 20, 20],
                "maxItems": 3,
                "minSpacing": 6,
                "seed": 42,
            },
        )
        self.assertEqual(est.status_code, 200)
        est_body = est.json()
        self.assertTrue(est_body.get("ok"))
        self.assertTrue(est_body.get("planId"), "Preview must return a server-side planId bound to studio-A")

        # Switch live connection to studio-B before submitting the preview
        studio.switch_studio("studio-B")
        studio.destinations.clear()

        apply_res = client.post(
            "/api/map-editor/scatter/apply",
            json={
                "projectId": "project-A",
                "planId": est_body.get("planId"),
                "assetIds": ["camp_pine_tree"],
                "region": [-20, -20, 20, 20],
                "maxItems": 3,
                "minSpacing": 6,
                "seed": 42,
                "expectedPlacements": est_body.get("placements") or [],
            },
        )
        apply_body = apply_res.json()
        self.assertFalse(apply_body.get("ok"), f"Cross-project apply to studio-B must be rejected: {apply_body}")
        self.assertEqual(
            [d for d in studio.destinations if d[0] == "studio-B"],
            [],
            f"Must emit 0 writes/reads to studio-B, got {studio.destinations}",
        )

    # ------------------------------------------------------------------
    # P0-03: Same-project terrain undo requires voxel snapshot; refusal fails outer ok
    # ------------------------------------------------------------------
    def test_p0_03_terrain_undo_requires_voxel_snapshot_and_bridge_failure_propagates(self) -> None:
        me = MapEditorEngine(self.data_dir)
        studio = SwitchableStudioDouble(studio_id="studio-A")

        # 1. Bridge refusal on forward sculpt must fail outer ok=False
        studio.reject_next_write = True
        refused = asyncio.run(me.sculpt_terrain(studio, op="raise", center=[0, 0, 0], radius=16, height=8))
        self.assertFalse(refused.get("ok"), f"Bridge rejection must fail outer ok, got {refused}")

        # 2a. Missing/failed pre-write voxel snapshot must refuse sculpt upfront and refuse undo
        studio.fail_voxel_snapshot = True
        no_snap = asyncio.run(me.sculpt_terrain(studio, op="raise", center=[0, 0, 0], radius=16, height=8))
        studio.fail_voxel_snapshot = False
        self.assertFalse(no_snap.get("ok"))
        self.assertFalse(no_snap["terrainOp"]["reversible"])
        undo_no_snap = asyncio.run(me.undo_terrain_op(studio, no_snap["terrainOp"]["opId"]))
        self.assertFalse(undo_no_snap.get("ok"))

        # 2b. Forward raise with valid pre-write voxel snapshot restores via WriteVoxels (never FillBall(Air))
        ok_raise = asyncio.run(me.sculpt_terrain(studio, op="raise", center=[0, 0, 0], radius=16, height=8))
        self.assertTrue(ok_raise.get("ok"))
        self.assertTrue(ok_raise["terrainOp"]["reversible"])
        op_id = ok_raise["terrainOp"]["opId"]
        studio.calls.clear()

        undo_res = asyncio.run(me.undo_terrain_op(studio, op_id))
        self.assertTrue(undo_res.get("ok"), undo_res)
        emitted_scripts = "\n".join(c["script"] for c in studio.calls)
        self.assertIn("WriteVoxels", emitted_scripts)
        self.assertNotIn(
            "FillBall",
            emitted_scripts,
            "Terrain undo must restore via WriteVoxels snapshot instead of destructive FillBall(Air)",
        )

    # ------------------------------------------------------------------
    # P1-01: Two-step register -> map preview -> apply preserves draft link
    # ------------------------------------------------------------------
    def test_p1_01_two_step_register_then_map_scatter_preserves_draft_link(self) -> None:
        studio = SwitchableStudioDouble(studio_id="studio-A")
        client = self._make_app_client(studio)

        parts = generate_tree_parts(normalize_tree_recipe({"trunkHeight": 9.0}, species="maple"))["parts"]
        cfg = client.post("/api/workbench/assets/draft", json={"name": "AutumnMaple", "parts": parts})
        self.assertEqual(cfg.status_code, 200)
        draft_id = cfg.json()["draft"]["draftId"]

        # 2. Register into asset library ("入库去地图撒树")
        reg = client.post(
            "/api/workbench/flow/promote-to-map",
            json={"draftId": draft_id, "mode": "register"},
        )
        self.assertEqual(reg.status_code, 200)
        asset_id = reg.json()["assetId"]

        # 3. Preview & apply in Map Editor
        est = client.post(
            "/api/map-editor/scatter/estimate",
            json={"projectId": "project-A", "assetIds": [asset_id], "region": [-20, -20, 20, 20], "maxItems": 2, "minSpacing": 8, "seed": 7},
        )
        est_body = est.json()
        app_res = client.post(
            "/api/map-editor/scatter/apply",
            json={
                "projectId": "project-A",
                "planId": est_body.get("planId"),
                "assetIds": [asset_id],
                "region": [-20, -20, 20, 20],
                "maxItems": 2,
                "minSpacing": 8,
                "seed": 7,
                "expectedPlacements": est_body.get("placements") or [],
            },
        )
        app_body = app_res.json()
        self.assertTrue(app_body.get("ok"), f"Map apply failed: {app_body}")
        batch_obj = app_body.get("batch") or {}
        placed_ids = (
            app_body.get("objectIds")
            or batch_obj.get("objectIds")
            or [p["objectId"] for p in (app_body.get("placed") or app_body.get("committedObjects") or batch_obj.get("committedObjects") or [])]
        )
        self.assertGreaterEqual(len(placed_ids), 1, f"Expected placed object IDs in apply response: {app_body}")

        # 4. Writeback from draft must find linked map objects
        wb = client.post(
            "/api/workbench/flow/writeback",
            json={"draftId": draft_id, "projectId": "project-A", "scope": "all"},
        )
        wb_body = wb.json()
        self.assertTrue(wb_body.get("ok"), f"Writeback after 2-step map scatter failed: {wb_body}")

        # 5. Extract map object back to workbench must reuse original parametric tree draft
        ext = client.post("/api/workbench/flow/extract-from-map", json={"objectId": placed_ids[0]})
        ext_body = ext.json()
        self.assertTrue(ext_body.get("ok"))
        self.assertTrue(ext_body.get("reused"), f"Extract lost draft linkage: {ext_body}")
        self.assertEqual(ext_body.get("draftId"), draft_id)
        self.assertEqual(ext_body["draft"]["parts"], parts)
        self.assertGreater(len((ext_body.get("draft") or {}).get("parts") or []), 0)

    # ------------------------------------------------------------------
    # P1-02: Cone geometry & writeback must carry full versioned parts
    # ------------------------------------------------------------------
    def test_p1_02_geometry_consistency_cone_and_writeback_parts(self) -> None:
        pine = generate_tree_parts(normalize_tree_recipe({}, species="pine"))
        cone_parts = [p for p in pine["parts"] if p.get("shape") == "cone"]
        self.assertGreater(len(cone_parts), 0)

        # Placement Luau must not silently flatten every cone into a plain Cylinder without cone/mesh representation
        luau = build_place_map_batch_luau([
            {
                "objectId": "gc_pine_cone_1",
                "assetId": "custom_pine",
                "name": "CustomPine",
                "pos": [0, 0, 0],
                "rotY": 0,
                "scale": 1.0,
                "parts": pine["parts"],
                "proceduralType": "tree",
                "vfxSockets": pine["sockets"],
            }
        ])
        self.assertNotIn(
            'sh == "cylinder" or sh == "cone"',
            luau,
            "Placement Luau must not equate cone directly to plain Cylinder",
        )

        # Writeback of edited red maple must include versioned parts in the replace_in_place payload
        studio = SwitchableStudioDouble(studio_id="studio-A")
        client = self._make_app_client(studio)
        parts = generate_tree_parts(normalize_tree_recipe({"lodLevel": 0}, species="maple"))["parts"]
        cfg = client.post("/api/workbench/assets/draft", json={"name": "MapleWB", "parts": parts})
        draft_id = cfg.json()["draft"]["draftId"]
        pro = client.post(
            "/api/workbench/flow/promote-to-map",
            json={"draftId": draft_id, "mode": "place", "position": [0, 0, 0]},
        )
        oid = pro.json()["placedObjectIds"][0]

        parts = generate_tree_parts(normalize_tree_recipe({"trunkHeight": 13.0}, species="maple"))["parts"]
        self.assertTrue(client.post(f"/api/workbench/assets/{draft_id}/versions/save", json={"parts": parts}).json()["ok"])
        studio.last_replace_edit = None
        wb = client.post(
            "/api/workbench/flow/writeback",
            json={"draftId": draft_id, "scope": "selected", "targetObjectIds": [oid]},
        )
        self.assertTrue(wb.json().get("ok"))
        self.assertIsNotNone(studio.last_replace_edit)
        draft_payload = (studio.last_replace_edit or {}).get("draft") or {}
        self.assertGreater(
            len(draft_payload.get("parts") or []),
            5,
            f"Writeback payload dropped parts list: keys={list(draft_payload.keys())}",
        )

    # ------------------------------------------------------------------
    # P1-03: Map redo must restore original asset version (31 parts) & original scale
    # ------------------------------------------------------------------
    def test_p1_03_map_redo_preserves_original_asset_version_and_scale(self) -> None:
        studio = SwitchableStudioDouble(studio_id="studio-A")
        client = self._make_app_client(studio)

        # 1. Create LOD0 red maple (31 parts) and scatter 2 trees
        parts = generate_tree_parts(normalize_tree_recipe({"lodLevel": 0}, species="maple"))["parts"]
        cfg = client.post("/api/workbench/assets/draft", json={"name": "RedoMaple", "parts": parts})
        draft_id = cfg.json()["draft"]["draftId"]
        orig_part_count = len(cfg.json()["draft"]["parts"])
        self.assertGreaterEqual(orig_part_count, 20)

        pro = client.post(
            "/api/workbench/flow/promote-to-map",
            json={"draftId": draft_id, "mode": "scatter", "region": [-20, -20, 20, 20], "maxItems": 2, "minSpacing": 8, "seed": 42},
        )
        self.assertTrue(pro.json().get("ok"))
        orig_scales = {it["objectId"]: float(it.get("scale", 1.0)) for it in studio.last_placed_items}
        self.assertTrue(any(abs(s - 1.0) > 1e-3 for s in orig_scales.values()), f"Expected non-1.0 scatter scales, got {orig_scales}")

        # 2. Undo the scatter batch
        undo = client.post("/api/map-editor/undo-batches", json={"count": 1})
        self.assertTrue(undo.json().get("ok"))

        # 3. Mutate the same draft to LOD4 (2 parts) and re-register in library
        client.post(f"/api/workbench/assets/{draft_id}/versions/save", json={"parts": cfg.json()["draft"]["parts"][:2]})
        client.post("/api/workbench/flow/promote-to-map", json={"draftId": draft_id, "mode": "register"})

        # 4. Redo MUST restore original 31-part red maple & original scales
        studio.last_placed_items = []
        redo = client.post("/api/map-editor/redo", json={})
        self.assertTrue(redo.json().get("ok"), f"Redo failed: {redo.json()}")
        self.assertGreaterEqual(len(studio.last_placed_items), 1)
        for item in studio.last_placed_items:
            self.assertEqual(
                len(item.get("parts") or []),
                orig_part_count,
                f"Redo mutated part count from {orig_part_count} to {len(item.get('parts') or [])}",
            )
            oid = item["objectId"]
            if oid in orig_scales:
                self.assertAlmostEqual(
                    float(item.get("scale", 1.0)),
                    orig_scales[oid],
                    places=3,
                    msg=f"Redo lost original scale {orig_scales[oid]} -> {item.get('scale')}",
                )

    # ------------------------------------------------------------------
    # P1-04: Agent LocalToolExecutor vfx_workbench_action(batch_attach) must await
    # ------------------------------------------------------------------
    def test_p1_04_agent_tool_vfx_batch_attach_awaited_with_studio(self) -> None:
        studio = SwitchableStudioDouble(studio_id="studio-A")
        executor = LocalToolExecutor(
            project_id="proj-A",
            project_root=self.data_dir,
            studio_bridge=studio,
        )
        effect = asyncio.run(executor.execute("vfx_workbench_action", {
            "action": "create_effect", "payload": {"layers": [{"type": "particle", "params": {"rate": 9}}]}}))
        self.assertTrue(effect.get("ok"), effect)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", RuntimeWarning)
            res = asyncio.run(
                executor.execute(
                    "vfx_workbench_action",
                    {
                        "action": "batch_attach",
                        "vfx_id": effect["vfxId"],
                        "payload": {"targets": [{"objectId": "lamp_01", "socketName": "lantern_flame"}]},
                    },
                )
            )
        self.assertIsInstance(res, dict)
        self.assertTrue(res.get("ok"), f"Agent batch_attach failed: {res}")
        self.assertTrue(res.get("studioApplied"), f"Agent batch_attach did not pass live studio bridge: {res}")
        unawaited = [w for w in caught if "was never awaited" in str(w.message)]
        self.assertEqual(unawaited, [], f"Found unawaited coroutine warning: {unawaited}")

    # ------------------------------------------------------------------
    # P1-05: Locked draft attach_vfx_and_sync must fail truthfully
    # ------------------------------------------------------------------
    def test_p1_05_locked_draft_attach_vfx_fails_truthfully(self) -> None:
        studio = SwitchableStudioDouble(studio_id="studio-A")
        client = self._make_app_client(studio)

        parts = generate_tree_parts(normalize_tree_recipe({"lodLevel": 0}, species="maple"))["parts"]
        cfg = client.post("/api/workbench/assets/draft", json={"name": "LockedOak", "parts": parts})
        draft_id = cfg.json()["draft"]["draftId"]
        lock_res = client.post(
            f"/api/workbench/assets/{draft_id}/versions/lock",
            json={"locked": True, "reason": "freeze"},
        )
        self.assertTrue(lock_res.json().get("ok"))

        before_state = client.get("/api/workbench/flow/state").json()
        before_events = len((before_state.get("state") or before_state).get("events") or [])
        studio.calls.clear()

        res = client.post(
            "/api/workbench/flow/attach-vfx",
            json={
                "vfxId": "wind_lantern_flame",
                "draftId": draft_id,
                "socketName": "New_Locked_Socket",
                "propagateToMap": False,
            },
        )
        body = res.json()
        self.assertFalse(body.get("ok"), f"Locked draft attach-vfx falsely reported ok=True: {body}")
        after_state = client.get("/api/workbench/flow/state").json()
        after_events = len((after_state.get("state") or after_state).get("events") or [])
        self.assertEqual(after_events, before_events, "Failed locked attach-vfx must not append success history")
        self.assertEqual(len(studio.calls), 0)

    # ------------------------------------------------------------------
    # P1-06: LOD actualPreviewTris must match real Three.js RenderStage3D geometry
    # ------------------------------------------------------------------
    def test_p1_06_lod_triangle_counts_match_threejs_preview_geometry(self) -> None:
        recipe = normalize_tree_recipe({}, species="maple")
        tree = generate_tree_parts(recipe)
        reported_lod0 = int(tree["activeLod"]["actualPreviewTris"])

        # Measure exact triangle count using the repo's installed Three.js and RenderStage3D.makeGeom params
        node_script = """
import * as THREE from 'three';
const parts = JSON.parse(process.argv[1]);
let tris = 0;
for (const p of parts) {
  let g;
  if (p.shape === 'ball' || p.shape === 'sphere') g = new THREE.SphereGeometry(0.5, 22, 16);
  else if (p.shape === 'cylinder') g = new THREE.CylinderGeometry(0.5, 0.5, 1, 20);
  else if (p.shape === 'cone') g = new THREE.ConeGeometry(0.5, 1, 20);
  else g = new THREE.BoxGeometry(1, 1, 1);
  tris += g.index ? g.index.count / 3 : g.attributes.position.count / 3;
  g.dispose();
}
console.log(JSON.stringify({ tris }));
"""
        node_bin = shutil.which("node")
        if not node_bin:
            for candidate in (
                Path("/opt/homebrew/bin/node"),
                Path("/usr/local/bin/node"),
                Path.home() / ".local" / "bin" / "node",
            ):
                if candidate.is_file():
                    node_bin = str(candidate)
                    break
        if not node_bin:
            self.skipTest("node runtime not found on PATH or standard install locations")
        proc = subprocess.run(
            [node_bin, "--input-type=module", "-e", node_script, json.dumps(tree["parts"])],
            cwd=str(REPO_ROOT / "frontend"),
            capture_output=True,
            text=True,
            check=True,
            timeout=15,
        )
        actual_three_tris = int(json.loads(proc.stdout.strip())["tris"])
        self.assertEqual(
            reported_lod0,
            actual_three_tris,
            f"LOD0 reported actualPreviewTris={reported_lod0} diverges from Three.js RenderStage3D={actual_three_tris}",
        )

    # ------------------------------------------------------------------
    # P1-07: Contrastive negation ("换成橡树而不是红枫") must pick oak, NOT maple
    # ------------------------------------------------------------------
    def test_p1_07_voice_contrastive_negation_keeps_target_and_excludes_negated(self) -> None:
        base = normalize_tree_recipe({}, species="pine")
        res = parse_tree_voice_patch("换成橡树而不是红枫", base)
        self.assertTrue(res.get("ok"), f"Failed to parse contrastive command: {res}")
        self.assertEqual(
            res["patch"].get("species"),
            "oak",
            f"Contrastive negation wrongly selected {res['patch']}",
        )
        self.assertNotEqual(res["patch"].get("season"), "autumn")

    # ------------------------------------------------------------------
    # P1-08: Monotonic v0.10.4 version & upgrade compatibility
    # ------------------------------------------------------------------
    def test_p1_08_monotonic_version_and_updater_comparison(self) -> None:
        ver_json = json.loads((REPO_ROOT / "version.json").read_text(encoding="utf-8"))
        current_ver = str(ver_json.get("version") or "")
        self.assertTrue(
            is_newer_version(current_ver, "0.10.3-fix"),
            f"version.json ({current_ver}) must be strictly newer than 0.10.3-fix (e.g. 0.10.4)",
        )
        self.assertTrue(is_newer_version(current_ver, "0.10.3"))
        self.assertFalse(is_newer_version(current_ver, current_ver))

    # ------------------------------------------------------------------
    # P2-02: 120 red maples Luau must deduplicate shared asset definitions
    # ------------------------------------------------------------------
    def test_p2_02_map_batch_deduplicates_asset_definitions(self) -> None:
        maple = generate_tree_parts(normalize_tree_recipe({}, species="maple"))
        items = [
            {
                "objectId": f"gc_maple_{i}",
                "assetId": "custom_maple",
                "name": "CustomMaple",
                "pos": [float(i * 4), 0.0, 0.0],
                "rotY": 0.0,
                "scale": 1.0,
                "parts": maple["parts"],
                "proceduralType": "tree",
                "vfxSockets": maple["sockets"],
            }
            for i in range(120)
        ]
        luau = build_place_map_batch_luau(items)
        self.assertLess(
            len(luau.encode("utf-8")),
            120_000,
            f"120-tree Luau script is {len(luau.encode('utf-8'))} bytes; asset definitions are duplicated per instance",
        )


if __name__ == "__main__":
    unittest.main()
