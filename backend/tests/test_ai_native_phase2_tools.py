"""Phase 2 Batch 1 AI-Native regression suite.

Drives the ENTIRE J05 8-step core loop, server-side ManualPartOverlay,
backend rejection of legacy prop generators, unified world-state readback,
spatial queries (inspect_terrain_region / find_buildable_areas), and unified
operation envelopes 100% headlessly via execute_creator_workbench_tool(...)
with ZERO UI open.
"""
from __future__ import annotations

import copy
import json
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any

from gas.agent.creator_workbench_tools import execute_creator_workbench_tool, workbench_service


class _HeadlessStudioDouble:
    """In-memory Roblox Studio double supporting place, read, lock, patchDiff, restoreDiff, VFX toggle/detach."""

    def __init__(self, studio_id: str = "studio-A") -> None:
        self.studio_id = studio_id
        self.models: dict[str, dict[str, Any]] = {}
        self.patch_calls = 0

    def has_live_connection(self) -> bool:
        return bool(self.studio_id)

    async def list_studios(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return [{"id": self.studio_id, "name": self.studio_id, "mode": "Edit"}] if self.studio_id else []

    def _capture(self, m: dict[str, Any]) -> dict[str, Any]:
        return {
            "objectId": m["objectId"],
            "name": m["name"],
            "path": m["path"],
            "className": "Model",
            "pivot": list(m["pivot"]),
            "parts": copy.deepcopy(m["parts"]),
            "sockets": [{"name": k, "offset": list(v["offset"])} for k, v in m["sockets"].items()],
        }

    def part_color(self, oid: str, part_name: str) -> str:
        for p in self.models[oid]["parts"]:
            if p["name"] == part_name:
                return str(p["color"]).lower()
        raise KeyError(part_name)

    def move(self, oid: str, x: float, y: float, z: float) -> None:
        m = self.models[oid]
        m["pivot"][:3] = [float(x), float(y), float(z)]
        m["pos"] = [float(x), float(y), float(z)]

    async def execute_luau(self, script: str, studio_id: str = "", timeout: float = 10.0) -> dict[str, Any]:
        # Place batch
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
                pos = [float(v) for v in (merged.get("pos") or [0, 0, 0])]
                m = {
                    "objectId": oid,
                    "assetId": str(merged.get("assetId") or ""),
                    "assetVersionId": str(merged.get("assetVersionId") or ""),
                    "name": str(merged.get("name") or oid),
                    "path": f"Workspace.__GAS_MAP_WORLD__.{oid}",
                    "pos": pos,
                    "pivot": [pos[0], pos[1], pos[2], 1, 0, 0, 0, 1, 0, 0, 0, 1],
                    "rotY": float(merged.get("rotY") or 0.0),
                    "scale": float(merged.get("scale") or 1.0),
                    "layer": str(merged.get("layer") or "default"),
                    "locked": bool(merged.get("locked", False)),
                    "parts": copy.deepcopy(merged.get("parts") or []),
                    "sockets": {
                        str(sk.get("name") or "Socket_VFX"): {"offset": list(sk.get("offset") or [0, 1, 0]), "vfx": {}}
                        for sk in (merged.get("vfxSockets") or [])
                    },
                    "fingerprint": f"fp_{oid}",
                }
                self.models[oid] = m
                placed.append(self._capture(m))
            return {"ok": True, "placed": placed, "blocked": 0}

        # Read objects
        if "objects=found" in script:
            m_ids = re.search(r'HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script)
            wanted = json.loads(json.loads(m_ids.group(1))) if m_ids else []
            out = {}
            for oid in wanted:
                m = self.models.get(oid)
                if m:
                    out[oid] = {
                        "objectId": m["objectId"],
                        "assetId": m["assetId"],
                        "assetVersionId": m["assetVersionId"],
                        "name": m["name"],
                        "path": m["path"],
                        "pos": list(m["pos"]),
                        "rotY": m["rotY"],
                        "scale": m["scale"],
                        "layer": m["layer"],
                        "locked": m["locked"],
                        "fingerprint": m["fingerprint"],
                    }
            return {"ok": True, "objects": out}

        # Set locks
        if 'SetAttribute("GameCraftLocked"' in script:
            m_ids = re.search(r'HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script)
            wanted = json.loads(json.loads(m_ids.group(1))) if m_ids else []
            locked = 'SetAttribute("GameCraftLocked", true)' in script
            for oid in wanted:
                if oid in self.models:
                    self.models[oid]["locked"] = locked
            return {"ok": True, "updated": wanted, "locked": locked}

        # _stage_parts_command (patchDiff / restoreDiff)
        if "local edit = HttpService:JSONDecode(" in script and "resolveTarget" in script:
            spec = json.loads(json.loads(re.search(r'local edit = HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script).group(1)))
            m = self.models.get(str(spec.get("objectId") or ""))
            if not m:
                return {"ok": False, "error": "object_id_not_found"}
            if m.get("locked"):
                return {"ok": False, "error": "locked"}
            prev = self._capture(m)
            by_name = {p["name"]: p for p in m["parts"]}
            if spec.get("patchDiff"):
                self.patch_calls += 1
                for sp in spec["patchDiff"]:
                    p = by_name[sp["name"]]
                    for fk, fv in sp["fields"].items():
                        p[fk] = copy.deepcopy(fv)
                return {"ok": True, "previous": prev, "after": self._capture(m), "pivotPreserved": True}
            if spec.get("restoreDiff"):
                for mp in spec["restoreDiff"].get("modifiedParts") or []:
                    p = by_name[mp["name"]]
                    for fk in mp.get("fields") or []:
                        p[fk] = copy.deepcopy(mp["prev"][fk])
                return {"ok": True, "previous": prev, "after": self._capture(m), "pivotPreserved": True}

        # VFX attach
        if "local layers = HttpService:JSONDecode(" in script:
            layers = json.loads(json.loads(re.search(r'local layers = HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script).group(1)))
            oid = json.loads(re.search(r'targetObjectId=("[^"]*")', script).group(1))
            sk_name = json.loads(re.search(r'socketName=("[^"]*")', script).group(1))
            vid = json.loads(re.search(r'vfxId=("[^"]*")', script).group(1))
            m = self.models[oid]
            sk = m["sockets"].setdefault(sk_name, {"offset": [0, 2, 0], "vfx": {}})
            mounted = []
            for ly in layers:
                if not ly.get("enabled", True):
                    continue
                pr = ly.get("params") or {}
                rec = {"layerId": ly["layerId"], "name": ly.get("name", ""), "type": ly.get("type", "particle"), "enabled": True}
                for k in ("color", "rate", "opacity", "brightness", "range", "intensity"):
                    if k in pr:
                        rec[k] = pr[k]
                if ly.get("type") == "light" and "brightness" not in rec and "intensity" in pr:
                    rec["brightness"] = pr["intensity"]
                mounted.append(rec)
            sk["vfx"][vid] = {"enabled": True, "layers": mounted}
            return {"ok": True, "targetObjectId": oid, "socketName": sk_name, "socketPath": f"{m['path']}.{sk_name}", "vfxId": vid, "mountedLayers": mounted}

        # VFX toggle
        if "updatedCount=updated, states=states" in script:
            oid = json.loads(re.search(r'targetObjectId=("[^"]*")', script).group(1))
            sk_name = json.loads(re.search(r'socketName=("[^"]*")', script).group(1))
            vid = json.loads(re.search(r'vfxId=("[^"]*")', script).group(1))
            en = "enabled=true" in script
            vrec = self.models[oid]["sockets"][sk_name]["vfx"][vid]
            vrec["enabled"] = en
            return {"ok": True, "targetObjectId": oid, "socketName": sk_name, "vfxId": vid, "enabled": en, "updatedCount": len(vrec["layers"]), "states": [{"layerId": ly["layerId"], "enabled": en} for ly in vrec["layers"]]}

        # VFX detach
        if "removed=removed, targetObjectId=" in script:
            oid = json.loads(re.search(r'targetObjectId=("[^"]*")', script).group(1))
            sk_name = json.loads(re.search(r'socketName=("[^"]*")', script).group(1))
            vid = json.loads(re.search(r'vfxId=("[^"]*")', script).group(1))
            removed = len(self.models[oid]["sockets"][sk_name]["vfx"].pop(vid)["layers"])
            return {"ok": True, "removed": removed, "targetObjectId": oid, "socketName": sk_name, "vfxId": vid}

        return {"ok": True}


class TestAiNativePhase2Tools(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        workbench_service.cache_clear()

    def tearDown(self) -> None:
        workbench_service.cache_clear()
        self._tmp.cleanup()

    async def _call(self, tool: str, action: str, payload: dict[str, Any] | None = None, studio: Any = None, **extra: Any) -> dict[str, Any]:
        return await execute_creator_workbench_tool(
            tool,
            {"action": action, "payload": payload or {}, **extra},
            data_dir=self.data_dir,
            studio_bridge=studio,
        )

    async def test_headless_agent_only_j05_and_manual_overlay_persistence(self) -> None:
        studio = _HeadlessStudioDouble("studio-A")

        # Geometry must come from the tool caller.
        cab = await self._call("asset_workbench_action", "create_draft", {
            "name": "TestHouse", "parts": [
                dict(name="RoofFront", shape="wedge", size=[6, 2, 4], pos=[0, 5, 0], color="#883322"),
                dict(name="WindowLeft", shape="block", size=[1, 1, .2], pos=[-1, 2, 0], color="#fef08a"),
                dict(name="Walls", shape="block", size=[5, 4, 3], pos=[0, 2, 0], color="#663311")],
            "vfxSockets": [{"name": "ChimneySmoke", "offset": [0, 5, 0]}]})
        self.assertTrue(cab["ok"])
        did = cab["draftId"]
        self.assertTrue(any(p["name"] == "RoofFront" for p in cab["parts"]))

        # 2. Set server-side ManualPartOverlay (roof -> blue, add custom lantern part)
        ov = await self._call(
            "asset_workbench_action",
            "set_manual_overlay",
            {
                "draftId": did,
                "overlay": {
                    "overrides": {"RoofFront": {"color": "#2563eb"}},
                    "added": [{"name": "CustomBell", "shape": "ball", "pos": [0, 5.5, 0], "size": [0.6, 0.6, 0.6], "color": "#eab308"}],
                    "removed": [],
                },
            },
        )
        self.assertTrue(ov["ok"] and ov["hasChanges"])

        # The manually edited geometry must be used without re-generating the house.
        regen = ov
        by_name = {p["name"]: p for p in regen["parts"]}
        self.assertEqual(by_name["RoofFront"]["color"], "#2563eb")
        self.assertIn("CustomBell", by_name)

        # 4. Commit version via save_version (persists merged parts & clears pending overlay)
        saved = await self._call(
            "asset_workbench_action",
            "save_version",
            {"draftId": did, "label": "D2_cabin", "expectedVersionId": regen["draft"]["versionId"]},
        )
        self.assertTrue(saved["ok"])
        draft_ver = saved["versionId"]
        ov_after = await self._call("asset_workbench_action", "get_manual_overlay", {"draftId": did})
        self.assertFalse(ov_after["hasChanges"])

        # 5. Promote to library & place House A & B + lock B via Agent tools
        reg = await self._call(
            "creation_flow_action",
            "promote_to_map",
            {"draftId": did, "mode": "register", "draftVersionId": draft_ver},
            studio=studio,
        )
        self.assertTrue(reg["ok"])
        self.assertIn("envelope", reg)
        aid = reg["assetId"]
        av_id = reg["assetVersionId"]

        pa = await self._call("map_editor_action", "place", {"assetId": aid, "pos": [0, 0, 0]}, studio=studio)
        pb = await self._call("map_editor_action", "place", {"assetId": aid, "pos": [24, 0, 0]}, studio=studio)
        self.assertTrue(pa["ok"] and pb["ok"])
        self.assertIn("envelope", pa)
        oid_a = pa["objects"][0]["objectId"]
        oid_b = pb["objects"][0]["objectId"]
        self.assertEqual(studio.models[oid_a]["assetVersionId"], av_id)

        lock_b = await self._call("map_editor_action", "lock", {"objects": [{"objectId": oid_b, "pos": [24, 0, 0], "radius": 8}], "locked": True}, studio=studio)
        self.assertTrue(lock_b["ok"])

        # 6. Attach smoke VFX ONLY to House A (draftId optional, instance_only!)
        effect = await self._call("vfx_workbench_action", "create_effect", {
            "layers": [{"type": "particle", "params": {"rate": 11}}]})
        self.assertTrue(effect["ok"], effect)
        vfx = await self._call(
            "creation_flow_action",
            "attach_vfx_sync",
            {"vfxId": effect["vfxId"], "socketName": "ChimneySmoke", "scope": "instance_only", "targetObjectIds": [oid_a], "propagateToMap": True, "projectId": "proj_p2"},
            studio=studio,
        )
        self.assertTrue(vfx["ok"])
        self.assertEqual(vfx["syncedMapObjectIds"], [oid_a])
        self.assertFalse(vfx["draftSocketUpdated"])
        self.assertIn("envelope", vfx)

        # Toggle stop/play via vfx_workbench_action
        mounts = await self._call("vfx_workbench_action", "list_mounts", {"targetObjectId": oid_a})
        self.assertEqual(len(mounts["mounts"]), 1)
        self.assertEqual(mounts["mounts"][0]["playbackState"], "playing")

        stopped = await self._call("vfx_workbench_action", "set_mount_enabled", {"targetObjectId": oid_a, "socketName": "ChimneySmoke", "enabled": False}, vfx_id=effect["vfxId"], studio=studio)
        self.assertTrue(stopped["ok"] and stopped["playbackState"] == "stopped")
        played = await self._call("vfx_workbench_action", "set_mount_enabled", {"targetObjectId": oid_a, "socketName": "ChimneySmoke", "enabled": True}, vfx_id=effect["vfxId"], studio=studio)
        self.assertTrue(played["ok"] and played["playbackState"] == "playing")

        # 7. Move House A manually in Studio, then surgical window patch + idempotency
        studio.move(oid_a, 42.0, 0.0, 15.0)
        wb1 = await self._call(
            "creation_flow_action",
            "writeback_to_map",
            {
                "draftId": did,
                "scope": "single",
                "targetObjectIds": [oid_a],
                "partPatches": [{"name": "WindowLeft", "fields": {"color": "#f59e0b"}}],
                "idempotencyKey": "p2-win-001",
                "projectId": "proj_p2",
            },
            studio=studio,
        )
        wb2 = await self._call(
            "creation_flow_action",
            "writeback_to_map",
            {
                "draftId": did,
                "scope": "single",
                "targetObjectIds": [oid_a],
                "partPatches": [{"name": "WindowLeft", "fields": {"color": "#f59e0b"}}],
                "idempotencyKey": "p2-win-001",
                "projectId": "proj_p2",
            },
            studio=studio,
        )
        self.assertTrue(wb1["ok"] and wb1["readbackVerified"])
        self.assertTrue(wb2["ok"] and wb2["alreadyExecuted"])
        self.assertEqual(studio.patch_calls, 1)
        self.assertIn("envelope", wb1)

        # 8. Unified World-State Readback separates engineFacts, computed, constraints
        ws = await self._call("creation_flow_action", "world_state_snapshot", {"projectId": "proj_p2", "targetObjectIds": [oid_a, oid_b]}, studio=studio)
        self.assertTrue(ws["ok"])
        self.assertFalse(ws["engineFacts"]["unverified"])
        self.assertIn(oid_a, ws["engineFacts"]["objects"])
        self.assertIn(oid_b, ws["constraints"]["lockedObjectIds"])
        self.assertEqual(ws["computed"]["activeVfxMountCount"], 1)
        self.assertIn("envelope", ws)

        # 9. Undo window edit -> preserves blue roof & manual Studio move [42,0,15]!
        undo = await self._call("creation_flow_action", "undo_instance_edit", {"objectId": oid_a, "projectId": "proj_p2"}, studio=studio)
        self.assertTrue(undo["ok"] and undo["pivotPreserved"])
        self.assertIn("envelope", undo)
        self.assertEqual(studio.part_color(oid_a, "RoofFront"), "#2563eb")
        self.assertEqual(studio.part_color(oid_a, "WindowLeft"), "#fef08a")
        self.assertEqual(studio.models[oid_a]["pivot"][:3], [42.0, 0.0, 15.0])
        # Locked B untouched
        self.assertEqual(studio.part_color(oid_b, "WindowLeft"), "#fef08a")

    async def test_no_agent_content_defaults(self):
        for tool, action, payload in [
            ("map_editor_action", "place", {}),
            ("map_editor_action", "place", {"assetId": "camp_tent"}),
            ("map_editor_action", "scatter_estimate", {"region": [0,0,10,10]}),
            ("map_editor_action", "scatter_estimate", {"region": [0,0,10,10], "assetId":"camp_pine_tree"}),
            ("map_editor_action", "place_preset", {"presetId":"camp"}),
            ("map_editor_action", "apply_atmosphere", {}),
            ("playable_loop_action", "create", {}),
            ("vfx_workbench_action", "preview_offline", {}),
            ("vfx_workbench_action", "preview_offline", {"vfxId":"wind_lantern_flame"}),
            ("vfx_workbench_action", "create_effect", {"layers":[{}]}),
            ("vfx_workbench_action", "clone_preset", {"vfxId":"wind_lantern_flame"}),
        ]:
            with self.subTest(tool=tool, action=action, payload=payload):
                self.assertFalse((await self._call(tool, action, payload))["ok"])
        self.assertEqual((await self._call("map_editor_action", "search_assets"))["assets"], [])
        self.assertEqual((await self._call("vfx_workbench_action", "list_effects"))["effects"], [])

    async def test_no_prop_presets_and_spatial_queries(self) -> None:
        for pid in ("cabin", "fence", "campfire", "streetlamp", "boulder"):
            res = await self._call("asset_workbench_action", "generate_parametric_prop", {"presetId": pid})
            self.assertFalse(res["ok"], pid)
        for payload in ({}, {"name": "Empty"}, {"parts": []}, {"parts": [{"name": "Fake"}]}, {"presetId": "cabin"}):
            rejected = await self._call("asset_workbench_action", "create_draft", payload)
            self.assertFalse(rejected["ok"])
        self.assertFalse((await self._call("asset_workbench_action", "list_drafts", {}))["drafts"])

        # Register road + locked keepout -> find_buildable_areas avoids both
        await self._call("map_editor_action", "road", {"id": "main_road", "points": [[-40, 0], [40, 0]], "width": 12})
        areas = await self._call("map_editor_action", "find_buildable_areas", {"center": [0, 0, 0], "searchRadius": 40, "minSize": [8, 8], "limit": 3})
        self.assertTrue(areas["ok"])
        self.assertGreaterEqual(len(areas["areas"]), 1)
        for cand in areas["areas"]:
            self.assertGreater(abs(cand["pos"][2]), 6.0)

        # inspect_terrain_region (read-only)
        insp = await self._call("map_editor_action", "inspect_terrain_region", {"region": [-20, -20, 20, 20]})
        self.assertTrue(insp["ok"])
        self.assertEqual(insp["source"], "persisted_terrain_history")
        self.assertFalse(insp["liveVoxelVerified"])


if __name__ == "__main__":
    unittest.main()
