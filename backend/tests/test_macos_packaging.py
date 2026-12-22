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

    def test_build_mac_app_plist_version_encoding(self) -> None:
        script = (REPO_ROOT / "macos" / "build_mac_app.sh").read_text(encoding="utf-8")
        self.assertIn("CFBundleShortVersionString string $APP_VER", script)
        self.assertIn("CFBundleVersion string $APP_BUILD_VER", script)
        self.assertNotIn("echo '1.0.9'", script)
        self.assertIn("0.10.9-r2", script)
        self.assertIn("[语音资源]", script)
        self.assertIn(":models/voice\"", script)

    def test_release_workflow_strict_and_draft_first(self) -> None:
        import yaml

        rel_path = REPO_ROOT / ".github" / "workflows" / "release.yml"
        mac_path = REPO_ROOT / ".github" / "workflows" / "build-macos.yml"
        rel_data = yaml.safe_load(rel_path.read_text(encoding="utf-8"))
        mac_data = yaml.safe_load(mac_path.read_text(encoding="utf-8"))

        pub = rel_data["jobs"]["publish-release"]
        pub_if = str(pub.get("if") or "")
        self.assertIn("needs.build-macos-arm64.result == 'success'", pub_if)
        self.assertIn("needs.build-windows-x64.result == 'success'", pub_if)
        self.assertNotIn("|| needs.build-windows-x64.result == 'success'", pub_if)
        self.assertIn("&&", pub_if)

        rel_text = rel_path.read_text(encoding="utf-8")
        self.assertIn("draft: true", rel_text)
        self.assertIn("prerelease: false", rel_text)
        self.assertIn("fail_on_unmatched_files: true", rel_text)
        self.assertIn("sha256sum -c SHA256SUMS.txt", rel_text)
        self.assertIn("GameCraft-{ver}-macOS-arm64.dmg", rel_text)
        self.assertIn("GameCraft-{ver}-macOS-arm64.zip", rel_text)
        self.assertIn("GameCraft-{ver}-win64.zip", rel_text)
        self.assertIn("voice_models", rel_text)
        self.assertIn("50962009761", rel_text)

        mac_text = mac_path.read_text(encoding="utf-8")
        self.assertIn("draft: true", mac_text)
        self.assertIn("fail_on_unmatched_files: true", mac_text)
        self.assertIn("voice_models", mac_text)
        self.assertIn("shasum -a 256 -c SHA256SUMS.txt", mac_text)


if __name__ == "__main__":
    unittest.main()
