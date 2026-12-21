"""Batch 4 acceptance tests: Modeling Workbench & Layered VFX Editor."""
from __future__ import annotations

import copy
import json
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict

from gas.engines.asset_vfx_workbench import AssetWorkbenchManager, VfxWorkbenchManager
from gas.engines.map_editor import AssetLibraryStore


class _FakeRobloxWorkbenchBridge:
    def __init__(self) -> None:
        base = {
            "assetName": "WoodenLantern_v0", "versionId": "v0",
            "dimensions": [1.2, 2.4, 1.2], "colorHex": "#b08d57",
            "originAnchor": "bottom_center", "collisionMode": "box",
            "layer": "Lighting", "locked": False, "sockets": {},
        }
        self.objects: Dict[str, Dict[str, Any]] = {
            "lantern_1": {**copy.deepcopy(base), "objectId": "lantern_1", "pos": [10.0, 0.0, -4.0], "rotY": 0.5},
            "lantern_2": {**copy.deepcopy(base), "objectId": "lantern_2", "pos": [22.0, 0.0, 8.0], "rotY": 1.2},
            "lantern_locked": {**copy.deepcopy(base), "objectId": "lantern_locked", "pos": [-5.0, 0.0, 3.0], "rotY": 0.0, "layer": "HeroProps", "locked": True},
        }

    @staticmethod
    def _extract_lua_json(code: str, var_name: str) -> Any:
        m = re.search(rf"local {var_name} = HttpService:JSONDecode\((.+)\)", code)
        return json.loads(json.loads(m.group(1))) if m else None

    @staticmethod
    def _extract_attr(code: str, attr: str, default: str = "") -> str:
        m = re.search(rf'SetAttribute\("{attr}",\s*(".*?")\)', code)
        return json.loads(m.group(1)) if m else default

    async def list_studios(self, **kwargs):
        return [{"id": "test-studio"}]

    async def execute_luau(self, code: str, studio_id=None) -> Dict[str, Any]:
        if "local edit =" in code:
            edit = self._extract_lua_json(code, "edit")
            replaced, blocked, missing = [], [], []
            if "restore" in edit and any(self.objects.get(k) != v for k, v in edit["expected"].items()):
                return {"ok": False, "error": "conflict"}
            for oid in edit["ids"]:
                obj = self.objects.get(oid)
                if not obj:
                    missing.append(oid)
                elif obj["locked"]:
                    blocked.append({"objectId": oid, "reason": "locked"})
                else:
                    prev = copy.deepcopy(obj)
                    if "restore" in edit:
                        obj.clear()
                        obj.update(edit["restore"][oid])
                    else:
                        draft = edit["draft"]
                        for key, value in draft.items():
                            if key != "sockets":
                                obj[key] = value
                        for key in draft["sockets"]:
                            obj["sockets"].setdefault(key, [])
                    replaced.append({"objectId": oid, "previous": prev, "after": copy.deepcopy(obj)})
            return {"ok": True, "replaced": replaced, "blocked": blocked, "missing": missing}

        if "GameCraftVfxId" in code:
            layers = self._extract_lua_json(code, "layers") or []
            m_oid = re.search(r'GetAttribute\("GameCraftObjectId"\) == (".*?")', code)
            oid = json.loads(m_oid.group(1)) if m_oid else ""
            m_sk = re.search(r'FindFirstChild\((".*?")\)', code)
            sk = json.loads(m_sk.group(1)) if m_sk else "lantern_flame"
            vid = self._extract_attr(code, "GameCraftVfxId")
            obj = self.objects.get(oid)
            if not obj:
                return {"ok": True, "output": json.dumps({"ok": False, "error": "target_not_found"})}
            mounted = []
            for ly in layers:
                if not ly.get("enabled", True):
                    continue
                pr = ly.get("params") or {}
                item = {"layerId": ly["layerId"], "name": ly["name"], "type": ly["type"]}
                for k in ("color", "rate", "opacity", "brightness", "range", "intensity"):
                    if k in pr:
                        item[k] = pr[k]
                if ly.get("type") == "light" and "brightness" not in item and "intensity" in pr:
                    item["brightness"] = pr["intensity"]
                mounted.append(item)
            obj["sockets"][sk] = mounted
            return {"ok": True, "output": json.dumps({"ok": True, "targetObjectId": oid, "socketName": sk, "vfxId": vid, "mountedLayers": mounted, "previewFidelity": "live_engine_verified"})}

        return {"ok": False, "output": ""}


class TestBatch4AssetVfxWorkbench(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self.bridge = _FakeRobloxWorkbenchBridge()
        self.assets = AssetWorkbenchManager(self.data_dir)
        self.vfx = VfxWorkbenchManager(self.data_dir)
        self.library = AssetLibraryStore(self.data_dir)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    async def test_01_draft_preflight_and_socket_validation(self) -> None:
        good = self.assets.create_asset_draft(
            name="IronStormLantern",
            category="lighting",
            dimensions=[1.4, 2.8, 1.4],
            color_hex="#3a3f47",
            origin_anchor="bottom_center",
            collision_mode="box",
            uv_verified=True,
            vfx_sockets=[{"name": "lantern_flame", "offset": [0, 1.1, 0]}],
        )
        self.assertTrue(good["preflight"]["ok"])
        self.assertEqual(good["status"], "ready")
        self.assertEqual(good["vfxSockets"][0]["name"], "lantern_flame")

        warn_uv = self.assets.create_asset_draft(
            name="RoughLantern", dimensions=[1.0, 2.0, 1.0], uv_verified=False,
        )
        self.assertTrue(warn_uv["preflight"]["ok"])
        self.assertTrue(any("uv_unverified" in w for w in warn_uv["preflight"]["warnings"]))

        bad = self.assets.create_asset_draft(
            name="BrokenMesh",
            dimensions=[-1.0, 0.0, 999.0],
            origin_anchor="invalid_anchor",
            collision_mode="bad_col",
            vfx_sockets=[{"name": "flame"}, {"name": "flame"}],
        )
        self.assertFalse(bad["preflight"]["ok"])
        self.assertEqual(bad["status"], "needs_fix")
        self.assertGreaterEqual(len(bad["preflight"]["errors"]), 4)

    async def test_02_scoped_in_place_replace_lock_protection_and_rollback(self) -> None:
        draft = self.assets.create_asset_draft(
            name="IronStormLantern_v2",
            category="lighting",
            dimensions=[1.5, 3.0, 1.5],
            color_hex="#2d3138",
            vfx_sockets=[{"name": "lantern_flame", "offset": [0, 1.2, 0]}],
        )
        bad_scope = await self.assets.replace_in_place(
            self.bridge, target_object_ids=["lantern_1", "lantern_2"], draft_id=draft["draftId"], scope="instance_only"
        )
        self.assertFalse(bad_scope["ok"])

        rep = await self.assets.replace_in_place(
            self.bridge, target_object_ids=["lantern_1"], draft_id=draft["draftId"], scope="instance_only"
        )
        self.assertTrue(rep["ok"])
        self.assertEqual(len(rep["replaced"]), 1)
        self.assertEqual(self.bridge.objects["lantern_1"]["assetName"], "IronStormLantern_v2")
        self.assertEqual(self.bridge.objects["lantern_1"]["pos"], [10.0, 0.0, -4.0])
        self.assertEqual(self.bridge.objects["lantern_1"]["rotY"], 0.5)
        self.assertEqual(self.bridge.objects["lantern_1"]["layer"], "Lighting")
        self.assertIn("lantern_flame", self.bridge.objects["lantern_1"]["sockets"])
        self.assertEqual(self.bridge.objects["lantern_2"]["assetName"], "WoodenLantern_v0")

        sel = await self.assets.replace_in_place(
            self.bridge, target_object_ids=["lantern_2", "lantern_locked"], draft_id=draft["draftId"], scope="selected_references"
        )
        self.assertTrue(sel["ok"])
        self.assertEqual(len(sel["replaced"]), 1)
        self.assertEqual(len(sel["blocked"]), 1)
        self.assertEqual(sel["blocked"][0]["objectId"], "lantern_locked")
        self.assertEqual(self.bridge.objects["lantern_locked"]["assetName"], "WoodenLantern_v0")

        rb = await self.assets.rollback_replacement(self.bridge, replacement_id=rep["replacementId"])
        self.assertTrue(rb["ok"])
        self.assertEqual(self.bridge.objects["lantern_1"]["assetName"], "WoodenLantern_v0")
        self.assertEqual(self.bridge.objects["lantern_1"]["versionId"], "v0")
        self.assertEqual(self.bridge.objects["lantern_1"]["dimensions"], [1.2, 2.4, 1.2])

    async def test_conflict_and_socket_recovery(self):
        lamp = self.bridge.objects["lantern_1"]
        before = copy.deepcopy(lamp)
        draft = self.assets.create_asset_draft(name="New", category="lighting", dimensions=[1, 2, 1],
                                               vfx_sockets=[{"name": "flame", "offset": [0, 1, 0]}])
        rep = await self.assets.replace_in_place(self.bridge, target_object_ids=["lantern_1"], draft_id=draft["draftId"])
        self.assertTrue(rep["ok"])
        color = lamp["colorHex"]
        lamp["colorHex"] = "#00ff88"
        self.assertFalse((await self.assets.rollback_replacement(self.bridge))["ok"])
        self.assertEqual(lamp["colorHex"], "#00ff88")
        lamp["colorHex"] = color
        self.assertTrue((await self.assets.rollback_replacement(self.bridge))["ok"])
        self.assertEqual(lamp, before)
        self.assertFalse((await self.assets.rollback_replacement(self.bridge))["ok"])

    async def test_03_layered_vfx_isolated_edit_fidelity_and_socket_attach(self) -> None:
        preview = self.vfx.preview_offline("wind_lantern_flame")
        self.assertTrue(preview["ok"])
        self.assertEqual(preview["previewFidelity"], "approximate_preview")
        self.assertEqual(preview["activeLayerCount"], 3)

        before = self.vfx.get_preset("wind_lantern_flame")
        before_light = copy.deepcopy(before["layers"][0])
        before_sparks = copy.deepcopy(before["layers"][1])

        upd = self.vfx.update_vfx_layer(
            "wind_lantern_flame",
            "烟雾层",
            {"params": {"opacity": 0.2, "rate": 4.0}, "delaySec": 0.35},
        )
        self.assertTrue(upd["ok"])
        after = upd["preset"]
        self.assertEqual(after["layers"][0], before_light)
        self.assertEqual(after["layers"][1], before_sparks)
        self.assertEqual(after["layers"][2]["params"]["opacity"], 0.2)
        self.assertEqual(after["layers"][2]["delaySec"], 0.35)
        self.assertEqual(after["layers"][2]["revision"], 2)

        self.vfx.update_vfx_layer("wind_lantern_flame", "layer_sparks", {"enabled": False})
        att = await self.vfx.attach_vfx_to_socket(
            self.bridge,
            vfx_id="wind_lantern_flame",
            target_object_id="lantern_1",
            socket_name="lantern_flame",
        )
        self.assertTrue(att["ok"])
        self.assertEqual(att["previewFidelity"], "live_engine_verified")
        mounted_ids = [m["layerId"] for m in att["mount"]["mountedLayers"]]
        self.assertEqual(mounted_ids, ["layer_light", "layer_smoke"])

    async def test_04_cross_map_reuse_in_asset_library_without_mutating_original(self) -> None:
        before_builtin = self.library.all_assets()
        orig_count = len(before_builtin)
        draft = self.assets.create_asset_draft(
            name="StormIronLantern",
            category="lighting",
            dimensions=[1.4, 2.8, 1.4],
            vfx_sockets=[{"name": "lantern_flame", "offset": [0, 1.1, 0]}],
        )
        rep = await self.assets.replace_in_place(
            self.bridge,
            target_object_ids=["lantern_1"],
            draft_id=draft["draftId"],
            scope="instance_only",
            register_to_library=True,
            library=self.library,
        )
        self.assertTrue(rep["ok"])
        self.assertIsNotNone(rep["libraryEntry"])

        att = await self.vfx.attach_vfx_to_socket(
            self.bridge,
            vfx_id="wind_lantern_flame",
            target_object_id="lantern_1",
            socket_name="lantern_flame",
            register_to_library=True,
            asset_name="StormIronLantern + WindFlame",
            library=self.library,
        )
        self.assertTrue(att["ok"])
        self.assertIsNotNone(att["libraryEntry"])

        all_assets = self.library.all_assets()
        self.assertEqual(len(all_assets), orig_count + 2)
        self.assertEqual(all_assets[:orig_count], before_builtin)
        reused = self.library.search_assets(query="StormIronLantern")
        self.assertEqual(len(reused), 2)


    def test_studio_mesh_snapshot_luau_and_route(self):
        from backend.gas.engines.asset_vfx_workbench import build_studio_mesh_snapshot_luau
        from backend.gas.app import app
        luau = build_studio_mesh_snapshot_luau(path="Workspace.Tree_01")
        self.assertIn("Workspace.Tree_01", luau)
        self.assertIn("BasePart", luau)
        self.assertIn("Attachment", luau)
        routes = {getattr(r, "path", "") for r in app.routes}
        self.assertIn("/api/workbench/studio-mesh-snapshot", routes)

if __name__ == "__main__":
    unittest.main()
