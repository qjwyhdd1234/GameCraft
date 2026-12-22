"""Phase 2 Batch 2 regression suite.

Covers:
1. map_editor_action(action="place") & place_preset auto-link via link_map_placement_result
   so world_state_snapshot computedActiveCount == engineObjectCount.
2. Live-Studio spatial probe (build_spatial_probe_luau, probe_spatial_points, find_buildable_areas_live):
   returns real ground Y, normal, slopeDeg, filters steep/occluded spots, sets slopeVerified=True online
   and honestly returns slopeVerified=False offline.
3. Playtest runtime safe recovery (deploy captures prePlaytestBaseline -> recover_session removes ONLY
   session fixtures, restores Lighting baseline, verifies clean readback, rejects session mismatch,
   and returns honest waiting_reconnect when disconnected).
"""
from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any

from gas.agent.creator_workbench_tools import execute_creator_workbench_tool, workbench_service
from gas.engines.creation_flow import CreationFlowManager, link_map_placement_result
from gas.engines.map_editor import MapEditorEngine
from gas.engines.playable_template import PlaytestTuningManager


class _P2B2StudioDouble:
    def __init__(self, studio_id: str = "studio-A") -> None:
        self.studio_id = studio_id
        self.models: dict[str, dict[str, Any]] = {}
        self.playable_root_session: str | None = None
        self.has_server_script = False
        self.has_view_script = False
        self.lighting = {"clockTime": 14.0, "fogStart": 0, "fogEnd": 500, "fogColor": [192, 200, 210]}
        self.slope_map: dict[tuple[int, int], float] = {}
        self.occluded_coords: set[tuple[int, int]] = set()
        self.user_objects = ["Baseplate", "Camera", "Terrain", "UserCastle"]

    def has_live_connection(self) -> bool:
        return bool(self.studio_id)

    async def list_studios(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return [{"id": self.studio_id, "name": self.studio_id, "mode": "Edit"}] if self.studio_id else []

    async def execute_luau(self, script: str, studio_id: str = "", timeout: float = 10.0) -> dict[str, Any]:
        # 1. Place batch
        m_defs = re.search(r'local assetDefs = HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script)
        m_inst = re.search(r'local instances = HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script)
        if m_defs and m_inst:
            defs = json.loads(json.loads(m_defs.group(1)))
            insts = json.loads(json.loads(m_inst.group(1)))
            placed = []
            for inst in insts:
                oid = str(inst["objectId"])
                merged = dict(defs.get(str(inst.get("defKey") or "")) or {})
                merged.update(inst)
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
                self.models[oid] = rec
                placed.append(rec)
            return {"ok": True, "placed": placed, "blocked": 0}

        # 2. Read map objects
        if "objects=found" in script:
            m_ids = re.search(r'HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script)
            wanted = json.loads(json.loads(m_ids.group(1))) if m_ids else []
            return {"ok": True, "objects": {oid: dict(self.models[oid]) for oid in wanted if oid in self.models}}

        # 3. Spatial probe (build_spatial_probe_luau)
        if "overheadBlocked" in script and "local spec = HttpService:JSONDecode(" in script:
            spec = json.loads(json.loads(re.search(r'local spec = HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script).group(1)))
            samples = []
            for pt in spec.get("points") or []:
                px = float(pt[0])
                pz = float(pt[2] if len(pt) >= 3 else pt[1])
                key = (round(px), round(pz))
                slope = float(self.slope_map.get(key, 2.5))
                occ = key in self.occluded_coords
                samples.append({
                    "x": px,
                    "y": 0.5 if slope <= 15 else 6.0,
                    "z": pz,
                    "hit": True,
                    "surfaceNormal": [0.0, 1.0, 0.0] if slope <= 5 else [0.5, 0.86, 0.0],
                    "slopeDeg": slope,
                    "material": "Grass",
                    "hitName": "HouseA" if occ else "Baseplate",
                    "hitObjectId": "house_a" if occ else "",
                    "isTerrain": False,
                    "occluded": occ,
                    "overheadBlocked": False,
                })
            los = None
            if spec.get("losFrom") and spec.get("losTo"):
                los = {"occluded": True, "hitName": "HouseA", "hitObjectId": "house_a", "hitPos": [0.0, 3.0, 0.0], "distance": 12.0}
            return {"ok": True, "samples": samples, "los": los}

        # 4. Playtest baseline capture (must NOT match recover script which also mentions hasServerScript)
        if "hasPlayableRoot" in script and "stillHasRoot" not in script:
            children = list(self.user_objects) + (["__GAS_PLAYABLE_RAINY_CAMP__"] if self.playable_root_session else [])
            return {
                "ok": True,
                "wsChildren": sorted(children),
                "hasPlayableRoot": self.playable_root_session is not None,
                "hasServerScript": self.has_server_script,
                "hasViewScript": self.has_view_script,
                "rootOwner": self.playable_root_session or "",
                "serverScriptOwner": self.playable_root_session if self.has_server_script else "",
                "viewScriptOwner": self.playable_root_session if self.has_view_script else "",
                "lighting": dict(self.lighting),
            }

        # 5. Playtest deploy
        if 'local rootName = "__GAS_PLAYABLE_RAINY_CAMP__"' in script:
            m_sid = re.search(r'local sid = ("[^"]*")', script)
            self.playable_root_session = json.loads(m_sid.group(1)) if m_sid else "sess"
            self.has_server_script = True
            self.has_view_script = True
            self.lighting["clockTime"] = 0.5
            self.lighting["fogStart"] = 12.0
            self.lighting["fogEnd"] = 78.0
            self.lighting["fogColor"] = [16, 22, 34]
            return {
                "ok": True,
                "root": "Workspace.__GAS_PLAYABLE_RAINY_CAMP__",
                "postDeployLighting": dict(self.lighting),
            }

        # 6. Playtest recover
        if "stillHasRoot" in script:
            m_sid = re.search(r'local sid = ("[^"]*")', script)
            req_sid = json.loads(m_sid.group(1)) if m_sid else ""
            m_bl = re.search(r'local bl = HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script)
            bl = json.loads(json.loads(m_bl.group(1))) if m_bl else {}
            m_af = re.search(r'local afterLt = HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script)
            after_lt = json.loads(json.loads(m_af.group(1))) if m_af else None
            cleaned, skipped, preserved_conflicts = [], [], []
            lighting_audit = {}
            root_removed = False
            if self.playable_root_session:
                if req_sid and req_sid == self.playable_root_session:
                    self.playable_root_session = None
                    root_removed = True
                    cleaned.append("Workspace.__GAS_PLAYABLE_RAINY_CAMP__")
                else:
                    skipped.append("Workspace.__GAS_PLAYABLE_RAINY_CAMP__:session_mismatch")
            if not skipped:
                if not bl.get("hasServerScript") and self.has_server_script:
                    self.has_server_script = False
                    cleaned.append("ServerScriptService.__GAS_RainyCampCore")
                if not bl.get("hasViewScript") and self.has_view_script:
                    self.has_view_script = False
                    cleaned.append("StarterPlayerScripts.__GAS_RainyCampView")
                if isinstance(bl.get("lighting"), dict):
                    for k in ("clockTime", "fogStart", "fogEnd", "fogColor"):
                        bval = bl["lighting"].get(k)
                        aval = after_lt.get(k) if isinstance(after_lt, dict) else None
                        cval = self.lighting.get(k)
                        if cval == bval:
                            lighting_audit[k] = {"action": "already_restored", "before": bval, "after": aval, "current": cval}
                        elif aval is not None and cval == aval:
                            self.lighting[k] = bval
                            lighting_audit[k] = {"action": "restored", "before": bval, "after": aval, "current": cval}
                        else:
                            lighting_audit[k] = {"action": "preserved_manual_edit", "before": bval, "after": aval, "current": cval}
                            preserved_conflicts.append({"target": f"Lighting.{k}", "field": k, "before": bval, "after": aval, "current": cval})
            return {
                "ok": len(skipped) == 0,
                "rootRemoved": root_removed,
                "cleaned": cleaned,
                "skipped": skipped,
                "preservedConflicts": preserved_conflicts,
                "lightingAudit": lighting_audit,
                "scriptAudit": {},
                "stillHasRoot": self.playable_root_session is not None,
            }

        return {"ok": True}


class TestAiNativePhase2Batch2(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        workbench_service.cache_clear()

    def tearDown(self) -> None:
        workbench_service.cache_clear()
        self._tmp.cleanup()

    async def test_place_auto_links_and_world_state_matches_engine_count(self) -> None:
        studio = _P2B2StudioDouble("studio-A")

        cab = await execute_creator_workbench_tool(
            "asset_workbench_action",
            {"action": "create_draft", "payload": {"name": "Building", "parts": [
                dict(name="Wall", shape="block", pos=[0, 1, 0], size=[2, 2, 1], color="#987654")]}},
            data_dir=self.data_dir,
            studio_bridge=studio,
        )
        reg = await execute_creator_workbench_tool(
            "creation_flow_action",
            {"action": "promote_to_map", "payload": {"draftId": cab["draftId"], "mode": "register"}},
            data_dir=self.data_dir,
            studio_bridge=studio,
        )
        aid = reg["assetId"]

        p1 = await execute_creator_workbench_tool(
            "map_editor_action",
            {"action": "place", "payload": {"assetId": aid, "pos": [0, 0, 0], "projectId": "proj_b2"}},
            data_dir=self.data_dir,
            studio_bridge=studio,
        )
        p2 = await execute_creator_workbench_tool(
            "map_editor_action",
            {"action": "place", "payload": {"assetId": aid, "pos": [24, 0, 0], "projectId": "proj_b2"}},
            data_dir=self.data_dir,
            studio_bridge=studio,
        )
        self.assertTrue(p1["ok"] and p2["ok"])

        ws = await execute_creator_workbench_tool(
            "creation_flow_action",
            {"action": "world_state_snapshot", "payload": {"projectId": "proj_b2"}},
            data_dir=self.data_dir,
            studio_bridge=studio,
        )
        self.assertTrue(ws["ok"])
        self.assertEqual(ws["computed"]["activeInstanceCount"], 2)
        self.assertEqual(len(ws["engineFacts"]["objects"]), 2)
        self.assertEqual(ws["computed"]["activeInstanceCount"], len(ws["engineFacts"]["objects"]))

        # Shared helper link_map_placement_result works cleanly for HTTP callers
        me = workbench_service(MapEditorEngine, self.data_dir)
        cf = workbench_service(CreationFlowManager, self.data_dir)
        self.assertEqual(link_map_placement_result(cf, me, p1, project_id="proj_b2"), 1)

    async def test_live_spatial_probe_and_buildable_slope_occlusion_filter(self) -> None:
        studio = _P2B2StudioDouble("studio-A")
        studio.slope_map[(0, 0)] = 35.0      # too steep (> 15 deg)
        studio.occluded_coords.add((8, 0))   # occluded by HouseA

        # Online find_buildable_areas verifies real slope & occlusion
        online = await execute_creator_workbench_tool(
            "map_editor_action",
            {"action": "find_buildable_areas", "payload": {"center": [0, 0, 0], "searchRadius": 24, "minSize": [6, 6], "maxSlope": 15.0, "limit": 4}},
            data_dir=self.data_dir,
            studio_bridge=studio,
        )
        self.assertTrue(online["ok"])
        self.assertTrue(online["slopeVerified"])
        self.assertEqual(online["source"], "live_studio_raycast")
        self.assertGreaterEqual(online["rejectedBySlope"], 1)
        self.assertGreaterEqual(online["rejectedByOcclusion"], 1)
        for area in online["areas"]:
            self.assertLessEqual(area["slopeDeg"], 15.0)
            self.assertFalse(area["occluded"])
            self.assertEqual(area["pos"][1], 0.5)

        # Offline fallback honestly reports slopeVerified=False
        offline = await execute_creator_workbench_tool(
            "map_editor_action",
            {"action": "find_buildable_areas", "payload": {"center": [0, 0, 0], "searchRadius": 24, "limit": 3}},
            data_dir=self.data_dir,
            studio_bridge=None,
        )
        self.assertTrue(offline["ok"])
        self.assertFalse(offline["slopeVerified"])

        # Direct spatial_probe with LOS occlusion check
        probe = await execute_creator_workbench_tool(
            "map_editor_action",
            {"action": "spatial_probe", "payload": {"points": [[0, 0, 0], [16, 0, 0]], "losFrom": [-10, 3, 0], "losTo": [10, 3, 0]}},
            data_dir=self.data_dir,
            studio_bridge=studio,
        )
        self.assertTrue(probe["ok"] and probe["slopeVerified"])
        self.assertEqual(len(probe["samples"]), 2)
        self.assertTrue(probe["los"]["occluded"])
        self.assertEqual(probe["los"]["hitName"], "HouseA")

    async def test_playtest_safe_recovery_preserves_user_objects_and_lighting(self) -> None:
        studio = _P2B2StudioDouble("studio-A")
        # An existing session created manually in the playable editor can still be recovered.
        created = PlaytestTuningManager(self.data_dir).create_session(idea="test wayfinding")
        self.assertTrue(created["ok"])
        sid = created["session"]["sessionId"]

        dep = await execute_creator_workbench_tool(
            "playable_loop_action",
            {"action": "deploy", "session_id": sid},
            data_dir=self.data_dir,
            studio_bridge=studio,
        )
        self.assertTrue(dep["ok"] and dep["hasPrePlaytestBaseline"])
        self.assertEqual(studio.playable_root_session, sid)
        self.assertEqual(studio.lighting["clockTime"], 0.5)

        # Offline recover returns honest waiting_reconnect
        off_rec = await execute_creator_workbench_tool(
            "playable_loop_action",
            {"action": "recover", "session_id": sid},
            data_dir=self.data_dir,
            studio_bridge=None,
        )
        self.assertFalse(off_rec["ok"])
        self.assertEqual(off_rec["recoveryStatus"], "waiting_reconnect")

        # Live recover cleans ONLY session fixtures and restores Lighting baseline
        rec = await execute_creator_workbench_tool(
            "playable_loop_action",
            {"action": "recover", "session_id": sid},
            data_dir=self.data_dir,
            studio_bridge=studio,
        )
        self.assertTrue(rec["ok"] and rec["readbackVerified"])
        self.assertEqual(rec["recoveryStatus"], "recovered")
        self.assertIn("envelope", rec)
        self.assertIsNone(studio.playable_root_session)
        self.assertFalse(studio.has_server_script)
        self.assertFalse(studio.has_view_script)
        self.assertEqual(studio.lighting["clockTime"], 14.0)
        self.assertEqual(studio.lighting["fogEnd"], 500)
        self.assertIn("UserCastle", studio.user_objects)

        # Second recover is idempotent already_clean
        rec2 = await execute_creator_workbench_tool(
            "playable_loop_action",
            {"action": "recover", "session_id": sid},
            data_dir=self.data_dir,
            studio_bridge=studio,
        )
        self.assertTrue(rec2["ok"])
        self.assertEqual(rec2["recoveryStatus"], "already_clean")


if __name__ == "__main__":
    unittest.main()
