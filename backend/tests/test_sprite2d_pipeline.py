"""Comprehensive deterministic unit tests for GameCraft sprite2d engine & runtime pipeline."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from gas.agent.runtime import sprite2d  # noqa: E402
from gas.engines.sprite2d import (  # noqa: E402
    audit_sprite_frames,
    build_autotile_tileset,
    build_tilemap_layout,
    key_background_border_connected,
    normalize_pixelspec,
    resolve_engine_budget,
)


class TestSprite2DPipeline(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="gc_sprite2d_pipe_")
        self.root = Path(self._tmp.name)
        self.proj = self.root / "proj"
        self.data = self.root / "data"
        self.proj.mkdir(parents=True)
        self.data.mkdir(parents=True)
        self.ctx = {
            "projectId": "proj_pipe",
            "projectRoot": str(self.proj),
            "dataDir": str(self.data),
            "engineKind": "web",
            "mode": "agent",
            "sessionId": "sess_pipe",
            "turnId": "turn_pipe",
            "runId": "turn_pipe",
            "context_ok": lambda: True,
        }

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_pixelspec_all_ops_pixel_stamp_and_nearest_scale(self) -> None:
        spec = {
            "title": "魔法药水瓶",
            "width": 16,
            "height": 16,
            "scale": 2,
            "palette": {
                "glass": "#a8e6cf",
                "liquid": "#ff5277",
                "cork": "#b07d4f",
                "shine": "#ffffff",
                "edge": "#1a1c2c",
            },
            "layers": [
                {
                    "name": "bottle",
                    "mirrorX": True,
                    "ops": [
                        {"op": "ellipse", "x": 3, "y": 6, "w": 10, "h": 9, "color": "glass"},
                        {"op": "polygon", "points": [[4, 10], [8, 10], [8, 13], [5, 13]], "color": "liquid"},
                        {"op": "line", "x0": 6, "y0": 3, "x1": 6, "y1": 6, "width": 1, "color": "glass"},
                        {"op": "pixel", "x": 5, "y": 8, "color": "shine"},
                    ],
                },
                {
                    "name": "cork",
                    "ops": [
                        {
                            "op": "pixel_stamp",
                            "x": 6,
                            "y": 1,
                            "rows": ["####", ".##."],
                            "colorMap": {"#": "cork"},
                        }
                    ],
                },
            ],
            "outline": {"enabled": True, "color": "edge"},
        }
        res = asyncio.run(sprite2d.invoke(None, "sprite.render_spec", spec, self.ctx))
        self.assertTrue(res["ok"], res)
        png = self.proj / res["data"]["previewPath"]
        with Image.open(png) as im:
            im.load()
            self.assertEqual(im.size, (32, 32))
            # Crisp nearest upscale -> binary alpha preserved (no semi-alpha blur!)
            qa = audit_sprite_frames([im], profile="pixel", max_colors=16)
            self.assertTrue(qa["passed"], qa)
            self.assertEqual(qa["metrics"]["maxSemiAlphaRatio"], 0.0)

    def test_border_connected_keying_protects_interior_matching_pixels(self) -> None:
        # Outer white border + black box + white interior eye -> keying white MUST NOT erase interior eye!
        im = Image.new("RGBA", (16, 16), (255, 255, 255, 255))
        px = im.load()
        for y in range(3, 13):
            for x in range(3, 13):
                px[x, y] = (20, 20, 30, 255)
        for y in range(6, 10):
            for x in range(6, 10):
                px[x, y] = (255, 255, 255, 255)

        keyed = key_background_border_connected(im, mode="corner_auto", tolerance=10)
        self.assertEqual(keyed.getpixel((0, 0))[3], 0, "Outer border must be transparent")
        self.assertEqual(keyed.getpixel((8, 8))[3], 255, "Interior white pixel enclosed by body must stay opaque")

    def test_process_sheet_frame_grid_slicing_and_source_asset_id(self) -> None:
        # Build a 2x2 raw grid sheet on green screen
        sheet = Image.new("RGBA", (64, 64), (0, 255, 0, 255))
        px = sheet.load()
        for gy in range(2):
            for gx in range(2):
                ox, oy = gx * 32, gy * 32
                for y in range(oy + 8, oy + 26):
                    for x in range(ox + 10 + gx * 2, ox + 22 + gx * 2):
                        px[x, y] = (220, 80, 60, 255)
        raw_sheet = self.proj / "raw_grid.png"
        sheet.save(raw_sheet, format="PNG")

        res = asyncio.run(
            sprite2d.invoke(
                None,
                "sprite.process_sheet",
                {
                    "title": "网格切帧角色",
                    "inputPaths": ["raw_grid.png"],
                    "frameGrid": {"cols": 2, "rows": 2},
                    "keyBackground": {"mode": "chroma", "color": "#00ff00", "tolerance": 20},
                    "alignAnchor": "bottom_center",
                    "exportFormats": ["web_atlas"],
                },
                self.ctx,
            )
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["data"]["frameCount"], 4)
        self.assertEqual(res["data"]["qa"]["metrics"]["footAnchorDriftPx"], 0)

    def test_blob47_autotile_parallax_city_clouds_and_layout_collider_merge(self) -> None:
        # Blob-47 produces 47 tiles in 8x6 sheet and passes seam proof
        blob = build_autotile_tileset(tile_size=16, scheme="blob47")
        self.assertEqual(blob["tileCount"], 47)
        self.assertEqual(blob["sheet"].size, (128, 96))
        self.assertTrue(blob["seamProof"]["passed"], blob["seamProof"])
        self.assertLessEqual(blob["seamProof"]["worstEdgeDiff"], 8.0)

        # Parallax with clouds & city patterns passes horizontal seam proof
        r_par = asyncio.run(
            sprite2d.invoke(
                None,
                "sprite.build_map_assets",
                {
                    "kind": "parallax",
                    "title": "都市夜空",
                    "width": 120,
                    "height": 64,
                    "layers": [
                        {"name": "sky", "depth": 0.1, "baseColor": "#0f172a", "accentColor": "#1e293b", "pattern": "sky"},
                        {"name": "clouds", "depth": 0.25, "baseColor": "#334155", "accentColor": "#94a3b8", "pattern": "clouds"},
                        {"name": "city", "depth": 0.6, "baseColor": "#1e293b", "accentColor": "#facc15", "pattern": "city"},
                    ],
                },
                self.ctx,
            )
        )
        self.assertTrue(r_par["ok"], r_par)
        self.assertTrue(r_par["data"]["seamProofPassed"])

        # Layout merges contiguous solid block (2x3) into 1 AABB collider instead of 6 tile boxes
        lay = build_tilemap_layout(
            title="碰撞合并",
            tile_size=16,
            grid=[
                [0, 0, 0, 0],
                [0, 1, 1, 0],
                [0, 1, 1, 0],
                [0, 1, 1, 0],
            ],
        )
        self.assertEqual(lay["solidTileCount"], 6)
        self.assertEqual(lay["colliderCount"], 1)
        self.assertEqual(lay["webDoc"]["colliders"][0], {"x": 16, "y": 16, "w": 32, "h": 48, "tileX": 1, "tileY": 1, "tileW": 2, "tileH": 3})

    def test_qa_catches_alpha_halo_and_corrupt_png_and_budget_warnings(self) -> None:
        # Semi-transparent halo image fails pixel QA
        halo_im = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
        px = halo_im.load()
        for y in range(4, 12):
            for x in range(4, 12):
                px[x, y] = (100, 150, 200, 120)  # semi-alpha!
        halo_p = self.proj / "halo.png"
        halo_im.save(halo_p, format="PNG")
        r_halo = asyncio.run(sprite2d.invoke(None, "sprite.qa", {"path": "halo.png", "profile": "pixel"}, self.ctx))
        self.assertFalse(r_halo["data"]["passed"])
        self.assertEqual(r_halo["status"], "qa_failed")
        self.assertTrue(any("ALPHA_HALO" in e for e in r_halo["data"]["qa"]["errors"]))

        # Corrupt PNG rejected cleanly
        bad_p = self.proj / "corrupt.png"
        bad_p.write_bytes(b"\x89PNG\r\n\x1a\nbroken")
        r_bad = asyncio.run(sprite2d.invoke(None, "sprite.qa", {"path": "corrupt.png"}, self.ctx))
        self.assertFalse(r_bad["ok"])
        self.assertEqual(r_bad["code"], "INVALID_IMAGE")

        # Engine budget checks (both legacy names and canonical g0_contracts mini_wx / mini_tt)
        for kind in ("wechat_minigame", "douyin_minigame", "mini_wx", "mini_tt"):
            mb = resolve_engine_budget(kind, total_bytes=600_000, max_dimension=2048)
            self.assertEqual(mb["engineKind"], kind)
            self.assertEqual(mb["mainPackageBudgetBytes"], 4 * 1024 * 1024)
            self.assertGreater(mb["mainPackageBudgetPct"], 0.0)
            self.assertTrue(mb["warnings"])
            cap = asyncio.run(sprite2d.invoke(None, "sprite.capabilities", {}, {**self.ctx, "engineKind": kind}))
            self.assertTrue(cap["ok"])
            self.assertEqual(cap["data"]["engineBudget"]["mainPackageBudgetBytes"], 4 * 1024 * 1024)
        rb = resolve_engine_budget("roblox", total_bytes=100_000, max_dimension=2048)
        self.assertTrue(any("1024px" in w for w in rb["warnings"]))

    def test_frame_validation_alias_and_qa_path_reverse_metadata(self) -> None:
        # 1) Unknown frame key rejected explicitly (never silently duplicates frames)
        bad_spec = {
            "title": "BadFrames",
            "width": 16,
            "height": 16,
            "palette": {"a": "#2244aa"},
            "layers": [{"name": "body", "ops": [{"op": "rect", "x": 4, "y": 4, "w": 8, "h": 8, "color": "a"}]}],
            "frames": [{"name": "f0", "bogusKey": {"body": [1, 0]}}],
        }
        with self.assertRaises(ValueError) as ctx_err:
            normalize_pixelspec(bad_spec)
        self.assertIn("bogusKey", str(ctx_err.exception))

        # 2) Unknown layer referenced in offsets rejected explicitly
        typo_spec = {
            **bad_spec,
            "frames": [{"name": "f0", "offsets": {"bdy_typo": [1, 0]}}],
        }
        with self.assertRaises(ValueError) as typo_err:
            normalize_pixelspec(typo_spec)
        self.assertIn("bdy_typo", str(typo_err.exception))

        # 3) layerOffsets alias accepted cleanly
        alias_spec = normalize_pixelspec(
            {
                **bad_spec,
                "frames": [
                    {"name": "f0", "layerOffsets": {}},
                    {"name": "f1", "layerOffsets": {"body": [1, 0]}},
                ],
            }
        )
        self.assertEqual(alias_spec["frames"][1]["offsets"], {"body": [1, 0]})

        # 4) sprite.qa(path=...) reverse-matches managed asset and returns assetId/versionId/layerNames/frameNames/palette
        example = sprite2d.DETAILED_SCHEMAS["sprite.render_spec"]["example"]
        created = asyncio.run(sprite2d.invoke(None, "sprite.render_spec", example, self.ctx))
        self.assertTrue(created["ok"], created)
        self.assertEqual(created["data"]["frameNames"], ["idle_0", "idle_1"])
        self.assertIn("plume", created["data"]["paletteKeys"])
        sheet_rel = created["data"]["outputPaths"]["atlasPath"]
        qa = asyncio.run(sprite2d.invoke(None, "sprite.qa", {"path": sheet_rel}, self.ctx))
        self.assertTrue(qa["ok"], qa)
        self.assertEqual(qa["data"]["assetId"], created["data"]["assetId"])
        self.assertEqual(qa["data"]["versionId"], created["data"]["versionId"])
        self.assertTrue(qa["data"]["canIterateInPlace"])
        self.assertEqual(qa["data"]["layerNames"], ["body", "plume"])
        self.assertEqual(qa["data"]["frameNames"], ["idle_0", "idle_1"])
        self.assertEqual(qa["data"]["palette"]["plume"], "#e43b44")


if __name__ == "__main__":
    unittest.main()
