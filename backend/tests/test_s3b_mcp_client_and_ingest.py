"""MCP image results through real sprite export and versioned asset storage."""

import base64
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from gas.engines.mcp_client.manager import _normalize_mcp_content
from gas.engines.sprite2d import mcp_ingest
from gas.engines.sprite2d.store import Sprite2DAssetStore


class McpSpriteIngestTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "project"
        self.root.mkdir()
        self.data = self.root.parent / "data"
        self.export = self.root / "assets/sprites/hero"

    def save_result(self, color):
        sheet = Image.new("RGBA", (32, 16))
        draw = ImageDraw.Draw(sheet)
        draw.rectangle((4, 3, 11, 12), fill=color)
        draw.rectangle((20, 3, 27, 12), fill="yellow")
        buf = BytesIO()
        sheet.save(buf, format="PNG")
        block = {"type": "image", "mimeType": "image/png", "data": base64.b64encode(buf.getvalue()).decode()}
        result = _normalize_mcp_content(
            {"content": [block]}, [], artifact_dir=self.root / ".gamecraft/mcp_artifacts",
            project_root=self.root, server_id="art", tool_name="render",
        )
        self.assertFalse(result["isError"])
        self.assertEqual(len(result["savedImages"]), 1)
        path = result["savedImages"][0]["relativePath"]
        self.assertTrue(path.startswith(".gamecraft/mcp_artifacts/art_render_"))
        self.assertEqual((self.root / path).read_bytes(), buf.getvalue())
        return path

    def ingest(self, source, version=None):
        return mcp_ingest.process_external_image_to_sprite(
            project_root=self.root, data_dir=self.data, project_id="p", asset_id="hero",
            source_rel_path=source, expected_version_id=version, cols=2, anchor="none",
            export_dir=self.export.relative_to(self.root).as_posix(), export_godot=True,
        )

    def test_image_result_produces_two_frames_with_traceable_source(self):
        source = self.save_result("red")
        result = self.ingest(source)
        self.assertTrue(result["ok"])
        self.assertEqual(result["frameCount"], 2)
        self.assertNotIn(str(self.root), json.dumps(result))
        self.assertTrue(result["qa"]["atlasIntegrity"]["passed"])
        first, second = result["outputPaths"]["framePaths"]
        for path, color in ((first, (255, 0, 0, 255)), (second, (255, 255, 0, 255))):
            with Image.open(self.root / path) as frame:
                self.assertEqual(frame.size, (16, 16))
                self.assertEqual(frame.getpixel((8, 8)), color)
                self.assertEqual(frame.getpixel((0, 0))[3], 0)
        resource = (self.export / "spriteframes.tres").read_text(encoding="utf-8")
        self.assertIn('path="res://assets/sprites/hero/sheet.png"', resource)
        record = Sprite2DAssetStore(self.data).get_asset(result["assetId"])
        self.assertEqual(record["spec"]["sourcePath"], source)
        self.assertEqual(record["versionId"], result["versionId"])
        snapshot = self.root / record["snapshotDir"]
        self.assertEqual((snapshot / "sheet.png").read_bytes(), (self.export / "sheet.png").read_bytes())

    def test_stale_ingest_cannot_publish_over_competing_update_during_qa(self):
        source = self.save_result("red")
        initial = self.ingest(source)["versionId"]
        stale, winner = self.save_result("blue"), self.save_result("lime")
        audit = mcp_ingest.audit_sprite_frames
        published = {}

        def finish_other_update(*args, **kwargs):
            report = audit(*args, **kwargs)
            # Interleave a complete second import between the first one's validation and publication.
            with patch.object(mcp_ingest, "audit_sprite_frames", audit):
                published.update(self.ingest(winner, initial))
            return report

        with (patch.object(mcp_ingest, "audit_sprite_frames", side_effect=finish_other_update),
              patch.object(mcp_ingest, "_publish_staged_files", wraps=mcp_ingest._publish_staged_files) as publish):
            with self.assertRaisesRegex(ValueError, "版本冲突"):
                self.ingest(stale, initial)
            publish.assert_called_once()

        record = Sprite2DAssetStore(self.data).get_asset("hero")
        self.assertEqual(record["versionId"], published["versionId"])
        self.assertEqual(record["revision"], 2)
        self.assertEqual([v["state"]["spec"]["sourcePath"] for v in record["versions"]], [source, winner])
        snapshots = (self.root / record["snapshotDir"]).parent
        self.assertEqual({p.name for p in snapshots.iterdir()}, {initial, published["versionId"]})
        for entry in record["generatedArtifacts"]:
            output = self.root / entry["relPath"]
            saved = self.root / record["snapshotDir"] / output.relative_to(self.export)
            self.assertEqual(output.read_bytes(), saved.read_bytes())
        with Image.open(self.root / published["outputPaths"]["framePaths"][0]) as frame:
            self.assertEqual(frame.getpixel((8, 8)), (0, 255, 0, 255))
        self.assertFalse(list((self.root / ".gamecraft/.tmp").glob("mcp_sprite_*")))
