from __future__ import annotations

import json
from pathlib import Path
import struct
import tempfile
import time
import unittest

from gas.agent.orchestrator import (
    discover_turn_model_deliverable,
    inspect_cli_conversation_bloat,
    match_fast_parametric_tree_request,
)
from gas.agent.workflow import evaluate_hard_finish_gate, infer_delivery_target
from gas.engines.asset_vfx_workbench import AssetWorkbenchManager
from gas.engines.concept_art import discover_reference_images


def _make_minimal_glb(path: Path, *, mesh_count: int = 1, tri_count: int = 12) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    meshes = [{"primitives": [{"attributes": {"POSITION": 0}, "mode": 4}]} for _ in range(mesh_count)]
    gltf = {
        "asset": {"version": "2.0"},
        "meshes": meshes,
        "accessors": [{"count": tri_count * 3}],
    }
    js_bytes = json.dumps(gltf).encode("utf-8")
    pad = (4 - (len(js_bytes) % 4)) % 4
    js_bytes += b" " * pad
    total_len = 12 + 8 + len(js_bytes)
    header = struct.pack("<4sII", b"glTF", 2, total_len)
    chunk = struct.pack("<II", len(js_bytes), 0x4E4F534A) + js_bytes
    path.write_bytes(header + chunk)
    return path


class _DummyExec:
    def __init__(self) -> None:
        self.studio_disconnected = False
        self.studio_last_mutation_failed = False
        self.studio_over_mutation_defects: list[str] = []
        self.studio_mutation_confirmed = False
        self.studio_mutated = False
        self.code_touched_files: list[str] = []
        self.model_touched = True
        self.visual_verified = False
        self.latest_render_path = None
        self.latest_snapshot_payload = None
        self.turn_workflow_domain = "scene_prop_foliage"
        self.turn_deliverable = None


class _BlankStudioBridge:
    def has_live_connection(self) -> bool:
        return True

    async def list_studios(self, *args, **kwargs):
        return [{"id": "s1", "name": "Baseplate.rbxl", "mode": "Edit", "responsive": True}]


class TestR210ModelingDeliveryAndFastTree(unittest.IsolatedAsyncioTestCase):
    def test_infer_delivery_target(self) -> None:
        self.assertEqual(infer_delivery_target("给我直接做一个树的建模", "scene_prop_foliage"), "local_model")
        self.assertEqual(infer_delivery_target("做一个木屋模型", ""), "local_model")
        self.assertEqual(infer_delivery_target("做一棵树并放到地图里", "scene_prop_foliage"), "both")
        self.assertEqual(infer_delivery_target("把左边房子窗户改暖黄", "map_level"), "studio_scene")
        self.assertEqual(infer_delivery_target("帮我改颜色", "", has_picks=True), "studio_scene")

    async def test_local_model_gate_rejects_blank_studio_and_requires_real_model(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ex = _DummyExec()
            bridge = _BlankStudioBridge()
            # No model deliverable -> must FAIL (must NOT capture blank Baseplate!)
            verdict_fail = await evaluate_hard_finish_gate(
                contract={"required": "visual"},
                studio_bridge=bridge,
                project_id="p1",
                project_root=root,
                executor=ex,
                user_text="给我直接做一个树的建模",
                picks=[],
                reference_camera=None,
                delivery_target="local_model",
                deliverable=None,
            )
            self.assertFalse(verdict_fail["passed"])
            self.assertEqual(verdict_fail["criticDisplayStatus"], "not_run")
            self.assertFalse(verdict_fail["visualReviewed"])

            # Valid GLB deliverable -> PASS even without Studio snapshot!
            glb = _make_minimal_glb(root / "assets/models/oak/SM_Oak.glb", mesh_count=2, tri_count=24)
            deliv = discover_turn_model_deliverable(
                root,
                time.time() - 5.0,
                turn_id="turn_1",
                session_id="sess_1",
                explicit_model_paths=[str(glb)],
                subject="橡树",
            )
            self.assertIsNotNone(deliv)
            assert deliv is not None
            self.assertEqual(deliv["status"], "ready")
            self.assertEqual(deliv["meshCount"], 2)
            self.assertEqual(deliv["triCount"], 48)

            verdict_ok = await evaluate_hard_finish_gate(
                contract={"required": "visual"},
                studio_bridge=bridge,
                project_id="p1",
                project_root=root,
                executor=ex,
                user_text="给我直接做一个树的建模",
                picks=[],
                reference_camera=None,
                delivery_target="local_model",
                deliverable=deliv,
            )
            self.assertTrue(verdict_ok["passed"], verdict_ok)
            self.assertEqual(verdict_ok["evidenceKind"], "local_model_deliverable")

            # delivery_target="both" without Studio placement must FAIL
            verdict_both = await evaluate_hard_finish_gate(
                contract={"required": "visual"},
                studio_bridge=bridge,
                project_id="p1",
                project_root=root,
                executor=ex,
                user_text="做一棵树并放到地图里",
                picks=[],
                reference_camera=None,
                delivery_target="both",
                deliverable=deliv,
            )
            self.assertFalse(verdict_both["passed"])

    def test_discover_excludes_pbr_textures_old_files_and_flags_corrupt_glb(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            now = time.time()
            # Textures and old preview must be ignored
            tex_dir = root / "assets/models/oak/textures"
            tex_dir.mkdir(parents=True)
            (tex_dir / "Oak_BaseColor.png").write_bytes(b"png")
            (root / "assets/models/oak/Oak_Normal.png").write_bytes(b"png")
            review = root / "assets/models/oak/review_sheet.png"
            review.write_bytes(b"png")
            # Corrupt GLB
            bad_glb = root / "assets/models/oak/broken.glb"
            bad_glb.write_bytes(b"NOT_A_GLB_FILE")

            deliv = discover_turn_model_deliverable(
                root,
                now - 5.0,
                turn_id="t_bad",
                session_id="s_bad",
            )
            self.assertIsNotNone(deliv)
            assert deliv is not None
            self.assertEqual(deliv["status"], "invalid_model")
            self.assertIn("error", deliv)
            self.assertTrue(deliv["previewImage"].endswith("review_sheet.png"))

            # Old files before turn_started_ts must not be picked up
            self.assertIsNone(
                discover_turn_model_deliverable(
                    root,
                    now + 60.0,
                    turn_id="t_future",
                    session_id="s_future",
                )
            )

    def test_discover_parametric_tree_draft_ready(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            deliv = discover_turn_model_deliverable(
                Path(td),
                time.time() - 5.0,
                turn_id="t_tree",
                session_id="s_tree",
                explicit_draft={
                    "draftId": "draft_tree_1",
                    "versionId": "v1",
                    "name": "Stylized Oak",
                    "parts": [{"name": "Trunk"}, {"name": "Canopy"}],
                },
            )
            self.assertIsNotNone(deliv)
            assert deliv is not None
            self.assertEqual(deliv["status"], "ready")
            self.assertEqual(deliv["previewType"], "interactive_3d")
            self.assertEqual(deliv["draftId"], "draft_tree_1")
            self.assertEqual(deliv["partCount"], 2)

    def test_fast_parametric_tree_match_and_5_run_hot_latency(self) -> None:
        self.assertEqual(match_fast_parametric_tree_request("给我直接做一个树的建模"), "oak")
        self.assertEqual(match_fast_parametric_tree_request("做一棵红枫树"), "maple")
        self.assertEqual(match_fast_parametric_tree_request("建一棵松树"), "pine")
        self.assertEqual(match_fast_parametric_tree_request("做一棵樱花树"), "sakura")
        # High-poly / Blender / placement requests must NOT take fast draft shortcut
        self.assertIsNone(match_fast_parametric_tree_request("做一个写实 PBR 橡树高模"))
        self.assertIsNone(match_fast_parametric_tree_request("用 Blender 精修一棵树"))
        self.assertIsNone(match_fast_parametric_tree_request("做一棵树放到地图里"))

        with tempfile.TemporaryDirectory() as td:
            awm = AssetWorkbenchManager(Path(td))
            timings: list[float] = []
            for _ in range(5):
                t0 = time.perf_counter()
                res = awm.configure_parametric_tree(name="Oak Draft", species="oak")
                timings.append(time.perf_counter() - t0)
                self.assertTrue(res.get("ok"), res)
                draft = res.get("draft") or {}
                self.assertTrue(draft.get("id") or draft.get("draftId"))
            self.assertLess(max(timings), 1.0, f"Fast parametric tree exceeded 1s: {timings}")

    def test_bloat_check_uses_peak_single_input_not_cumulative(self) -> None:
        # 1.67M cumulative tokens in a single turn with 108k peak must NOT rotate
        should_rot, reason = inspect_cli_conversation_bloat(
            "cli_codex",
            "conv_1",
            last_input_tokens=1_670_058,
            peak_single_input_tokens=108_335,
        )
        self.assertFalse(should_rot, reason)

        # True single-call peak >= _CLI_ROTATE_INPUT_TOKENS (180k) MUST rotate
        should_rot_hi, reason_hi = inspect_cli_conversation_bloat(
            "cli_codex",
            "conv_1",
            last_input_tokens=200_000,
            peak_single_input_tokens=195_000,
        )
        self.assertTrue(should_rot_hi, reason_hi)

    def test_discover_reference_images_skips_heavy_dirs_quickly(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for heavy in ("outputs/a", "crashes/b", "2026-12-22_run/c", "tmp_scratch/d", ".venv/e", "node_modules/f"):
                d = root / heavy
                d.mkdir(parents=True)
                (d / "noise.png").write_bytes(b"png")
            t0 = time.perf_counter()
            res = discover_reference_images(
                db=None,
                project_id="p1",
                project_root=root,
                user_text="给我直接做一个树的建模",
                domain="scene_prop_foliage",
            )
            elapsed = time.perf_counter() - t0
            self.assertLess(elapsed, 0.5)
            self.assertIsNone(res["primaryPath"])


if __name__ == "__main__":
    unittest.main()
