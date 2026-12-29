"""Unit & HTTP integration tests for Stage 3B Mini-Game 4MB budget audit & export router."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from fastapi.testclient import TestClient

from gas.app import create_app
from gas.config import ConfigStore
from gas.db import StudioDB
from gas.engines.portable2d.budget_audit import (
    MAIN_PACKAGE_LIMIT_BYTES,
    TOTAL_PACKAGE_LIMIT_BYTES,
    audit_minigame_package,
)
from gas.engines.portable2d.contracts import export_minigame_project


def _write_clean_portable_game(root: Path) -> None:
    src = root / "src"
    src.mkdir(parents=True, exist_ok=True)
    (src / "logic.js").write_text(
        "export function addScore(a, b) { return a + b; }\n",
        encoding="utf-8",
    )
    (src / "main.js").write_text(
        'import { addScore } from "./logic.js";\n'
        "export function bootGame(port) {\n"
        '  port.log("info", String(addScore(1, 2)));\n'
        "}\n",
        encoding="utf-8",
    )


def _assert_no_abs_paths(testcase: unittest.TestCase, payload: object, root: Path) -> None:
    root_str = str(root.resolve())
    root_posix = root.resolve().as_posix()

    def _walk(node: object, loc: str) -> None:
        if isinstance(node, str):
            testcase.assertNotIn(root_str, node, f"Absolute root path leaked at {loc}: {node}")
            testcase.assertNotIn(root_posix, node, f"Absolute POSIX path leaked at {loc}: {node}")
            testcase.assertFalse(
                node.startswith(("/Users/", "/private/", "/tmp/", "/var/")),
                f"Host absolute path leaked at {loc}: {node}",
            )
        elif isinstance(node, list):
            for i, item in enumerate(node):
                _walk(item, f"{loc}[{i}]")
        elif isinstance(node, dict):
            for k, v in node.items():
                _walk(v, f"{loc}.{k}")

    _walk(payload, "$")


class TestMinigameBudgetAudit(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "game_proj"
        self.root.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_ok_budget_and_schema_structure(self) -> None:
        _write_clean_portable_game(self.root)
        res = audit_minigame_package(self.root, "mini_wx")
        self.assertTrue(res["ok"])
        self.assertEqual(res["platform"], "mini_wx")
        self.assertEqual(res["platformLabel"], "微信小游戏")
        self.assertEqual(res["auditSource"], "source_estimate")
        self.assertEqual(res["bundleRelPath"], ".")
        self.assertEqual(res["budget"]["mainLimitBytes"], MAIN_PACKAGE_LIMIT_BYTES)
        self.assertEqual(res["budget"]["totalLimitBytes"], TOTAL_PACKAGE_LIMIT_BYTES)
        self.assertEqual(res["budget"]["status"], "ok")
        self.assertEqual(res["fileCount"], 2)
        self.assertGreater(res["categories"]["scripts"], 0)
        self.assertTrue(res["compatibility"]["portable"])
        self.assertEqual(res["compatibility"]["blockerCount"], 0)
        self.assertIn("devtools", res)
        self.assertIn("recommendations", res)
        _assert_no_abs_paths(self, res, self.root)

    def test_warning_budget_over_80_pct(self) -> None:
        _write_clean_portable_game(self.root)
        assets = self.root / "assets"
        assets.mkdir()
        # 82% of 4MB -> warning
        target_bytes = int(MAIN_PACKAGE_LIMIT_BYTES * 0.82)
        (assets / "bg.jpg").write_bytes(b"\x00" * target_bytes)

        res = audit_minigame_package(self.root, "mini_tt")
        self.assertTrue(res["ok"])
        self.assertEqual(res["platformLabel"], "抖音小游戏")
        self.assertEqual(res["budget"]["status"], "warning")
        self.assertGreaterEqual(res["budget"]["mainUsagePct"], 80.0)
        self.assertTrue(any("80%" in rec or "预警" in rec for rec in res["recommendations"]))

    def test_over_budget_over_4mb(self) -> None:
        _write_clean_portable_game(self.root)
        assets = self.root / "assets"
        assets.mkdir()
        (assets / "huge.bin").write_bytes(b"\x01" * (MAIN_PACKAGE_LIMIT_BYTES + 1024))

        res = audit_minigame_package(self.root, "mini_wx")
        self.assertTrue(res["ok"])
        self.assertEqual(res["budget"]["status"], "over_budget")
        self.assertGreater(res["budget"]["mainBytes"], MAIN_PACKAGE_LIMIT_BYTES)
        self.assertTrue(any("4MB" in rec and "分包" in rec for rec in res["recommendations"]))

    def test_categories_top_files_cap_and_large_png_wav_suggestions(self) -> None:
        _write_clean_portable_game(self.root)
        assets = self.root / "assets"
        assets.mkdir()
        # Large PNG (>300KB) and large WAV (>250KB)
        (assets / "hero.png").write_bytes(b"\x89PNG" + b"\x00" * (320 * 1024))
        (assets / "bgm.wav").write_bytes(b"RIFF" + b"\x00" * (280 * 1024))
        (assets / "level.json").write_text('{"ok":true}', encoding="utf-8")
        (assets / "misc.bin").write_bytes(b"xyz" * 10)
        # Add extra files so total fileCount > 10 and topFiles caps at 10
        for i in range(10):
            (assets / f"small_{i}.txt").write_text("a" * (100 + i), encoding="utf-8")

        res = audit_minigame_package(self.root, "mini_wx")
        self.assertTrue(res["ok"])
        self.assertEqual(res["fileCount"], 16)
        self.assertEqual(len(res["topFiles"]), 10)
        # Descending order
        sizes = [item["bytes"] for item in res["topFiles"]]
        self.assertEqual(sizes, sorted(sizes, reverse=True))
        # Categories populated accurately
        self.assertEqual(res["categories"]["images"], 320 * 1024 + 4)
        self.assertEqual(res["categories"]["audio"], 280 * 1024 + 4)
        self.assertEqual(res["categories"]["other"], 30)
        self.assertGreater(res["categories"]["scripts"], 0)
        self.assertGreater(res["categories"]["data"], 0)
        # Suggestions for hero.png and bgm.wav
        by_path = {item["path"]: item for item in res["topFiles"]}
        self.assertIn("suggestion", by_path["assets/hero.png"])
        self.assertIn("PNG", by_path["assets/hero.png"]["suggestion"])
        self.assertIn("suggestion", by_path["assets/bgm.wav"])
        self.assertIn("WAV", by_path["assets/bgm.wav"]["suggestion"])
        self.assertTrue(any("PNG" in r for r in res["recommendations"]))
        self.assertTrue(any("WAV" in r for r in res["recommendations"]))

    def test_skips_ignored_dirs_and_escaping_symlink(self) -> None:
        _write_clean_portable_game(self.root)
        outside = Path(self._tmp.name) / "outside_secret.bin"
        outside.write_bytes(b"\xFF" * (2 * 1024 * 1024))

        for d in (".git", ".gamecraft", "node_modules", "__pycache__"):
            sub = self.root / d
            sub.mkdir(parents=True, exist_ok=True)
            (sub / "ignored.dat").write_bytes(b"\xAA" * (512 * 1024))

        link_path = self.root / "escape.bin"
        try:
            os.symlink(outside, link_path)
            symlink_created = True
        except OSError:
            symlink_created = False

        res = audit_minigame_package(self.root, "mini_wx")
        self.assertTrue(res["ok"])
        self.assertEqual(res["fileCount"], 2)
        self.assertLess(res["budget"]["mainBytes"], 4096)
        if symlink_created:
            self.assertNotIn("escape.bin", [f["path"] for f in res["topFiles"]])
        _assert_no_abs_paths(self, res, self.root)

    def test_exported_bundle_detection_and_dist_dir(self) -> None:
        _write_clean_portable_game(self.root)
        # Before export -> source_estimate
        pre = audit_minigame_package(self.root, "mini_wx")
        self.assertEqual(pre["auditSource"], "source_estimate")

        # After real export_minigame_project -> auto-detects exported_bundle
        exp = export_minigame_project(self.root, platform="mini_wx", project_id="demo")
        self.assertTrue(exp["ok"])
        post = audit_minigame_package(self.root, "mini_wx")
        self.assertEqual(post["auditSource"], "exported_bundle")
        self.assertTrue(post["bundleRelPath"].startswith("exports/mini_wx-"))
        self.assertTrue(post["devtools"]["layoutOk"])
        _assert_no_abs_paths(self, post, self.root)

        # Reject out-of-root export_dir
        bad = audit_minigame_package(self.root, "mini_wx", export_dir="../outside")
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["code"], "INVALID_EXPORT_DIR")

    def test_subpackages_reduce_main_bytes_not_total_bytes(self) -> None:
        bundle = self.root / "dist" / "wx-minigame"
        subpkg = bundle / "subpacks" / "level2"
        subpkg.mkdir(parents=True, exist_ok=True)
        (bundle / "game.js").write_text('console.log("hi");\n', encoding="utf-8")
        (bundle / "project.config.json").write_text(
            '{"appid":"touristappid","compileType":"game"}',
            encoding="utf-8",
        )
        (bundle / "game.json").write_text(
            '{"subpackages":[{"name":"level2","root":"subpacks/level2"}]}',
            encoding="utf-8",
        )
        (subpkg / "big.bin").write_bytes(b"\x02" * (4 * 1024 * 1024 + 512))

        res = audit_minigame_package(self.root, "mini_wx")
        self.assertTrue(res["ok"])
        self.assertEqual(res["auditSource"], "exported_bundle")
        self.assertEqual(res["bundleRelPath"], "dist/wx-minigame")
        self.assertEqual(res["budget"]["status"], "ok")
        self.assertLess(res["budget"]["mainBytes"], 4096)
        self.assertGreater(res["budget"]["totalBytes"], MAIN_PACKAGE_LIMIT_BYTES)

    def test_unsupported_platform_rejected(self) -> None:
        _write_clean_portable_game(self.root)
        res = audit_minigame_package(self.root, "steam")
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "UNSUPPORTED_PROFILE")


class TestStage3MinigameRoutes(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.proj_wx = self.base / "wx_game"
        self.proj_tt = self.base / "tt_game"
        self.proj_wx.mkdir()
        self.proj_tt.mkdir()

        self.cfg_store = ConfigStore(self.base / "config.json")
        self.db = StudioDB(self.base / "studio.db")
        self.wx_id = self.cfg_store.add_project(str(self.proj_wx), name="WX Demo", kind="mini_wx")["activeProjectId"]
        self.tt_id = self.cfg_store.add_project(str(self.proj_tt), name="TT Demo", kind="mini_tt")["activeProjectId"]

        app = create_app(config_store=self.cfg_store, db=self.db, frontend_dist=self.base / "no_dist")
        self.client = TestClient(app)

    def tearDown(self) -> None:
        self.client.close()
        self._tmp.cleanup()

    def test_get_audit_infers_platform_from_project_kind(self) -> None:
        _write_clean_portable_game(self.proj_tt)
        resp = self.client.get(f"/api/stage3/minigame/audit?project_id={self.tt_id}")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["platform"], "mini_tt")
        self.assertEqual(data["platformLabel"], "抖音小游戏")
        self.assertEqual(data["auditSource"], "source_estimate")
        _assert_no_abs_paths(self, data, self.proj_tt)

        # Explicit platform query param overrides project kind
        resp_wx = self.client.get(f"/api/stage3/minigame/audit?project_id={self.tt_id}&platform=mini_wx")
        self.assertEqual(resp_wx.status_code, 200)
        self.assertEqual(resp_wx.json()["platform"], "mini_wx")

    def test_post_export_success_and_post_export_audit(self) -> None:
        _write_clean_portable_game(self.proj_wx)
        with mock.patch("gas.engines.portable2d.target_probe._probe_ide", return_value={"installed": False, "path": "/Applications/wechatwebdevtools.app", "cliPath": None, "cliAvailable": False, "version": None}):
            resp = self.client.post(
                "/api/stage3/minigame/export",
                json={"project_id": self.wx_id},
            )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["ok"])
        self.assertTrue(data["export"]["ok"])
        self.assertTrue(data["audit"]["ok"])
        self.assertEqual(data["audit"]["auditSource"], "exported_bundle")
        self.assertEqual(data["audit"]["platform"], "mini_wx")
        self.assertTrue(data["audit"]["devtools"]["layoutOk"])
        _assert_no_abs_paths(self, data, self.proj_wx)

    def test_post_export_failure_returns_honest_blockers(self) -> None:
        src = self.proj_wx / "src"
        src.mkdir(parents=True, exist_ok=True)
        # Direct DOM usage should fail portability scan
        (src / "main.js").write_text(
            "export function bootGame(port) {\n"
            '  const el = document.getElementById("root");\n'
            '  port.log("info", String(el));\n'
            "}\n",
            encoding="utf-8",
        )
        resp = self.client.post(
            "/api/stage3/minigame/export",
            json={"project_id": self.wx_id, "platform": "mini_wx"},
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertFalse(data["ok"])
        self.assertIn("error", data)
        self.assertGreater(len(data["blockers"]), 0)
        self.assertIn("audit", data)
        self.assertFalse(data["audit"]["compatibility"]["portable"])
        _assert_no_abs_paths(self, data, self.proj_wx)


if __name__ == "__main__":
    unittest.main()
