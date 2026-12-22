"""Regression tests for macOS Apple Silicon compatibility & packaging assets."""

from __future__ import annotations

from pathlib import Path
import struct
import sys
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]


class TestMacOSPackaging(unittest.TestCase):
    def test_icns_icon_valid(self) -> None:
        icns = REPO_ROOT / "assets" / "gamecraft.icns"
        self.assertTrue(icns.is_file(), f"Missing {icns}")
        raw = icns.read_bytes()
        self.assertEqual(raw[:4], b"icns")
        total_len = struct.unpack(">I", raw[4:8])[0]
        self.assertEqual(total_len, len(raw))
        tags: set[bytes] = set()
        off = 8
        while off + 8 <= len(raw):
            tag = raw[off : off + 4]
            sz = struct.unpack(">I", raw[off + 4 : off + 8])[0]
            self.assertGreaterEqual(sz, 8)
            tags.add(tag)
            off += sz
        for req in (b"ic07", b"ic08", b"ic09", b"ic10"):
            self.assertIn(req, tags)

    def test_macos_scripts_strict_lf(self) -> None:
        scripts = list((REPO_ROOT / "macos").glob("*.sh")) + list((REPO_ROOT / "macos").glob("*.command"))
        self.assertGreaterEqual(len(scripts), 3)
        for p in scripts:
            raw = p.read_bytes()
            self.assertNotIn(b"\r", raw, f"CR byte found in {p.name}; macOS bash requires strict LF")
            self.assertTrue(raw.startswith(b"#!/usr/bin/env bash\n"), f"Missing bash shebang in {p.name}")

    def test_desktop_api_platform_flags(self) -> None:
        from gas.desktop import _DesktopWindowApi

        api = _DesktopWindowApi()
        self.assertEqual(api.get_platform(), sys.platform)
        self.assertEqual(api.is_frameless(), sys.platform == "win32")

    def test_config_darwin_app_data_dir(self) -> None:
        from gas.data_paths import desktop_data_dir
        import tempfile

        with tempfile.TemporaryDirectory() as home, mock.patch.object(sys, "platform", "darwin"), mock.patch.object(Path, "home", return_value=Path(home)):
            base = Path(home) / "Library" / "Application Support"
            self.assertEqual(desktop_data_dir(), base / "GameCraft")
            (base / "GameAgentStudio").mkdir(parents=True)
            self.assertEqual(desktop_data_dir(), base / "GameAgentStudio")
            (base / "GameCraft").mkdir()
            (base / "GameCraft" / "config.json").write_text("{}")
            self.assertEqual(desktop_data_dir(), base / "GameCraft")


if __name__ == "__main__":
    unittest.main()
