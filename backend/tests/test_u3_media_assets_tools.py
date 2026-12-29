"""Unit tests for read-only local media asset inspection runtime (`media.*`, Track E)."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import struct
import tempfile
import unittest
import wave

from PIL import Image

from gas.agent.runtime import media_assets


def _make_png(path: Path, size: tuple[int, int] = (16, 12), mode: str = "RGBA") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    color = (40, 120, 220, 255) if mode == "RGBA" else (40, 120, 220)
    Image.new(mode, size, color).save(path, format="PNG")


def _make_wav(path: Path, sample_rate: int = 22050, channels: int = 2, frames: int = 11025) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * channels * frames)


def _make_anim_glb(path: Path, duration_sec: float = 1.25) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    gltf = {
        "asset": {"version": "2.0"},
        "nodes": [{"name": "Root"}, {"name": "Arm"}],
        "skins": [{"joints": [0, 1]}],
        "accessors": [
            {"componentType": 5126, "count": 2, "type": "SCALAR", "min": [0.0], "max": [duration_sec]},
        ],
        "animations": [
            {
                "name": "Slash",
                "samplers": [{"input": 0, "output": 0, "interpolation": "LINEAR"}],
                "channels": [{"sampler": 0, "target": {"node": 1, "path": "rotation"}}],
            }
        ],
    }
    raw_json = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    pad = (4 - (len(raw_json) % 4)) % 4
    raw_json += b" " * pad
    total_len = 12 + 8 + len(raw_json)
    header = struct.pack("<4sII", b"glTF", 2, total_len)
    chunk_hdr = struct.pack("<I4s", len(raw_json), b"JSON")
    path.write_bytes(header + chunk_hdr + raw_json)


class TestMediaAssetsTools(unittest.TestCase):
    def _ctx(self, root: Path, pid: str = "proj_a", engine: str = "web") -> dict:
        return {"projectId": pid, "projectRoot": str(root), "engineKind": engine}

    def test_contract_exports_and_schema_budget(self) -> None:
        names = [n for n, _ in media_assets.TOOLS]
        self.assertEqual(names, ["media.inspect_2d", "media.inspect_audio", "media.inspect_animation"])
        self.assertEqual(len(media_assets.TOOL_SPECS), 3)
        self.assertEqual(media_assets.READS, frozenset(names))
        self.assertTrue(all(s["readOnly"] for s in media_assets.TOOL_SPECS))
        self.assertTrue(all(media_assets.EFFECTS[n] == "read" for n in names))
        compact_cost = sum(len(n) + len(d) for n, d in media_assets.TOOLS)
        self.assertLess(compact_cost, 600, f"Compact schema cost too large: {compact_cost}")

    def test_all_four_platforms_valid_assets_and_corrupt_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_png(root / "assets/hero.png", size=(32, 24), mode="RGBA")
            (root / "assets/icon.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 48"></svg>', encoding="utf-8")
            (root / "assets/broken.png").write_bytes(b"not a real png")
            (root / "assets/empty.jpg").write_bytes(b"")

            _make_wav(root / "audio/hit.wav", sample_rate=22050, channels=2, frames=11025)
            (root / "audio/bgm.ogg").write_bytes(b"OggS\x00" + b"\x00" * 24 + b"\x01vorbis\x00\x00\x00\x00\x02" + struct.pack("<I", 44100))
            (root / "audio/bad.wav").write_bytes(b"RIFFjunk")
            (root / "audio/empty.mp3").write_bytes(b"")

            _make_anim_glb(root / "anim/sword.glb", duration_sec=1.25)
            (root / "anim/walk.bvh").write_text(
                "HIERARCHY\nROOT Hips\n{\n  JOINT Spine\n  {\n  }\n}\nMOTION\nFrames: 30\nFrame Time: 0.033333\n",
                encoding="utf-8",
            )
            (root / "anim/custom.json").write_text(
                json.dumps({"durationSec": 2.0, "bones": ["root", "hand"], "tracks": [{"node": "hand"}]}),
                encoding="utf-8",
            )
            (root / "game.json").write_text(json.dumps({"deviceOrientation": "landscape"}), encoding="utf-8")
            (root / "anim/bad.bvh").write_text("broken content", encoding="utf-8")

            for engine in ("roblox", "web", "mini_wx", "mini_tt"):
                ctx = self._ctx(root, pid=f"p_{engine}", engine=engine)

                r2d = asyncio.run(media_assets.invoke(None, "media.inspect_2d", {}, ctx))
                self.assertTrue(r2d["ok"], r2d)
                self.assertFalse(r2d["mutated"])
                self.assertEqual(r2d["data"]["validCount"], 2)
                self.assertEqual(r2d["data"]["invalidCount"], 2)
                by_2d = {i["path"]: i for i in r2d["data"]["items"]}
                self.assertEqual(by_2d["assets/hero.png"]["width"], 32)
                self.assertEqual(by_2d["assets/hero.png"]["height"], 24)
                self.assertEqual(by_2d["assets/hero.png"]["channels"], 4)
                self.assertTrue(by_2d["assets/hero.png"]["hasAlpha"])
                self.assertEqual(by_2d["assets/icon.svg"]["width"], 64)
                self.assertFalse(by_2d["assets/broken.png"]["valid"])
                self.assertEqual(by_2d["assets/empty.jpg"]["error"], "empty_file")

                raud = asyncio.run(media_assets.invoke(None, "media.inspect_audio", {}, ctx))
                self.assertTrue(raud["ok"], raud)
                self.assertFalse(raud["mutated"])
                self.assertEqual(raud["data"]["validCount"], 2)
                self.assertEqual(raud["data"]["invalidCount"], 2)
                by_aud = {i["path"]: i for i in raud["data"]["items"]}
                self.assertEqual(by_aud["audio/hit.wav"]["sampleRate"], 22050)
                self.assertEqual(by_aud["audio/hit.wav"]["channels"], 2)
                self.assertAlmostEqual(by_aud["audio/hit.wav"]["durationSec"], 0.5, places=3)
                self.assertEqual(by_aud["audio/bgm.ogg"]["sampleRate"], 44100)
                self.assertFalse(by_aud["audio/bad.wav"]["valid"])
                self.assertEqual(by_aud["audio/empty.mp3"]["error"], "empty_file")

                ranim = asyncio.run(media_assets.invoke(None, "media.inspect_animation", {}, ctx))
                self.assertTrue(ranim["ok"], ranim)
                self.assertFalse(ranim["mutated"])
                # Unrelated game.json skipped silently during directory scan
                self.assertEqual(ranim["data"]["validCount"], 3)
                self.assertEqual(ranim["data"]["invalidCount"], 1)
                by_anim = {i["path"]: i for i in ranim["data"]["items"]}
                self.assertEqual(by_anim["anim/sword.glb"]["boneCount"], 2)
                self.assertEqual(by_anim["anim/sword.glb"]["clipCount"], 1)
                self.assertAlmostEqual(by_anim["anim/sword.glb"]["durationSec"], 1.25, places=3)
                self.assertEqual(by_anim["anim/walk.bvh"]["boneCount"], 2)
                self.assertEqual(by_anim["anim/walk.bvh"]["frameCount"], 30)
                self.assertAlmostEqual(by_anim["anim/walk.bvh"]["durationSec"], 1.0, places=3)
                self.assertEqual(by_anim["anim/custom.json"]["boneCount"], 2)
                self.assertFalse(by_anim["anim/bad.bvh"]["valid"])

    def test_empty_project_and_pagination(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctx = self._ctx(root)
            for tool in ("media.inspect_2d", "media.inspect_audio", "media.inspect_animation"):
                res = asyncio.run(media_assets.invoke(None, tool, {}, ctx))
                self.assertTrue(res["ok"])
                self.assertEqual(res["data"]["total"], 0)
                self.assertIsNone(res["data"]["nextOffset"])

            for i in range(5):
                _make_png(root / f"imgs/t{i}.png")
            page1 = asyncio.run(media_assets.invoke(None, "media.inspect_2d", {"offset": 0, "limit": 2}, ctx))
            self.assertEqual(page1["data"]["total"], 5)
            self.assertEqual(len(page1["data"]["items"]), 2)
            self.assertEqual(page1["data"]["nextOffset"], 2)
            page3 = asyncio.run(media_assets.invoke(None, "media.inspect_2d", {"offset": 4, "limit": 2}, ctx))
            self.assertEqual(len(page3["data"]["items"]), 1)
            self.assertIsNone(page3["data"]["nextOffset"])

    def test_traversal_symlink_escape_and_project_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_a, tempfile.TemporaryDirectory() as tmp_b:
            root_a = Path(tmp_a)
            root_b = Path(tmp_b)
            _make_png(root_a / "ok.png")
            _make_png(root_b / "secret_b.png")
            ctx_a = self._ctx(root_a, pid="proj_A")
            ctx_b = self._ctx(root_b, pid="proj_B")

            # ../ traversal hard-rejected
            for arg in ({"path": "../secret_b.png"}, {"subdir": ".."}, {"path": str(root_b / "secret_b.png")}):
                for tool in ("media.inspect_2d", "media.inspect_audio", "media.inspect_animation"):
                    bad = asyncio.run(media_assets.invoke(None, tool, arg, ctx_a))
                    self.assertFalse(bad["ok"], (tool, arg, bad))
                    self.assertEqual(bad["code"], "PATH_OUTSIDE_PROJECT", (tool, arg, bad))

            # Missing scope rejected
            no_scope = asyncio.run(media_assets.invoke(None, "media.inspect_2d", {}, {}))
            self.assertFalse(no_scope["ok"])
            self.assertEqual(no_scope["code"], "SCOPE_CHANGED")

            # Symlink escaping root rejected (when OS permits symlink creation)
            sym = root_a / "escape.png"
            sym_created = False
            try:
                os.symlink(root_b / "secret_b.png", sym)
                sym_created = True
            except OSError:
                pass
            if sym_created:
                explicit = asyncio.run(media_assets.invoke(None, "media.inspect_2d", {"path": "escape.png"}, ctx_a))
                self.assertFalse(explicit["ok"])
                self.assertEqual(explicit["code"], "PATH_OUTSIDE_PROJECT")
                scan = asyncio.run(media_assets.invoke(None, "media.inspect_2d", {}, ctx_a))
                self.assertTrue(scan["ok"])
                self.assertEqual(scan["data"]["total"], 1)
                self.assertEqual(scan["data"]["skippedOutOfScope"], 1)

            # Project A and B see only their own files
            la = asyncio.run(media_assets.invoke(None, "media.inspect_2d", {}, ctx_a))
            lb = asyncio.run(media_assets.invoke(None, "media.inspect_2d", {}, ctx_b))
            self.assertEqual([i["path"] for i in la["data"]["items"]], ["ok.png"])
            self.assertEqual([i["path"] for i in lb["data"]["items"]], ["secret_b.png"])

    def test_four_platform_registration_and_read_parity(self) -> None:
        from gas.agent.runtime import authz, contracts, tools as rtools

        self.assertEqual(rtools.READS, authz.READS)
        self.assertIn("session.history", rtools.READS)
        additions = {
            "session.history",
            "sprite.capabilities",
            "sprite.qa",
            "sfx.capabilities",
            "sfx.qa",
            "mcp.servers",
            "mcp.list_tools",
            "mcp.read_resource",
            "progress.read",
            "exec.capabilities",
        }
        self.assertTrue(additions <= rtools.READS)
        self.assertEqual(len(rtools.READS - additions), 49)
        media_names = ("media.inspect_2d", "media.inspect_audio", "media.inspect_animation")
        for name in media_names:
            self.assertIn(name, rtools.READS)
            self.assertEqual(authz.operation_effect(name), "read")
            self.assertEqual(contracts.infer_operation_effect(name), "read")
            self.assertEqual(authz.operation_target(name, {"path": "assets/hero.png"}), "assets/hero.png")
        for engine in ("roblox", "web", "mini_wx", "mini_tt"):
            ctx = {"projectId": f"p_{engine}", "engineKind": engine, "mode": "agent", "allowStudio": False, "webEnabled": True, "miniEnabled": True}
            reg = rtools.registry(ctx)
            for name in media_names:
                self.assertIn(name, reg, f"{engine} missing {name}")
                verdict = authz.authorize_operation(ctx, name, {})
                self.assertTrue(verdict["allowed"], f"{engine} denied {name}: {verdict}")
        # Read-only / previewOnly / worker retain read-only media access
        for ro_ctx in (
            {"projectId": "p1", "engineKind": "web", "mode": "ask", "allowStudio": False},
            {"projectId": "p1", "engineKind": "web", "mode": "agent", "previewOnly": True, "allowStudio": False},
            {"projectId": "p1", "engineKind": "roblox", "mode": "agent", "worker": True, "allowStudio": False},
        ):
            reg = rtools.registry(ro_ctx)
            for name in media_names:
                self.assertIn(name, reg)


if __name__ == "__main__":
    unittest.main()
