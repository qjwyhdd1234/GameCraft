"""Unit tests for the GitCode auto-updater engine and FastAPI endpoints."""

from __future__ import annotations

import asyncio
import unittest
from unittest import mock

from fastapi.testclient import TestClient

from gas.app import create_app
from gas.engines.updater import (
    check_for_updates,
    is_newer_version,
    parse_repo_url,
    select_platform_asset,
)


class _FakeResponse:
    def __init__(self, status_code: int, payload: object):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class TestGitCodeUpdater(unittest.TestCase):
    def test_semver_comparison(self) -> None:
        self.assertTrue(is_newer_version("1.0.1", "1.0.0"))
        self.assertTrue(is_newer_version("v1.2.0", "1.0.9"))
        self.assertTrue(is_newer_version("1.0.0", "1.0.0-beta.1"))
        self.assertFalse(is_newer_version("1.0.0", "1.0.0"))
        self.assertFalse(is_newer_version("0.9.9", "1.0.0"))

    def test_parse_repo_url_variants(self) -> None:
        p1 = parse_repo_url("https://gitcode.com/alice/GameCraft.git")
        assert p1 is not None
        self.assertEqual(p1["provider"], "gitcode")
        self.assertEqual(p1["owner"], "alice")
        self.assertEqual(p1["repo"], "GameCraft")
        self.assertEqual(p1["canonicalUrl"], "https://gitcode.com/alice/GameCraft")

        p2 = parse_repo_url("git@gitcode.com:alice/GameCraft.git")
        assert p2 is not None
        self.assertEqual(p2["provider"], "gitcode")
        self.assertEqual(p2["canonicalUrl"], "https://gitcode.com/alice/GameCraft")

        p3 = parse_repo_url("alice/GameCraft")
        assert p3 is not None
        self.assertEqual(p3["provider"], "gitcode")
        self.assertEqual(p3["canonicalUrl"], "https://gitcode.com/alice/GameCraft")

    def test_select_platform_asset(self) -> None:
        assets = [
            {"name": "GameCraft-win64.zip", "browser_download_url": "https://gitcode.com/a/b/win.zip", "size": 100},
            {"name": "GameCraft-macOS-arm64.dmg", "browser_download_url": "https://gitcode.com/a/b/mac.dmg", "size": 200},
            {"name": "GameCraft-macOS-M4安装包.zip", "browser_download_url": "https://gitcode.com/a/b/mac.zip", "size": 150},
        ]
        win_pick = select_platform_asset(assets, "win32")
        assert win_pick is not None
        self.assertEqual(win_pick["name"], "GameCraft-win64.zip")

        mac_pick = select_platform_asset(assets, "darwin")
        assert mac_pick is not None
        self.assertEqual(mac_pick["name"], "GameCraft-macOS-arm64.dmg")

    def test_check_gitcode_releases_api(self) -> None:
        fake_release = {
            "tag_name": "v1.2.0",
            "name": "v1.2.0 正式版",
            "body": "- 新增自动更新\n- 支持 macOS M4",
            "draft": False,
            "prerelease": False,
            "published_at": "2026-12-15T10:00:00Z",
            "html_url": "https://gitcode.com/alice/GameCraft/releases/tag/v1.2.0",
            "assets": [
                {
                    "name": "GameCraft-win64.zip",
                    "size": 52428800,
                    "browser_download_url": "https://gitcode.com/alice/GameCraft/releases/download/v1.2.0/GameCraft-win64.zip",
                },
                {
                    "name": "GameCraft-macOS-arm64.dmg",
                    "size": 62428800,
                    "browser_download_url": "https://gitcode.com/alice/GameCraft/releases/download/v1.2.0/mac.dmg",
                },
            ],
        }

        class _MockClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url, **kwargs):
                if "releases/latest" in url:
                    return _FakeResponse(200, fake_release)
                return _FakeResponse(404, {})

        with mock.patch("gas.engines.updater.create_async_http_client", return_value=_MockClient()):
            res = asyncio.run(check_for_updates(repo_url="https://gitcode.com/alice/GameCraft"))
            self.assertTrue(res["ok"])
            self.assertTrue(res["hasUpdate"])
            self.assertEqual(res["latestVersion"], "1.2.0")
            self.assertEqual(res["source"], "gitcode_release")
            self.assertIn("新增自动更新", res["releaseNotes"])

    def test_check_gitcode_raw_manifest_fallback(self) -> None:
        class _MockClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url, **kwargs):
                if "raw/version.json" in url:
                    return _FakeResponse(200, {"version": "9.9.9", "notes": "热修复版本"})
                return _FakeResponse(404, {})

        with mock.patch("gas.engines.updater.create_async_http_client", return_value=_MockClient()):
            res = asyncio.run(check_for_updates(repo_url="https://gitcode.com/alice/GameCraft"))
            self.assertTrue(res["ok"])
            self.assertTrue(res["hasUpdate"])
            self.assertEqual(res["latestVersion"], "9.9.9")
            self.assertEqual(res["source"], "gitcode_manifest")

    def test_updater_fastapi_status_endpoint(self) -> None:
        app = create_app()
        client = TestClient(app)
        resp = client.get("/api/updater/status")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertIn("currentVersion", body)
        self.assertIn("status", body)
        self.assertIn("platform", body)


    def test_legacy_repo_url_always_migrates_to_official_github(self):
        from unittest.mock import patch
        from backend.gas.engines.updater import resolve_repo_url
        with patch("backend.gas.engines.updater._read_local_manifest", return_value={}),              patch("backend.gas.engines.updater._detect_git_origin_url", return_value="https://gitcode.com/qjwyhdd/dreamcraft-studio.git"):
            self.assertEqual(
                resolve_repo_url("https://gitcode.com/qjwyhdd/dreamcraft-studio"),
                "https://github.com/qjwyhdd1234/GameCraft",
            )

    def test_r2_revision_comparison_and_tag_matching(self) -> None:
        self.assertTrue(is_newer_version("0.10.9-r2", "0.10.9"))
        self.assertFalse(is_newer_version("0.10.9-r2", "0.10.9-r2"))
        self.assertFalse(is_newer_version("v0.10.9-r2", "0.10.9-r2"))
        self.assertFalse(is_newer_version("0.10.9-r2", "v0.10.9-r2"))
        self.assertTrue(is_newer_version("0.10.10", "0.10.9-r2"))
        self.assertFalse(is_newer_version("0.10.9-r2", "0.10.10"))
        self.assertFalse(is_newer_version("0.10.9", "0.10.9-r2"))

        fake_release = {
            "tag_name": "v0.10.9-r2",
            "name": "GameCraft v0.10.9-r2",
            "body": "r2 release",
            "draft": False,
            "prerelease": False,
            "published_at": "2026-12-22T00:00:00Z",
            "html_url": "https://github.com/qjwyhdd1234/GameCraft/releases/tag/v0.10.9-r2",
            "assets": [
                {
                    "name": "GameCraft-0.10.9-r2-win64.zip",
                    "size": 1000,
                    "browser_download_url": "https://github.com/qjwyhdd1234/GameCraft/releases/download/v0.10.9-r2/GameCraft-0.10.9-r2-win64.zip",
                },
                {
                    "name": "GameCraft-0.10.9-r2-macOS-arm64.dmg",
                    "size": 2000,
                    "browser_download_url": "https://github.com/qjwyhdd1234/GameCraft/releases/download/v0.10.9-r2/GameCraft-0.10.9-r2-macOS-arm64.dmg",
                },
            ],
        }

        class _MockClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url, **kwargs):
                if "releases/latest" in url:
                    return _FakeResponse(200, fake_release)
                return _FakeResponse(404, {})

        with mock.patch("gas.engines.updater.create_async_http_client", return_value=_MockClient()):
            with mock.patch("gas.engines.updater.__version__", "0.10.9"):
                res_old = asyncio.run(check_for_updates(repo_url="https://github.com/qjwyhdd1234/GameCraft"))
                self.assertTrue(res_old["ok"])
                self.assertEqual(res_old["latestVersion"], "0.10.9-r2")
                self.assertTrue(res_old["hasUpdate"])
            with mock.patch("gas.engines.updater.__version__", "0.10.9-r2"):
                res_same = asyncio.run(check_for_updates(repo_url="https://github.com/qjwyhdd1234/GameCraft"))
                self.assertTrue(res_same["ok"])
                self.assertEqual(res_same["latestVersion"], "0.10.9-r2")
                self.assertFalse(res_same["hasUpdate"])

    def test_version_manifests_unified_for_r2(self) -> None:
        import json
        import tomllib
        from pathlib import Path
        from packaging.version import Version
        from gas import __version__

        root = Path(__file__).resolve().parents[2]
        vj = json.loads((root / "version.json").read_text(encoding="utf-8"))
        fe = json.loads((root / "frontend" / "package.json").read_text(encoding="utf-8"))
        el = json.loads((root / "electron" / "package.json").read_text(encoding="utf-8"))
        py = tomllib.loads((root / "backend" / "pyproject.toml").read_text(encoding="utf-8"))

        ver = vj["version"]
        self.assertEqual(ver, "0.10.15")
        self.assertEqual(__version__, ver)
        self.assertEqual(fe["version"], ver)
        self.assertEqual(el["version"], ver)
        py_ver = py["project"]["version"]
        self.assertEqual(Version(py_ver), Version(ver))
        self.assertEqual(py_ver, "0.10.15")
        self.assertTrue(Version("0.10.14") < Version(py_ver) < Version("0.10.16"))

    def test_select_platform_asset_rejects_metadata_and_intel_arm_mismatch(self) -> None:
        metadata_only = [
            {"name": "SHA256SUMS.txt", "browser_download_url": "https://github.com/a/b/SHA256SUMS.txt", "size": 256},
            {"name": "build-manifest.json", "browser_download_url": "https://github.com/a/b/build-manifest.json", "size": 1024},
        ]
        self.assertIsNone(select_platform_asset(metadata_only, "win32", machine="AMD64"))
        self.assertIsNone(select_platform_asset(metadata_only, "darwin", machine="arm64"))
        self.assertIsNone(select_platform_asset(metadata_only, "linux", machine="x86_64"))

        arm_only = [
            {"name": "GameCraft-0.10.15-macOS-arm64.dmg", "browser_download_url": "https://github.com/a/b/arm64.dmg", "size": 200},
            {"name": "SHA256SUMS.txt", "browser_download_url": "https://github.com/a/b/SHA256SUMS.txt", "size": 256},
        ]
        self.assertIsNone(select_platform_asset(arm_only, "darwin", machine="x86_64"))
        picked_arm = select_platform_asset(arm_only, "darwin", machine="arm64")
        assert picked_arm is not None
        self.assertEqual(picked_arm["name"], "GameCraft-0.10.15-macOS-arm64.dmg")

    def test_sha256_verification_and_win_rollback_script(self) -> None:
        import hashlib
        import io
        import tempfile
        import zipfile
        from pathlib import Path
        from gas.engines.updater import (
            UpdateManager,
            build_win_update_script,
            parse_build_manifest_sha256,
            parse_sha256sums,
        )

        # Build a valid >1KB zip payload
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("GameCraft/GameCraft.exe", b"MZ" + b"0" * 2048)
        good_bytes = buf.getvalue()
        good_sha = hashlib.sha256(good_bytes).hexdigest()
        bad_sha = "0" * 64

        self.assertEqual(
            parse_sha256sums(f"{good_sha}  GameCraft-win64.zip\n", "GameCraft-win64.zip"),
            good_sha,
        )
        self.assertEqual(
            parse_build_manifest_sha256(
                {"artifacts": [{"name": "GameCraft-win64.zip", "sha256": good_sha}]},
                "GameCraft-win64.zip",
            ),
            good_sha,
        )

        class _FakeStreamResp:
            def __init__(self, data: bytes):
                self.status_code = 200
                self.headers = {"Content-Length": str(len(data))}
                self._data = data

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def aiter_bytes(self, chunk_size=131072):
                yield self._data

        class _FakeTextResp:
            def __init__(self, text: str):
                self.status_code = 200
                self.headers = {}
                self.text = text

        class _FakeDlClient:
            def __init__(self, zip_bytes: bytes, sums_text: str):
                self._zip = zip_bytes
                self._sums = sums_text

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            def stream(self, method, url, **kwargs):
                return _FakeStreamResp(self._zip)

            async def get(self, url, **kwargs):
                return _FakeTextResp(self._sums)

        with tempfile.TemporaryDirectory() as tmp:
            upd_dir = Path(tmp) / "updates"
            check_base = {
                "ok": True,
                "hasUpdate": True,
                "latestVersion": "0.10.16",
                "repoUrl": "https://github.com/qjwyhdd1234/GameCraft",
                "assetName": "GameCraft-0.10.16-win64.zip",
                "assetSize": len(good_bytes),
                "downloadUrl": "https://github.com/qjwyhdd1234/GameCraft/releases/download/v0.10.16/GameCraft-0.10.16-win64.zip",
                "checksumUrl": "https://github.com/qjwyhdd1234/GameCraft/releases/download/v0.10.16/SHA256SUMS.txt",
                "manifestUrl": "",
                "expectedSha256": "",
                "applyMode": "windows_zip",
            }
            with mock.patch("gas.engines.updater.UPDATES_DIR", upd_dir):
                # 1. Missing checksum fails closed
                mgr_missing = UpdateManager()
                with mock.patch("gas.engines.updater.create_async_http_client", return_value=_FakeDlClient(good_bytes, "")):
                    asyncio.run(mgr_missing._run_apply_pipeline({**check_base, "checksumUrl": ""}, {}))
                st_missing = mgr_missing.get_state()
                self.assertEqual(st_missing["status"], "error")
                self.assertFalse(st_missing["canRestart"])
                self.assertIn("SHA-256", st_missing["error"])

                # 2. Mismatched checksum fails closed
                mgr_bad = UpdateManager()
                with mock.patch(
                    "gas.engines.updater.create_async_http_client",
                    return_value=_FakeDlClient(good_bytes, f"{bad_sha}  GameCraft-0.10.16-win64.zip\n"),
                ):
                    asyncio.run(mgr_bad._run_apply_pipeline(check_base, {}))
                st_bad = mgr_bad.get_state()
                self.assertEqual(st_bad["status"], "error")
                self.assertFalse(st_bad["canRestart"])
                self.assertIn("校验失败", st_bad["error"])

                # 3. Matching SHA256SUMS succeeds and marks verifiedSha256
                mgr_ok = UpdateManager()
                with mock.patch(
                    "gas.engines.updater.create_async_http_client",
                    return_value=_FakeDlClient(good_bytes, f"{good_sha}  GameCraft-0.10.16-win64.zip\n"),
                ):
                    asyncio.run(mgr_ok._run_apply_pipeline(check_base, {}))
                st_ok = mgr_ok.get_state()
                self.assertEqual(st_ok["status"], "ready_to_restart")
                self.assertTrue(st_ok["canRestart"])
                self.assertEqual(st_ok["verifiedSha256"], good_sha)

        # 4. Windows rollback batch script checks backup, errorlevel 8, and rollback restore
        script = build_win_update_script(
            pid=12345,
            src_root=Path(r"C:\tmp\staged\GameCraft"),
            install_dir=Path(r"C:\App\GameCraft"),
            next_exe_path=Path(r"C:\App\GameCraft\GameCraft.exe"),
            orig_exe_path=Path(r"C:\App\GameCraft\GameCraft.exe"),
            backup_dir=Path(r"C:\tmp\rollback_backup_12345"),
        )
        self.assertIn("enabledelayedexpansion", script)
        self.assertIn("if errorlevel 8 goto backupfail", script)
        self.assertIn("if errorlevel 8 goto rollback", script)
        self.assertIn(":rollback", script)
        self.assertIn(r'robocopy "C:\tmp\rollback_backup_12345" "C:\App\GameCraft"', script)


if __name__ == "__main__":
    unittest.main()
