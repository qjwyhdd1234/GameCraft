"""Phase 3 Track C1/C2 tests: controlled mesh generation, GLB preflight, and Toon/Cel material tools."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from gas.agent.creator_workbench_tools import workbench_service
from gas.agent.runtime import mesh
from gas.agent.runtime.tools import _balanced_arg_block_end
from gas.engines.asset_vfx_workbench import AssetWorkbenchManager


def _run(coro):
    return asyncio.run(coro)


class TestMeshRuntimeContract(unittest.TestCase):
    def test_module_exports_and_balanced_schemas(self):
        expected_names = [
            "mesh.capabilities",
            "mesh.inspect_glb",
            "mesh.generate",
            "material.inspect",
            "material.patch",
        ]
        self.assertEqual([name for name, _desc in mesh.TOOLS], expected_names)
        self.assertEqual(set(mesh.SCHEMAS.keys()), set(expected_names))
        self.assertEqual(
            mesh.READS,
            frozenset({"mesh.capabilities", "mesh.inspect_glb", "material.inspect"}),
        )
        self.assertEqual(set(mesh.LABELS.keys()), set(expected_names))
        self.assertEqual(
            mesh.EFFECTS,
            {
                "mesh.capabilities": "read",
                "mesh.inspect_glb": "read",
                "mesh.generate": "create",
                "material.inspect": "read",
                "material.patch": "modify",
            },
        )
        # P2-01: DETAILED_SCHEMAS exposes nested Prim/Op/Toon/Outline definitions
        self.assertEqual(set(mesh.DETAILED_SCHEMAS.keys()), set(expected_names))
        gen_detail = mesh.DETAILED_SCHEMAS["mesh.generate"]
        self.assertIn("primitives", gen_detail["args"])
        self.assertIn("items", gen_detail["args"]["primitives"])
        self.assertIn("enumByBackend", gen_detail["args"]["primitives"]["items"]["type"])
        self.assertIn("operations", gen_detail["args"])
        self.assertIn("toonProfile", gen_detail["args"])
        self.assertIn("outline", gen_detail["args"]["toonProfile"]["fields"])
        self.assertIn("STALE_GLB_ARTIFACT", mesh.DETAILED_SCHEMAS["mesh.inspect_glb"]["errorCodes"])
        for name, desc in mesh.TOOLS:
            end = _balanced_arg_block_end(desc)
            self.assertGreater(end, 0, f"Unbalanced arg block in {name}: {desc}")
            self.assertTrue(mesh.LABELS[name].strip())

    def test_unknown_tool_rejected(self):
        res = _run(mesh.invoke(None, "mesh.exec_python", {}, {}))
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "UNKNOWN_TOOL")


class TestMeshCapabilitiesAndRealBackends(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="gc_u2_mesh_")
        self.base = Path(self._tmp.name).resolve()
        self.proj_a = self.base / "proj_a"
        self.proj_b = self.base / "proj_b"
        self.data_dir = self.base / "data"
        self.proj_a.mkdir(parents=True)
        self.proj_b.mkdir(parents=True)
        self.data_dir.mkdir(parents=True)
        self.ctx_a = {
            "projectId": "proj_a",
            "projectRoot": str(self.proj_a),
            "dataDir": str(self.data_dir),
        }
        self.ctx_b = {
            "projectId": "proj_b",
            "projectRoot": str(self.proj_b),
            "dataDir": str(self.data_dir),
        }

    def tearDown(self):
        self._tmp.cleanup()

    def test_capabilities_probe_is_readonly_and_accurate(self):
        res = _run(mesh.invoke(None, "mesh.capabilities", {}, {}))
        self.assertTrue(res["ok"])
        self.assertFalse(res["mutated"])
        self.assertIn("installed", res)
        self.assertIn("version", res)
        self.assertIn("accessible", res)
        self.assertIn("supportedBackends", res)
        self.assertIn("supportedFormats", res)
        self.assertIn("reasonCode", res)
        self.assertFalse(res["arbitraryScriptExecution"])
        self.assertTrue(res["backends"]["glbPreflight"]["accessible"])
        for bname in ("sculta", "blender"):
            info = res["backends"][bname]
            self.assertIn("installed", info)
            self.assertIn("accessible", info)
            if info["installed"] and info["accessible"]:
                self.assertIn(bname, res["supportedBackends"])
            else:
                self.assertNotIn(bname, res["supportedBackends"])

    def test_sculta_generate_and_inspect_glb_roundtrip(self):
        caps = _run(mesh.invoke(None, "mesh.capabilities", {}, {}))
        if "sculta" not in caps["supportedBackends"]:
            self.skipTest("Sculta CLI not installed")

        gen = _run(
            mesh.invoke(
                None,
                "mesh.generate",
                {
                    "backend": "sculta",
                    "title": "Sculta Stylized Pillar",
                    "category": "architecture",
                    "previewSize": 256,
                    "primitives": [
                        {
                            "name": "body",
                            "type": "box",
                            "pos": [0, 1.0, 0],
                            "size": [1.0, 2.0, 1.0],
                            "color": "#7b8fa1",
                            "material": "stone",
                            "metallic": 0.05,
                            "roughness": 0.8,
                        },
                        {
                            "name": "cap",
                            "type": "cylinder",
                            "pos": [0, 2.15, 0],
                            "radius": 0.80,
                            "height": 0.30,
                            "color": "#d4af37",
                            "material": "trim",
                            "metallic": 0.85,
                            "roughness": 0.25,
                        },
                    ],
                },
                self.ctx_a,
            )
        )
        self.assertTrue(gen["ok"], gen)
        self.assertTrue(gen["preflightPassed"])
        self.assertTrue(gen["qaExecuted"])
        self.assertTrue(gen["qaPassed"], gen.get("qa"))
        self.assertTrue(gen["localSaved"])
        self.assertFalse(gen["studioApplied"])
        self.assertFalse(gen["previewRendered"])
        self.assertEqual(gen["targetCompatibility"], "not_tested")
        self.assertTrue(gen["preflightPassed"])
        self.assertGreater(gen["triangles"], 0)
        self.assertEqual(gen["meshCount"], 2)
        self.assertTrue(gen["glbPath"].startswith(".gamecraft/assets/mesh_"))
        self.assertTrue(gen["editableSourcePath"].endswith("source.sculta"))
        self.assertTrue(gen["recipePath"].endswith("recipe.json"))
        self.assertIsNotNone(gen["previewImagePath"])
        self.assertTrue((self.proj_a / gen["glbPath"]).is_file())
        self.assertTrue((self.proj_a / gen["editableSourcePath"]).is_file())
        self.assertTrue((self.proj_a / gen["recipePath"]).is_file())
        self.assertTrue((self.proj_a / gen["previewImagePath"]).is_file())
        self.assertTrue((self.proj_a / gen["previewImagePath"]).read_bytes().startswith(b"\x89PNG"))

        # Verify mesh.inspect_glb by relative path
        insp_path = _run(
            mesh.invoke(
                None,
                "mesh.inspect_glb",
                {"path": gen["glbPath"]},
                self.ctx_a,
            )
        )
        self.assertTrue(insp_path["ok"], insp_path)
        self.assertTrue(insp_path["passed"])
        self.assertEqual(insp_path["triangles"], gen["triangles"])
        self.assertEqual(insp_path["meshCount"], 2)
        self.assertGreaterEqual(insp_path["materialCount"], 2)
        self.assertIsNotNone(insp_path["bounds"])

        # Verify mesh.inspect_glb by draftId
        insp_draft = _run(
            mesh.invoke(
                None,
                "mesh.inspect_glb",
                {"draftId": gen["draftId"]},
                self.ctx_a,
            )
        )
        self.assertTrue(insp_draft["ok"], insp_draft)
        self.assertEqual(insp_draft["sha256"], insp_path["sha256"])

        # Cross-project inspect by draftId must fail
        cross_insp = _run(
            mesh.invoke(
                None,
                "mesh.inspect_glb",
                {"draftId": gen["draftId"]},
                self.ctx_b,
            )
        )
        self.assertFalse(cross_insp["ok"])
        self.assertEqual(cross_insp["code"], "WRONG_PROJECT")

    def test_sculta_csg_dependency_order(self):
        caps = _run(mesh.invoke(None, "mesh.capabilities", {}, {}))
        if "sculta" not in caps["supportedBackends"]:
            self.skipTest("Sculta CLI not installed")

        # Declare target before cutter to verify server topological ordering
        gen = _run(
            mesh.invoke(
                None,
                "mesh.generate",
                {
                    "backend": "sculta",
                    "title": "Slotted Block",
                    "previewSize": 256,
                    "runQa": False,
                    "primitives": [
                        {"name": "block_main", "type": "box", "pos": [0, 0.5, 0], "size": [1.0, 1.0, 1.0], "color": "#557799"},
                        {"name": "hole_cut", "type": "cylinder", "pos": [0, 0.5, 0], "radius": 0.25, "height": 1.4, "color": "#222222"},
                    ],
                    "operations": [
                        {"op": "cut", "target": "block_main", "other": "hole_cut"},
                    ],
                },
                self.ctx_a,
            )
        )
        self.assertTrue(gen["ok"], gen)
        src = (self.proj_a / gen["editableSourcePath"]).read_text(encoding="utf-8")
        self.assertLess(src.index("hole_cut ="), src.index("block_main ="))

    def test_blender_generate_with_toon_profile_and_qa(self):
        caps = _run(mesh.invoke(None, "mesh.capabilities", {}, {}))
        if "blender" not in caps["supportedBackends"]:
            self.skipTest("Blender executable not installed")

        toon = {
            "shading": "toon",
            "bands": 3,
            "shadowThreshold": 0.42,
            "shadowSoftness": 0.05,
            "shadowTint": "#2b3058",
            "rimColor": "#8ad8ff",
            "rimStrength": 0.65,
            "specularStep": 0.78,
            "outline": {"enabled": True, "width": 0.025, "color": "#14141f"},
            "lightDirection": [0.5, 0.9, 0.4],
        }
        gen = _run(
            mesh.invoke(
                None,
                "mesh.generate",
                {
                    "backend": "blender",
                    "title": "Cel Shaded Blade",
                    "category": "weapon",
                    "primitives": [
                        {
                            "name": "a_hilt",
                            "type": "cylinder",
                            "pos": [0, 0.30, 0],
                            "radius": 0.045,
                            "height": 0.60,
                            "segments": 12,
                            "color": "#4e342e",
                            "material": "grip",
                            "metallic": 0.0,
                            "roughness": 0.85,
                        },
                        {
                            "name": "b_blade",
                            "type": "box",
                            "pos": [0, 1.37, 0],
                            "size": [0.16, 1.30, 0.05],
                            "color": "#cfd8dc",
                            "material": "primary",
                            "metallic": 0.85,
                            "roughness": 0.2,
                        },
                        {
                            "name": "c_guard",
                            "type": "box",
                            "pos": [0, 0.66, 0],
                            "size": [0.55, 0.12, 0.16],
                            "color": "#d4af37",
                            "material": "accent",
                            "metallic": 0.9,
                            "roughness": 0.25,
                        },
                    ],
                    "operations": [
                        {"op": "bevel", "target": "c_guard", "width": 0.015, "segments": 2},
                    ],
                    "toonProfile": toon,
                },
                self.ctx_a,
            )
        )
        self.assertTrue(gen["ok"], gen)
        self.assertTrue(gen["preflightPassed"])
        self.assertTrue(gen["qaExecuted"])
        self.assertTrue(gen["qaPassed"], gen.get("qa"))
        self.assertTrue(gen["localSaved"])
        self.assertFalse(gen["studioApplied"])
        self.assertEqual(gen["targetCompatibility"], "not_tested")
        self.assertEqual(gen["toonProfile"]["shading"], "toon")
        self.assertEqual(gen["toonProfile"]["bands"], 3)
        self.assertTrue(gen["toonProfile"]["outline"]["enabled"])
        self.assertAlmostEqual(gen["toonProfile"]["outline"]["width"], 0.025, places=4)
        self.assertTrue(gen["editableSourcePath"].endswith("source.py"))
        recipe = json.loads((self.proj_a / gen["recipePath"]).read_text(encoding="utf-8"))
        self.assertEqual(recipe["toonProfile"]["shadowTint"], "#2b3058")

        # Read back materials via material.inspect and verify part-level toonProfile sync (P1-04)
        mat_insp = _run(
            mesh.invoke(None, "material.inspect", {"draftId": gen["draftId"]}, self.ctx_a)
        )
        self.assertTrue(mat_insp["ok"], mat_insp)
        self.assertEqual(sorted(mat_insp["materialIds"]), ["accent", "grip", "primary"])
        self.assertEqual(mat_insp["toonProfile"]["rimColor"], "#8ad8ff")
        self.assertEqual(mat_insp["materials"]["primary"]["bands"], 3)
        store_a = workbench_service(AssetWorkbenchManager, str(self.data_dir))
        saved_draft = store_a.get_draft(gen["draftId"])
        self.assertTrue(all((p.get("toonProfile") or {}).get("bands") == 3 for p in saved_draft["parts"]))
        self.assertIn("undoToken", gen)

        # Patch primary slot to 5 bands -> verify part sync + undoToken works
        p5 = _run(
            mesh.invoke(
                None,
                "material.patch",
                {
                    "draftId": gen["draftId"],
                    "baseVersion": gen["versionId"],
                    "materialId": "primary",
                    "shading": "toon",
                    "bands": 5,
                },
                self.ctx_a,
            )
        )
        self.assertTrue(p5["ok"], p5)
        store_a.reload_state()
        d5 = store_a.get_draft(gen["draftId"])
        self.assertEqual(d5["toonProfile"]["bands"], 5)
        blade_part = next(p for p in d5["parts"] if p["material"] == "primary")
        self.assertEqual(blade_part["toonProfile"]["bands"], 5)

        # Undo material patch via internal mesh.undo -> restores 3 bands cleanly
        u_mat = _run(mesh.invoke(None, "mesh.undo", {"undoToken": p5["undoToken"]}, self.ctx_a))
        self.assertTrue(u_mat["ok"], u_mat)
        store_a.reload_state()
        d_reverted = store_a.get_draft(gen["draftId"])
        self.assertEqual(d_reverted["materials"]["primary"]["bands"], 3)

    def test_blender_qa_catches_floating_part_honestly(self):
        caps = _run(mesh.invoke(None, "mesh.capabilities", {}, {}))
        if "blender" not in caps["supportedBackends"]:
            self.skipTest("Blender executable not installed")

        store_a = workbench_service(AssetWorkbenchManager, str(self.data_dir))
        before_count = len(store_a.list_drafts(project_id="proj_a"))

        gen = _run(
            mesh.invoke(
                None,
                "mesh.generate",
                {
                    "backend": "blender",
                    "title": "Disconnected Parts",
                    "primitives": [
                        {"name": "base", "type": "box", "pos": [0, 0.5, 0], "size": [1.0, 1.0, 1.0]},
                        {"name": "floater", "type": "box", "pos": [0, 2.5, 0], "size": [0.4, 0.4, 0.4]},
                    ],
                },
                self.ctx_a,
            )
        )
        self.assertFalse(gen["ok"])
        self.assertEqual(gen["code"], "QA_OR_PREFLIGHT_FAILED")
        self.assertTrue(gen["preflightPassed"])
        self.assertTrue(gen["qaExecuted"])
        self.assertFalse(gen["qaPassed"])
        self.assertTrue(any("floating" in e for e in gen["qa"]["errors"]))
        # P1-02: failed QA must NOT persist any draft or leave published artifacts behind!
        self.assertEqual(gen["draftId"], "")
        self.assertFalse(gen["localSaved"])
        self.assertFalse(gen["mutated"])
        self.assertFalse(gen["verified"])
        self.assertFalse(gen["studioApplied"])
        self.assertEqual(gen["targetCompatibility"], "not_tested")
        store_a.reload_state()
        self.assertEqual(len(store_a.list_drafts(project_id="proj_a")), before_count)
        assets_dir = self.proj_a / ".gamecraft" / "assets"
        self.assertFalse(assets_dir.exists() and any(assets_dir.iterdir()))

    def test_late_project_switch_during_generate_discards_draft(self):
        caps = _run(mesh.invoke(None, "mesh.capabilities", {}, {}))
        if "blender" not in caps["supportedBackends"]:
            self.skipTest("Blender executable not installed")

        from unittest.mock import patch

        flag = {"switched": False}
        orig_runner = mesh.run_blender_script

        def _switch_during_run(*args, **kwargs):
            out = orig_runner(*args, **kwargs)
            flag["switched"] = True
            return out

        ctx = dict(self.ctx_a, context_ok=lambda: not flag["switched"])
        with patch.object(mesh, "run_blender_script", side_effect=_switch_during_run):
            res = _run(
                mesh.invoke(
                    None,
                    "mesh.generate",
                    {
                        "backend": "blender",
                        "title": "Late Switch Cube",
                        "primitives": [{"name": "box1", "type": "box", "size": [1, 1, 1], "pos": [0, 0.5, 0]}],
                    },
                    ctx,
                )
            )
        self.assertTrue(flag["switched"])
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "SCOPE_CHANGED")
        self.assertEqual(res["draftId"], "")
        self.assertFalse(res["localSaved"])
        self.assertFalse(res["mutated"])
        store_a = workbench_service(AssetWorkbenchManager, str(self.data_dir))
        store_a.reload_state()
        self.assertEqual(len(store_a.list_drafts(project_id="proj_a")), 0)

    def test_inspect_glb_rejects_stale_geometry_artifact(self):
        draft = workbench_service(AssetWorkbenchManager, str(self.data_dir)).create_asset_draft(
            name="StaleGlbDraft",
            dimensions=[3, 1, 1],
            parts=[{"name": "p", "shape": "block", "pos": [0, 0.5, 0], "size": [3, 1, 1], "color": "#334455"}],
            project_id="proj_a",
        )
        store = workbench_service(AssetWorkbenchManager, str(self.data_dir))
        with store._lock:
            stored = store._state["drafts"][draft["draftId"]]
            stored["meshSource"] = {
                "backend": "blender",
                "geometryStale": True,
                "staleReason": "GEOMETRY_MODIFIED",
                "glbPath": "",
                "supersededGlbPath": ".gamecraft/assets/mesh_old/model.glb",
                "supersededGlbSha256": "deadbeef",
            }
            store._save()
        res = _run(mesh.invoke(None, "mesh.inspect_glb", {"draftId": draft["draftId"]}, self.ctx_a))
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "STALE_GLB_ARTIFACT")
        self.assertTrue(res["geometryStale"])

    def test_mesh_generate_undo_and_conflict_protection(self):
        caps = _run(mesh.invoke(None, "mesh.capabilities", {}, {}))
        if "sculta" not in caps["supportedBackends"]:
            self.skipTest("Sculta CLI not installed")

        gen = _run(
            mesh.invoke(
                None,
                "mesh.generate",
                {
                    "backend": "sculta",
                    "title": "Undoable Cube",
                    "previewSize": 256,
                    "runQa": False,
                    "primitives": [{"name": "c", "type": "box", "pos": [0, 0.5, 0], "size": [1, 1, 1]}],
                },
                self.ctx_a,
            )
        )
        self.assertTrue(gen["ok"], gen)
        did = gen["draftId"]
        glb_file = self.proj_a / gen["glbPath"]
        self.assertTrue(glb_file.is_file())

        # Undo should cleanly remove unmodified draft and clean GLB directory
        u_res = _run(mesh.invoke(None, "mesh.undo", {"undoToken": gen["undoToken"]}, self.ctx_a))
        self.assertTrue(u_res["ok"], u_res)
        self.assertFalse(glb_file.exists())
        store = workbench_service(AssetWorkbenchManager, str(self.data_dir))
        store.reload_state()
        self.assertIsNone(store.get_draft(did))

        # Re-create and modify draft -> undo MUST conflict and preserve manual edit!
        gen2 = _run(
            mesh.invoke(
                None,
                "mesh.generate",
                {
                    "backend": "sculta",
                    "title": "Protected Cube",
                    "previewSize": 256,
                    "runQa": False,
                    "primitives": [{"name": "c", "type": "box", "pos": [0, 0.5, 0], "size": [1, 1, 1]}],
                },
                self.ctx_a,
            )
        )
        self.assertTrue(gen2["ok"], gen2)
        store.update_material_profile(gen2["draftId"], material_id="primary", base_color="#112233")
        u_conflict = _run(mesh.invoke(None, "mesh.undo", {"undoToken": gen2["undoToken"]}, self.ctx_a))
        self.assertFalse(u_conflict["ok"])
        self.assertEqual(u_conflict["code"], "VERSION_CONFLICT")
        store.reload_state()
        self.assertIsNotNone(store.get_draft(gen2["draftId"]))

    def test_undo_preserves_manual_source_edits_extra_files_and_legacy_records(self):
        caps = _run(mesh.invoke(None, "mesh.capabilities", {}, {}))
        if "sculta" not in caps["supportedBackends"]:
            self.skipTest("Sculta CLI not installed")

        store = workbench_service(AssetWorkbenchManager, str(self.data_dir))

        def _make(title: str) -> dict:
            g = _run(
                mesh.invoke(
                    None,
                    "mesh.generate",
                    {
                        "backend": "sculta",
                        "title": title,
                        "previewSize": 256,
                        "runQa": False,
                        "primitives": [{"name": "c", "type": "box", "pos": [0, 0.5, 0], "size": [1, 1, 1]}],
                    },
                    self.ctx_a,
                )
            )
            self.assertTrue(g["ok"], g)
            self.assertTrue(g["meshSource"]["generatedArtifacts"])
            return g

        # Case 1: Human edits source.sculta -> undo MUST refuse and keep file intact
        g1 = _make("ManualSource")
        src1 = self.proj_a / g1["editableSourcePath"]
        orig_bytes = src1.read_bytes()
        src1.write_bytes(orig_bytes + b"\n# QA manual edit\n")
        u1 = _run(mesh.invoke(None, "mesh.undo", {"undoToken": g1["undoToken"]}, self.ctx_a))
        self.assertFalse(u1["ok"])
        self.assertEqual(u1["code"], "MANUAL_ARTIFACT_MODIFIED")
        self.assertTrue(src1.is_file())
        self.assertIn(b"# QA manual edit", src1.read_bytes())
        self.assertIsNotNone(store.get_draft(g1["draftId"]))

        # Case 2: Human adds sidecar file -> undo MUST refuse and keep sidecar + draft intact
        g2 = _make("ExtraSidecar")
        job_dir2 = (self.proj_a / g2["glbPath"]).parent
        sidecar = job_dir2 / "manual-adjustment.txt"
        sidecar.write_text("user edits", encoding="utf-8")
        u2 = _run(mesh.invoke(None, "mesh.undo", {"undoToken": g2["undoToken"]}, self.ctx_a))
        self.assertFalse(u2["ok"])
        self.assertEqual(u2["code"], "EXTRA_USER_FILES_PRESENT")
        self.assertTrue(sidecar.is_file())
        self.assertEqual(sidecar.read_text(encoding="utf-8"), "user edits")
        self.assertIsNotNone(store.get_draft(g2["draftId"]))

        # Case 3: Legacy token missing generatedArtifacts manifest -> conservative refusal
        g3 = _make("MissingManifest")
        tok_payload = mesh._decode_undo_token(g3["undoToken"])
        tok_payload.pop("generatedArtifacts", None)
        legacy_tok = mesh._encode_undo_token(tok_payload)
        with store._lock:
            store._state["drafts"][g3["draftId"]]["meshSource"].pop("generatedArtifacts", None)
            store._save()
        u3 = _run(mesh.invoke(None, "mesh.undo", {"undoToken": legacy_tok}, self.ctx_a))
        self.assertFalse(u3["ok"])
        self.assertEqual(u3["code"], "MISSING_ARTIFACT_MANIFEST")
        self.assertTrue((self.proj_a / g3["glbPath"]).is_file())
        self.assertIsNotNone(store.get_draft(g3["draftId"]))

        # Case 4: Shared artifact referenced by another draft -> refuse deletion
        g4 = _make("SharedRef")
        sibling = store.create_asset_draft(
            name="SiblingRef",
            dimensions=[1, 1, 1],
            parts=[{"name": "p", "shape": "block", "pos": [0, 0.5, 0], "size": [1, 1, 1], "color": "#334455"}],
            project_id="proj_a",
        )
        with store._lock:
            store._state["drafts"][sibling["draftId"]]["meshSource"] = {"supersededGlbPath": g4["glbPath"]}
            store._save()
        u4 = _run(mesh.invoke(None, "mesh.undo", {"undoToken": g4["undoToken"]}, self.ctx_a))
        self.assertFalse(u4["ok"])
        self.assertEqual(u4["code"], "SHARED_ARTIFACT_REFERENCED")
        self.assertTrue((self.proj_a / g4["glbPath"]).is_file())

        # Case 5: Clean undo after fresh store reload (simulated restart) succeeds cleanly
        g5 = _make("RestartClean")
        glb5 = self.proj_a / g5["glbPath"]
        fresh_store = AssetWorkbenchManager(self.data_dir)
        self.assertIsNotNone(fresh_store.get_draft(g5["draftId"]))
        u5 = _run(mesh.invoke(None, "mesh.undo", {"undoToken": g5["undoToken"]}, self.ctx_a))
        self.assertTrue(u5["ok"], u5)
        self.assertFalse(glb5.exists())
        self.assertFalse(glb5.parent.exists())
        fresh_store.reload_state()
        self.assertIsNone(fresh_store.get_draft(g5["draftId"]))


class TestMeshSecurityAndMaterialLifecycle(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="gc_u2_mat_")
        self.base = Path(self._tmp.name).resolve()
        self.proj_a = self.base / "proj_a"
        self.proj_b = self.base / "proj_b"
        self.outside = self.base / "outside.glb"
        self.data_dir = self.base / "data"
        self.proj_a.mkdir(parents=True)
        self.proj_b.mkdir(parents=True)
        self.data_dir.mkdir(parents=True)
        self.outside.write_bytes(b"glTF" + b"\x00" * 32)
        self.ctx_a = {
            "projectId": "proj_a",
            "projectRoot": str(self.proj_a),
            "dataDir": str(self.data_dir),
        }
        self.ctx_b = {
            "projectId": "proj_b",
            "projectRoot": str(self.proj_b),
            "dataDir": str(self.data_dir),
        }
        self.store = workbench_service(AssetWorkbenchManager, str(self.data_dir))

    def tearDown(self):
        self._tmp.cleanup()

    def test_generate_rejects_arbitrary_code_and_commands(self):
        for bad_key in ("code", "script", "python", "command", "shell", "exec", "eval"):
            res = _run(
                mesh.invoke(
                    None,
                    "mesh.generate",
                    {
                        "backend": "blender",
                        "title": "Bad",
                        "primitives": [{"name": "cube", "type": "box", "size": [1, 1, 1]}],
                        bad_key: "import os; os.system('whoami')",
                    },
                    self.ctx_a,
                )
            )
            self.assertFalse(res["ok"])
            self.assertEqual(res["code"], "FORBIDDEN_ARGUMENT")

    def test_inspect_glb_rejects_out_of_scope_paths(self):
        bad_paths = [str(self.outside), "../outside.glb", ""]
        if os.name == "nt":
            bad_paths.append("..\\outside.glb")
        for bad_path in bad_paths:
            res = _run(
                mesh.invoke(None, "mesh.inspect_glb", {"path": bad_path}, self.ctx_a)
            )
            self.assertFalse(res["ok"])
            self.assertIn(res["code"], ("PATH_OUT_OF_SCOPE", "INVALID_ARGUMENT"))

    def test_material_inspect_and_patch_version_isolation_and_toon_fidelity(self):
        # Create project A draft with 2 parts, 2 material slots, and a bone rig
        draft_a = self.store.create_asset_draft(
            name="Toon Shield",
            category="weapon",
            dimensions=[1.2, 1.5, 0.3],
            color_hex="#8899aa",
            parts=[
                {"name": "Body", "shape": "block", "pos": [0, 0.75, 0], "size": [1.0, 1.4, 0.2], "color": "#8899aa", "material": "primary"},
                {"name": "Emblem", "shape": "cylinder", "pos": [0, 0.75, 0.12], "size": [0.4, 0.08, 0.4], "color": "#d4af37", "material": "accent"},
            ],
            project_id="proj_a",
        )
        did = draft_a["draftId"]
        self.store.update_material_profile(
            did,
            material_id="primary",
            base_color="#8899aa",
            metallic=0.3,
            roughness=0.4,
        )
        self.store.update_material_profile(
            did,
            material_id="accent",
            base_color="#d4af37",
            metallic=0.95,
            roughness=0.2,
        )
        self.store.configure_rig_and_sockets(
            did,
            rig_type="CustomSkinned",
            bones=[{"name": "Root", "parent": ""}, {"name": "Strap", "parent": "Root"}],
            sockets=[{"name": "Socket_Grip", "bone": "Root", "offset": [0, 0, -0.15]}],
        )

        # Create an unowned legacy draft
        legacy = self.store.create_asset_draft(
            name="LegacyUnowned",
            dimensions=[1, 1, 1],
            parts=[{"name": "Box", "shape": "block", "pos": [0, 0.5, 0], "size": [1, 1, 1], "color": "#cccccc"}],
            project_id=None,
        )
        legacy_id = legacy["draftId"]

        # Create project B draft
        draft_b = self.store.create_asset_draft(
            name="OtherProjectAsset",
            dimensions=[1, 1, 1],
            parts=[{"name": "Box", "shape": "block", "pos": [0, 0.5, 0], "size": [1, 1, 1], "color": "#224466"}],
            project_id="proj_b",
        )
        bid = draft_b["draftId"]

        # Cross-project & unowned drafts MUST be denied on inspect and patch
        for bad_id, expected_code in ((bid, "WRONG_PROJECT"), (legacy_id, "UNOWNED_DRAFT")):
            r_insp = _run(mesh.invoke(None, "material.inspect", {"draftId": bad_id}, self.ctx_a))
            self.assertFalse(r_insp["ok"])
            self.assertEqual(r_insp["code"], expected_code)
            r_patch = _run(
                mesh.invoke(
                    None,
                    "material.patch",
                    {"draftId": bad_id, "baseVersion": "any", "baseColor": "#112233"},
                    self.ctx_a,
                )
            )
            self.assertFalse(r_patch["ok"])
            self.assertEqual(r_patch["code"], expected_code)

        # Inspect valid project A draft
        insp0 = _run(mesh.invoke(None, "material.inspect", {"draftId": did}, self.ctx_a))
        self.assertTrue(insp0["ok"], insp0)
        v0 = insp0["versionId"]
        self.assertEqual(sorted(insp0["materialIds"]), ["accent", "primary"])
        self.assertEqual(insp0["rig"]["rigType"], "CustomSkinned")
        self.assertEqual(len(insp0["rig"]["bones"]), 2)
        self.assertEqual(len(insp0["sockets"]), 1)

        # Patch primary slot with Toon/Cel + outline
        patch1 = _run(
            mesh.invoke(
                None,
                "material.patch",
                {
                    "draftId": did,
                    "baseVersion": v0,
                    "materialId": "primary",
                    "baseColor": "#4a78b8",
                    "shading": "toon",
                    "bands": 4,
                    "shadowThreshold": 0.48,
                    "shadowSoftness": 0.04,
                    "shadowTint": "#232a52",
                    "rimColor": "#9ce0ff",
                    "rimStrength": 0.75,
                    "specularStep": 0.82,
                    "outline": {"enabled": True, "width": 0.02, "color": "#11121a"},
                    "lightDirection": [0.7, 0.6, 0.3],
                },
                self.ctx_a,
            )
        )
        self.assertTrue(patch1["ok"], patch1)
        v1 = patch1["versionId"]
        self.assertNotEqual(v1, v0)
        self.assertTrue(patch1["localSaved"])
        self.assertFalse(patch1["previewRendered"])
        self.assertFalse(patch1["studioApplied"])
        self.assertEqual(patch1["targetCompatibility"], "not_tested")
        self.assertTrue(patch1["unchanged"]["partsPreserved"])
        self.assertTrue(patch1["unchanged"]["otherMaterialSlotsPreserved"])
        self.assertTrue(patch1["unchanged"]["rigPreserved"])
        self.assertEqual(patch1["unchanged"]["otherMaterialSlots"], ["accent"])
        self.assertEqual(patch1["toonProfile"]["bands"], 4)
        self.assertEqual(patch1["toonProfile"]["shadowTint"], "#232a52")
        self.assertEqual(patch1["toonProfile"]["outline"], {"enabled": True, "width": 0.02, "color": "#11121a"})

        # Old baseVersion MUST now conflict!
        stale = _run(
            mesh.invoke(
                None,
                "material.patch",
                {
                    "draftId": did,
                    "baseVersion": v0,
                    "materialId": "primary",
                    "baseColor": "#ff0000",
                },
                self.ctx_a,
            )
        )
        self.assertFalse(stale["ok"])
        self.assertEqual(stale["code"], "VERSION_CONFLICT")

        # Partial outline patch must preserve enabled=True and color="#11121a"
        patch2 = _run(
            mesh.invoke(
                None,
                "material.patch",
                {
                    "draftId": did,
                    "baseVersion": v1,
                    "materialId": "primary",
                    "outline": {"width": 0.04},
                },
                self.ctx_a,
            )
        )
        self.assertTrue(patch2["ok"], patch2)
        self.assertNotEqual(patch2["versionId"], v1)
        self.assertEqual(
            patch2["toonProfile"]["outline"],
            {"enabled": True, "width": 0.04, "color": "#11121a"},
        )

        # Verify untouched accent slot, parts, and rig after readback
        insp_final = _run(mesh.invoke(None, "material.inspect", {"draftId": did}, self.ctx_a))
        self.assertTrue(insp_final["ok"])
        self.assertEqual(insp_final["versionId"], patch2["versionId"])
        self.assertEqual(insp_final["materials"]["accent"]["baseColor"], "#d4af37")
        self.assertEqual(insp_final["materials"]["accent"]["metallic"], 0.95)
        self.assertEqual(insp_final["materials"]["primary"]["baseColor"], "#4a78b8")
        self.assertEqual(insp_final["materials"]["primary"]["bands"], 4)
        self.assertEqual(insp_final["materials"]["primary"]["rimColor"], "#9ce0ff")
        self.assertEqual(insp_final["partCount"], 2)
        self.assertEqual(len(insp_final["rig"]["bones"]), 2)
        self.assertEqual(len(insp_final["sockets"]), 1)

        # Invalid toon bands must be rejected
        bad_bands = _run(
            mesh.invoke(
                None,
                "material.patch",
                {
                    "draftId": did,
                    "baseVersion": patch2["versionId"],
                    "bands": 9,
                },
                self.ctx_a,
            )
        )
        self.assertFalse(bad_bands["ok"])
        self.assertEqual(bad_bands["code"], "INVALID_ARGUMENT")

    def test_p102_multi_error_validation_qa_categories_and_candidate_patching(self) -> None:
        # 1. Batch validation detects BOTH tubeRadius and primitives[18].size[0] issues in a single call.
        args4_path = Path("F:/Administrator/Documents/codex/2026-12-24/new-chat-4/GC6-Review/args4.json")
        if args4_path.is_file():
            bad_args = json.loads(args4_path.read_text(encoding="utf-8"))
        else:
            bad_args = {
                "backend": "blender",
                "title": "SyntheticMultiErr",
                "primitives": [
                    {"name": f"p{i}", "type": "box", "pos": [0, i * 0.2, 0], "size": [0.1, 0.1, 0.1]}
                    for i in range(19)
                ],
            }
            bad_args["primitives"][10] = {
                "name": "bad_torus",
                "type": "torus",
                "pos": [0, 0.2, 0],
                "radius": 0.03,
                "tubeRadius": 0.0045,
            }
            bad_args["primitives"][18] = {
                "name": "thin_strip",
                "type": "box",
                "pos": [0, 0.4, 0],
                "size": [0.008, 0.2, 0.007],
            }

        res1 = _run(mesh.invoke(None, "mesh.generate", bad_args, self.ctx_a))
        self.assertFalse(res1["ok"])
        self.assertEqual(res1["code"], "INVALID_ARGUMENT")
        val = res1["validation"]
        self.assertFalse(val["valid"])
        self.assertGreaterEqual(val["issueCount"], 2)
        fields = [it["field"] for it in val["issues"]]
        self.assertTrue(any("tubeRadius" in f for f in fields), fields)
        self.assertTrue(any("primitives[18].size[0]" in f for f in fields), fields)
        # Timing payload always present.
        for k in ("validateMs", "generateMs", "qaMs", "totalMs"):
            self.assertIn(k, res1["timing"])

        # Candidate must NOT pollute formal drafts list and must be isolated by (projectId, sessionId).
        cand_id = res1["candidateId"]
        self.assertTrue(cand_id)
        self.assertTrue(res1["canPatchCandidate"])
        self.assertEqual(self.store.list_drafts(project_id=self.ctx_a["projectId"]), [])
        cross_proj = _run(
            mesh.invoke(None, "mesh.generate", {"candidateId": cand_id}, self.ctx_b)
        )
        self.assertFalse(cross_proj["ok"])
        self.assertEqual(cross_proj["code"], "CANDIDATE_NOT_FOUND")
        cross_sess = _run(
            mesh.invoke(
                None,
                "mesh.generate",
                {"candidateId": cand_id},
                {**self.ctx_a, "sessionId": "other_session"},
            )
        )
        self.assertFalse(cross_sess["ok"])
        self.assertEqual(cross_sess["code"], "CANDIDATE_NOT_FOUND")

        # 2. QA failure category summary exposes diverse classes on page 1 (never 10x identical scale errors).
        raw_errors = [f"Unapplied scale on part_{i}: scale=(1,2,1)" for i in range(14)]
        raw_errors += [f"Coplanar overlap (z-fighting) between a_{i} and b_{i}" for i in range(16)]
        raw_errors += [f"Floating part detected: float_{i}" for i in range(19)]
        qa_cat = mesh._build_qa_category_summary(raw_errors, [], page=1, page_size=10)
        self.assertEqual(qa_cat["errorCount"], 49)
        self.assertEqual(qa_cat["categories"]["unapplied_scale"]["count"], 14)
        self.assertEqual(qa_cat["categories"]["coplanar_overlap"]["count"], 16)
        self.assertEqual(qa_cat["categories"]["floating_part"]["count"], 19)
        self.assertTrue(qa_cat["hasMore"])
        page1_classes = {mesh._classify_qa_error(e) for e in qa_cat["errors"]}
        self.assertEqual(page1_classes, {"unapplied_scale", "coplanar_overlap", "floating_part"})

        # 3. Local patch on a failed candidate succeeds, promotes to a formal draft, and cleans up the candidate.
        caps = _run(mesh.invoke(None, "mesh.capabilities", {}, self.ctx_a))
        if "blender" not in caps["supportedBackends"]:
            self.skipTest("Blender 5.2 not installed; skipping real backend candidate promotion check")
        seed_bad = _run(
            mesh.invoke(
                None,
                "mesh.generate",
                {
                    "backend": "blender",
                    "title": "PatchPromoBox",
                    "primitives": [
                        {"name": "body", "type": "box", "pos": [0, 0.5, 0], "size": [0.005, 1.0, 1.0], "color": "#446688"},
                    ],
                    "runQa": False,
                },
                self.ctx_a,
            )
        )
        self.assertFalse(seed_bad["ok"])
        cid = seed_bad["candidateId"]
        self.assertEqual(self.store.list_drafts(project_id=self.ctx_a["projectId"]), [])

        # Patch only body.size[0] using candidateId without resending the full recipe.
        promoted = _run(
            mesh.invoke(
                None,
                "mesh.generate",
                {
                    "candidateId": cid,
                    "primitivePatches": [{"name": "body", "set": {"size": [1.0, 1.0, 1.0]}}],
                },
                self.ctx_a,
            )
        )
        self.assertTrue(promoted["ok"], promoted)
        self.assertTrue(promoted["localSaved"])
        self.assertTrue(promoted["draftId"])
        self.assertEqual(promoted["recoveredFromCandidateId"], cid)
        self.assertIn("candidateRevision", promoted)
        self.assertIn("generatedArtifacts", promoted["meshSource"])
        for k in ("validateMs", "generateMs", "qaMs", "totalMs"):
            self.assertIn(k, promoted["timing"])
        # Candidate is cleaned up after promotion.
        reused = _run(mesh.invoke(None, "mesh.generate", {"candidateId": cid}, self.ctx_a))
        self.assertFalse(reused["ok"])
        self.assertEqual(reused["code"], "CANDIDATE_NOT_FOUND")

    def test_p104_index_name_mismatch_and_qa_revalidation_guard(self):
        # A1: (index, name) conflict must atomically reject without mutating primitives[0]
        base_recipe = {
            "backend": "blender",
            "title": "MismatchTest",
            "primitives": [
                {"name": "pommel_tip", "type": "box", "pos": [0, 0.5, 0], "size": [1, 1, 1], "color": "#111111"},
                {"name": "pommel_ring", "type": "box", "pos": [0, 1.5, 0], "size": [1, 1, 1], "color": "#222222"},
            ],
        }
        merged, issues = mesh._apply_candidate_patches(
            base_recipe,
            {"primitivePatches": [{"index": 0, "name": "pommel_ring", "set": {"color": "#abcdef"}}]},
        )
        self.assertTrue(issues)
        self.assertEqual(issues[0]["code"], "INDEX_NAME_MISMATCH")
        self.assertEqual(issues[0]["actualName"], "pommel_tip")
        self.assertEqual(issues[0]["requestedName"], "pommel_ring")
        self.assertEqual(merged["primitives"][0]["color"], "#111111")
        self.assertEqual(merged["primitives"][1]["color"], "#222222")

        # Multi-patch atomic rollback: valid patch + conflicting patch must leave base untouched
        merged2, issues2 = mesh._apply_candidate_patches(
            base_recipe,
            {
                "primitivePatches": [
                    {"index": 1, "name": "pommel_ring", "set": {"color": "#00ff00"}},
                    {"index": 0, "name": "wrong_name", "set": {"color": "#ff0000"}},
                ]
            },
        )
        self.assertTrue(issues2)
        self.assertEqual(merged2["primitives"][1]["color"], "#222222")
        self.assertEqual(merged2["primitives"][0]["color"], "#111111")

        # A2: Failed-QA candidate MUST NOT be promoted by disabling QA (runQa=False)
        caps = _run(mesh.invoke(None, "mesh.capabilities", {}, {}))
        if "blender" not in caps["supportedBackends"]:
            self.skipTest("Blender executable not installed")
        qa_fail = _run(
            mesh.invoke(
                None,
                "mesh.generate",
                {
                    "backend": "blender",
                    "title": "FloatingReject",
                    "primitives": [
                        {"name": "base", "type": "box", "pos": [0, 0.5, 0], "size": [1, 1, 1]},
                        {"name": "floater", "type": "box", "pos": [0, 2.5, 0], "size": [0.4, 0.4, 0.4]},
                    ],
                },
                self.ctx_a,
            )
        )
        self.assertFalse(qa_fail["ok"])
        self.assertEqual(qa_fail["code"], "QA_OR_PREFLIGHT_FAILED")
        cid = qa_fail["candidateId"]
        self.assertGreaterEqual(qa_fail["candidateRevision"], 1)

        bypass = _run(
            mesh.invoke(
                None,
                "mesh.generate",
                {"backend": "blender", "title": "FloatingReject", "candidateId": cid, "runQa": False},
                self.ctx_a,
            )
        )
        self.assertFalse(bypass["ok"])
        self.assertEqual(bypass["code"], "QA_REVALIDATION_REQUIRED")
        self.assertFalse(bypass["localSaved"])
        self.assertFalse(bypass["verified"])
        self.assertGreater(bypass["candidateRevision"], qa_fail["candidateRevision"])
        self.store.reload_state()
        self.assertEqual(len(self.store.list_drafts(project_id="proj_a")), 0)

        # Schema documents mutually exclusive primitives vs candidateId+primitivePatches
        self.assertIn("OR candidateId+primitivePatches", mesh.SCHEMAS["mesh.generate"])
        self.assertIn("EITHER full `primitives` OR `candidateId`", mesh.DETAILED_SCHEMAS["mesh.generate"]["description"])


if __name__ == "__main__":
    unittest.main()
