"""Unit & end-to-end tests for Stage 3A external MCP image persistence and Sprite2D ingest pipeline."""

from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import unittest
from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from gas.app import create_app
from gas.config import ConfigStore
from gas.db import StudioDB
from gas.engines.mcp_client.manager import (
    MAX_MCP_IMAGE_BYTES,
    McpClientManager,
    _normalize_mcp_content,
)
from gas.engines.sprite2d.mcp_ingest import process_external_image_to_sprite
from gas.engines.sprite2d.store import Sprite2DAssetStore


def _make_image_bytes(fmt: str = "PNG", size: tuple[int, int] = (24, 24), color: tuple[int, int, int] = (200, 60, 80)) -> bytes:
    mode = "RGBA" if fmt.upper() == "PNG" else "RGB"
    fill = (*color, 255) if mode == "RGBA" else color
    im = Image.new(mode, size, fill)
    buf = BytesIO()
    im.save(buf, format=fmt)
    return buf.getvalue()


def _make_2x2_colored_bg_sheet(
    *,
    cell_w: int = 32,
    cell_h: int = 32,
    bg: tuple[int, int, int, int] = (255, 0, 255, 255),
) -> Image.Image:
    """Create a 2x2 sprite sheet on a solid magenta background with slight vertical pose shifts and >12 colors."""
    sheet = Image.new("RGBA", (cell_w * 2, cell_h * 2), bg)
    draw = ImageDraw.Draw(sheet)
    y_offsets = [0, 2, 4, 1]
    body_colors = [
        (40, 120, 220, 255),
        (48, 128, 228, 255),
        (56, 136, 236, 255),
        (64, 144, 240, 255),
    ]
    trim_colors = [
        (240, 200, 40, 255),
        (232, 188, 36, 255),
        (224, 176, 32, 255),
        (248, 212, 52, 255),
    ]
    helmet_colors = [
        (190, 50, 60, 255),
        (180, 44, 54, 255),
        (200, 62, 72, 255),
        (210, 70, 80, 255),
    ]
    for idx in range(4):
        cx = (idx % 2) * cell_w
        cy = (idx // 2) * cell_h
        yo = y_offsets[idx]
        # Body
        draw.rectangle([cx + 10, cy + 10 + yo, cx + 21, cy + 25 + yo], fill=body_colors[idx])
        # Trim stripe
        draw.rectangle([cx + 10, cy + 18 + yo, cx + 21, cy + 20 + yo], fill=trim_colors[idx])
        # Helmet
        draw.rectangle([cx + 12, cy + 5 + yo, cx + 19, cy + 10 + yo], fill=helmet_colors[idx])
        # Eyes / highlight (adds extra colors to exercise quantization)
        draw.point((cx + 14, cy + 7 + yo), fill=(255, 255, 255, 255))
        draw.point((cx + 17, cy + 7 + yo), fill=(20, 20, 28, 255))
        # Subtle shading gradient pixels
        for s in range(4):
            draw.point((cx + 11 + s, cy + 14 + yo), fill=(20 + s * 15, 90 + s * 10, 180 + s * 12, 255))
    return sheet


_STDIO_IMAGE_MCP_SERVER_PY = r"""
import json, sys

PNG_B64 = sys.argv[1]

for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    try:
        req = json.loads(line)
    except Exception:
        continue
    rid = req.get("id")
    method = req.get("method", "")
    if rid is None:
        continue
    if method == "initialize":
        resp = {
            "jsonrpc": "2.0",
            "id": rid,
            "result": {
                "protocolVersion": "2025-03-26",
                "serverInfo": {"name": "mock-img-mcp", "version": "1.0.0"},
                "capabilities": {"tools": {}},
            },
        }
    elif method == "tools/list":
        resp = {
            "jsonrpc": "2.0",
            "id": rid,
            "result": {
                "tools": [
                    {
                        "name": "gen_sprite",
                        "description": "Generate a mock sprite image",
                        "inputSchema": {"type": "object", "properties": {}},
                        "annotations": {"readOnlyHint": True},
                    }
                ]
            },
        }
    elif method == "tools/call":
        resp = {
            "jsonrpc": "2.0",
            "id": rid,
            "result": {
                "content": [
                    {"type": "text", "text": "generated hero sheet"},
                    {"type": "image", "mimeType": "image/png", "data": PNG_B64},
                ]
            },
        }
    else:
        resp = {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "unknown"}}
    sys.stdout.write(json.dumps(resp) + "\n")
    sys.stdout.flush()
"""


class TestMcpImagePersistence(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="gc_s3a_mcp_img_")
        self.root = Path(self._tmp.name).resolve()
        self.proj_root = self.root / "project"
        self.proj_root.mkdir(parents=True)
        self.art_dir = self.proj_root / ".gamecraft" / "mcp_artifacts"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_default_artifact_dir_none_backward_compatible(self) -> None:
        png_b64 = base64.b64encode(_make_image_bytes("PNG", (16, 16))).decode("ascii")
        norm = _normalize_mcp_content(
            {"content": [{"type": "image", "mimeType": "image/png", "data": png_b64}]},
            [],
        )
        self.assertFalse(norm["isError"])
        self.assertEqual(len(norm["blocks"]), 1)
        blk = norm["blocks"][0]
        self.assertTrue(blk["omittedBinary"])
        self.assertNotIn("savedPath", blk)
        self.assertEqual(norm["savedImages"], [])
        self.assertFalse(self.art_dir.exists())

    def test_valid_png_saved_atomically_with_metadata_and_relative_path(self) -> None:
        raw_png = _make_image_bytes("PNG", (32, 20), (30, 144, 255))
        b64 = base64.b64encode(raw_png).decode("ascii")
        norm = _normalize_mcp_content(
            {"content": [{"type": "image", "mimeType": "image/png", "data": b64}]},
            [],
            artifact_dir=self.art_dir,
            project_root=self.proj_root,
            server_id="comfy",
            tool_name="render_sprite",
        )
        self.assertEqual(len(norm["savedImages"]), 1)
        blk = norm["blocks"][0]
        self.assertFalse(blk["omittedBinary"])
        self.assertEqual(blk["format"], "PNG")
        self.assertEqual(blk["width"], 32)
        self.assertEqual(blk["height"], 20)
        self.assertEqual(blk["bytes"], len(raw_png))
        saved = Path(blk["savedPath"])
        self.assertTrue(saved.is_file())
        self.assertEqual(saved.parent, self.art_dir.resolve())
        self.assertEqual(saved.suffix, ".png")
        self.assertTrue(saved.name.startswith("comfy_render_sprite_"))
        self.assertEqual(saved.read_bytes(), raw_png)
        self.assertEqual(blk["relativePath"], saved.relative_to(self.proj_root).as_posix())
        self.assertEqual(norm["savedImages"][0]["relativePath"], blk["relativePath"])

    def test_valid_jpeg_saved_and_server_tool_names_sanitized(self) -> None:
        raw_jpg = _make_image_bytes("JPEG", (18, 12), (240, 120, 40))
        b64 = base64.b64encode(raw_jpg).decode("ascii")
        norm = _normalize_mcp_content(
            {"content": [{"type": "image", "mimeType": "image/jpeg", "data": b64}]},
            [],
            artifact_dir=self.art_dir,
            project_root=self.proj_root,
            server_id="../../evil",
            tool_name="gen/../img",
        )
        self.assertEqual(len(norm["savedImages"]), 1)
        blk = norm["blocks"][0]
        saved = Path(blk["savedPath"]).resolve()
        self.assertTrue(saved.is_relative_to(self.art_dir.resolve()))
        self.assertEqual(saved.parent, self.art_dir.resolve())
        self.assertEqual(blk["format"], "JPEG")
        self.assertEqual(saved.suffix, ".jpg")
        self.assertEqual(blk["width"], 18)
        self.assertEqual(blk["height"], 12)

    def test_oversized_image_rejected_without_writing(self) -> None:
        # Exceed 16 MiB decoded limit
        oversized_raw = b"\x89PNG\r\n\x1a\n" + (b"\x00" * (MAX_MCP_IMAGE_BYTES + 1024))
        b64 = base64.b64encode(oversized_raw).decode("ascii")
        norm = _normalize_mcp_content(
            {"content": [{"type": "image", "mimeType": "image/png", "data": b64}]},
            [],
            artifact_dir=self.art_dir,
            project_root=self.proj_root,
            server_id="big",
            tool_name="huge",
        )
        blk = norm["blocks"][0]
        self.assertTrue(blk["omittedBinary"])
        self.assertEqual(blk["omittedReason"], "exceeds_max_image_bytes")
        self.assertEqual(norm["savedImages"], [])
        self.assertFalse(self.art_dir.exists())

    def test_forged_binary_and_invalid_base64_rejected(self) -> None:
        fake_b64 = base64.b64encode(b"NOT_A_REAL_PNG_FILE_AT_ALL_12345").decode("ascii")
        norm_fake = _normalize_mcp_content(
            {"content": [{"type": "image", "mimeType": "image/png", "data": fake_b64}]},
            [],
            artifact_dir=self.art_dir,
            project_root=self.proj_root,
        )
        self.assertTrue(norm_fake["blocks"][0]["omittedBinary"])
        self.assertEqual(norm_fake["blocks"][0]["omittedReason"], "invalid_image")
        self.assertEqual(norm_fake["savedImages"], [])

        norm_bad_b64 = _normalize_mcp_content(
            {"content": [{"type": "image", "mimeType": "image/png", "data": "!!!not-base64!!!"}]},
            [],
            artifact_dir=self.art_dir,
            project_root=self.proj_root,
        )
        self.assertTrue(norm_bad_b64["blocks"][0]["omittedBinary"])
        self.assertEqual(norm_bad_b64["blocks"][0]["omittedReason"], "invalid_base64")
        self.assertEqual(norm_bad_b64["savedImages"], [])
        self.assertFalse(self.art_dir.exists())

    async def test_manager_call_tool_persists_stdio_mcp_image(self) -> None:
        raw_sheet = _make_2x2_colored_bg_sheet()
        buf = BytesIO()
        raw_sheet.save(buf, format="PNG")
        sheet_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

        script = self.root / "mock_img_mcp.py"
        script.write_text(_STDIO_IMAGE_MCP_SERVER_PY, encoding="utf-8")

        data_dir = self.root / "data"
        data_dir.mkdir(parents=True)
        mgr = McpClientManager()
        try:
            cfgs = mgr.load_configs(
                data_dir=data_dir,
                project_root=self.proj_root,
                inline_servers={
                    "imgsvc": {
                        "command": sys.executable,
                        "args": [str(script), sheet_b64],
                        "allowWrites": False,
                    }
                },
            )
            res = await mgr.call_tool(
                "proj_1",
                cfgs["imgsvc"],
                tool_name="gen_sprite",
                arguments={},
                read_only_mode=True,
                artifact_dir=self.art_dir,
                project_root=self.proj_root,
            )
            saved_list = res["result"]["savedImages"]
            self.assertEqual(len(saved_list), 1)
            rel_path = saved_list[0]["relativePath"]
            self.assertTrue((self.proj_root / rel_path).is_file())
            self.assertEqual(saved_list[0]["width"], 64)
            self.assertEqual(saved_list[0]["height"], 64)
        finally:
            await mgr.close_all()


class TestSpriteMcpIngestAndApi(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="gc_s3a_ingest_")
        self.tmp = Path(self._tmp.name).resolve()
        self.data_dir = self.tmp / "data"
        self.data_dir.mkdir(parents=True)
        self.proj_dir = self.tmp / "proj_game"
        self.proj_dir.mkdir(parents=True)

        self.cfg_store = ConfigStore(self.data_dir / "config.json")
        self.cfg_store.add_project(str(self.proj_dir), name="S3AGame", kind="web")
        projects = self.cfg_store.load().get("projects") or []
        self.pid = next(p["id"] for p in projects if Path(p["root"]).resolve() == self.proj_dir)

        self.sheet_rel = "imports/hero_2x2.png"
        sheet_path = self.proj_dir / self.sheet_rel
        sheet_path.parent.mkdir(parents=True, exist_ok=True)
        _make_2x2_colored_bg_sheet().save(sheet_path, format="PNG")

        self.db = StudioDB(self.data_dir / "studio.sqlite3")
        self.app = create_app(config_store=self.cfg_store, db=self.db)
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.client.close()
        self._tmp.cleanup()

    def test_process_external_2x2_sheet_full_pipeline_and_update(self) -> None:
        res = process_external_image_to_sprite(
            project_root=self.proj_dir,
            project_id=self.pid,
            data_dir=self.data_dir,
            source_rel_path=self.sheet_rel,
            title="Hero Knight",
            export_dir="assets/sprites/hero_knight",
            cols=2,
            rows=2,
            remove_background=True,
            bg_tolerance=28,
            max_colors=8,
            anchor="bottom_center",
            fps=10,
            export_aseprite=True,
            export_godot=True,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["revision"], 1)
        self.assertEqual(res["frameCount"], 4)
        self.assertEqual(res["exportDir"], "assets/sprites/hero_knight")
        self.assertTrue(res["qa"]["passed"], res["qa"])
        self.assertLessEqual(res["qa"]["metrics"]["uniqueColorCount"], 8)
        self.assertEqual(res["qa"]["metrics"]["footAnchorDriftPx"], 0)
        self.assertNotIn(str(self.proj_dir), json.dumps(res))

        atlas_fp = self.proj_dir / res["atlasPath"]
        anim_fp = self.proj_dir / res["animationJsonPath"]
        ase_fp = self.proj_dir / "assets/sprites/hero_knight/aseprite.json"
        godot_fp = self.proj_dir / "assets/sprites/hero_knight/spriteframes.tres"
        self.assertTrue(atlas_fp.is_file())
        self.assertTrue(anim_fp.is_file())
        self.assertTrue(ase_fp.is_file())
        self.assertTrue(godot_fp.is_file())

        # Verify corners of first exported frame are transparent (background keyed out)
        frame0_fp = self.proj_dir / res["outputPaths"]["framePaths"][0]
        with Image.open(frame0_fp) as fim:
            rgba = fim.convert("RGBA")
            self.assertEqual(rgba.getpixel((0, 0))[3], 0)
            self.assertEqual(rgba.getpixel((rgba.width - 1, 0))[3], 0)

        # Verify animation.json schema
        anim_doc = json.loads(anim_fp.read_text(encoding="utf-8"))
        self.assertEqual(anim_doc["schemaVersion"], "gamecraft.sprite_animation.v1")
        self.assertEqual(len(anim_doc["frames"]), 4)
        self.assertEqual(anim_doc["fps"], 10)

        # Verify persisted in Sprite2DAssetStore with snapshot directory
        store = Sprite2DAssetStore(self.data_dir)
        rec = store.get_asset(res["assetId"])
        self.assertIsNotNone(rec)
        self.assertEqual(rec["revision"], 1)
        self.assertTrue((self.proj_dir / rec["snapshotDir"] / "sheet.png").is_file())

        # In-place CAS update increments revision to 2
        res2 = process_external_image_to_sprite(
            project_root=self.proj_dir,
            project_id=self.pid,
            data_dir=self.data_dir,
            source_rel_path=self.sheet_rel,
            title="Hero Knight v2",
            export_dir="assets/sprites/hero_knight",
            cols=2,
            rows=2,
            remove_background=True,
            max_colors=6,
            target_width=24,
            target_height=24,
            asset_id=res["assetId"],
            expected_version_id=res["versionId"],
        )
        self.assertEqual(res2["assetId"], res["assetId"])
        self.assertEqual(res2["revision"], 2)
        self.assertEqual(res2["frameSize"], [24, 24])
        self.assertLessEqual(res2["qa"]["metrics"]["uniqueColorCount"], 6)

    def test_process_external_rejects_traversal_symlink_and_invalid_grid(self) -> None:
        outside_png = self.tmp / "outside.png"
        _make_2x2_colored_bg_sheet().save(outside_png, format="PNG")

        with self.assertRaises(PermissionError):
            process_external_image_to_sprite(
                project_root=self.proj_dir,
                project_id=self.pid,
                data_dir=self.data_dir,
                source_rel_path="../outside.png",
            )
        with self.assertRaises(PermissionError):
            process_external_image_to_sprite(
                project_root=self.proj_dir,
                project_id=self.pid,
                data_dir=self.data_dir,
                source_rel_path=str(outside_png),
            )
        with self.assertRaises(PermissionError):
            process_external_image_to_sprite(
                project_root=self.proj_dir,
                project_id=self.pid,
                data_dir=self.data_dir,
                source_rel_path=self.sheet_rel,
                export_dir="../escape_out",
            )

        escape_link = self.proj_dir / "imports" / "escape_link.png"
        try:
            os.symlink(outside_png, escape_link)
            with self.assertRaises(PermissionError):
                process_external_image_to_sprite(
                    project_root=self.proj_dir,
                    project_id=self.pid,
                    data_dir=self.data_dir,
                    source_rel_path="imports/escape_link.png",
                )
        except OSError:
            pass

        with self.assertRaises(ValueError):
            process_external_image_to_sprite(
                project_root=self.proj_dir,
                project_id=self.pid,
                data_dir=self.data_dir,
                source_rel_path=self.sheet_rel,
                cols=33,
                rows=1,
            )
        with self.assertRaises(ValueError):
            process_external_image_to_sprite(
                project_root=self.proj_dir,
                project_id=self.pid,
                data_dir=self.data_dir,
                source_rel_path=self.sheet_rel,
                cols=9,
                rows=8,
            )

    def test_api_process_external_end_to_end(self) -> None:
        resp = self.client.post(
            "/api/stage2/sprite/process-external",
            json={
                "project_id": self.pid,
                "sourcePath": self.sheet_rel,
                "title": "API Hero",
                "exportDir": "assets/sprites/api_hero",
                "cols": 2,
                "rows": 2,
                "removeBackground": True,
                "bgTolerance": 28,
                "maxColors": 12,
                "anchor": "bottom_center",
                "fps": 8,
                "exportAseprite": True,
            },
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["frameCount"], 4)
        self.assertTrue(body["qa"]["passed"], body["qa"])
        self.assertEqual(body["exportDir"], "assets/sprites/api_hero")
        self.assertNotIn(str(self.proj_dir), json.dumps(body))
        self.assertNotIn(str(self.tmp), json.dumps(body))

        # Asset should appear in GET /api/stage2/assets
        assets_resp = self.client.get("/api/stage2/assets", params={"project_id": self.pid})
        self.assertEqual(assets_resp.status_code, 200)
        sprites = assets_resp.json()["sprites"]
        self.assertTrue(any(s["assetId"] == body["assetId"] for s in sprites))

    def test_api_process_external_rejects_traversal_and_bad_params_no_path_leak(self) -> None:
        r_trav = self.client.post(
            "/api/stage2/sprite/process-external",
            json={"project_id": self.pid, "sourcePath": "../../etc/passwd"},
        )
        self.assertIn(r_trav.status_code, (400, 403))
        self.assertNotIn(str(self.proj_dir), r_trav.text)

        r_abs = self.client.post(
            "/api/stage2/sprite/process-external",
            json={"project_id": self.pid, "sourcePath": str(self.proj_dir / self.sheet_rel)},
        )
        self.assertIn(r_abs.status_code, (400, 403))
        self.assertNotIn(str(self.proj_dir), r_abs.text)

        r_grid = self.client.post(
            "/api/stage2/sprite/process-external",
            json={"project_id": self.pid, "sourcePath": self.sheet_rel, "cols": 10, "rows": 10},
        )
        self.assertEqual(r_grid.status_code, 400)
        self.assertNotIn(str(self.proj_dir), r_grid.text)


if __name__ == "__main__":
    unittest.main()
