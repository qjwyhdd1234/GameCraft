"""End-to-end tests for Scheme D Hybrid Contour Engine (MobileSAM ONNX + Studio RayGrid + Refine API)."""

from __future__ import annotations

import pathlib
import tempfile
import time
import unittest

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from gas.app import create_app
from gas.engines.sam_engine import (
    auto_segment_image_with_sam,
    get_sam_status,
    segment_with_sam_prompts,
)
from gas.engines.visual_parser import (
    _build_raygrid_masks_from_studio_payload,
    build_hybrid_studio_regions,
)


def _make_scene_image(path: pathlib.Path) -> pathlib.Path:
    """Create a multi-object stylized scene image (sky + hill + house + tree)."""
    im = Image.new("RGB", (640, 360), (120, 185, 240))
    draw = ImageDraw.Draw(im)
    # Grass hill
    draw.rectangle([0, 210, 640, 360], fill=(82, 178, 108))
    # House body + red roof
    draw.rectangle([140, 150, 290, 270], fill=(235, 220, 195))
    draw.polygon([(125, 155), (215, 85), (305, 155)], fill=(196, 68, 62))
    # Tree trunk + canopy
    draw.rectangle([455, 190, 485, 285], fill=(115, 75, 45))
    draw.ellipse([400, 95, 540, 215], fill=(45, 138, 92))
    im.save(path, format="PNG")
    return path


class TestSamAndStudioRayGridContours(unittest.TestCase):
    def test_sam_status_when_weights_missing(self) -> None:
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as td:
            with patch("gas.engines.sam_engine._resolve_sam_model_dir", return_value=pathlib.Path(td)):
                st = get_sam_status()
                self.assertFalse(st["weightsReady"])
                self.assertFalse(st["ready"])

    def test_sam_status_and_interactive_refine(self) -> None:
        st = get_sam_status()
        if not st.get("weightsReady"):
            self.skipTest("MobileSAM ONNX weights not pre-downloaded in clean environment")
        self.assertTrue(st["onnxruntimeInstalled"])
        self.assertTrue(st["weightsReady"])
        self.assertTrue(st["ready"])

        with tempfile.TemporaryDirectory() as td:
            img = _make_scene_image(pathlib.Path(td) / "scene.png")
            # 1. Full auto decomposition
            regs = auto_segment_image_with_sam(img, content_kind="concept_art", max_regions=12)
            self.assertGreaterEqual(len(regs), 2)
            self.assertTrue(all(r.get("polygons") and r.get("source") == "mobilesam_onnx" for r in regs))

            # 2. Single-point click on house roof (cached embedding should be super fast & tightly localized!)
            t0 = time.perf_counter()
            s1 = segment_with_sam_prompts(img, points=[{"u": 0.34, "v": 0.34, "label": 1}])
            dt_ms = (time.perf_counter() - t0) * 1000.0
            self.assertIsNotNone(s1)
            assert s1 is not None
            self.assertGreater(len(s1["polygons"]), 0)
            self.assertLess(dt_ms, 800.0)
            # Roof lies cleanly in x=[0.18..0.49], y=[0.20..0.46] — guard against 1024-scaling misalignment!
            self.assertGreater(s1["box"][0], 0.14)
            self.assertLess(s1["box"][2], 0.56)
            self.assertGreater(s1["box"][1], 0.18)
            self.assertLess(s1["box"][3], 0.80)

            # 3. Drag-box auto-hug onto the tree (right side)
            s_box = segment_with_sam_prompts(img, box=[0.60, 0.22, 0.88, 0.84])
            self.assertIsNotNone(s_box)
            assert s_box is not None
            self.assertGreater(len(s_box["polygons"]), 0)
            self.assertGreaterEqual(s_box["box"][0], 0.52)

            # 4. Positive add + negative exclude refinement
            s2 = segment_with_sam_prompts(
                img,
                points=[
                    {"u": 0.34, "v": 0.34, "label": 1},
                    {"u": 0.34, "v": 0.60, "label": 1},
                    {"u": 0.74, "v": 0.42, "label": 0},
                ],
            )
            self.assertIsNotNone(s2)
            assert s2 is not None
            self.assertGreater(len(s2["polygons"]), 0)

    def test_studio_raygrid_rle_decode_and_hybrid_fusion(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            img = _make_scene_image(pathlib.Path(td) / "live_studio.png")
            gw, gh = 32, 18
            # Build synthetic RLE grid where house occupies cols 7..14 rows 4..13 (id=1), tree cols 20..26 rows 5..14 (id=2)
            flat = []
            for y in range(gh):
                for x in range(gw):
                    if 7 <= x <= 14 and 4 <= y <= 13:
                        flat.append(1)
                    elif 20 <= x <= 26 and 5 <= y <= 14:
                        flat.append(2)
                    else:
                        flat.append(0)
            runs = []
            cur, cnt = flat[0], 1
            for v in flat[1:]:
                if v == cur:
                    cnt += 1
                else:
                    runs.append([cur, cnt])
                    cur, cnt = v, 1
            runs.append([cur, cnt])

            ray_grid = {
                "w": gw,
                "h": gh,
                "palette": [
                    {"id": 1, "name": "WindmillHouse", "fullName": "Workspace.WindmillHouse", "className": "Model", "worldPos": [10, 5, 20]},
                    {"id": 2, "name": "MeadowTree", "fullName": "Workspace.MeadowTree", "className": "Model", "worldPos": [28, 6, 15]},
                ],
                "runs": runs,
            }
            masks, discovered = _build_raygrid_masks_from_studio_payload(ray_grid, 320, 180)
            self.assertIn("Workspace.WindmillHouse", masks)
            self.assertIn("Workspace.MeadowTree", masks)
            self.assertEqual(len(discovered), 2)

            hybrid = build_hybrid_studio_regions(img, meta={"rayGrid": ray_grid, "objects": []}, include_sam_fill=True)
            full_names = {r.get("fullName") for r in hybrid}
            self.assertIn("Workspace.WindmillHouse", full_names)
            self.assertIn("Workspace.MeadowTree", full_names)
            for r in hybrid:
                if r.get("fullName") in ("Workspace.WindmillHouse", "Workspace.MeadowTree"):
                    self.assertTrue(r.get("polygons"))
                    self.assertIn(r.get("source"), ("studio_ray_sam", "studio_raycast"))

    def test_fastapi_sam_status_and_segment_refine_endpoint(self) -> None:
        import base64
        from unittest.mock import patch

        from gas.config import ConfigStore
        from gas.db import StudioDB

        with tempfile.TemporaryDirectory() as td:
            td_p = pathlib.Path(td)
            proj_dir = td_p / "proj"
            proj_dir.mkdir(parents=True)
            cfg_store = ConfigStore(td_p / "config.json")
            cfg_store.save(
                {
                    "activeProjectId": "sam_test_proj",
                    "projects": [{"id": "sam_test_proj", "name": "SamTest", "root": str(proj_dir), "kind": "roblox"}],
                }
            )
            db = StudioDB(td_p / "studio.sqlite3")
            snap_tmp = td_p / "snapshots"
            snap_tmp.mkdir(parents=True)

            with patch("gas.app.SNAPSHOTS_DIR", snap_tmp), patch("gas.engines.spatial_studio.SNAPSHOTS_DIR", snap_tmp):
                app = create_app(config_store=cfg_store, db=db)
                client = TestClient(app)
                r_st = client.get("/api/vision/sam-status")
                self.assertEqual(r_st.status_code, 200)
                body = r_st.json()
                self.assertTrue(body["ok"])
                if not body.get("weightsReady"):
                    self.skipTest("MobileSAM ONNX weights not pre-downloaded in clean environment")
                self.assertTrue(body["ready"])

                # Upload a synthetic image, run local SAM decompose, pick, then refine with +/- points
                img_path = _make_scene_image(td_p / "up.png")
                b64 = base64.b64encode(img_path.read_bytes()).decode("ascii")
                r_up = client.post(
                    "/api/snapshots/upload-image",
                    json={"data_url": f"data:image/png;base64,{b64}", "title": "test_sam_scene"},
                )
                self.assertEqual(r_up.status_code, 200)
                snap_id = r_up.json()["snapshot"]["id"]
                pick_id = r_up.json()["pick"]["id"]

                r_dec = client.post(f"/api/snapshots/{snap_id}/decompose?mode=auto")
                self.assertEqual(r_dec.status_code, 200)
                dec_json = r_dec.json()
                self.assertEqual(dec_json["engine"], "mobilesam_onnx")
                self.assertGreaterEqual(len(dec_json["snapshot"]["regions"]), 2)

                r_ref = client.post(
                    f"/api/snapshots/{snap_id}/segment-refine",
                    json={
                        "pick_id": pick_id,
                        "prompt_points": [
                            {"u": 0.34, "v": 0.45, "label": 1},
                            {"u": 0.74, "v": 0.42, "label": 0},
                        ],
                    },
                )
                self.assertEqual(r_ref.status_code, 200)
                ref_json = r_ref.json()
                self.assertTrue(ref_json["ok"])
                self.assertGreater(len(ref_json["silhouette"]["polygons"]), 0)
                self.assertEqual(ref_json["pick"]["id"], pick_id)
                self.assertEqual(len(ref_json["pick"]["anchor"]["promptPoints"]), 2)


if __name__ == "__main__":
    unittest.main()
