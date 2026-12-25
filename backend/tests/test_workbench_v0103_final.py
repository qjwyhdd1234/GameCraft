"""Comprehensive regression tests for GameCraft v0.10.3 Final Form: 3 Creator Workbench Editors."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from typing import Any

from backend.gas.agent.creator_workbench_tools import execute_creator_workbench_tool
from backend.gas.engines.asset_vfx_workbench import (
    MODELING_SUBCATEGORY_CATALOG,
    VFX_SUBCATEGORY_CATALOG,
    AssetWorkbenchManager,
    VfxWorkbenchManager,
)
from backend.gas.engines.map_editor import (
    ATMOSPHERE_PRESETS,
    MAP_SUBCATEGORY_CATALOG,
    MapEditorEngine,
)


class _DummyBridge:
    """Minimal mock Roblox Studio bridge for offline verification."""

    def __init__(self) -> None:
        self.scripts: list[str] = []

    async def list_studios(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return [{"id": "studio_mock_1", "name": "MockStudio"}]

    async def execute_luau(self, script: str, studio_id: str = "", timeout: float = 10.0) -> dict[str, Any]:
        self.scripts.append(script)
        if "Terrain:ReadVoxels" in script and "palette = palette" in script:
            import re as _re
            m_mm = _re.search(r"min\s*=\s*\{([^}]+)\},\s*max\s*=\s*\{([^}]+)\}", script)
            if m_mm:
                rmin = [int(float(x.strip())) for x in m_mm.group(1).split(",")]
                rmax = [int(float(x.strip())) for x in m_mm.group(2).split(",")]
                sz = [max(1, (rmax[i] - rmin[i]) // 4) for i in range(3)]
                return {"ok": True, "min": rmin, "max": rmax, "size": sz, "resolution": 4, "palette": ["Air"], "runs": [[1, 0, sz[0] * sz[1] * sz[2]]]}
        if "hasAtmosphere" in script and "Lighting.ClockTime" in script:
            snap = getattr(
                self,
                "_atmo",
                {
                    "hasAtmosphere": True,
                    "clockTime": 14.0,
                    "brightness": 2.0,
                    "ambient": [90, 90, 90],
                    "outdoorAmbient": [128, 128, 128],
                    "exposureCompensation": 0.0,
                    "globalShadows": True,
                    "fogDensity": 0.2,
                    "fogColor": [196, 218, 240],
                },
            )
            return {"ok": True, "atmosphere": dict(snap)}
        if "Lighting.ClockTime =" in script and "atmo.Density =" in script:
            import re as _re
            def _num(pat: str, default: float) -> float:
                m = _re.search(pat, script)
                return float(m.group(1)) if m else default
            def _rgb(pat: str, default: list[int]) -> list[int]:
                m = _re.search(pat, script)
                return [int(m.group(1)), int(m.group(2)), int(m.group(3))] if m else default
            self._atmo = {
                "hasAtmosphere": True,
                "clockTime": _num(r"Lighting\.ClockTime\s*=\s*([-\d.]+)", 14.0),
                "brightness": _num(r"Lighting\.Brightness\s*=\s*([-\d.]+)", 2.0),
                "ambient": _rgb(r"Lighting\.Ambient\s*=\s*Color3\.fromRGB\((\d+),\s*(\d+),\s*(\d+)\)", [90, 90, 90]),
                "outdoorAmbient": _rgb(r"Lighting\.OutdoorAmbient\s*=\s*Color3\.fromRGB\((\d+),\s*(\d+),\s*(\d+)\)", [128, 128, 128]),
                "exposureCompensation": _num(r"Lighting\.ExposureCompensation\s*=\s*([-\d.]+)", 0.0),
                "globalShadows": "Lighting.GlobalShadows = true" in script,
                "fogDensity": _num(r"atmo\.Density\s*=\s*([-\d.]+)", 0.2),
                "fogColor": _rgb(r"atmo\.Color\s*=\s*Color3\.fromRGB\((\d+),\s*(\d+),\s*(\d+)\)", [196, 218, 240]),
            }
            return {"ok": True, "applied": True}
        return {"ok": True, "output": 'GC_BRIDGE_JSON:{"ok":true,"applied":true,"removed":[],"restored":[]}'}


class TestWorkbenchV0103Final(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self.bridge = _DummyBridge()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_map_editor_catalog_terrain_spatial_atmosphere_layers_undo_redo_handoff(self) -> None:
        me = MapEditorEngine(self.data_dir)
        cat = me.get_catalog()
        self.assertTrue(cat["ok"])
        self.assertEqual(len(cat["subcategories"]), 15)
        self.assertEqual(len(MAP_SUBCATEGORY_CATALOG), 15)
        self.assertEqual(len(ATMOSPHERE_PRESETS), 7)

        # Terrain sculpt & undo
        res_sculpt = asyncio.run(
            me.sculpt_terrain(self.bridge, op="raise", center=[10, 0, 10], radius=20, height=6, material="Rock", label="mountain_peak")
        )
        self.assertTrue(res_sculpt["ok"])
        self.assertIn("terrainOp", res_sculpt)
        op_id = res_sculpt["terrainOp"]["opId"]

        res_undo_t = asyncio.run(me.undo_terrain_op(self.bridge, op_id))
        self.assertTrue(res_undo_t["ok"])
        self.assertTrue(res_undo_t.get("restoredViaSnapshot"))

        # Atmosphere preset
        res_atmo = asyncio.run(me.apply_atmosphere_preset(self.bridge, "rainy_night", overrides={"fogDensity": 0.45}))
        self.assertTrue(res_atmo["ok"])
        self.assertEqual(res_atmo["atmosphere"]["id"], "rainy_night")

        # Layer management (preserves layers: list[str] compatibility)
        res_layer = me.manage_layer("foliage", visible=False, locked=True)
        self.assertTrue(res_layer["ok"])
        snap = me.snapshot_state()
        self.assertIsInstance(snap["layers"], list)
        self.assertIn("foliage", snap["layers"])
        self.assertEqual(snap["layerSettings"]["foliage"]["visible"], False)
        self.assertEqual(snap["layerSettings"]["foliage"]["locked"], True)

        # Register road & committed batch objects for spatial validation + handoff
        me.register_road_corridor("main_road", [[0, -20], [0, 20]], width=8.0)
        me._state.setdefault("batches", []).append({
            "batchId": "batch_spatial_test",
            "status": "committed",
            "objectIds": ["obj_bad_1", "obj_bad_2"],
            "committedObjects": {
                "obj_bad_1": {
                    "objectId": "obj_bad_1",
                    "assetId": "camp_pine_tree",
                    "name": "TreeOnRoad",
                    "pos": [0.5, 5.0, 0.0],
                    "radius": 3.0,
                    "layer": "foliage",
                },
                "obj_bad_2": {
                    "objectId": "obj_bad_2",
                    "assetId": "camp_tent",
                    "name": "OverlapTent",
                    "pos": [1.0, 0.0, 0.5],
                    "radius": 3.0,
                    "layer": "default",
                },
            },
        })
        me._save()

        audit = me.validate_spatial_layout()
        self.assertIn("score", audit)
        self.assertLess(audit["score"], 100)
        self.assertGreater(len(audit["issues"]), 0)
        self.assertIn("autoFixPlan", audit)

        handoff = me.handoff_object_context("obj_bad_1")
        self.assertTrue(handoff["ok"])
        self.assertEqual(handoff["handoff"]["objectId"], "obj_bad_1")

    def test_asset_workbench_12_subcats_pbr_rig_versions_lock_roundtrip_damage_audit(self) -> None:
        aw = AssetWorkbenchManager(self.data_dir)
        cat = aw.get_catalog()
        self.assertTrue(cat["ok"])
        self.assertEqual(cat["totalSubcategories"], 12)
        self.assertEqual(len(MODELING_SUBCATEGORY_CATALOG), 12)
        self.assertNotIn("materialPresets", cat)

        draft = aw.create_asset_draft(
            name="CyberKatana",
            category="weapon",
            dimensions=[0.3, 1.4, 0.15],
            color_hex="#c0c8d0",
            vfx_sockets=[{"name": "Socket_BladeTip", "offset": [0, 1.3, 0]}],
        )
        did = draft["draftId"]

        # Save v1
        v1 = aw.save_version(did, label="v1_base", note="Initial silhouette")
        self.assertTrue(v1["ok"])
        v1_id = v1["version"]["versionId"]

        mat = aw.update_material_profile(did, metallic=0.84, roughness=0.32, roblox_material="Metal")
        self.assertTrue(mat["ok"])
        self.assertEqual(mat["material"]["robloxMaterial"], "Metal")
        self.assertIn("@@GAS_JSON@@", mat["luau"])
        self.assertIn("@@END_GAS_JSON@@", mat["luau"])

        # Configure rig & sockets + validate
        rig = aw.configure_rig_and_sockets(
            did,
            rig_type="MechanicalRig",
            bones=[{"name": "Root", "parent": ""}, {"name": "Blade", "parent": "Root"}],
            sockets=[{"name": "Socket_BladeTip", "bone": "Blade", "offset": [0, 1.3, 0]}],
        )
        self.assertTrue(rig["ok"])
        self.assertTrue(rig["validation"]["ok"])

        # Configure damage states
        dmg = aw.configure_damage_states(
            did,
            [
                {"stateId": "chipped", "label": "刃口微缺", "hpThreshold": 0.6, "materialOverride": "worn_leather"},
                {"stateId": "shattered", "label": "断刃", "hpThreshold": 0.2, "detachParts": ["BladeTip"]},
            ],
        )
        self.assertTrue(dmg["ok"])
        self.assertEqual(len(dmg["damageStates"]), 2)

        # Save v2 & diff
        v2 = aw.save_version(did, label="v2_pbr_rig")
        self.assertTrue(v2["ok"])
        diff = aw.diff_versions(did, v1_id, v2["version"]["versionId"])
        self.assertTrue(diff["ok"])
        self.assertIn("materials", diff["changedFields"])
        self.assertIn("rig", diff["changedFields"])

        # Version lock blocks restore & material edit unless forced/unlocked
        lock = aw.set_version_lock(did, True, reason="Approved hero weapon")
        self.assertTrue(lock["ok"])
        blocked_restore = aw.restore_version(did, v1_id)
        self.assertFalse(blocked_restore["ok"])
        self.assertEqual(blocked_restore["error"], "version_locked")

        # Roundtrip export & import as new copy
        pkg = aw.export_roundtrip_package(did)
        self.assertTrue(pkg["ok"])
        self.assertEqual(pkg["schemaVersion"], "gamecraft.asset_roundtrip.v1")
        imp = aw.import_roundtrip_package(pkg, overwrite_draft_id="draft_imported_copy")
        self.assertTrue(imp["ok"])
        self.assertEqual(imp["draftId"], "draft_imported_copy")

        # Quality audit
        audit = aw.audit_asset_quality(did)
        self.assertTrue(audit["ok"])
        self.assertGreaterEqual(audit["score"], 80)

    def test_vfx_workbench_6_subcats_timeline_events_bundle_clone_batch_budget(self) -> None:
        vw = VfxWorkbenchManager(self.data_dir)
        cat = vw.get_catalog()
        self.assertTrue(cat["ok"])
        self.assertEqual(cat["totalSubcategories"], 6)
        self.assertEqual(len(VFX_SUBCATEGORY_CATALOG), 6)

        vid = "wind_lantern_flame"
        tl = vw.configure_timeline(vid, duration_sec=3.0, loop=True, fps=60)
        self.assertTrue(tl["ok"])
        self.assertEqual(tl["timeline"]["durationSec"], 3.0)

        cue = vw.add_timeline_cue(vid, time_sec=0.8, action_type="camera_shake", layer_id="layer_sparks", params={"intensity": 0.4})
        self.assertTrue(cue["ok"])
        self.assertEqual(cue["cue"]["phase"], "impact")

        frames = vw.preview_timeline_frames(vid, sample_count=6)
        self.assertTrue(frames["ok"])
        self.assertEqual(len(frames["frames"]), 6)

        bind = vw.bind_event_trigger(vid, event_type="OnHit", source_tag="Enemy", socket_name="Socket_Hit", cooldown_sec=0.2, pool_size=6)
        self.assertTrue(bind["ok"])
        self.assertIn("POOL_SIZE = 6", bind["luau"])

        bindings = vw.list_event_bindings(vid)
        self.assertTrue(bindings["ok"])
        self.assertEqual(len(bindings["bindings"]), 1)

        bundle = vw.export_vfx_bundle(vid)
        self.assertTrue(bundle["ok"])
        imp = vw.import_vfx_bundle(bundle, new_vfx_id="vfx_imported_1", new_name="Imported Lantern")
        self.assertTrue(imp["ok"])
        self.assertEqual(imp["vfxId"], "vfx_imported_1")

        cloned = vw.clone_vfx_preset(vid, new_name="Boss Torch", target_scene="boss_arena")
        self.assertTrue(cloned["ok"])
        self.assertEqual(cloned["preset"]["targetScene"], "boss_arena")

        batch = asyncio.run(vw.batch_attach_vfx(vid, [{"objectId": "torch_1", "socketName": "top"}, {"objectId": "torch_2", "socketName": "top"}]))
        self.assertTrue(batch["ok"])
        self.assertEqual(batch["succeeded"], 2)

        budget = vw.audit_vfx_budget(vid, target_platform="mobile")
        self.assertIn("score", budget)
        self.assertIn("estimatedActiveParticles", budget)

    def test_agent_tools_dispatch_all_three_editors(self) -> None:
        r1 = asyncio.run(execute_creator_workbench_tool("map_editor_action", {"action": "catalog"}, data_dir=self.data_dir))
        self.assertTrue(r1["ok"])
        self.assertEqual(len(r1["subcategories"]), 15)

        r2 = asyncio.run(execute_creator_workbench_tool("asset_workbench_action", {"action": "catalog"}, data_dir=self.data_dir))
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["totalSubcategories"], 12)

        r3 = asyncio.run(execute_creator_workbench_tool("vfx_workbench_action", {"action": "catalog"}, data_dir=self.data_dir))
        self.assertTrue(r3["ok"])
        self.assertEqual(r3["totalSubcategories"], 6)


if __name__ == "__main__":
    unittest.main()
