"""Phase 3 U0+U1+U2 workbench & editors verification tests (G01-G07, G17-G19, G23-G24, V07)."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from gas.agent.basic_models import save_model
from gas.agent.runtime import editors, loop
from gas.engines.asset_vfx_workbench import AssetWorkbenchManager, VfxWorkbenchManager


def _part(i: int, color: str = "#334455") -> dict:
    return {
        "name": f"ProbePart{i:03d}",
        "shape": "block",
        "color": color,
        "pos": [i % 15, 1, i // 15],
        "size": [1, 1, 1],
    }


class TestU0U1WorkbenchAndEditors(unittest.IsolatedAsyncioTestCase):
    def test_g23_roundtrip_import_creates_copy_and_preserves_v2_history(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = AssetWorkbenchManager(Path(td))
            d = mgr.create_asset_draft(
                project_id="proj_a",
                name="Chair",
                dimensions=[1, 1, 1],
                parts=[_part(0, "#112233")],
            )
            did = d["draftId"]
            v1_pkg = mgr.export_roundtrip_package(did)
            saved = mgr.save_version(did, parts=[_part(0, "#884477")], expected_version_id=d["versionId"])
            self.assertTrue(saved["ok"])
            v2_before = mgr.get_draft(did)
            self.assertEqual(v2_before["parts"][0]["color"], "#884477")
            self.assertEqual(len(v2_before["versions"]), 2)

            # Default import must NEVER overwrite v2 or wipe its version history.
            imp = mgr.import_roundtrip_package(v1_pkg, project_id="proj_a")
            self.assertTrue(imp["ok"])
            self.assertTrue(imp["importedAsCopy"])
            self.assertNotEqual(imp["draftId"], did)
            self.assertEqual(imp["importedFromDraftId"], did)
            v2_after = mgr.get_draft(did)
            self.assertEqual(v2_after["versionId"], v2_before["versionId"])
            self.assertEqual(v2_after["parts"][0]["color"], "#884477")
            self.assertEqual(len(v2_after["versions"]), 2)

            # Explicit overwrite with stale version rejected; valid version appends history.
            bad_ow = mgr.import_roundtrip_package(
                v1_pkg,
                overwrite=True,
                overwrite_draft_id=did,
                expected_version_id=d["versionId"],
                project_id="proj_a",
            )
            self.assertFalse(bad_ow["ok"])
            self.assertEqual(bad_ow["code"], "STALE_REVISION")

            ok_ow = mgr.import_roundtrip_package(
                v1_pkg,
                overwrite=True,
                overwrite_draft_id=did,
                expected_version_id=v2_before["versionId"],
                project_id="proj_a",
            )
            self.assertTrue(ok_ow["ok"])
            self.assertEqual(ok_ow["draftId"], did)
            self.assertEqual(len(mgr.get_draft(did)["versions"]), 3)

    def test_g24_vfx_import_copy_and_duplicate_id_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            vfx = VfxWorkbenchManager(Path(td))
            p = vfx.create_vfx_preset(
                name="FxQA",
                project_id="proj_a",
                layers=[{"type": "particle", "name": "QA", "params": {"rate": 10}}],
            )
            vid = p["vfxId"]
            lid = p["layers"][0]["layerId"]
            bundle = vfx.export_vfx_bundle(vid)
            vfx.update_vfx_layer(vid, lid, {"params": {"rate": 33}})
            imp = vfx.import_vfx_bundle(bundle, project_id="proj_a")
            self.assertTrue(imp["ok"])
            self.assertNotEqual(imp["vfxId"], vid)
            self.assertEqual(vfx.get_preset(vid)["layers"][0]["params"]["rate"], 33)
            self.assertEqual(vfx.get_preset(imp["vfxId"])["layers"][0]["params"]["rate"], 10)
            self.assertEqual(vfx.get_preset(vid)["projectId"], "proj_a")

            red = vfx.create_vfx_preset(
                name="QA_Red",
                project_id="proj_a",
                layers=[{"type": "particle", "name": "Glow", "params": {"rate": 33}}],
            )
            with self.assertRaises(ValueError) as ctx_err:
                vfx.create_vfx_preset(
                    vfx_id=red["vfxId"],
                    name="QA_Blue",
                    layers=[{"type": "particle", "name": "Spin", "params": {"rate": 19}}],
                )
            self.assertIn("VFX_ID_CONFLICT", str(ctx_err.exception))
            self.assertEqual(vfx.get_preset(red["vfxId"])["name"], "QA_Red")

    async def test_g01_g04_ownership_and_unowned_draft_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data = Path(td)
            mgr = AssetWorkbenchManager(data)
            own = mgr.create_asset_draft(project_id="proj_a", name="OwnA", dimensions=[1, 1, 1], parts=[_part(0)])
            other = mgr.create_asset_draft(project_id="proj_b", name="OtherB", dimensions=[1, 1, 1], parts=[_part(0)])
            unowned = mgr.create_asset_draft(project_id=None, name="Legacy", dimensions=[1, 1, 1], parts=[_part(0)])

            ctx = {
                "projectId": "proj_a",
                "sessionId": "s1",
                "engineKind": "roblox",
                "mode": "agent",
                "dataDir": data,
                "context_ok": lambda: True,
            }
            listed = await editors.invoke(None, "model.list", {}, ctx)
            names = [d["name"] for d in listed["data"]["drafts"]]
            self.assertEqual(names, ["OwnA"])

            r_own = await editors.invoke(None, "model.inspect", {"draftId": own["draftId"]}, ctx)
            r_other = await editors.invoke(None, "model.inspect", {"draftId": other["draftId"]}, ctx)
            r_unowned = await editors.invoke(None, "model.inspect", {"draftId": unowned["draftId"]}, ctx)
            self.assertTrue(r_own["ok"])
            self.assertFalse(r_other["ok"])
            self.assertFalse(r_unowned["ok"])
            self.assertIn("UNOWNED_DRAFT", r_unowned["summary"])

    async def test_g07_large_draft_cursor_pagination_and_stale_cursor(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data = Path(td)
            mgr = AssetWorkbenchManager(data)
            d = mgr.create_asset_draft(
                project_id="proj_a",
                name="Long180",
                dimensions=[15, 1, 12],
                parts=[_part(i) for i in range(180)],
            )
            ctx = {
                "projectId": "proj_a",
                "sessionId": "s1",
                "engineKind": "roblox",
                "mode": "agent",
                "dataDir": data,
                "context_ok": lambda: True,
            }
            seen = set()
            cursor = None
            pages = 0
            while True:
                pages += 1
                args = {"draftId": d["draftId"], "versionId": d["versionId"]}
                if cursor:
                    args["cursor"] = cursor
                res = await editors.invoke(None, "model.inspect", args, ctx)
                self.assertTrue(res["ok"], res)
                summarized = loop.summarize(res)
                self.assertFalse(summarized.get("truncated") and "excerpt" in summarized, "page must fit without excerpt truncation")
                for p in summarized["data"]["parts"]:
                    seen.add(p["name"])
                cursor = summarized.get("nextCursor") or summarized["data"].get("nextCursor")
                if not cursor:
                    break
                self.assertLess(pages, 16)
            self.assertEqual(seen, {f"ProbePart{i:03d}" for i in range(180)})

            # Stale cursor pointing to a different version must fail closed.
            bad = await editors.invoke(
                None,
                "model.inspect",
                {"draftId": d["draftId"], "cursor": f"mp1:{d['draftId']}:old_ver:45"},
                ctx,
            )
            self.assertFalse(bad["ok"])
            self.assertIn("STALE_CURSOR", bad["summary"])

    async def test_g17_g18_g19_metadata_version_bump_toon_and_derivation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data = Path(td)
            mgr = AssetWorkbenchManager(data)
            d = mgr.create_asset_draft(project_id="proj_a", name="MetaProbe", dimensions=[1, 1, 1], parts=[_part(0)])
            did = d["draftId"]
            m = mgr.update_material_profile(
                did,
                material_id="customCopper",
                base_color="#AABBAA",
                metallic=0.88,
                roughness=0.15,
                roblox_material="Metal",
                shading="toon",
                bands=3,
                shadow_tint="#223344",
                rim_color="#FFEEDD",
                rim_strength=0.65,
                outline={"enabled": True, "width": 0.03, "color": "#111111"},
            )
            self.assertTrue(m["ok"])
            self.assertNotEqual(m["versionId"], d["versionId"])
            b = mgr.configure_rig_and_sockets(did, rig_type="custom", bones=[{"name": "SpineProbe"}])
            self.assertTrue(b["ok"])
            self.assertNotEqual(b["versionId"], m["versionId"])

            ctx = {
                "projectId": "proj_a",
                "sessionId": "s1",
                "runId": "r1",
                "turnId": "r1",
                "callId": "c1",
                "engineKind": "roblox",
                "mode": "agent",
                "dataDir": data,
                "context_ok": lambda: True,
            }
            cur = mgr.get_draft(did)
            ins = await editors.invoke(None, "model.inspect", {"draftId": did, "versionId": cur["versionId"]}, ctx)
            self.assertTrue(ins["ok"])
            self.assertIn("customCopper", ins["data"]["materials"])
            self.assertEqual(ins["data"]["materials"]["customCopper"]["bands"], 3)
            self.assertEqual(ins["data"]["materials"]["customCopper"]["outline"]["width"], 0.03)
            self.assertIn("SpineProbe", json.dumps(ins["data"]["rig"]))

            patched = await editors.invoke(
                None,
                "model.patch",
                {
                    "draftId": did,
                    "versionId": cur["versionId"],
                    "edits": [{"index": 0, "name": "ProbePart000", "size": [2, 1, 1]}],
                },
                ctx,
            )
            self.assertTrue(patched["ok"], patched)
            mgr.reload_state()
            child = mgr.get_draft(patched["data"]["draftId"])
            self.assertEqual(child["parts"][0]["size"], [2, 1, 1])
            self.assertIn("customCopper", child["materials"])
            self.assertIn("SpineProbe", json.dumps(child["rig"]))
            self.assertEqual(child["toonProfile"]["bands"], 3)
            # Original draft stays intact.
            orig = mgr.get_draft(did)
            self.assertEqual(orig["parts"][0]["size"], [1, 1, 1])

    async def test_v07_no_ack_cannot_claim_preview_rendered(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data = Path(td)
            events = []

            async def _silent_sink(ev):
                events.append(ev)
                return None

            ctx = {
                "projectId": "proj_a",
                "sessionId": "s1",
                "runId": "run_v07",
                "turnId": "run_v07",
                "callId": "call_v07",
                "engineKind": "roblox",
                "mode": "agent",
                "modelFrames": True,
                "dataDir": data,
                "emit": _silent_sink,
                "context_ok": lambda: True,
            }
            res = await editors.invoke(
                None,
                "model.create",
                {"title": "NoAck", "parts": [_part(0)]},
                ctx,
            )
            self.assertTrue(res["ok"], res)
            self.assertTrue(events)
            self.assertFalse(res["data"]["previewRendered"])
            self.assertFalse(res["data"]["canvasVisible"])

    def test_g05_model_create_schema_compact_and_balanced(self) -> None:
        desc = editors.SCHEMAS["model.create"]
        self.assertIn("batches", desc[:180])
        self.assertEqual(desc.count("{"), desc.count("}"))

    def test_p001_vfx_project_isolation_shared_and_cas_version(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data = Path(td)
            vfx_a = VfxWorkbenchManager(data)
            vfx_b = VfxWorkbenchManager(data)

            created = vfx_a.create_vfx_preset(
                name="ProjAOnly",
                project_id="proj_a",
                layers=[{"type": "particle", "name": "QA", "params": {"rate": 10}}],
            )
            vid = created["vfxId"]
            lid = created["layers"][0]["layerId"]
            v1 = created["versionId"]
            self.assertTrue(v1)
            self.assertEqual(created["projectId"], "proj_a")

            # B cannot list, read, mutate, export, timeline-edit, event-bind, clone, or delete A's preset.
            b_ids = [p["vfxId"] for p in vfx_b.list_presets(project_id="proj_b")]
            self.assertNotIn(vid, b_ids)
            self.assertIn("wind_lantern_flame", b_ids)
            self.assertIsNone(vfx_b.get_preset(vid, project_id="proj_b"))

            for res in (
                vfx_b.update_vfx_layer(vid, lid, {"params": {"rate": 55}}, project_id="proj_b"),
                vfx_b.export_vfx_bundle(vid, project_id="proj_b"),
                vfx_b.configure_timeline(vid, duration_sec=3.0, project_id="proj_b"),
                vfx_b.add_timeline_cue(vid, time_sec=0.5, action_type="emit", project_id="proj_b"),
                vfx_b.preview_timeline_frames(vid, project_id="proj_b"),
                vfx_b.bind_event_trigger(vid, event_type="OnHit", project_id="proj_b"),
                vfx_b.list_event_bindings(vid, project_id="proj_b"),
                vfx_b.clone_vfx_preset(vid, project_id="proj_b"),
                vfx_b.delete_vfx_preset(vid, project_id="proj_b"),
                vfx_b.preview_offline(vid, project_id="proj_b"),
                vfx_b.audit_vfx_budget(vid, project_id="proj_b"),
            ):
                self.assertFalse(res["ok"], res)
                self.assertEqual(res["code"], "WRONG_PROJECT", res)

            # Verify zero disk mutation after B's rejected edits.
            self.assertEqual(vfx_a.get_preset(vid, project_id="proj_a")["layers"][0]["params"]["rate"], 10)

            # Shared built-in preset allows read/clone but blocks direct write.
            self.assertIsNotNone(vfx_b.get_preset("wind_lantern_flame", project_id="proj_b"))
            ro = vfx_b.update_vfx_layer("wind_lantern_flame", "layer_sparks", {"params": {"rate": 99}}, project_id="proj_b")
            self.assertFalse(ro["ok"])
            self.assertEqual(ro["code"], "SHARED_READONLY")
            cloned = vfx_b.clone_vfx_preset("wind_lantern_flame", project_id="proj_b")
            self.assertTrue(cloned["ok"])
            self.assertEqual(cloned["preset"]["projectId"], "proj_b")
            self.assertFalse(cloned["preset"].get("shared", False))

            # Unowned preset rejected when project_id is provided.
            unowned = vfx_a.create_vfx_preset(
                name="LegacyNoOwner",
                project_id=None,
                layers=[{"type": "particle", "name": "L", "params": {"rate": 5}}],
            )
            uo_res = vfx_b.update_vfx_layer(unowned["vfxId"], unowned["layers"][0]["layerId"], {"params": {"rate": 7}}, project_id="proj_b")
            self.assertFalse(uo_res["ok"])
            self.assertEqual(uo_res["code"], "UNOWNED_PRESET")

            # CAS expected_version_id and commit_boundary checks on owner project.
            upd = vfx_a.update_vfx_layer(vid, lid, {"params": {"rate": 20}}, project_id="proj_a", expected_version_id=v1)
            self.assertTrue(upd["ok"])
            self.assertNotEqual(upd["versionId"], v1)
            stale = vfx_a.update_vfx_layer(vid, lid, {"params": {"rate": 99}}, project_id="proj_a", expected_version_id=v1)
            self.assertFalse(stale["ok"])
            self.assertEqual(stale["code"], "VERSION_CONFLICT")
            self.assertTrue(stale["conflict"])
            blocked = vfx_a.update_vfx_layer(
                vid,
                lid,
                {"params": {"rate": 88}},
                project_id="proj_a",
                expected_version_id=upd["versionId"],
                commit_boundary=lambda: {"ok": False, "code": "USER_STEER_PENDING"},
            )
            self.assertFalse(blocked["ok"])
            self.assertEqual(blocked["code"], "USER_STEER_PENDING")
            self.assertEqual(vfx_a.get_preset(vid, project_id="proj_a")["layers"][0]["params"]["rate"], 20)

    def test_p002_material_atomic_conflict_toon_sync_and_undo_helpers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data = Path(td)
            mgr_agent = AssetWorkbenchManager(data)
            mgr_human = AssetWorkbenchManager(data)

            draft = mgr_agent.create_asset_draft(
                project_id="proj_a",
                name="RaceSample",
                dimensions=[1, 1, 1],
                parts=[{**_part(0, "#334455"), "materialId": "primary"}],
            )
            did = draft["draftId"]
            v0 = draft["versionId"]

            # Simulate concurrent HTTP/human edit on a separate AssetWorkbenchManager instance.
            human = mgr_human.update_material_profile(
                did,
                material_id="primary",
                base_color="#112233",
                shading="toon",
                bands=3,
                outline={"enabled": True, "width": 0.02, "color": "#111111"},
                project_id="proj_a",
            )
            self.assertTrue(human["ok"])
            v_human = human["versionId"]

            # Agent instance still has stale in-memory state; lock + reload_state must detect conflict.
            agent_race = mgr_agent.update_material_profile(
                did,
                material_id="primary",
                base_color="#CCBB00",
                expected_version_id=v0,
                project_id="proj_a",
            )
            self.assertFalse(agent_race["ok"])
            self.assertEqual(agent_race["code"], "VERSION_CONFLICT")
            self.assertTrue(agent_race["conflict"])
            self.assertEqual(agent_race["currentVersionId"], v_human)
            after_race = mgr_human.get_draft(did)
            self.assertEqual(after_race["materials"]["primary"]["baseColor"], "#112233")
            self.assertEqual(after_race["versionId"], v_human)
            # Only the baseline snapshot exists before human edit; no extra version created by conflict.
            self.assertEqual(len(after_race["versions"]), 1)
            # Part-level toonProfile synced.
            self.assertEqual(after_race["parts"][0]["toonProfile"]["bands"], 3)

            # commit_boundary rejection leaves state untouched.
            cb_fail = mgr_agent.update_material_profile(
                did,
                material_id="primary",
                base_color="#0011FF",
                expected_version_id=v_human,
                project_id="proj_a",
                commit_boundary=lambda: {"ok": False, "code": "USER_STEER_PENDING"},
            )
            self.assertFalse(cb_fail["ok"])
            self.assertEqual(cb_fail["code"], "USER_STEER_PENDING")
            self.assertEqual(mgr_human.get_draft(did)["materials"]["primary"]["baseColor"], "#112233")

            # Wrong project blocked.
            wrong = mgr_agent.update_material_profile(did, material_id="primary", base_color="#000000", project_id="proj_b")
            self.assertFalse(wrong["ok"])
            self.assertEqual(wrong["code"], "WRONG_PROJECT")

            # Update to 5 bands syncs top-level toonProfile and part toonProfile.
            v2_res = mgr_agent.update_material_profile(
                did,
                material_id="primary",
                shading="toon",
                bands=5,
                expected_version_id=v_human,
                project_id="proj_a",
            )
            self.assertTrue(v2_res["ok"])
            v2 = v2_res["versionId"]
            mgr_human.reload_state()
            now = mgr_human.get_draft(did)
            self.assertEqual(now["toonProfile"]["bands"], 5)
            self.assertEqual(now["parts"][0]["toonProfile"]["bands"], 5)
            self.assertEqual(now["parts"][0]["toonProfile"]["outline"]["width"], 0.02)

            # rollback_material_version rejects stale/wrong-project, succeeds on matching version.
            rb_stale = mgr_agent.rollback_material_version(
                did,
                target_version_id=v_human,
                expected_current_version_id=v0,
                project_id="proj_a",
            )
            self.assertFalse(rb_stale["ok"])
            self.assertEqual(rb_stale["code"], "VERSION_CONFLICT")
            rb_ok = mgr_agent.rollback_material_version(
                did,
                target_version_id=v_human,
                expected_current_version_id=v2,
                project_id="proj_a",
            )
            self.assertTrue(rb_ok["ok"])
            self.assertNotEqual(rb_ok["versionId"], v2)
            self.assertEqual(rb_ok["toonProfile"]["bands"], 3)
            mgr_human.reload_state()
            self.assertEqual(mgr_human.get_draft(did)["parts"][0]["toonProfile"]["bands"], 3)

            # archive_or_delete_draft enforces ownership and exact version.
            del_bad = mgr_agent.archive_or_delete_draft(did, expected_version_id=v2, project_id="proj_a")
            self.assertFalse(del_bad["ok"])
            self.assertEqual(del_bad["code"], "VERSION_CONFLICT")
            del_other = mgr_agent.archive_or_delete_draft(did, expected_version_id=rb_ok["versionId"], project_id="proj_b")
            self.assertFalse(del_other["ok"])
            self.assertEqual(del_other["code"], "WRONG_PROJECT")
            del_ok = mgr_agent.archive_or_delete_draft(did, expected_version_id=rb_ok["versionId"], project_id="proj_a")
            self.assertTrue(del_ok["ok"])
            self.assertTrue(del_ok["archived"])
            mgr_human.reload_state()
            self.assertIsNone(mgr_human.get_draft(did))

    async def test_p103_derived_geometry_edit_invalidates_stale_glb(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data = Path(td)
            mgr = AssetWorkbenchManager(data)
            parent = mgr.create_asset_draft(
                project_id="proj_a",
                name="MeshProp",
                dimensions=[1, 1, 1],
                parts=[_part(0, "#336699")],
                mesh_source={
                    "backend": "blender",
                    "glbPath": "assets/mesh_prop.glb",
                    "glbSha256": "deadbeef1234",
                    "editableSourcePath": "assets/mesh_prop.py",
                    "qaPassed": True,
                    "preflightPassed": True,
                },
            )
            ctx = {
                "projectId": "proj_a",
                "sessionId": "s1",
                "runId": "r_p103",
                "turnId": "r_p103",
                "callId": "c_p103",
                "engineKind": "roblox",
                "mode": "agent",
                "dataDir": data,
                "context_ok": lambda: True,
            }
            # Geometry change must clear glbPath/glbSha256 on derived draft while preserving parent.
            patched = await editors.invoke(
                None,
                "model.patch",
                {
                    "draftId": parent["draftId"],
                    "versionId": parent["versionId"],
                    "edits": [{"index": 0, "name": "ProbePart000", "size": [3, 1, 1]}],
                },
                ctx,
            )
            self.assertTrue(patched["ok"], patched)
            mgr.reload_state()
            child = mgr.get_draft(patched["data"]["draftId"])
            cms = child["meshSource"]
            self.assertTrue(cms["geometryStale"])
            self.assertEqual(cms["staleReason"], "GEOMETRY_MODIFIED")
            self.assertEqual(cms["glbPath"], "")
            self.assertEqual(cms["glbSha256"], "")
            self.assertEqual(cms["supersededGlbPath"], "assets/mesh_prop.glb")
            self.assertEqual(cms["supersededGlbSha256"], "deadbeef1234")
            self.assertEqual(cms["editableSourcePath"], "assets/mesh_prop.py")
            self.assertEqual(cms["parentDraftId"], parent["draftId"])
            self.assertEqual(cms["parentVersionId"], parent["versionId"])
            self.assertFalse(cms["qaPassed"])
            self.assertFalse(cms["preflightPassed"])

            # Parent meshSource must remain intact.
            orig = mgr.get_draft(parent["draftId"])
            self.assertEqual(orig["meshSource"]["glbPath"], "assets/mesh_prop.glb")
            self.assertEqual(orig["meshSource"]["glbSha256"], "deadbeef1234")
            self.assertFalse(orig["meshSource"].get("geometryStale", False))

            # Color-only patch (no geometry change) keeps GLB reference intact.
            ctx2 = {
                "projectId": "proj_a",
                "sessionId": "s1",
                "runId": "r_p103_col",
                "turnId": "r_p103_col",
                "callId": "c_p103_col",
                "engineKind": "roblox",
                "mode": "agent",
                "dataDir": data,
                "context_ok": lambda: True,
            }
            col_patch = await editors.invoke(
                None,
                "model.patch",
                {
                    "draftId": parent["draftId"],
                    "versionId": parent["versionId"],
                    "edits": [{"index": 0, "name": "ProbePart000", "color": "#AA5522"}],
                },
                ctx2,
            )
            self.assertTrue(col_patch["ok"], col_patch)
            mgr.reload_state()
            col_child = mgr.get_draft(col_patch["data"]["draftId"])
            self.assertEqual(col_child["meshSource"]["glbPath"], "assets/mesh_prop.glb")
            self.assertFalse(col_child["meshSource"].get("geometryStale", False))

    def test_b75_vfx_atomic_create_timeline_cas_and_restore(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data = Path(td)
            vmgr = VfxWorkbenchManager(data)
            vmgr_http = VfxWorkbenchManager(data)

            # P1-A: invalid cue / eventBinding on create leaves zero residue and keeps ID reusable.
            with self.assertRaises(ValueError) as bad_create:
                vmgr.create_vfx_preset(
                    vfx_id="broken_fx",
                    name="Broken",
                    project_id="proj_a",
                    layers=[{"layerId": "glow", "type": "particle", "params": {"rate": 10}}],
                    cues=[{"actionType": "typo", "timeSec": 0.2}],
                )
            self.assertIn("INVALID_ARGUMENT", str(bad_create.exception))
            self.assertIsNone(vmgr.get_preset("broken_fx", project_id="proj_a"))
            with self.assertRaises(ValueError):
                vmgr.create_vfx_preset(
                    vfx_id="broken_fx",
                    name="BrokenBind",
                    project_id="proj_a",
                    layers=[{"layerId": "glow", "type": "particle", "params": {"rate": 10}}],
                    event_bindings=[{"eventType": "BadEvent"}],
                )
            self.assertIsNone(vmgr.get_preset("broken_fx", project_id="proj_a"))

            # Reusing same vfxId immediately succeeds once payload is valid.
            created = vmgr.create_vfx_preset(
                vfx_id="broken_fx",
                name="Fixed",
                project_id="proj_a",
                layers=[{"layerId": "glow", "type": "particle", "params": {"rate": 10}}],
                timeline={"durationSec": 2.0, "loop": True, "fps": 30},
                cues=[{"actionType": "sfx_cue", "timeSec": 0.25, "label": "original"}],
            )
            vid = created["vfxId"]
            v1 = created["versionId"]
            self.assertEqual([c["label"] for c in created["timeline"]["cues"]], ["original"])

            # P0-B: invalid first cue, invalid last cue, valid cue + invalid binding, string "false" all preserve old cues & version.
            for kwargs in (
                {"cues": [{"actionType": "typo", "timeSec": 0.1}], "replace_cues": True},
                {"cues": [{"actionType": "sfx_cue", "timeSec": 0.5, "label": "ok"}, {"actionType": "typo", "timeSec": 0.9}], "replace_cues": True},
                {"cues": [{"actionType": "sfx_cue", "timeSec": 0.5, "label": "ok"}], "replace_cues": True, "event_bindings": [{"eventType": "BadEvent"}]},
                {"cues": [{"actionType": "sfx_cue", "timeSec": 0.5, "label": "add"}], "replace_cues": "false"},
                {"loop": "false"},
            ):
                res = vmgr.configure_timeline(vid, project_id="proj_a", expected_version_id=v1, **kwargs)
                self.assertFalse(res["ok"], (kwargs, res))
                self.assertEqual(res["code"], "INVALID_ARGUMENT", res)
                cur = vmgr.get_preset(vid, project_id="proj_a")
                self.assertEqual(cur["versionId"], v1)
                self.assertEqual([c["label"] for c in cur["timeline"]["cues"]], ["original"])

            # replace_cues=False appends; replace_cues=True replaces atomically.
            appended = vmgr.configure_timeline(
                vid,
                project_id="proj_a",
                expected_version_id=v1,
                cues=[{"actionType": "sfx_cue", "timeSec": 0.5, "label": "keep"}],
                replace_cues=False,
            )
            self.assertTrue(appended["ok"], appended)
            v2 = appended["versionId"]
            self.assertEqual([c["label"] for c in appended["timeline"]["cues"]], ["original", "keep"])
            self.assertEqual([c["label"] for c in appended["previousPreset"]["timeline"]["cues"]], ["original"])

            # P0-C: concurrent HTTP edit wins; stale Agent write rejected with VERSION_CONFLICT and preserves 7.5s.
            human = vmgr_http.configure_timeline(vid, project_id="proj_a", duration_sec=7.5, expected_version_id=v2)
            self.assertTrue(human["ok"])
            v_human = human["versionId"]
            stale = vmgr.configure_timeline(vid, project_id="proj_a", duration_sec=4.5, expected_version_id=v2)
            self.assertFalse(stale["ok"])
            self.assertEqual(stale["code"], "VERSION_CONFLICT")
            self.assertEqual(stale["currentVersionId"], v_human)
            self.assertEqual(vmgr_http.get_preset(vid, project_id="proj_a")["timeline"]["durationSec"], 7.5)

            # commit_boundary rejection leaves state untouched.
            cb_fail = vmgr.configure_timeline(
                vid,
                project_id="proj_a",
                duration_sec=9.0,
                expected_version_id=v_human,
                commit_boundary=lambda: {"ok": False, "code": "USER_STEER_PENDING"},
            )
            self.assertFalse(cb_fail["ok"])
            self.assertEqual(cb_fail["code"], "USER_STEER_PENDING")
            self.assertEqual(vmgr_http.get_preset(vid, project_id="proj_a")["timeline"]["durationSec"], 7.5)

            # P1-B: restore_preset_snapshot & delete_vfx_preset enforce CAS and project isolation.
            rb_stale = vmgr.restore_preset_snapshot(
                vid,
                snapshot=appended["previousPreset"],
                expected_current_version_id=v2,
                project_id="proj_a",
            )
            self.assertFalse(rb_stale["ok"])
            self.assertEqual(rb_stale["code"], "VERSION_CONFLICT")
            rb_wrong = vmgr.restore_preset_snapshot(
                vid,
                snapshot=appended["previousPreset"],
                expected_current_version_id=v_human,
                project_id="proj_b",
            )
            self.assertFalse(rb_wrong["ok"])
            self.assertEqual(rb_wrong["code"], "WRONG_PROJECT")
            rb_ok = vmgr.restore_preset_snapshot(
                vid,
                snapshot=appended["previousPreset"],
                expected_current_version_id=v_human,
                project_id="proj_a",
            )
            self.assertTrue(rb_ok["ok"], rb_ok)
            self.assertEqual([c["label"] for c in rb_ok["preset"]["timeline"]["cues"]], ["original"])
            self.assertNotEqual(rb_ok["versionId"], v_human)

            del_cb = vmgr.delete_vfx_preset(
                vid,
                project_id="proj_a",
                expected_version_id=rb_ok["versionId"],
                commit_boundary=lambda: {"ok": False, "code": "SCOPE_CHANGED"},
            )
            self.assertFalse(del_cb["ok"])
            self.assertEqual(del_cb["code"], "SCOPE_CHANGED")
            del_stale = vmgr.delete_vfx_preset(vid, project_id="proj_a", expected_version_id=v_human)
            self.assertFalse(del_stale["ok"])
            self.assertEqual(del_stale["code"], "VERSION_CONFLICT")
            del_ok = vmgr.delete_vfx_preset(vid, project_id="proj_a", expected_version_id=rb_ok["versionId"])
            self.assertTrue(del_ok["ok"])
            self.assertIsNone(vmgr_http.get_preset(vid, project_id="proj_a"))

    async def test_model_inspect_exposes_inplace_mesh_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proj = root / "proj"
            data = proj / ".gamecraft"
            recipe_dir = data / "assets" / "mesh_demo"
            recipe_dir.mkdir(parents=True, exist_ok=True)
            recipe_rel = ".gamecraft/assets/mesh_demo/recipe.json"
            (proj / recipe_rel).write_text(
                json.dumps(
                    {
                        "primitives": [
                            {"name": "blade", "shape": "box"},
                            {"name": "guard", "shape": "box"},
                            {"name": "grip", "shape": "cylinder"},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            # Out-of-scope file to confirm containment
            outside = root / "outside_recipe.json"
            outside.write_text(json.dumps({"primitives": [{"name": "secret"}]}), encoding="utf-8")

            mgr = AssetWorkbenchManager(data)
            draft = mgr.create_asset_draft(
                name="SwordMesh",
                category="weapons",
                parts=[_part(0), _part(1)],
                dimensions=[1.0, 2.0, 0.3],
                color_hex="#AABBCC",
                project_id="proj_a",
                mesh_source={
                    "backend": "sculta",
                    "glbPath": ".gamecraft/assets/mesh_demo/model.glb",
                    "recipePath": recipe_rel,
                    "geometryStale": False,
                },
            )
            ctx = {
                "projectId": "proj_a",
                "sessionId": "s1",
                "runId": "r_insp_mesh",
                "turnId": "r_insp_mesh",
                "callId": "c_insp_mesh",
                "engineKind": "roblox",
                "mode": "agent",
                "projectRoot": str(proj),
                "dataDir": data,
                "context_ok": lambda: True,
            }

            # 1) Active tip with valid in-scope recipe -> canIterateInPlace=True + primitiveNames
            res = await editors.invoke(None, "model.inspect", {"draftId": draft["draftId"]}, ctx)
            self.assertTrue(res["ok"], res)
            d = res["data"]
            self.assertTrue(d.get("canIterateInPlace"))
            self.assertEqual(d.get("primitiveNames"), ["blade", "guard", "grip"])
            self.assertTrue(d["meshSource"].get("canIterateInPlace"))
            self.assertEqual(d["meshSource"].get("primitiveNames"), ["blade", "guard", "grip"])

            # 2) Historical snapshot must never claim canIterateInPlace=True
            v1 = draft["versionId"]
            saved_v2 = mgr.save_version(
                draft["draftId"],
                parts=[_part(0), _part(1), _part(2)],
                expected_version_id=v1,
            )
            self.assertTrue(saved_v2["ok"], saved_v2)
            hist_res = await editors.invoke(
                None, "model.inspect", {"draftId": draft["draftId"], "versionId": v1}, ctx
            )
            self.assertTrue(hist_res["ok"], hist_res)
            self.assertFalse(hist_res["data"].get("canIterateInPlace"))
            self.assertFalse(hist_res["data"]["meshSource"].get("canIterateInPlace"))

            # 3) Geometry-stale or path-escape meshSource -> canIterateInPlace=False, never reads outside
            stale_draft = mgr.create_asset_draft(
                name="StaleMesh",
                category="weapons",
                parts=[_part(0), _part(1)],
                dimensions=[1.0, 2.0, 0.3],
                color_hex="#AABBCC",
                project_id="proj_a",
                mesh_source={
                    "backend": "sculta",
                    "recipePath": recipe_rel,
                    "geometryStale": True,
                },
            )
            stale_res = await editors.invoke(None, "model.inspect", {"draftId": stale_draft["draftId"]}, ctx)
            self.assertTrue(stale_res["ok"], stale_res)
            self.assertFalse(stale_res["data"].get("canIterateInPlace"))
            self.assertFalse(stale_res["data"]["meshSource"].get("canIterateInPlace"))

            escape_draft = mgr.create_asset_draft(
                name="EscapeMesh",
                category="weapons",
                parts=[_part(0), _part(1)],
                dimensions=[1.0, 2.0, 0.3],
                color_hex="#AABBCC",
                project_id="proj_a",
                mesh_source={
                    "backend": "sculta",
                    "recipePath": "../outside_recipe.json",
                    "geometryStale": False,
                },
            )
            esc_res = await editors.invoke(None, "model.inspect", {"draftId": escape_draft["draftId"]}, ctx)
            self.assertTrue(esc_res["ok"], esc_res)
            self.assertFalse(esc_res["data"].get("canIterateInPlace"))
            self.assertNotIn("primitiveNames", esc_res["data"])


if __name__ == "__main__":
    unittest.main()
