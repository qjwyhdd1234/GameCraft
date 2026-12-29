"""TDD tests for G3-M2 in-place parametric mesh iteration, manual overlay preservation, undo, and M1 preview PNG."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from gas.agent.runtime import mesh as mesh_tools  # noqa: E402
from gas.agent.creator_workbench_tools import AssetWorkbenchManager, workbench_service  # noqa: E402
from gas.engines.blender_runner import find_blender_exe  # noqa: E402


def _has_blender() -> bool:
    try:
        find_blender_exe()
        return True
    except FileNotFoundError:
        return False


def _make_minimal_glb(path: Path) -> None:
    """Write a valid minimal GLB with one unit triangle so glb_preflight passes without Blender."""
    import struct

    # 3 vertices (vec3 float32 = 36 bytes) + 3 indices (uint16 = 6 bytes, padded to 8)
    verts = struct.pack(
        "<9f",
        0.0, 0.0, 0.0,
        1.0, 0.0, 0.0,
        0.0, 1.0, 0.0,
    )
    indices = struct.pack("<3H2x", 0, 1, 2)
    bin_chunk = verts + indices
    while len(bin_chunk) % 4 != 0:
        bin_chunk += b"\x00"
    gltf = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"name": "trunk", "mesh": 0}],
        "meshes": [{
            "name": "trunk",
            "primitives": [{
                "attributes": {"POSITION": 0},
                "indices": 1,
                "material": 0,
            }],
        }],
        "materials": [{"name": "bark"}],
        "buffers": [{"byteLength": len(bin_chunk)}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(verts)},
            {"buffer": 0, "byteOffset": len(verts), "byteLength": 6},
        ],
        "accessors": [
            {
                "bufferView": 0,
                "componentType": 5126,
                "count": 3,
                "type": "VEC3",
                "min": [0.0, 0.0, 0.0],
                "max": [1.0, 1.0, 0.0],
            },
            {
                "bufferView": 1,
                "componentType": 5123,
                "count": 3,
                "type": "SCALAR",
                "min": [0],
                "max": [2],
            },
        ],
    }
    json_bytes = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    while len(json_bytes) % 4 != 0:
        json_bytes += b" "
    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_chunk)
    header = struct.pack("<4sII", b"glTF", 2, total_len)
    chunk0 = struct.pack("<I4s", len(json_bytes), b"JSON") + json_bytes
    chunk1 = struct.pack("<I4s", len(bin_chunk), b"BIN\x00") + bin_chunk
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header + chunk0 + chunk1)


def _write_valid_png(path: Path, size: int = 512) -> None:
    from PIL import Image

    img = Image.new("RGBA", (size, size), (42, 90, 56, 255))
    img.putpixel((0, 0), (120, 82, 48, 255))
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, format="PNG")


def _fake_blender_runner(tmp_dir: Path, *, code: str, **kwargs):
    _make_minimal_glb(tmp_dir / "model.glb")
    psize = 512
    import re
    m = re.search(r'"previewSize"\s*:\s*(\d+)', code)
    if m:
        psize = int(m.group(1))
    _write_valid_png(tmp_dir / "preview.png", size=psize)
    return {"ok": True, "returncode": 0, "stdout": "", "stderr": ""}


def _fake_qa_pass(tmp_dir: Path, *, model_path: Path, **kwargs):
    return {
        "available": True,
        "ok": True,
        "passed": True,
        "report": {"errors": [], "warnings": []},
    }


def _tree_primitives() -> list[dict]:
    return [
        {
            "name": "trunk",
            "type": "cylinder",
            "pos": [0.0, 1.5, 0.0],
            "size": [0.6, 3.0, 0.6],
            "radius": 0.3,
            "height": 3.0,
            "color": "#6e4b2a",
            "material": "bark",
        },
        {
            "name": "foliage_a",
            "type": "sphere",
            "pos": [0.5, 3.1, 0.0],
            "size": [1.8, 1.4, 1.6],
            "radius": 0.8,
            "color": "#3f7d3a",
            "material": "leaves",
        },
        {
            "name": "foliage_b",
            "type": "sphere",
            "pos": [1.1, 2.7, 0.3],
            "size": [1.4, 1.1, 1.3],
            "radius": 0.65,
            "color": "#4d8f44",
            "material": "leaves",
        },
        {
            "name": "foliage_c",
            "type": "sphere",
            "pos": [0.9, 3.5, -0.3],
            "size": [1.2, 1.0, 1.2],
            "radius": 0.6,
            "color": "#5aa04e",
            "material": "leaves",
        },
    ]


class TestG3M2InPlaceMeshIteration(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="gc_g3_m2_")
        self.root = Path(self._tmp.name)
        self.project_root = self.root / "proj"
        self.project_root.mkdir(parents=True, exist_ok=True)
        self.data_dir = self.root / "data"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.ctx = {
            "projectId": "proj_m2",
            "projectRoot": str(self.project_root),
            "dataDir": str(self.data_dir),
            "sessionId": "sess_m2",
            "turnId": "turn_m2_1",
            "runId": "turn_m2_1",
        }

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_inplace_iteration_preserves_draft_id_trunk_manual_overlay_and_supports_undo(self) -> None:
        with mock.patch.object(mesh_tools, "run_blender_script", side_effect=_fake_blender_runner), \
             mock.patch.object(mesh_tools, "run_blender_mesh_qa", side_effect=_fake_qa_pass):
            # Step 1 (M1): create initial windblown tree draft
            r1 = asyncio.run(
                mesh_tools.invoke(
                    None,
                    "mesh.generate",
                    {
                        "backend": "blender",
                        "title": "风吹斜树",
                        "category": "foliage",
                        "primitives": _tree_primitives(),
                    },
                    self.ctx,
                )
            )
            self.assertTrue(r1["ok"], r1)
            d1 = r1["data"]
            draft_id = d1["draftId"]
            v1 = d1["versionId"]
            glb1 = d1["glbPath"]
            self.assertTrue(draft_id)
            self.assertTrue(v1)
            self.assertEqual(d1.get("primitiveNames"), ["trunk", "foliage_a", "foliage_b", "foliage_c"])

            # Step 2: mesh.inspect_glb(draftId=...) exposes recipePrimitives & versionId without private raw read
            insp = asyncio.run(
                mesh_tools.invoke(None, "mesh.inspect_glb", {"draftId": draft_id}, self.ctx)
            )
            self.assertTrue(insp["ok"], insp)
            insp_data = insp["data"]
            self.assertEqual(insp_data.get("versionId"), v1)
            self.assertEqual(insp_data.get("backend"), "blender")
            self.assertTrue(insp_data.get("canIterateInPlace"))
            self.assertEqual(
                [p["name"] for p in (insp_data.get("recipePrimitives") or [])],
                ["trunk", "foliage_a", "foliage_b", "foliage_c"],
            )

            # Step 3: User applies a manual overlay edit on the trunk before asking AI to thin foliage
            store = workbench_service(AssetWorkbenchManager, str(self.data_dir))
            ov_res = store.set_manual_overlay(
                draft_id,
                {
                    "overrides": {"trunk": {"color": "#8b5a2b"}},
                    "added": [
                        {
                            "name": "user_ribbon",
                            "shape": "block",
                            "pos": [0.0, 1.2, 0.35],
                            "size": [0.2, 0.2, 0.2],
                            "color": "#cc3333",
                        }
                    ],
                },
            )
            self.assertTrue(ov_res["ok"], ov_res)
            v_after_manual = ov_res["versionId"]

            # Step 4: Stale baseVersion MUST be rejected with VERSION_CONFLICT and zero writes
            stale = asyncio.run(
                mesh_tools.invoke(
                    None,
                    "mesh.generate",
                    {
                        "draftId": draft_id,
                        "baseVersion": v1,
                        "removePrimitives": ["foliage_c"],
                    },
                    self.ctx,
                )
            )
            self.assertFalse(stale["ok"])
            self.assertEqual(stale["code"], "VERSION_CONFLICT")
            self.assertEqual(store.get_draft(draft_id)["versionId"], v_after_manual)

            # Step 5 (M2): In-place iteration with current baseVersion updates SAME draftId as a NEW version
            r2 = asyncio.run(
                mesh_tools.invoke(
                    None,
                    "mesh.generate",
                    {
                        "draftId": draft_id,
                        "baseVersion": v_after_manual,
                        "removePrimitives": ["foliage_b", "foliage_c"],
                        "primitivePatches": [{"name": "foliage_a", "set": {"radius": 0.65}}],
                    },
                    self.ctx,
                )
            )
            self.assertTrue(r2["ok"], r2)
            d2 = r2["data"]
            v2 = d2["versionId"]
            glb2 = d2["glbPath"]
            undo_tok_2 = r2["undoToken"]
            self.assertEqual(d2["draftId"], draft_id)
            self.assertNotEqual(v2, v_after_manual)
            self.assertEqual(d2.get("previousVersionId"), v_after_manual)
            self.assertTrue(d2.get("iteratedInPlace"))
            self.assertNotEqual(glb2, glb1)
            self.assertEqual(d2.get("primitiveNames"), ["trunk", "foliage_a"])

            # Verify only ONE draft exists, trunk identity & user manual overlay are preserved, foliage_b/c removed
            self.assertEqual(len(store.list_drafts(project_id="proj_m2")), 1)
            draft_now = store.get_draft(draft_id)
            parts_by_name = {p["name"]: p for p in draft_now["parts"]}
            self.assertIn("trunk", parts_by_name)
            self.assertEqual(parts_by_name["trunk"]["color"].lower(), "#8b5a2b")
            self.assertIn("user_ribbon", parts_by_name)
            self.assertIn("foliage_a", parts_by_name)
            self.assertNotIn("foliage_b", parts_by_name)
            self.assertNotIn("foliage_c", parts_by_name)
            self.assertTrue(draft_now.get("hasManualChanges"))
            # Both M1 and M2 GLBs exist on disk right now
            self.assertTrue((self.project_root / glb1).is_file())
            self.assertTrue((self.project_root / glb2).is_file())

            # Step 6 (M2 Undo): Undo restores exact pre-M2 state on SAME draftId & safely cleans M2 files while keeping M1 GLB
            u2 = asyncio.run(
                mesh_tools.invoke(None, "mesh.undo", {"undoToken": undo_tok_2}, self.ctx)
            )
            self.assertTrue(u2["ok"], u2)
            draft_restored = store.get_draft(draft_id)
            self.assertIsNotNone(draft_restored)
            self.assertEqual(draft_restored.get("restoredFromVersionId"), v_after_manual)
            restored_names = {p["name"] for p in draft_restored["parts"]}
            self.assertEqual(
                restored_names,
                {"trunk", "foliage_a", "foliage_b", "foliage_c", "user_ribbon"},
            )
            self.assertEqual(
                {p["name"]: p for p in draft_restored["parts"]}["trunk"]["color"].lower(),
                "#8b5a2b",
            )
            self.assertEqual(draft_restored["meshSource"]["glbPath"], glb1)
            self.assertTrue((self.project_root / glb1).is_file())
            self.assertFalse((self.project_root / glb2).exists())

            # Re-inspect restored draft GLB still succeeds
            insp_after = asyncio.run(
                mesh_tools.invoke(None, "mesh.inspect_glb", {"draftId": draft_id}, self.ctx)
            )
            self.assertTrue(insp_after["ok"], insp_after)

    def test_inplace_iteration_qa_retry_via_candidate_preserves_same_draft_id(self) -> None:
        qa_calls = {"n": 0}

        def _qa_fail_then_pass(tmp_dir: Path, *, model_path: Path, **kwargs):
            qa_calls["n"] += 1
            if qa_calls["n"] == 2:
                return {
                    "available": True,
                    "ok": True,
                    "passed": False,
                    "report": {"errors": ["Coplanar overlap between foliage_a and trunk"], "warnings": []},
                }
            return _fake_qa_pass(tmp_dir, model_path=model_path)

        with mock.patch.object(mesh_tools, "run_blender_script", side_effect=_fake_blender_runner), \
             mock.patch.object(mesh_tools, "run_blender_mesh_qa", side_effect=_qa_fail_then_pass):
            r1 = asyncio.run(
                mesh_tools.invoke(
                    None,
                    "mesh.generate",
                    {"backend": "blender", "title": "斜树", "primitives": _tree_primitives()},
                    self.ctx,
                )
            )
            self.assertTrue(r1["ok"], r1)
            draft_id = r1["data"]["draftId"]
            v1 = r1["data"]["versionId"]

            # M2 attempt 1 fails QA -> returns candidateId
            r2_fail = asyncio.run(
                mesh_tools.invoke(
                    None,
                    "mesh.generate",
                    {
                        "draftId": draft_id,
                        "baseVersion": v1,
                        "removePrimitives": ["foliage_c"],
                    },
                    self.ctx,
                )
            )
            self.assertFalse(r2_fail["ok"])
            cand_id = r2_fail["data"]["candidateId"]
            self.assertTrue(cand_id)

            # Retry with candidateId MUST still update the SAME draftId in-place!
            r2_retry = asyncio.run(
                mesh_tools.invoke(
                    None,
                    "mesh.generate",
                    {
                        "candidateId": cand_id,
                        "primitivePatches": [{"name": "foliage_a", "set": {"pos": [0.6, 3.2, 0.0]}}],
                    },
                    self.ctx,
                )
            )
            self.assertTrue(r2_retry["ok"], r2_retry)
            self.assertEqual(r2_retry["data"]["draftId"], draft_id)
            self.assertTrue(r2_retry["data"].get("iteratedInPlace"))
            store = workbench_service(AssetWorkbenchManager, str(self.data_dir))
            self.assertEqual(len(store.list_drafts(project_id="proj_m2")), 1)

    @unittest.skipUnless(_has_blender(), "Blender not installed on this machine")
    def test_blender_generate_renders_real_preview_png(self) -> None:
        r = asyncio.run(
            mesh_tools.invoke(
                None,
                "mesh.generate",
                {
                    "backend": "blender",
                    "title": "实机预览测试树",
                    "category": "foliage",
                    "previewSize": 256,
                    "primitives": [
                        {
                            "name": "trunk",
                            "type": "cylinder",
                            "pos": [0.0, 1.0, 0.0],
                            "size": [0.5, 2.0, 0.5],
                            "radius": 0.25,
                            "height": 2.0,
                            "color": "#6e4b2a",
                            "material": "bark",
                        },
                        {
                            "name": "crown",
                            "type": "sphere",
                            "pos": [0.2, 2.3, 0.0],
                            "size": [1.4, 1.4, 1.4],
                            "radius": 0.7,
                            "color": "#3d7a37",
                            "material": "leaves",
                        },
                    ],
                },
                self.ctx,
            )
        )
        self.assertTrue(r["ok"], r)
        preview_rel = r["data"].get("previewImagePath")
        self.assertTrue(preview_rel, f"Expected Blender preview.png to be generated, got {r['data']}")
        preview_abs = self.project_root / preview_rel
        self.assertTrue(preview_abs.is_file())
        self.assertGreater(preview_abs.stat().st_size, 1024)
        from PIL import Image
        with Image.open(preview_abs) as im:
            im.verify()
        with Image.open(preview_abs) as im2:
            im2.load()
            self.assertEqual(im2.format, "PNG")
            self.assertEqual(im2.size, (256, 256))

    def test_blender_preview_script_prefers_cycles_cpu_without_bl_rna_filter(self) -> None:
        recipe = {
            "primitives": _tree_primitives(),
            "operations": [],
            "toonProfile": None,
        }
        code = mesh_tools._build_blender_script(
            recipe,
            self.project_root / "m.glb",
            out_png_path=self.project_root / "p.png",
            preview_size=256,
        )
        self.assertIn('"CYCLES"', code)
        self.assertIn('scene.cycles.device = "CPU"', code)
        self.assertIn("scene.cycles.samples = 8", code)
        self.assertIn("scene.cycles.use_denoising = False", code)
        self.assertNotIn("bl_rna.properties", code)
        self.assertEqual(code.count("        bpy.ops.render.render(write_still=True)"), 1)

    def test_blender_crash_with_png_retries_once_isolated_and_guards_cancel_and_corrupt_png(self) -> None:
        store = workbench_service(AssetWorkbenchManager, str(self.data_dir))

        # 1. Simulated Windows 0xC0000374 crash (even though preview.png was written):
        #    MUST clean first temp dir, retry ONCE in a fresh isolated temp dir with cpuOnly=True,
        #    and publish ONLY ONE draft when retry succeeds cleanly.
        seen_dirs: list[Path] = []
        seen_cpu_flags: list[bool] = []

        def _crash_once_then_pass(tmp_dir: Path, *, code: str, **kwargs):
            seen_dirs.append(tmp_dir)
            seen_cpu_flags.append('"cpuOnly": true' in code or '"cpuOnly":true' in code)
            _make_minimal_glb(tmp_dir / "model.glb")
            _write_valid_png(tmp_dir / "preview.png", size=256)
            if len(seen_dirs) == 1:
                return {
                    "ok": False,
                    "returncode": 3221226356,
                    "stdout": "Saved: 'preview.png'\n",
                    "stderr": "",
                    "diagnosis": {"errorKind": "runtime_error", "fixHint": "blender 运行期报错（退出码 3221226356）"},
                }
            return {"ok": True, "returncode": 0, "stdout": "Saved: 'preview.png'\n", "stderr": ""}

        with mock.patch.object(mesh_tools, "run_blender_script", side_effect=_crash_once_then_pass), \
             mock.patch.object(mesh_tools, "run_blender_mesh_qa", side_effect=_fake_qa_pass):
            r_ok = asyncio.run(
                mesh_tools.invoke(
                    None,
                    "mesh.generate",
                    {"backend": "blender", "title": "崩溃重试恢复树", "previewSize": 256, "primitives": _tree_primitives()},
                    self.ctx,
                )
            )
            self.assertTrue(r_ok["ok"], r_ok)
            self.assertEqual(len(seen_dirs), 2)
            self.assertNotEqual(seen_dirs[0], seen_dirs[1])
            self.assertFalse(seen_dirs[0].exists(), "Failed staging dir must be removed before retry")
            self.assertTrue(seen_cpu_flags[1], "Retry must force cpuOnly=True")
            self.assertEqual(len(store.list_drafts(project_id="proj_m2")), 1)
            self.assertTrue(r_ok["data"].get("previewImagePath"))

        # 2. Both attempts exit 3221226356 (even with preview.png present) -> MUST fail & never publish draft
        crash_calls = {"n": 0}

        def _always_crash(tmp_dir: Path, *, code: str, **kwargs):
            crash_calls["n"] += 1
            _make_minimal_glb(tmp_dir / "model.glb")
            _write_valid_png(tmp_dir / "preview.png", size=256)
            return {
                "ok": False,
                "returncode": 3221226356,
                "stdout": "Saved: 'preview.png'\n",
                "stderr": "",
                "diagnosis": {"errorKind": "runtime_error", "fixHint": "blender 运行期报错（退出码 3221226356）"},
            }

        with mock.patch.object(mesh_tools, "run_blender_script", side_effect=_always_crash), \
             mock.patch.object(mesh_tools, "run_blender_mesh_qa", side_effect=_fake_qa_pass):
            r_fail = asyncio.run(
                mesh_tools.invoke(
                    None,
                    "mesh.generate",
                    {"backend": "blender", "title": "双次崩溃树", "previewSize": 256, "primitives": _tree_primitives()},
                    self.ctx,
                )
            )
            self.assertFalse(r_fail["ok"])
            self.assertEqual(r_fail["code"], "RUNTIME_ERROR")
            self.assertEqual(crash_calls["n"], 2, "Must retry at most once")
            self.assertEqual(len(store.list_drafts(project_id="proj_m2")), 1, "Failed run must publish zero drafts")

        # 3. Cancelled / scope changed after first crash -> MUST NOT retry at all
        cancel_flag = {"cancelled": False}
        cancel_calls = {"n": 0}

        def _crash_and_cancel(tmp_dir: Path, *, code: str, **kwargs):
            cancel_calls["n"] += 1
            cancel_flag["cancelled"] = True
            _make_minimal_glb(tmp_dir / "model.glb")
            _write_valid_png(tmp_dir / "preview.png", size=256)
            return {
                "ok": False,
                "returncode": 3221226356,
                "stdout": "Saved: 'preview.png'\n",
                "stderr": "",
                "diagnosis": {"errorKind": "runtime_error", "fixHint": "crash"},
            }

        ctx_cancel = {**self.ctx, "context_ok": lambda: not cancel_flag["cancelled"]}
        with mock.patch.object(mesh_tools, "run_blender_script", side_effect=_crash_and_cancel), \
             mock.patch.object(mesh_tools, "run_blender_mesh_qa", side_effect=_fake_qa_pass):
            r_cancel = asyncio.run(
                mesh_tools.invoke(
                    None,
                    "mesh.generate",
                    {"backend": "blender", "title": "取消禁重试树", "previewSize": 256, "primitives": _tree_primitives()},
                    ctx_cancel,
                )
            )
            self.assertFalse(r_cancel["ok"])
            self.assertEqual(cancel_calls["n"], 1, "Must NOT auto-retry when scope/cancel boundary fails")
            self.assertEqual(len(store.list_drafts(project_id="proj_m2")), 1)

        # 4. Exit 0 with corrupt/wrong-size PNG -> MUST fail with PREVIEW_INVALID & zero drafts published
        def _corrupt_png_runner(tmp_dir: Path, *, code: str, **kwargs):
            _make_minimal_glb(tmp_dir / "model.glb")
            (tmp_dir / "preview.png").write_bytes(b"\x89PNG\r\n\x1a\nCORRUPT")
            return {"ok": True, "returncode": 0, "stdout": "", "stderr": ""}

        with mock.patch.object(mesh_tools, "run_blender_script", side_effect=_corrupt_png_runner), \
             mock.patch.object(mesh_tools, "run_blender_mesh_qa", side_effect=_fake_qa_pass):
            r_bad_png = asyncio.run(
                mesh_tools.invoke(
                    None,
                    "mesh.generate",
                    {"backend": "blender", "title": "坏图拒绝树", "previewSize": 256, "primitives": _tree_primitives()},
                    self.ctx,
                )
            )
            self.assertFalse(r_bad_png["ok"])
            self.assertEqual(r_bad_png["code"], "PREVIEW_INVALID")
            self.assertEqual(len(store.list_drafts(project_id="proj_m2")), 1)

    def test_model_patch_persisted_draft_undo_without_live_preview_and_conflict_guard(self) -> None:
        from gas.agent.runtime import editors as editor_tools

        ctx_turn = {
            "projectId": "proj_m2",
            "sessionId": "sess_m2_ed",
            "runId": "run_ed_1",
            "turnId": "run_ed_1",
            "callId": "call_ed_1",
            "engineKind": "web",
            "mode": "agent",
            "dataDir": self.data_dir,
            "context_ok": lambda: True,
        }
        c_res = asyncio.run(
            editor_tools.invoke(
                None,
                "model.create",
                {
                    "title": "风吹斜树",
                    "parts": [
                        {"name": "trunk", "shape": "cylinder", "pos": [0, 1.5, 0], "size": [0.5, 3.0, 0.5], "color": "#6e4b2a"},
                        {"name": "leaf_1", "shape": "ball", "pos": [0.6, 3.1, 0], "size": [1.5, 1.2, 1.5], "color": "#3d7a37"},
                        {"name": "leaf_2", "shape": "ball", "pos": [1.2, 2.8, 0.3], "size": [1.2, 1.0, 1.2], "color": "#4c8f43"},
                    ],
                },
                ctx_turn,
            )
        )
        self.assertTrue(c_res["ok"], c_res)
        self.assertTrue(c_res.get("undoToken"), "model.create should emit persisted draft undoToken")
        d1_id = c_res["data"]["draftId"]
        v1_id = c_res["data"]["versionId"]

        # Patch in a new turn context (same session/project, no live preview)
        ctx_turn2 = {
            **ctx_turn,
            "runId": "run_ed_2",
            "turnId": "run_ed_2",
            "callId": "call_ed_2",
        }
        ctx_turn2.pop("modelDraft", None)
        p_res = asyncio.run(
            editor_tools.invoke(
                None,
                "model.patch",
                {
                    "draftId": d1_id,
                    "versionId": v1_id,
                    "edits": [{"index": 2, "name": "leaf_2", "size": [0.8, 0.7, 0.8]}],
                },
                ctx_turn2,
            )
        )
        self.assertTrue(p_res["ok"], p_res)
        tok2 = p_res.get("undoToken")
        self.assertTrue(tok2 and tok2.startswith("stage_draft_"), p_res)
        d2_id = p_res["data"]["draftId"]
        store = workbench_service(AssetWorkbenchManager, str(self.data_dir))
        self.assertIsNotNone(store.get_draft(d2_id))

        # If user manually edits derived draft d2 before undo, undo MUST refuse and keep user edit
        ov = store.set_manual_overlay(d2_id, {"overrides": {"trunk": {"color": "#994422"}}})
        self.assertTrue(ov["ok"], ov)
        u_conflict = asyncio.run(
            editor_tools.invoke(None, "stage.undo", {"undoToken": tok2}, ctx_turn2)
        )
        self.assertFalse(u_conflict["ok"])
        self.assertIn("已被后续修改", u_conflict["summary"])
        self.assertIsNotNone(store.get_draft(d2_id))

        # Fresh unmodified patch undoes cleanly back to parent draft d1
        p_res3 = asyncio.run(
            editor_tools.invoke(
                None,
                "model.patch",
                {
                    "draftId": d1_id,
                    "versionId": v1_id,
                    "edits": [{"index": 2, "name": "leaf_2", "size": [0.8, 0.7, 0.8]}],
                },
                {**ctx_turn, "runId": "run_ed_3", "turnId": "run_ed_3", "callId": "call_ed_3"},
            )
        )
        self.assertTrue(p_res3["ok"], p_res3)
        d3_id = p_res3["data"]["draftId"]
        tok3 = p_res3["undoToken"]
        u_ok = asyncio.run(
            editor_tools.invoke(None, "stage.undo", {"undoToken": tok3}, ctx_turn2)
        )
        self.assertTrue(u_ok["ok"], u_ok)
        self.assertIsNone(store.get_draft(d3_id))
        self.assertIsNotNone(store.get_draft(d1_id))
        self.assertEqual(u_ok["data"]["restoredDraftId"], d1_id)


if __name__ == "__main__":
    unittest.main()
