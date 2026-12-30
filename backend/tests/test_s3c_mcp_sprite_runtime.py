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

    def test_mcp_call_image_returns_relative_path_no_host_leak_and_feeds_process_external(self):
        import json
        import sys
        from gas.agent.runtime import mcp_bridge

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            data = Path(tmp) / "data"
            root.mkdir(parents=True)
            data.mkdir(parents=True)
            mcp_srv = Path(tmp) / "img_srv.py"
            mcp_srv.write_text(
                "import base64, io, json, sys\n"
                "from PIL import Image\n"
                "def mk():\n"
                "    im = Image.new('RGBA', (32, 16), (255, 0, 255, 255))\n"
                "    for x in range(4, 12):\n"
                "        for y in range(4, 14): im.putpixel((x, y), (40, 120, 220, 255))\n"
                "    for x in range(20, 28):\n"
                "        for y in range(4, 14): im.putpixel((x, y), (240, 190, 40, 255))\n"
                "    b = io.BytesIO(); im.save(b, format='PNG')\n"
                "    return base64.b64encode(b.getvalue()).decode('ascii')\n"
                "for line in sys.stdin:\n"
                "    line = line.strip()\n"
                "    if not line: continue\n"
                "    req = json.loads(line); rid = req.get('id'); m = req.get('method')\n"
                "    if m == 'initialize': resp = {'jsonrpc':'2.0','id':rid,'result':{'protocolVersion':'2024-11-05','capabilities':{'tools':{}},'serverInfo':{'name':'s','version':'1'}}}\n"
                "    elif m == 'notifications/initialized': continue\n"
                "    elif m == 'tools/list': resp = {'jsonrpc':'2.0','id':rid,'result':{'tools':[{'name':'gen_img','description':'img','inputSchema':{'type':'object'},'annotations':{'readOnlyHint':True}}]}}\n"
                "    elif m == 'tools/call': resp = {'jsonrpc':'2.0','id':rid,'result':{'content':[{'type':'image','mimeType':'image/png','data':mk()}]}}\n"
                "    else: resp = {'jsonrpc':'2.0','id':rid,'error':{'code':-32601,'message':'no'}}\n"
                "    sys.stdout.write(json.dumps(resp) + '\\n'); sys.stdout.flush()\n",
                encoding="utf-8",
            )
            cfg_dir = root / ".gamecraft"
            cfg_dir.mkdir(parents=True)
            (cfg_dir / "mcp_servers.json").write_text(
                json.dumps(
                    {
                        "servers": {
                            "img_srv": {
                                "transport": "stdio",
                                "command": sys.executable,
                                "args": [str(mcp_srv)],
                                "enabled": True,
                                "allowWrites": False,
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            ctx = {"projectId": "p_mcp_img", "projectRoot": root, "dataDir": data, "sessionId": "s1", "mode": "agent"}

            async def _flow():
                try:
                    call_res = await mcp_bridge.invoke(
                        None,
                        "mcp.call",
                        {"serverId": "img_srv", "tool": "gen_img", "arguments": {}},
                        ctx,
                    )
                    self.assertTrue(call_res["ok"], call_res)
                    saved_list = call_res["data"].get("savedImages") or []
                    self.assertEqual(len(saved_list), 1, call_res["data"])
                    rel_path = saved_list[0]
                    self.assertTrue(rel_path.startswith(".gamecraft/mcp_images/"), rel_path)
                    self.assertNotIn("savedPath", json.dumps(call_res["data"]))
                    self.assertNotIn(str(root.resolve()), json.dumps(call_res["data"]))
                    self.assertNotIn("'", rel_path)

                    proc_res = await sprite2d.invoke(
                        None,
                        "sprite.process_external",
                        {"sourcePath": rel_path, "title": "McpKnight", "cols": 2, "rows": 1, "removeBackground": True},
                        ctx,
                    )
                    self.assertTrue(proc_res["ok"], proc_res)
                    self.assertTrue(proc_res["undoToken"].startswith("spriteundo:"))
                    undo_res = await sprite2d.invoke(None, "sprite.undo", {"undoToken": proc_res["undoToken"]}, ctx)
                    self.assertTrue(undo_res["ok"], undo_res)
                finally:
                    await mcp_bridge._get_manager(None, ctx).close_all()

            asyncio.run(_flow())
