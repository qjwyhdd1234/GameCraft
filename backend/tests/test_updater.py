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
        p1 = parse_repo_url("https://gitcode.com/alice/dreamcraft-studio.git")
        assert p1 is not None
        self.assertEqual(p1["provider"], "gitcode")
        self.assertEqual(p1["owner"], "alice")
        self.assertEqual(p1["repo"], "dreamcraft-studio")
        self.assertEqual(p1["canonicalUrl"], "https://gitcode.com/alice/dreamcraft-studio")

        p2 = parse_repo_url("git@gitcode.com:alice/dreamcraft-studio.git")
        assert p2 is not None
        self.assertEqual(p2["provider"], "gitcode")
        self.assertEqual(p2["canonicalUrl"], "https://gitcode.com/alice/dreamcraft-studio")

        p3 = parse_repo_url("alice/dreamcraft-studio")
        assert p3 is not None
        self.assertEqual(p3["provider"], "gitcode")
        self.assertEqual(p3["canonicalUrl"], "https://gitcode.com/alice/dreamcraft-studio")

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
            "html_url": "https://gitcode.com/alice/dreamcraft-studio/releases/tag/v1.2.0",
            "assets": [
                {
                    "name": "GameCraft-win64.zip",
                    "size": 52428800,
                    "browser_download_url": "https://gitcode.com/alice/dreamcraft-studio/releases/download/v1.2.0/GameCraft-win64.zip",
                },
                {
                    "name": "GameCraft-macOS-arm64.dmg",
                    "size": 62428800,
                    "browser_download_url": "https://gitcode.com/alice/dreamcraft-studio/releases/download/v1.2.0/mac.dmg",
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
            res = asyncio.run(check_for_updates(repo_url="https://gitcode.com/alice/dreamcraft-studio"))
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
            res = asyncio.run(check_for_updates(repo_url="https://gitcode.com/alice/dreamcraft-studio"))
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


if __name__ == "__main__":
    unittest.main()
