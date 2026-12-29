import asyncio
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from gas.agent.runtime import sprite2d


class S3CMcpSpriteRuntimeTests(unittest.TestCase):
    def test_external_image_process_returns_host_undo_and_undoes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "data"
            source = root / ".gamecraft" / "mcp_images" / "image.png"
            source.parent.mkdir(parents=True)
            Image.new("RGBA", (8, 8), (255, 0, 0, 255)).save(source)
            ctx = {"projectId": "p1", "projectRoot": root, "dataDir": data, "sessionId": "s1"}
            result = asyncio.run(sprite2d.invoke(None, "sprite.process_external", {"sourcePath": ".gamecraft/mcp_images/image.png"}, ctx))
            self.assertTrue(result["ok"])
            self.assertTrue(result["undoToken"].startswith("spriteundo:"))
            self.assertTrue((root / result["exportDir"]).exists())
            undone = asyncio.run(sprite2d.invoke(None, "sprite.undo", {"undoToken": result["undoToken"]}, ctx))
            self.assertTrue(undone["ok"])

    def test_process_external_rejects_path_escape(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctx = {"projectId": "p1", "projectRoot": root, "dataDir": root / "data"}
            result = asyncio.run(sprite2d.invoke(None, "sprite.process_external", {"sourcePath": "../outside.png"}, ctx))
            self.assertFalse(result["ok"])
