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
            self.assertIsNone(res["data"]["canvasVisible"])

    def test_g05_model_create_schema_compact_and_balanced(self) -> None:
        desc = editors.SCHEMAS["model.create"]
        self.assertIn("batches", desc[:180])
        self.assertEqual(desc.count("{"), desc.count("}"))


if __name__ == "__main__":
    unittest.main()
