"""Foundation Round 1 regression suite for J05 8-step core loop, J06, J11, FX04, AS04, MP03/12/13, SB04/07.

Runs strictly in an isolated TemporaryDirectory with an in-memory multi-part Roblox Studio
double supporting real per-part CFrame/Pivot, Lock, Attachment/VFX Enabled state,
surgical patchDiff, 3-way restoreDiff with preservePivot, and readback verification.
"""
from __future__ import annotations

import copy
import json
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any

from backend.tests.legacy_tree_fixture import legacy_tree
from gas.engines.asset_vfx_workbench import AssetWorkbenchManager, VfxWorkbenchManager
from gas.engines.creation_flow import CreationFlowManager
from gas.engines.map_editor import MapEditorEngine


class _LiveHouseStudioDouble:
    """In-memory multi-part Roblox Studio double supporting J05 end-to-end physics/state."""

    def __init__(self, studio_id: str = "studio-A") -> None:
        self.studio_id = studio_id
        self.models: dict[str, dict[str, Any]] = {}
        self.destinations: list[tuple[str, str]] = []
        self.vfx_writes = 0
        self.patch_writes = 0
        self.switch_after_vfx_count: int | None = None
        self.switch_to: str = "studio-B"

    def has_live_connection(self) -> bool:
        return bool(self.studio_id)

    async def list_studios(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        if not self.studio_id:
            return []
        return [{"id": self.studio_id, "name": self.studio_id, "mode": "Edit"}]

    def _capture_model(self, m: dict[str, Any]) -> dict[str, Any]:
        return {
            "objectId": m["objectId"],
            "name": m["name"],
            "path": m["path"],
            "className": "Model",
            "pivot": list(m["pivot"]),
            "parts": copy.deepcopy(m["parts"]),
            "sockets": [
                {"name": sname, "offset": list(sdata["offset"])}
                for sname, sdata in m["sockets"].items()
            ],
        }

    def move_model(self, oid: str, x: float, y: float, z: float) -> None:
        m = self.models[oid]
        m["pivot"][0] = float(x)
        m["pivot"][1] = float(y)
        m["pivot"][2] = float(z)
        m["pos"] = [float(x), float(y), float(z)]

    def part_color(self, oid: str, part_name: str) -> str:
        for p in self.models[oid]["parts"]:
            if p["name"] == part_name:
                return str(p["color"]).lower()
        raise KeyError(part_name)

    def vfx_on(self, oid: str, socket_name: str, vfx_id: str) -> dict[str, Any] | None:
        sk = self.models[oid]["sockets"].get(socket_name)
        if not sk:
            return None
        return sk["vfx"].get(vfx_id)

    async def execute_luau(self, script: str, studio_id: str = "", timeout: float = 10.0) -> dict[str, Any]:
        sid = studio_id or self.studio_id or ""

        # 1. Place batch
        m_defs = re.search(r'local assetDefs = HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script)
        m_inst = re.search(r'local instances = HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script)
        if m_defs and m_inst:
            self.destinations.append((sid, "place"))
            defs = json.loads(json.loads(m_defs.group(1)))
            insts = json.loads(json.loads(m_inst.group(1)))
            placed = []
            for inst in insts:
                oid = str(inst["objectId"])
                if oid in self.models:
                    return {"ok": False, "error": "object_exists"}
                merged = dict(defs.get(str(inst.get("defKey") or "")) or {})
                merged.update(inst)
                pos = [float(v) for v in (merged.get("pos") or [0.0, 0.0, 0.0])]
                parts = copy.deepcopy(merged.get("parts") or [])
                sockets = {
                    str(sk.get("name") or "Socket_VFX"): {
                        "offset": list(sk.get("offset") or [0.0, 1.0, 0.0]),
                        "vfx": {},
                    }
                    for sk in (merged.get("vfxSockets") or [])
                }
                model = {
                    "objectId": oid,
                    "assetId": str(merged.get("assetId") or ""),
                    "assetVersionId": str(merged.get("assetVersionId") or ""),
                    "name": str(merged.get("name") or oid),
                    "path": f"Workspace.__GC_Foundation_J05__.{oid}",
                    "pos": pos,
                    "pivot": [pos[0], pos[1], pos[2], 1, 0, 0, 0, 1, 0, 0, 0, 1],
                    "rotY": float(merged.get("rotY") or 0.0),
                    "scale": float(merged.get("scale") or 1.0),
                    "layer": str(merged.get("layer") or "default"),
                    "locked": bool(merged.get("locked", False)),
                    "parts": parts,
                    "sockets": sockets,
                    "fingerprint": f"fp_{oid}",
                }
                self.models[oid] = model
                placed.append(self._capture_model(model))
            return {"ok": True, "placed": placed, "blocked": 0}

        # 2. Read map objects
        if "objects=found" in script:
            self.destinations.append((sid, "read"))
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

        # 3. _stage_parts_command (patchDiff & restoreDiff)
        if "local edit = HttpService:JSONDecode(" in script and "resolveTarget" in script:
            self.destinations.append((sid, "stage_parts"))
            m_ed = re.search(r'local edit = HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script)
            spec = json.loads(json.loads(m_ed.group(1)))
            oid = str(spec.get("objectId") or "")
            m = self.models.get(oid)
            if not m:
                return {"ok": False, "error": "object_id_not_found"}
            if m.get("locked"):
                return {"ok": False, "error": "locked"}
            prev = self._capture_model(m)
            by_name = {p["name"]: p for p in m["parts"]}

            if spec.get("patchDiff"):
                self.patch_writes += 1
                for sp in spec["patchDiff"]:
                    p = by_name.get(sp["name"])
                    if not p:
                        return {"ok": False, "error": "patch_part_not_found", "conflictPart": sp["name"]}
                    for fk, fv in (sp.get("fields") or {}).items():
                        p[fk] = copy.deepcopy(fv)
                return {"ok": True, "previous": prev, "after": self._capture_model(m), "pivotPreserved": True}

            if spec.get("restoreDiff"):
                diff = spec["restoreDiff"]
                if not spec.get("preservePivot") and spec.get("expectedPivot"):
                    if prev["pivot"][:3] != spec["expectedPivot"][:3]:
                        return {"ok": False, "error": "conflict", "conflictField": "pivot"}
                for mp in diff.get("modifiedParts") or []:
                    cp = by_name.get(mp["name"])
                    if not cp:
                        return {"ok": False, "error": "conflict", "conflictPart": mp["name"], "conflictField": "missing"}
                    for fk in mp.get("fields") or []:
                        cur_v = str(cp.get(fk) or "").lower() if fk == "color" else cp.get(fk)
                        exp_v = str((mp.get("after") or {}).get(fk) or "").lower() if fk == "color" else (mp.get("after") or {}).get(fk)
                        if cur_v != exp_v:
                            return {"ok": False, "error": "conflict", "conflictPart": mp["name"], "conflictField": fk}
                for mp in diff.get("modifiedParts") or []:
                    cp = by_name[mp["name"]]
                    for fk in mp.get("fields") or []:
                        if fk in (mp.get("prev") or {}):
                            cp[fk] = copy.deepcopy(mp["prev"][fk])
                return {"ok": True, "previous": prev, "after": self._capture_model(m), "pivotPreserved": True}

        # 4. VFX attach
        if "local layers = HttpService:JSONDecode(" in script:
            self.destinations.append((sid, "vfx_attach"))
            self.vfx_writes += 1
            if self.switch_after_vfx_count is not None and self.vfx_writes >= self.switch_after_vfx_count:
                self.studio_id = self.switch_to
                self.switch_after_vfx_count = None
            layers = json.loads(json.loads(re.search(r'local layers = HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script).group(1)))
            oid = json.loads(re.search(r'targetObjectId=("[^"]*")', script).group(1))
            sk_name = json.loads(re.search(r'socketName=("[^"]*")', script).group(1))
            vid = json.loads(re.search(r'vfxId=("[^"]*")', script).group(1))
            m = self.models.get(oid)
            if not m:
                return {"ok": False, "error": "target_not_found"}
            if m.get("locked"):
                return {"ok": False, "error": "locked"}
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
            return {
                "ok": True,
                "targetObjectId": oid,
                "socketName": sk_name,
                "socketPath": f"{m['path']}.{sk_name}",
                "vfxId": vid,
                "mountedLayers": mounted,
            }

        # 5. VFX enable/disable
        if "updatedCount=updated, states=states" in script:
            self.destinations.append((sid, "vfx_toggle"))
            oid = json.loads(re.search(r'targetObjectId=("[^"]*")', script).group(1))
            sk_name = json.loads(re.search(r'socketName=("[^"]*")', script).group(1))
            vid = json.loads(re.search(r'vfxId=("[^"]*")', script).group(1))
            en = "enabled=true" in script
            m = self.models.get(oid)
            if not m:
                return {"ok": False, "error": "target_not_found"}
            sk = m["sockets"].get(sk_name)
            if not sk or vid not in sk["vfx"]:
                return {"ok": False, "error": "vfx_binding_not_found"}
            sk["vfx"][vid]["enabled"] = en
            return {
                "ok": True,
                "targetObjectId": oid,
                "socketName": sk_name,
                "vfxId": vid,
                "enabled": en,
                "updatedCount": len(sk["vfx"][vid]["layers"]),
                "states": [{"layerId": ly["layerId"], "enabled": en} for ly in sk["vfx"][vid]["layers"]],
            }

        # 6. VFX detach
        if "removed=removed, targetObjectId=" in script:
            self.destinations.append((sid, "vfx_detach"))
            oid = json.loads(re.search(r'targetObjectId=("[^"]*")', script).group(1))
            sk_name = json.loads(re.search(r'socketName=("[^"]*")', script).group(1))
            vid = json.loads(re.search(r'vfxId=("[^"]*")', script).group(1))
            m = self.models.get(oid)
            if not m:
                return {"ok": False, "error": "target_not_found"}
            sk = m["sockets"].get(sk_name)
            removed = 0
            if sk and vid in sk["vfx"]:
                removed = len(sk["vfx"].pop(vid)["layers"])
            return {"ok": True, "removed": removed, "targetObjectId": oid, "socketName": sk_name, "vfxId": vid}

        return {"ok": True}


class TestFoundationR1J05Bridge(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _make_house_parts(self, roof_color: str = "#aa4433", window_color: str = "#8899aa") -> list[dict[str, Any]]:
        return [
            {"name": "Wall", "shape": "block", "size": [10, 6, 8], "pos": [0, 3, 0], "rot": [0, 0, 0], "color": "#ddd6c7", "transparency": 0.0},
            {"name": "Roof", "shape": "wedge", "size": [11, 3, 9], "pos": [0, 7.5, 0], "rot": [0, 0, 0], "color": roof_color, "transparency": 0.0},
            {"name": "Window", "shape": "block", "size": [2, 2, 0.4], "pos": [0, 3.2, 4.1], "rot": [0, 0, 0], "color": window_color, "transparency": 0.2},
        ]

    async def test_j05_full_8_step_house_closure_and_restart(self) -> None:
        studio = _LiveHouseStudioDouble("studio-A")
        awb = AssetWorkbenchManager(self.data_dir)
        vwb = VfxWorkbenchManager(self.data_dir)
        me = MapEditorEngine(self.data_dir)
        cf = CreationFlowManager(self.data_dir)

        # Step 1: Offline draft D1 -> manual roof edit to blue (#2266cc) -> D2
        created = awb.create_asset_draft(
            name="测试小屋",
            category="architecture",
            dimensions=[11, 9, 9],
            vfx_sockets=[{"name": "Socket_Smoke", "offset": [3, 9, 0]}],
        )
        did = created["draftId"]
        d1_res = awb.save_version(did, parts=self._make_house_parts(roof_color="#aa4433"), label="D1")
        self.assertTrue(d1_res["ok"])
        d1_vid = d1_res["versionId"]

        d2_res = awb.save_version(
            did,
            parts=self._make_house_parts(roof_color="#2266cc"),
            expected_version_id=d1_vid,
            label="D2_blue_roof",
        )
        self.assertTrue(d2_res["ok"])
        d2_vid = d2_res["versionId"]

        # Step 2: Promote D2 -> library V1 with immutable assetVersionId
        reg = await cf.promote_asset_to_map(
            draft_id=did, map_editor=me, asset_wb=awb, bridge=studio,
            mode="register", draft_version_id=d2_vid,
        )
        self.assertTrue(reg["ok"])
        v1_id = reg["assetVersionId"]
        self.assertTrue(v1_id.startswith("av_"))
        self.assertEqual(
            [p["color"] for p in me.library.get_asset_version(v1_id)["parts"] if p["name"] == "Roof"],
            ["#2266cc"],
        )

        # Step 3: Place House A & House B independently; lock House B (MP03/AS04)
        p_a = await cf.promote_asset_to_map(
            draft_id=did, map_editor=me, asset_wb=awb, bridge=studio,
            mode="place", position=[0, 0, 0], draft_version_id=d2_vid,
        )
        p_b = await cf.promote_asset_to_map(
            draft_id=did, map_editor=me, asset_wb=awb, bridge=studio,
            mode="place", position=[30, 0, 0], draft_version_id=d2_vid,
        )
        self.assertTrue(p_a["ok"] and p_b["ok"])
        oid_a = p_a["placedObjectIds"][0]
        oid_b = p_b["placedObjectIds"][0]
        self.assertNotEqual(oid_a, oid_b)
        self.assertEqual(cf._state["instanceRefs"][oid_a]["assetVersionId"], v1_id)
        self.assertEqual(cf._state["instanceRefs"][oid_b]["assetVersionId"], v1_id)
        # Verify placed Studio models carry exact immutable assetVersionId attribute (L4 catch #1)
        self.assertEqual(studio.models[oid_a]["assetVersionId"], v1_id)
        self.assertEqual(studio.models[oid_b]["assetVersionId"], v1_id)

        studio.models[oid_b]["locked"] = True
        me.register_locked_object(oid_b, pos=[30, 0, 0], radius=8.0, name="HouseB")

        # Attempt writeback on locked House B -> rejected with structured recovery
        wb_b = await cf.writeback_draft_to_map(
            draft_id=did, map_editor=me, asset_wb=awb, bridge=studio,
            scope="single", target_object_ids=[oid_b],
            part_patches=[{"name": "Window", "fields": {"color": "#ffcc77"}}],
        )
        self.assertFalse(wb_b["ok"])
        self.assertEqual(wb_b["error"], "map_object_locked")
        self.assertTrue(wb_b["recovery"]["nextActions"])

        # Step 4 (FX04): Attach smoke VFX ONLY to A (draft sockets untouched, B has NO VFX)
        draft_sockets_before = copy.deepcopy(awb.get_draft(did)["vfxSockets"])
        vfx_a = await cf.attach_vfx_and_sync(
            vfx_id="wind_lantern_flame", draft_id=did, socket_name="Socket_Smoke",
            propagate_to_map=True, scope="instance_only", target_object_ids=[oid_a],
            vfx_wb=vwb, asset_wb=awb, map_editor=me, bridge=studio,
        )
        self.assertTrue(vfx_a["ok"], vfx_a)
        self.assertEqual(vfx_a["syncedMapObjectIds"], [oid_a])
        self.assertFalse(vfx_a["draftSocketUpdated"])
        self.assertEqual(awb.get_draft(did)["vfxSockets"], draft_sockets_before)
        self.assertIsNotNone(studio.vfx_on(oid_a, "Socket_Smoke", "wind_lantern_flame"))
        self.assertIsNone(studio.vfx_on(oid_b, "Socket_Smoke", "wind_lantern_flame"))

        # Play/Stop toggle on A with readback
        stop_a = await vwb.set_vfx_enabled(
            studio, vfx_id="wind_lantern_flame", target_object_id=oid_a,
            socket_name="Socket_Smoke", enabled=False, instance_refs=cf._state["instanceRefs"],
        )
        self.assertTrue(stop_a["ok"] and stop_a["readbackVerified"])
        self.assertEqual(stop_a["playbackState"], "stopped")
        self.assertFalse(studio.vfx_on(oid_a, "Socket_Smoke", "wind_lantern_flame")["enabled"])

        play_a = await vwb.set_vfx_enabled(
            studio, vfx_id="wind_lantern_flame", target_object_id=oid_a,
            socket_name="Socket_Smoke", enabled=True, instance_refs=cf._state["instanceRefs"],
        )
        self.assertTrue(play_a["ok"] and play_a["playbackState"] == "playing")

        # Step 5–6: Surgical field-level edit on A ONLY ("只把窗改暖，屋顶别动") + duplicate-click idempotency
        writes_before = studio.patch_writes
        wb1 = await cf.writeback_draft_to_map(
            draft_id=did, map_editor=me, asset_wb=awb, bridge=studio,
            scope="single", target_object_ids=[oid_a],
            part_patches=[{"name": "Window", "fields": {"color": "#ffcc77"}}],
            idempotency_key="j05-window-warm-001",
        )
        wb2_dup = await cf.writeback_draft_to_map(
            draft_id=did, map_editor=me, asset_wb=awb, bridge=studio,
            scope="single", target_object_ids=[oid_a],
            part_patches=[{"name": "Window", "fields": {"color": "#ffcc77"}}],
            idempotency_key="j05-window-warm-001",
        )
        self.assertTrue(wb1["ok"] and wb1["readbackVerified"])
        self.assertTrue(wb2_dup["ok"] and wb2_dup["alreadyExecuted"])
        self.assertEqual(studio.patch_writes, writes_before + 1)
        # Verify A: warm window + blue roof preserved + smoke VFX preserved; B: untouched!
        self.assertEqual(studio.part_color(oid_a, "Window"), "#ffcc77")
        self.assertEqual(studio.part_color(oid_a, "Roof"), "#2266cc")
        self.assertIsNotNone(studio.vfx_on(oid_a, "Socket_Smoke", "wind_lantern_flame"))
        self.assertEqual(studio.part_color(oid_b, "Window"), "#8899aa")
        self.assertEqual(studio.part_color(oid_b, "Roof"), "#2266cc")
        self.assertIsNone(studio.vfx_on(oid_b, "Socket_Smoke", "wind_lantern_flame"))

        # Clone-project switch blocks writeback with 0 writes (SB07 / J11)
        studio.studio_id = "studio-B"
        studio.destinations.clear()
        wb_clone = await cf.writeback_draft_to_map(
            draft_id=did, map_editor=me, asset_wb=awb, bridge=studio,
            scope="single", target_object_ids=[oid_a],
            part_patches=[{"name": "Window", "fields": {"color": "#ff0000"}}],
        )
        self.assertFalse(wb_clone["ok"])
        self.assertEqual(studio.destinations, [])
        self.assertTrue(wb_clone["recovery"]["nextActions"])
        studio.studio_id = "studio-A"

        # User manually moves A in Studio!
        studio.move_model(oid_a, 42.0, 0.0, 15.0)

        # Step 7 (DS06): Simulate full restart with fresh manager instances reading disk + Studio
        awb2 = AssetWorkbenchManager(self.data_dir)
        vwb2 = VfxWorkbenchManager(self.data_dir)
        me2 = MapEditorEngine(self.data_dir)
        cf2 = CreationFlowManager(self.data_dir)
        self.assertEqual(cf2._state["instanceRefs"][oid_a]["assetVersionId"], v1_id)
        self.assertEqual(me2.library.get_asset_version(v1_id)["parts"][1]["color"], "#2266cc")
        mounts_a = vwb2.list_mounts(target_object_id=oid_a)
        mounts_b = vwb2.list_mounts(target_object_id=oid_b)
        self.assertEqual(len(mounts_a), 1)
        self.assertEqual(mounts_a[0]["enabled"], True)
        self.assertEqual(mounts_a[0]["playbackState"], "playing")
        self.assertEqual(mounts_b, [])

        # Step 8 (MP12): Undo A's window edit after restart -> reverts ONLY Window.color,
        # preserves manual blue roof, preserves smoke VFX, AND preserves manual Studio move [42,0,15]!
        undo_res = await cf2.undo_instance_edit(
            object_id=oid_a, asset_wb=awb2, bridge=studio,
        )
        self.assertTrue(undo_res["ok"], undo_res)
        self.assertTrue(undo_res["pivotPreserved"])
        self.assertTrue(undo_res["readbackVerified"])
        self.assertEqual(studio.part_color(oid_a, "Window"), "#8899aa")
        self.assertEqual(studio.part_color(oid_a, "Roof"), "#2266cc")
        self.assertEqual(studio.models[oid_a]["pivot"][:3], [42.0, 0.0, 15.0])
        self.assertIsNotNone(studio.vfx_on(oid_a, "Socket_Smoke", "wind_lantern_flame"))

        # Second undo attempt returns honest cross_restart_undo_unavailable with version-restore guidance
        undo_again = await cf2.undo_instance_edit(
            object_id=oid_a, asset_wb=awb2, bridge=studio,
        )
        self.assertFalse(undo_again["ok"])
        self.assertEqual(undo_again["error"], "cross_restart_undo_unavailable")
        self.assertTrue(undo_again["recovery"]["nextActions"])

        # Detach smoke from A and verify readback + mount status
        det = await vwb2.detach_vfx_from_socket(
            studio, vfx_id="wind_lantern_flame", target_object_id=oid_a,
            socket_name="Socket_Smoke", instance_refs=cf2._state["instanceRefs"],
        )
        self.assertTrue(det["ok"] and det["readbackVerified"])
        self.assertIsNone(studio.vfx_on(oid_a, "Socket_Smoke", "wind_lantern_flame"))
        self.assertEqual(vwb2.list_mounts(target_object_id=oid_a, active_only=True), [])
        # Legacy mount dict without playbackState must be normalized on list_mounts (L4 catch #2)
        vwb2._state.setdefault("mounts", []).append({
            "mountId": "mnt_legacy_test",
            "vfxId": "wind_lantern_flame",
            "targetObjectId": oid_a,
            "socketName": "Socket_Smoke",
            "enabled": True,
            "mountStatus": "mounted",
        })
        legacy_m = [m for m in vwb2.list_mounts(target_object_id=oid_a, active_only=True) if m["mountId"] == "mnt_legacy_test"]
        self.assertEqual(len(legacy_m), 1)
        self.assertEqual(legacy_m[0]["playbackState"], "playing")

    async def test_j06_extract_and_second_asset_tree_plus_midbatch_recovery(self) -> None:
        studio = _LiveHouseStudioDouble("studio-A")
        awb = AssetWorkbenchManager(self.data_dir)
        vwb = VfxWorkbenchManager(self.data_dir)
        me = MapEditorEngine(self.data_dir)
        cf = CreationFlowManager(self.data_dir)

        # Second asset check: parametric tree
        tree = legacy_tree(awb, species="maple", name="红枫_J05", lod_level=2)
        did = tree["draftId"]
        promo = await cf.promote_asset_to_map(
            draft_id=did, map_editor=me, asset_wb=awb, bridge=studio,
            mode="scatter", region=[-40, -40, 40, 40], max_items=2, min_spacing=8, seed=19,
        )
        self.assertTrue(promo["ok"])
        t1, t2 = promo["placedObjectIds"]

        # J06 extract_map_object_to_workbench returns targetContext with defaultScope=instance_only
        ext = cf.extract_map_object_to_workbench(object_id=t1, map_editor=me, asset_wb=awb)
        self.assertTrue(ext["ok"] and ext["reused"])
        self.assertEqual(ext["targetContext"]["objectId"], t1)
        self.assertEqual(ext["targetContext"]["defaultScope"], "instance_only")
        self.assertTrue(ext["targetContext"]["assetVersionId"].startswith("av_"))

        # Mid-batch studio switch A -> B returns structured recovery (Sec 05.5)
        studio.switch_after_vfx_count = 1
        studio.switch_to = "studio-B"
        res_mid = await cf.attach_vfx_and_sync(
            vfx_id="wind_lantern_flame", draft_id=did, socket_name="Socket_Canopy",
            propagate_to_map=True, scope="draft_all",
            vfx_wb=vwb, asset_wb=awb, map_editor=me, bridge=studio,
        )
        self.assertFalse(res_mid["ok"])
        self.assertEqual(res_mid["completedObjectIds"], [t1])
        self.assertEqual(res_mid["remainingObjectIds"], [t2])
        self.assertEqual(res_mid["recovery"]["completedObjectIds"], [t1])
        self.assertEqual(res_mid["recovery"]["notDone"], [t2])
        self.assertTrue(res_mid["recovery"]["nextAction"])
        # Zero VFX writes on studio-B
        self.assertFalse(any(sid == "studio-B" for sid, kind in studio.destinations if kind == "vfx_attach"))

    async def test_offline_part_patch_preserves_untouched_parts(self) -> None:
        awb = AssetWorkbenchManager(self.data_dir)
        me = MapEditorEngine(self.data_dir)
        cf = CreationFlowManager(self.data_dir)

        c = awb.create_asset_draft(name="离线小屋", category="architecture", dimensions=[10, 8, 8])
        did = c["draftId"]
        awb.save_version(did, parts=self._make_house_parts(roof_color="#2266cc"))
        p = await cf.promote_asset_to_map(
            draft_id=did, map_editor=me, asset_wb=awb, bridge=None, mode="place", position=[1, 0, 2],
        )
        oid = p["placedObjectIds"][0]
        wb = await cf.writeback_draft_to_map(
            draft_id=did, map_editor=me, asset_wb=awb, bridge=None,
            scope="single", target_object_ids=[oid],
            part_patches=[{"name": "Window", "fields": {"color": "#ffbb55"}}],
        )
        self.assertTrue(wb["ok"])
        parts_by_name = {pt["name"]: pt for pt in me._state["objects"][oid]["parts"]}
        self.assertEqual(parts_by_name["Window"]["color"], "#ffbb55")
        self.assertEqual(parts_by_name["Roof"]["color"], "#2266cc")


if __name__ == "__main__":
    unittest.main()
