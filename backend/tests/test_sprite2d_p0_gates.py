"""Contract-First P0 hard-gate tests for GameCraft 2D sprite & map asset pipeline."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def _knight_spec() -> dict:
    return {
        "title": "像素小骑士",
        "width": 32,
        "height": 32,
        "palette": {
            "outline": "#1a1c2c",
            "steel": "#94b0c2",
            "steel_dark": "#566c86",
            "plume": "#b13e53",
            "cape": "#3b5dc9",
            "skin": "#ffcd75",
            "boots": "#333c57",
        },
        "layers": [
            {
                "name": "plume",
                "mirrorX": False,
                "ops": [{"op": "rect", "x": 14, "y": 2, "w": 6, "h": 4, "color": "plume"}],
            },
            {
                "name": "helmet",
                "mirrorX": True,
                "ops": [
                    {"op": "rect", "x": 11, "y": 5, "w": 5, "h": 7, "color": "steel"},
                    {"op": "rect", "x": 12, "y": 8, "w": 4, "h": 2, "color": "skin"},
                ],
            },
            {
                "name": "torso",
                "mirrorX": True,
                "ops": [
                    {"op": "rect", "x": 10, "y": 12, "w": 6, "h": 9, "color": "steel_dark"},
                    {"op": "rect", "x": 8, "y": 13, "w": 3, "h": 8, "color": "cape"},
                ],
            },
            {
                "name": "legs",
                "mirrorX": True,
                "ops": [{"op": "rect", "x": 11, "y": 21, "w": 4, "h": 8, "color": "boots"}],
            },
        ],
        "frames": [
            {"name": "idle_0", "offsets": {}},
            {"name": "walk_1", "offsets": {"legs": [0, -1], "plume": [1, 0]}},
            {"name": "walk_2", "offsets": {"legs": [1, 0], "plume": [0, 1]}},
        ],
        "outline": {"enabled": True, "color": "outline"},
    }


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_noisy_frame(path: Path, shift_x: int = 0) -> None:
    """Create a 48x48 RGB/RGBA frame on a magenta chroma background with an off-center character."""
    img = Image.new("RGBA", (48, 48), (255, 0, 255, 255))
    px = img.load()
    # Slight noise on background border
    px[0, 0] = (252, 2, 253, 255)
    # Character body (varied shade pixels)
    for y in range(12, 38):
        for x in range(16 + shift_x, 30 + shift_x):
            px[x, y] = (70 + (x % 5) * 4, 140 + (y % 5) * 3, 210, 255)
    # Head
    for y in range(6, 14):
        for x in range(18 + shift_x, 28 + shift_x):
            px[x, y] = (240, 200, 150, 255)
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, format="PNG")


class TestSprite2DP0Gates(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="gc_sprite2d_p0_")
        self.root = Path(self._tmp.name)
        self.proj_a = self.root / "proj_a"
        self.proj_b = self.root / "proj_b"
        self.data_dir = self.root / "data"
        self.proj_a.mkdir(parents=True)
        self.proj_b.mkdir(parents=True)
        self.data_dir.mkdir(parents=True)
        self.ctx_a = {
            "projectId": "proj_a",
            "projectRoot": str(self.proj_a),
            "dataDir": str(self.data_dir),
            "engineKind": "web",
            "mode": "agent",
            "sessionId": "sess_a",
            "turnId": "turn_a1",
            "runId": "turn_a1",
            "context_ok": lambda: True,
        }
        self.ctx_b = {
            "projectId": "proj_b",
            "projectRoot": str(self.proj_b),
            "dataDir": str(self.data_dir),
            "engineKind": "wechat_minigame",
            "mode": "agent",
            "sessionId": "sess_b",
            "turnId": "turn_b1",
            "runId": "turn_b1",
            "context_ok": lambda: True,
        }

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_p0_01_path_scope_forbidden_args_and_size_caps(self) -> None:
        from gas.agent.runtime import sprite2d

        # Forbidden arbitrary code keys
        for bad_key in ("code", "script", "python", "command", "shell", "eval"):
            res = asyncio.run(
                sprite2d.invoke(None, "sprite.render_spec", {**_knight_spec(), bad_key: "print(1)"}, self.ctx_a)
            )
            self.assertFalse(res["ok"], f"Expected {bad_key} rejected")
            self.assertEqual(res["code"], "FORBIDDEN_ARGUMENT")

        # Out-of-scope exportDir traversal & absolute path
        bad_dir = asyncio.run(
            sprite2d.invoke(None, "sprite.render_spec", {**_knight_spec(), "exportDir": "../outside"}, self.ctx_a)
        )
        self.assertFalse(bad_dir["ok"])
        self.assertEqual(bad_dir["code"], "PATH_OUT_OF_SCOPE")

        outside_png = self.root / "escape.png"
        _make_noisy_frame(outside_png)
        bad_qa = asyncio.run(
            sprite2d.invoke(None, "sprite.qa", {"path": str(outside_png)}, self.ctx_a)
        )
        self.assertFalse(bad_qa["ok"])
        self.assertEqual(bad_qa["code"], "PATH_OUT_OF_SCOPE")

        # Oversized sprite rejected with zero files written
        oversized = asyncio.run(
            sprite2d.invoke(None, "sprite.render_spec", {**_knight_spec(), "width": 4096, "height": 4096}, self.ctx_a)
        )
        self.assertFalse(oversized["ok"])
        self.assertEqual(oversized["code"], "INVALID_ARGUMENT")
        self.assertEqual(list(self.proj_a.rglob("*.png")), [])

    def test_p0_02_qa_failure_publishes_zero_files_and_supports_candidate_patch_retry(self) -> None:
        from gas.agent.runtime import sprite2d

        # Empty/blank spec fails QA -> 0 files written, returns candidateId
        blank_spec = {
            "title": "空白精灵",
            "width": 32,
            "height": 32,
            "palette": {"red": "#ff3344"},
            "layers": [{"name": "body", "ops": []}],
        }
        r_fail = asyncio.run(sprite2d.invoke(None, "sprite.render_spec", blank_spec, self.ctx_a))
        self.assertFalse(r_fail["ok"])
        self.assertEqual(r_fail["code"], "QA_FAILED")
        cand_id = r_fail["data"].get("candidateId")
        self.assertTrue(cand_id)
        self.assertEqual(list(self.proj_a.rglob("*.png")), [])

        # Cannot promote failed QA candidate by setting runQa=False
        r_bypass = asyncio.run(
            sprite2d.invoke(None, "sprite.render_spec", {"candidateId": cand_id, "runQa": False}, self.ctx_a)
        )
        self.assertFalse(r_bypass["ok"])
        self.assertEqual(r_bypass["code"], "QA_REVALIDATION_REQUIRED")
        self.assertEqual(list(self.proj_a.rglob("*.png")), [])

        # Patch candidate with real geometry -> passes QA and publishes valid PNG
        r_fixed = asyncio.run(
            sprite2d.invoke(
                None,
                "sprite.render_spec",
                {
                    "candidateId": cand_id,
                    "layerPatches": [
                        {"name": "body", "ops": [{"op": "rect", "x": 8, "y": 8, "w": 16, "h": 16, "color": "red"}]}
                    ],
                },
                self.ctx_a,
            )
        )
        self.assertTrue(r_fixed["ok"], r_fixed)
        self.assertTrue(r_fixed["data"].get("assetId"))
        png_path = self.proj_a / r_fixed["data"]["previewPath"]
        self.assertTrue(png_path.is_file())
        with Image.open(png_path) as im:
            im.load()
            self.assertEqual(im.size, (32, 32))

    def test_p0_03_inplace_iteration_preserves_asset_id_and_enforces_cas(self) -> None:
        from gas.agent.runtime import sprite2d

        r1 = asyncio.run(sprite2d.invoke(None, "sprite.render_spec", _knight_spec(), self.ctx_a))
        self.assertTrue(r1["ok"], r1)
        d1 = r1["data"]
        aid = d1["assetId"]
        v1 = d1["versionId"]
        self.assertTrue(d1.get("canIterateInPlace"))
        self.assertEqual(d1.get("layerNames"), ["plume", "helmet", "torso", "legs"])
        self.assertEqual(len(d1.get("pngPaths") or []), 3)

        # Stale baseVersion MUST be rejected with VERSION_CONFLICT
        r_stale = asyncio.run(
            sprite2d.invoke(
                None,
                "sprite.render_spec",
                {
                    "assetId": aid,
                    "baseVersion": "stale_ver",
                    "palette": {"plume": "#ffd700"},
                },
                self.ctx_a,
            )
        )
        self.assertFalse(r_stale["ok"])
        self.assertEqual(r_stale["code"], "VERSION_CONFLICT")

        # Matching baseVersion updates SAME assetId to NEW versionId
        r2 = asyncio.run(
            sprite2d.invoke(
                None,
                "sprite.render_spec",
                {
                    "assetId": aid,
                    "baseVersion": v1,
                    "palette": {"plume": "#ffd700"},
                    "layerPatches": [
                        {"name": "plume", "ops": [{"op": "rect", "x": 13, "y": 1, "w": 7, "h": 5, "color": "plume"}]}
                    ],
                },
                self.ctx_a,
            )
        )
        self.assertTrue(r2["ok"], r2)
        d2 = r2["data"]
        self.assertEqual(d2["assetId"], aid)
        self.assertNotEqual(d2["versionId"], v1)
        self.assertEqual(d2.get("previousVersionId"), v1)
        self.assertTrue(d2.get("iteratedInPlace"))
        self.assertEqual(d2.get("layerNames"), ["plume", "helmet", "torso", "legs"])

    def test_p0_04_undo_creation_and_iteration_with_manual_edit_and_extra_file_protection(self) -> None:
        from gas.agent.runtime import sprite2d

        r1 = asyncio.run(sprite2d.invoke(None, "sprite.render_spec", _knight_spec(), self.ctx_a))
        self.assertTrue(r1["ok"], r1)
        aid = r1["data"]["assetId"]
        v1 = r1["data"]["versionId"]
        prev_path_1 = self.proj_a / r1["data"]["previewPath"]
        v1_hash = _sha256(prev_path_1)
        tok1 = r1["undoToken"]

        # In-place iteration
        r2 = asyncio.run(
            sprite2d.invoke(
                None,
                "sprite.render_spec",
                {"assetId": aid, "baseVersion": v1, "palette": {"plume": "#00ffcc"}},
                self.ctx_a,
            )
        )
        self.assertTrue(r2["ok"], r2)
        v2_hash = _sha256(self.proj_a / r2["data"]["previewPath"])
        self.assertNotEqual(v1_hash, v2_hash)
        tok2 = r2["undoToken"]

        # If user manually edits published PNG on disk, undo MUST refuse and preserve user edit!
        user_edit_path = self.proj_a / r2["data"]["previewPath"]
        orig_v2_bytes = user_edit_path.read_bytes()
        user_edit_path.write_bytes(orig_v2_bytes + b"USER_MANUAL_EDIT")
        u_mod = asyncio.run(sprite2d.invoke(None, "sprite.undo", {"undoToken": tok2}, self.ctx_a))
        self.assertFalse(u_mod["ok"])
        self.assertEqual(u_mod["code"], "MANUAL_ARTIFACT_MODIFIED")
        self.assertEqual(user_edit_path.read_bytes(), orig_v2_bytes + b"USER_MANUAL_EDIT")

        # Restore v2 bytes -> undo iteration cleanly restores exact v1 bytes!
        user_edit_path.write_bytes(orig_v2_bytes)
        u2_ok = asyncio.run(sprite2d.invoke(None, "sprite.undo", {"undoToken": tok2}, self.ctx_a))
        self.assertTrue(u2_ok["ok"], u2_ok)
        self.assertEqual(u2_ok["data"]["restoredFromVersionId"], v1)
        self.assertEqual(_sha256(prev_path_1), v1_hash)

        # Fresh creation + extra user file in exportDir blocks deletion of user file
        r_fresh = asyncio.run(
            sprite2d.invoke(
                None,
                "sprite.render_spec",
                {**_knight_spec(), "title": "独立道具", "exportDir": "assets/sprites/prop_extra"},
                self.ctx_a,
            )
        )
        self.assertTrue(r_fresh["ok"], r_fresh)
        extra_file = self.proj_a / "assets/sprites/prop_extra/user_notes.txt"
        extra_file.write_text("keep me", encoding="utf-8")
        u_extra = asyncio.run(sprite2d.invoke(None, "sprite.undo", {"undoToken": r_fresh["undoToken"]}, self.ctx_a))
        self.assertFalse(u_extra["ok"])
        self.assertEqual(u_extra["code"], "EXTRA_USER_FILES_PRESENT")
        self.assertTrue(extra_file.is_file())

        # Remove extra user file -> creation undo succeeds and cleans generated PNGs
        extra_file.unlink()
        u_clean = asyncio.run(sprite2d.invoke(None, "sprite.undo", {"undoToken": r_fresh["undoToken"]}, self.ctx_a))
        self.assertTrue(u_clean["ok"], u_clean)
        self.assertFalse((self.proj_a / r_fresh["data"]["previewPath"]).exists())

    def test_p0_05_commit_boundary_steer_and_project_switch_abort_before_publish(self) -> None:
        from gas.agent.runtime import sprite2d

        # Project context switches right before publish
        calls = {"n": 0}

        def _flip_context():
            calls["n"] += 1
            return calls["n"] == 1

        ctx_flip = {**self.ctx_a, "context_ok": _flip_context}
        res = asyncio.run(sprite2d.invoke(None, "sprite.render_spec", _knight_spec(), ctx_flip))
        self.assertFalse(res["ok"])
        self.assertEqual(list(self.proj_a.rglob("*.png")), [])

        # Steering sequence bumped during run
        steer_val = {"seq": 1}
        ctx_steer = {
            **self.ctx_a,
            "_initialSteeringSeq": 0,
            "getSteeringSeq": lambda: steer_val["seq"],
        }
        res_steer = asyncio.run(sprite2d.invoke(None, "sprite.render_spec", _knight_spec(), ctx_steer))
        self.assertFalse(res_steer["ok"])
        self.assertEqual(res_steer["code"], "USER_STEER_PENDING")
        self.assertEqual(list(self.proj_a.rglob("*.png")), [])

    def test_p0_06_process_sheet_keying_alignment_atlas_and_input_preservation(self) -> None:
        from gas.agent.runtime import sprite2d

        raw_dir = self.proj_a / "raw_frames"
        inputs = []
        orig_hashes = {}
        for i, dx in enumerate((-4, 0, 5, 1)):
            p = raw_dir / f"run_{i}.png"
            _make_noisy_frame(p, shift_x=dx)
            rel = p.relative_to(self.proj_a).as_posix()
            inputs.append(rel)
            orig_hashes[rel] = _sha256(p)

        res = asyncio.run(
            sprite2d.invoke(
                None,
                "sprite.process_sheet",
                {
                    "title": "奔跑动画",
                    "inputPaths": inputs,
                    "keyBackground": {"mode": "corner_auto", "tolerance": 24},
                    "maxColors": 16,
                    "outline": {"enabled": True, "color": "#111118"},
                    "alignAnchor": "bottom_center",
                    "fps": 10,
                    "loop": True,
                    "exportFormats": ["web_atlas", "aseprite", "godot"],
                },
                self.ctx_a,
            )
        )
        self.assertTrue(res["ok"], res)
        d = res["data"]
        self.assertEqual(d["frameCount"], 4)
        atlas_abs = self.proj_a / d["atlasPath"]
        self.assertTrue(atlas_abs.is_file())
        with Image.open(atlas_abs) as im:
            im.load()
            self.assertEqual(im.format, "PNG")
            # Corner must be keyed transparent!
            self.assertEqual(im.getpixel((0, 0))[3], 0)

        # Verify animation.json + Aseprite + Godot exports exist and reference real sheet
        anim_json_path = self.proj_a / d["metadataPaths"]["web_atlas"]
        anim_doc = json.loads(anim_json_path.read_text(encoding="utf-8"))
        self.assertEqual(anim_doc["schemaVersion"], "gamecraft.sprite_animation.v1")
        self.assertEqual(len(anim_doc["frames"]), 4)
        self.assertTrue((self.proj_a / d["metadataPaths"]["aseprite"]).is_file())
        self.assertTrue((self.proj_a / d["metadataPaths"]["godot"]).is_file())

        # Input files MUST remain byte-identical
        for rel, h in orig_hashes.items():
            self.assertEqual(_sha256(self.proj_a / rel), h)

    def test_p0_07_build_map_assets_autotile_seam_proof_parallax_and_layout(self) -> None:
        from gas.agent.runtime import sprite2d

        # Wang-16 autotile with seam proof
        r_tile = asyncio.run(
            sprite2d.invoke(
                None,
                "sprite.build_map_assets",
                {
                    "kind": "autotile",
                    "title": "草地石砖",
                    "tileSize": 16,
                    "scheme": "wang16",
                    "materials": {"fill": "#4e8c45", "edge": "#7b6d5a", "accent": "#76b852"},
                },
                self.ctx_b,  # wechat_minigame budget check
            )
        )
        self.assertTrue(r_tile["ok"], r_tile)
        self.assertTrue(r_tile["data"]["seamProofPassed"])
        self.assertIn("engineBudget", r_tile["data"])
        self.assertTrue((self.proj_b / r_tile["data"]["outputPaths"]["tilesetPng"]).is_file())

        # Seamless parallax layers
        r_par = asyncio.run(
            sprite2d.invoke(
                None,
                "sprite.build_map_assets",
                {
                    "kind": "parallax",
                    "title": "黄昏山谷视差",
                    "width": 128,
                    "height": 64,
                    "layers": [
                        {"name": "sky", "depth": 0.1, "baseColor": "#2d2a55", "accentColor": "#f08c55", "pattern": "sky"},
                        {"name": "mountains", "depth": 0.35, "baseColor": "#463f6b", "accentColor": "#5f5585", "pattern": "hills"},
                        {"name": "trees", "depth": 0.7, "baseColor": "#264635", "accentColor": "#3b6e4c", "pattern": "forest"},
                    ],
                },
                self.ctx_a,
            )
        )
        self.assertTrue(r_par["ok"], r_par)
        self.assertTrue(r_par["data"]["seamProofPassed"])
        self.assertEqual(len(r_par["data"]["outputPaths"]["layers"]), 3)

        # Playable Tiled + Web collision layout
        r_lay = asyncio.run(
            sprite2d.invoke(
                None,
                "sprite.build_map_assets",
                {
                    "kind": "layout",
                    "title": "第一关平台地图",
                    "tileSize": 16,
                    "grid": [
                        [0, 0, 0, 0, 0, 0],
                        [0, 0, 0, 0, 0, 0],
                        [0, 0, 1, 1, 0, 0],
                        [1, 1, 1, 1, 1, 1],
                    ],
                    "exportFormats": ["web_json", "tiled"],
                },
                self.ctx_a,
            )
        )
        self.assertTrue(r_lay["ok"], r_lay)
        tiled_doc = json.loads((self.proj_a / r_lay["data"]["outputPaths"]["tiled"]).read_text(encoding="utf-8"))
        self.assertEqual(tiled_doc["width"], 6)
        self.assertEqual(tiled_doc["height"], 4)

    def test_p0_08_cross_project_isolation_and_module_exports(self) -> None:
        from gas.agent.runtime import sprite2d

        # Verify module exports & sprite.undo is strictly host-private
        tool_names = [name for name, _ in sprite2d.TOOLS]
        self.assertEqual(
            set(tool_names),
            {"sprite.capabilities", "sprite.qa", "sprite.render_spec", "sprite.process_sheet", "sprite.process_external", "sprite.build_map_assets"},
        )
        self.assertNotIn("sprite.undo", tool_names)
        self.assertNotIn("sprite.undo", sprite2d.SCHEMAS)

        # Capabilities probe works read-only
        caps = asyncio.run(sprite2d.invoke(None, "sprite.capabilities", {}, self.ctx_a))
        self.assertTrue(caps["ok"], caps)
        self.assertTrue(caps["data"]["installed"])

        # Create in proj_a -> accessing/iterating/undoing from proj_b MUST fail with WRONG_PROJECT
        r1 = asyncio.run(sprite2d.invoke(None, "sprite.render_spec", _knight_spec(), self.ctx_a))
        self.assertTrue(r1["ok"], r1)
        aid = r1["data"]["assetId"]
        v1 = r1["data"]["versionId"]
        tok = r1["undoToken"]

        q_cross = asyncio.run(sprite2d.invoke(None, "sprite.qa", {"assetId": aid}, self.ctx_b))
        self.assertFalse(q_cross["ok"])
        self.assertEqual(q_cross["code"], "WRONG_PROJECT")

        it_cross = asyncio.run(
            sprite2d.invoke(None, "sprite.render_spec", {"assetId": aid, "baseVersion": v1, "palette": {"plume": "#ffffff"}}, self.ctx_b)
        )
        self.assertFalse(it_cross["ok"])
        self.assertEqual(it_cross["code"], "WRONG_PROJECT")

        u_cross = asyncio.run(sprite2d.invoke(None, "sprite.undo", {"undoToken": tok}, self.ctx_b))
        self.assertFalse(u_cross["ok"])
        self.assertEqual(u_cross["code"], "WRONG_PROJECT")

    def test_p0_09_pixelspec_ergonomics_fps_transparent_stamp_and_short_hex(self) -> None:
        from gas.agent.runtime import sprite2d

        spec = {
            "title": "ErgonomicSlime",
            "width": 16,
            "height": 16,
            "fps": 12,
            "loop": False,
            "palette": {"body": "#4c6", "shine": "#fff"},
            "layers": [
                {
                    "name": "body",
                    "ops": [
                        {"type": "rect", "x": 3, "y": 6, "width": 10, "height": 7, "color": "body"},
                        {
                            "op": "pixel_stamp",
                            "x": 5,
                            "y": 8,
                            "rows": ["..s.", ".s.."],
                            "colorMap": {".": "transparent", "s": "shine"},
                        },
                    ],
                }
            ],
            "frames": [
                {"name": "idle_0", "offsets": {}},
                {"name": "idle_1", "offsets": {"body": [0, -1]}},
            ],
            "exportDir": "assets/slime",
        }
        res = asyncio.run(sprite2d.invoke(None, "sprite.render_spec", spec, self.ctx_a))
        self.assertTrue(res["ok"], res)
        anim = json.loads((self.proj_a / "assets" / "slime" / "animation.json").read_text(encoding="utf-8"))
        self.assertEqual(anim["fps"], 12)
        self.assertIs(anim["loop"], False)

        # Forbidden keys and invalid color strings still strictly rejected
        bad = asyncio.run(
            sprite2d.invoke(None, "sprite.render_spec", {**spec, "python": "print(1)"}, self.ctx_a)
        )
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["code"], "FORBIDDEN_ARGUMENT")


if __name__ == "__main__":
    unittest.main()
