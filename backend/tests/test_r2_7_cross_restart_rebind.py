"""R2.7 regression suite: safe explicit cross-Studio-restart rebinding & post-reopen exact 3-way undo.

Covers:
1. Default mismatch after Studio restart remains strictly fail-closed:
   - rollback_replacement returns ok=False, rebindRequired=True, samePlaceFile=True, 0 Studio writes.
   - undo_instance_edit (confirm_rebind=False) returns ok=False, rebindRequired=True, 0 Studio writes.
2. confirm_rebind=False rejected with rebind_confirmation_required, 0 state changes.
3. Clone/different place file (123_copy.rbxl vs 123.rbxl) rejected with place_file_mismatch,
   0 state changes, 0 Studio writes.
4. Different projectId skipped/not rebound.
5. Confirmed same-place rebind updates instanceRefs + replacements + VFX mounts, records
   previousStudioIds audit list, persists across reload, and allows exact #93c5fd 3-way rollback
   while preserving external manual edit (RoofFront=#10b981) and moved/rotated pivot.
6. 3-way conflict after rebind: if user ALSO manually edited WindowLeft after reopen, rollback
   still detects conflict and preserves the manual user edit.
"""
from __future__ import annotations

import copy
import json
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any

from gas.engines.asset_vfx_workbench import AssetWorkbenchManager, VfxWorkbenchManager
from gas.engines.creation_flow import CreationFlowManager


def _extract_stage_cmd(script: str) -> dict[str, Any] | None:
    m = re.search(r"local edit = HttpService:JSONDecode\((\"(?:\\.|[^\"\\])*\")\)", script)
    if not m:
        return None
    return json.loads(json.loads(m.group(1)))


class _RebindStudioDouble:
    """In-memory Studio double supporting stage_parts apply + 3-way restoreDiff."""

    def __init__(self, studio_id: str, place_file: str, *, mode: str = "Edit") -> None:
        self.studio_id = studio_id
        self.place_file = place_file
        self.mode = mode
        self.write_calls = 0
        self.pivot = [-30.0, 2.5, 12.0]
        self.rot_y = 90.0
        self.parts: dict[str, dict[str, Any]] = {
            "WindowLeft": {"name": "WindowLeft", "color": "#93c5fd", "size": [1, 1, 0.2], "pos": [-2, 1, -3], "rot": [0, 0, 0], "material": "SmoothPlastic", "transparency": 0.0},
            "WindowRight": {"name": "WindowRight", "color": "#93c5fd", "size": [1, 1, 0.2], "pos": [2, 1, -3], "rot": [0, 0, 0], "material": "SmoothPlastic", "transparency": 0.0},
            "RoofFront": {"name": "RoofFront", "color": "#2563eb", "size": [6, 1, 4], "pos": [0, 4, -1], "rot": [0, 0, 0], "material": "SmoothPlastic", "transparency": 0.0},
            "RoofBack": {"name": "RoofBack", "color": "#2563eb", "size": [6, 1, 4], "pos": [0, 4, 1], "rot": [0, 0, 0], "material": "SmoothPlastic", "transparency": 0.0},
        }

    def _snapshot(self, oid: str) -> dict[str, Any]:
        return {
            "objectId": oid,
            "path": "Workspace.__J05_LIVE_A__",
            "pivot": list(self.pivot),
            "parts": [copy.deepcopy(self.parts[k]) for k in sorted(self.parts)],
            "sockets": [],
        }

    async def list_studios(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return [{"id": self.studio_id, "name": self.place_file, "file": self.place_file, "mode": self.mode}]

    async def execute_luau(self, script: str, studio_id: str | None = None, timeout: float = 15.0) -> dict[str, Any]:
        self.write_calls += 1
        cmd = _extract_stage_cmd(script)
        if not cmd:
            return {"ok": False, "error": "unexpected_luau"}
        oid = str(cmd.get("objectId") or "j05_live_house_a")
        if not cmd.get("restore"):
            prev = self._snapshot(oid)
            for sp in cmd.get("patchDiff") or []:
                pname = str(sp["name"])
                if pname not in self.parts:
                    return {"ok": False, "error": f"missing_part:{pname}"}
                self.parts[pname].update(copy.deepcopy(sp["fields"]))
            after = self._snapshot(oid)
            return {"ok": True, "previous": prev, "after": after, "pivotPreserved": True}

        # 3-way restoreDiff check
        expected = cmd.get("expected") or {}
        prev_snap = cmd.get("parts") or []
        exp_by_name = {str(p["name"]): p for p in (expected.get("parts") or [])}
        prev_by_name = {str(p["name"]): p for p in prev_snap}
        diff = cmd.get("restoreDiff") or {}
        for mp in diff.get("modifiedParts") or []:
            pname = str(mp["name"])
            cur = self.parts.get(pname)
            exp = exp_by_name.get(pname)
            if not cur or not exp:
                return {"ok": False, "error": "part_conflict", "conflictPart": pname, "pivotPreserved": False}
            for fk in mp.get("fields") or []:
                if str(cur.get(fk) or "").lower() != str(exp.get(fk) or "").lower():
                    return {
                        "ok": False,
                        "error": "manual_edit_conflict",
                        "conflictPart": pname,
                        "conflictField": fk,
                        "pivotPreserved": False,
                    }
        for mp in diff.get("modifiedParts") or []:
            pname = str(mp["name"])
            prv = prev_by_name.get(pname) or {}
            for fk in mp.get("fields") or []:
                self.parts[pname][fk] = copy.deepcopy(prv[fk])
        return {"ok": True, "after": self._snapshot(oid), "pivotPreserved": True}


class TestR27CrossRestartRebind(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    async def _stage_patched_house(self) -> tuple[_RebindStudioDouble, AssetWorkbenchManager, VfxWorkbenchManager, CreationFlowManager, str]:
        studio = _RebindStudioDouble("sid_old", "C:\\tmp\\123.rbxl")
        aw = AssetWorkbenchManager(self.data_dir)
        vw = VfxWorkbenchManager(self.data_dir)
        cf = CreationFlowManager(self.data_dir)
        cf._state.setdefault("instanceRefs", {})["j05_live_house_a"] = {
            "objectId": "j05_live_house_a",
            "draftId": "draft_cabin",
            "assetId": "asset_cabin",
            "assetVersionId": "av_1",
            "studioId": "sid_old",
            "placeFile": "C:\\tmp\\123.rbxl",
            "projectId": "proj_A",
            "status": "active",
        }
        cf._save()
        vw._state.setdefault("mounts", []).append({
            "mountId": "mnt_1",
            "vfxId": "j05_door_lantern",
            "targetObjectId": "j05_live_house_a",
            "socketName": "Socket_Doorway",
            "studioId": "sid_old",
            "placeFile": "C:\\tmp\\123.rbxl",
            "projectId": "proj_A",
            "enabled": True,
            "mountStatus": "mounted",
        })
        vw._save()
        patch = await aw.patch_instance_parts_in_place(
            studio,
            target_object_id="j05_live_house_a",
            patch_parts=[
                {"name": "WindowLeft", "color": "#ffc864"},
                {"name": "WindowRight", "color": "#ffc864"},
            ],
            expected_studio_id="sid_old",
            expected_project_id="proj_A",
            instance_refs=cf._state["instanceRefs"],
        )
        self.assertTrue(patch["ok"])
        return studio, aw, vw, cf, str(patch["replacementId"])

    async def test_default_mismatch_and_guards_fail_closed(self) -> None:
        studio, _, _, _, rep_id = await self._stage_patched_house()
        # Simulate Studio restart: new studioId, same placeFile
        studio.studio_id = "sid_new"
        studio.write_calls = 0

        aw2 = AssetWorkbenchManager(self.data_dir)
        vw2 = VfxWorkbenchManager(self.data_dir)
        cf2 = CreationFlowManager(self.data_dir)

        # 1. Default rollback_replacement -> fail-closed with diagnostic metadata
        rb = await aw2.rollback_replacement(studio, replacement_id=rep_id, target_object_id="j05_live_house_a")
        self.assertFalse(rb["ok"])
        self.assertTrue(rb["rebindRequired"])
        self.assertEqual(rb["recordedStudioId"], "sid_old")
        self.assertEqual(rb["liveStudioId"], "sid_new")
        self.assertTrue(rb["samePlaceFile"])
        self.assertEqual(studio.write_calls, 0)

        # 2. Default undo_instance_edit -> fail-closed
        u_def = await cf2.undo_instance_edit(object_id="j05_live_house_a", asset_wb=aw2, bridge=studio, expected_project_id="proj_A")
        self.assertFalse(u_def["ok"])
        self.assertTrue(u_def["rebindRequired"])
        self.assertEqual(studio.write_calls, 0)

        # 3. confirm_rebind=False -> rejected
        r_no_conf = await cf2.rebind_studio_session(bridge=studio, asset_wb=aw2, vfx_wb=vw2, confirm_rebind=False, expected_place_file="123.rbxl")
        self.assertFalse(r_no_conf["ok"])
        self.assertEqual(r_no_conf["error"], "rebind_confirmation_required")
        self.assertEqual(cf2._state["instanceRefs"]["j05_live_house_a"]["studioId"], "sid_old")

        # 4. Clone/different place file -> rejected
        studio.place_file = "C:\\tmp\\123_copy.rbxl"
        r_clone = await cf2.rebind_studio_session(bridge=studio, asset_wb=aw2, vfx_wb=vw2, confirm_rebind=True, expected_place_file="123.rbxl")
        self.assertFalse(r_clone["ok"])
        self.assertEqual(r_clone["error"], "place_file_mismatch")
        self.assertEqual(studio.write_calls, 0)

        # 5. Different projectId -> skipped, not rebound
        studio.place_file = "C:\\tmp\\123.rbxl"
        r_proj = await cf2.rebind_studio_session(bridge=studio, asset_wb=aw2, vfx_wb=vw2, confirm_rebind=True, expected_place_file="C:\\tmp\\123.rbxl", project_id="proj_OTHER")
        self.assertTrue(r_proj["ok"])
        self.assertEqual(r_proj["reboundInstanceRefIds"], [])
        self.assertEqual(r_proj["reboundReplacementIds"], [])
        self.assertEqual(r_proj["reboundMountIds"], [])
        self.assertTrue(any(s["reason"] == "project_mismatch" for s in r_proj["skippedMismatched"]))
        self.assertEqual(cf2._state["instanceRefs"]["j05_live_house_a"]["studioId"], "sid_old")

    async def test_confirmed_rebind_and_exact_three_way_undo_preserves_external_edits(self) -> None:
        studio, _, _, _, rep_id = await self._stage_patched_house()
        studio.studio_id = "sid_new"
        # External user edit in reopened Studio on RoofFront
        studio.parts["RoofFront"]["color"] = "#10b981"
        studio.write_calls = 0

        aw2 = AssetWorkbenchManager(self.data_dir)
        vw2 = VfxWorkbenchManager(self.data_dir)
        cf2 = CreationFlowManager(self.data_dir)

        rb_res = await cf2.rebind_studio_session(
            bridge=studio,
            asset_wb=aw2,
            vfx_wb=vw2,
            confirm_rebind=True,
            expected_place_file="C:\\tmp\\123.rbxl",
            project_id="proj_A",
        )
        self.assertTrue(rb_res["ok"])
        self.assertEqual(rb_res["reboundInstanceRefIds"], ["j05_live_house_a"])
        self.assertEqual(rb_res["reboundReplacementIds"], [rep_id])
        self.assertEqual(rb_res["reboundMountIds"], ["mnt_1"])

        # Reload fresh managers from disk to prove persistence of rebind & previousStudioIds audit
        aw3 = AssetWorkbenchManager(self.data_dir)
        vw3 = VfxWorkbenchManager(self.data_dir)
        cf3 = CreationFlowManager(self.data_dir)
        self.assertEqual(cf3._state["instanceRefs"]["j05_live_house_a"]["studioId"], "sid_new")
        self.assertEqual(cf3._state["instanceRefs"]["j05_live_house_a"]["previousStudioIds"], ["sid_old"])
        self.assertEqual(vw3._state["mounts"][0]["studioId"], "sid_new")
        self.assertEqual(vw3._state["mounts"][0]["previousStudioIds"], ["sid_old"])

        undo_res = await cf3.undo_instance_edit(
            object_id="j05_live_house_a",
            asset_wb=aw3,
            bridge=studio,
            expected_project_id="proj_A",
        )
        self.assertTrue(undo_res["ok"])
        self.assertTrue(undo_res["readbackVerified"])
        # Exact window revert to #93c5fd while preserving external RoofFront=#10b981 and RoofBack=#2563eb
        self.assertEqual(studio.parts["WindowLeft"]["color"], "#93c5fd")
        self.assertEqual(studio.parts["WindowRight"]["color"], "#93c5fd")
        self.assertEqual(studio.parts["RoofFront"]["color"], "#10b981")
        self.assertEqual(studio.parts["RoofBack"]["color"], "#2563eb")
        self.assertEqual(studio.pivot, [-30.0, 2.5, 12.0])

    async def test_rebind_still_blocks_rollback_on_manual_window_conflict(self) -> None:
        studio, _, _, _, _ = await self._stage_patched_house()
        studio.studio_id = "sid_new"
        # User manually changed WindowLeft after reopen -> 3-way conflict MUST still trigger!
        studio.parts["WindowLeft"]["color"] = "#ff00ff"

        aw2 = AssetWorkbenchManager(self.data_dir)
        vw2 = VfxWorkbenchManager(self.data_dir)
        cf2 = CreationFlowManager(self.data_dir)

        undo_res = await cf2.undo_instance_edit(
            object_id="j05_live_house_a",
            asset_wb=aw2,
            vfx_wb=vw2,
            bridge=studio,
            expected_project_id="proj_A",
            confirm_rebind=True,
            expected_place_file="C:\\tmp\\123.rbxl",
        )
        self.assertFalse(undo_res["ok"])
        self.assertEqual(undo_res["error"], "manual_edit_conflict")
        self.assertEqual(undo_res["conflictPart"], "WindowLeft")
        self.assertEqual(studio.parts["WindowLeft"]["color"], "#ff00ff")


if __name__ == "__main__":
    unittest.main()
