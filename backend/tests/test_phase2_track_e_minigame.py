"""Phase 2 Track E acceptance tests: strict ESM bootGame analysis, custom ports scanning,
reachable-only dual-platform mini-game exports, and read-only target probe (E-01 ~ E-03).
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from gas.agent.runtime import mini
from gas.engines.portable2d import (
    BROWSER_PORT_JS,
    TT_ADAPTER_VERSION,
    WX_ADAPTER_VERSION,
    export_minigame_project,
    inspect_minigame_target,
    inspect_portable_compatibility,
)


def _write(root: Path, rel: str, content: str | bytes) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        p.write_bytes(content)
    else:
        p.write_text(content, encoding="utf-8")
    return p


class TestPhase2TrackEMinigame(unittest.TestCase):
    # ------------------------------------------------------------------
    # E-01: Rigorous entrypoint & bootGame export analysis (no substring)
    # ------------------------------------------------------------------

    def test_e01_missing_entry_hard_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "src/game.js", "export const ok = true;\n")
            res = export_minigame_project(root, platform="mini_wx", project_id="P1")
            self.assertFalse(res["ok"])
            self.assertFalse(res["portableReady"])
            self.assertEqual(res["code"], "MISSING_ENTRY")
            self.assertEqual(res["verifiedLevel"], "none")
            self.assertFalse(res["runtimeVerified"])

    def test_e01_only_start_exported_rejected_in_check_and_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "src/main.js", "export function start() { return 1; }\n")
            chk = inspect_portable_compatibility(root)
            exp = export_minigame_project(root, platform="mini_wx", project_id="QA")
            for res in (chk, exp):
                self.assertFalse(res["ok"], res)
                self.assertFalse(res["portableReady"], res)
                self.assertEqual(res["code"], "MISSING_BOOT_EXPORT", res)
                self.assertNotEqual(res.get("verifiedLevel"), "static")

    def test_e01_comment_string_regex_bootGame_decoys_rejected(self) -> None:
        decoys = [
            "// export function bootGame(port) {}\nexport const x = 1;\n",
            "/* export function bootGame(port) {} */\nexport const x = 1;\n",
            'const fake = "export function bootGame(port) {}";\nexport const x = 1;\n',
            "const fake = `export function bootGame(port) {}`;\nexport const x = 1;\n",
            "const re = /export function bootGame\\(port\\)/;\nexport const x = 1;\n",
        ]
        for idx, code in enumerate(decoys):
            with self.subTest(decoy=idx), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                _write(root, "src/main.js", code)
                chk = inspect_portable_compatibility(root)
                exp = export_minigame_project(root, platform="mini_tt", project_id="QA")
                self.assertFalse(chk["ok"], (idx, chk))
                self.assertEqual(chk["code"], "MISSING_BOOT_EXPORT", (idx, chk))
                self.assertFalse(exp["ok"], (idx, exp))
                self.assertEqual(exp["code"], "MISSING_BOOT_EXPORT", (idx, exp))

    def test_e01_non_function_and_unstatic_boot_exports_rejected(self) -> None:
        cases = [
            ("export const bootGame = 42;\n", "INVALID_BOOT_EXPORT"),
            ("export let bootGame = { run() {} };\n", "INVALID_BOOT_EXPORT"),
            ("export var bootGame = null;\n", "INVALID_BOOT_EXPORT"),
            ('export const bootGame = "not-a-fn";\n', "INVALID_BOOT_EXPORT"),
            ("export class bootGame {}\n", "INVALID_BOOT_EXPORT"),
            ("const v = 99;\nexport { v as bootGame };\n", "INVALID_BOOT_EXPORT"),
            ("export const bootGame = makeBoot();\n", "INVALID_BOOT_EXPORT"),
            ("export default { notAFunction: true };\n", "INVALID_BOOT_EXPORT"),
            ("export default function bootGame(port) { return port; }\n", "MISSING_BOOT_EXPORT"),
        ]
        for code, expected_code in cases:
            with self.subTest(code=code.strip()), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                _write(root, "src/main.js", code)
                chk = inspect_portable_compatibility(root)
                exp = export_minigame_project(root, platform="mini_wx", project_id="QA")
                self.assertFalse(chk["ok"], (code, chk))
                self.assertFalse(chk["portableReady"], (code, chk))
                self.assertEqual(chk["code"], expected_code, (code, chk))
                self.assertFalse(exp["ok"], (code, exp))
                self.assertEqual(exp["code"], expected_code, (code, exp))

    def test_e01_valid_boot_export_forms_accepted(self) -> None:
        cases = [
            {"src/main.js": "export function bootGame(port) { return port; }\n"},
            {"src/main.js": "export async function bootGame(port) { return port; }\n"},
            {"src/main.js": "export const bootGame = (port) => ({ port });\n"},
            {"src/main.js": "export const bootGame = port => port;\n"},
            {"src/main.js": "const init = (port) => port;\nexport { init as bootGame };\n"},
            {
                "src/game.js": "export function createGame(port) { return port; }\n",
                "src/main.js": 'export { createGame as bootGame } from "./game.js";\n',
            },
            {
                "src/game.js": "export const bootGame = (port) => port;\n",
                "src/main.js": 'export * from "./game.js";\n',
            },
            {
                "src/game.js": "export function createGame(port) { return port; }\n",
                "src/main.js": 'import { createGame } from "./game.js";\nexport const bootGame = createGame;\n',
            },
            # Ternary inside default param must NOT trigger false TS detection
            {"src/main.js": "export function bootGame(port, flag = true ? 1 : 2) { return { port, flag }; }\n"},
        ]
        for idx, files in enumerate(cases):
            with self.subTest(case=idx), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                for rel, content in files.items():
                    _write(root, rel, content)
                chk = inspect_portable_compatibility(root)
                self.assertTrue(chk["ok"] and chk["portableReady"], (idx, chk))
                exp = export_minigame_project(root, platform="mini_wx", project_id="QA")
                self.assertTrue(exp["ok"], (idx, exp))
                self.assertEqual(exp["verifiedLevel"], "static_export")
                self.assertFalse(exp["runtimeVerified"])

    def test_e01_reexported_non_function_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "src/game.js", "export const createGame = { nope: true };\n")
            _write(root, "src/main.js", 'export { createGame as bootGame } from "./game.js";\n')
            chk = inspect_portable_compatibility(root)
            exp = export_minigame_project(root, platform="mini_wx")
            self.assertFalse(chk["ok"])
            self.assertEqual(chk["code"], "INVALID_BOOT_EXPORT")
            self.assertFalse(exp["ok"])
            self.assertEqual(exp["code"], "INVALID_BOOT_EXPORT")

    def test_e01_uncompiled_ts_and_tsx_rejected(self) -> None:
        cases = [
            {"src/main.ts": "export function bootGame(port: unknown): void {}\n"},
            {
                "src/main.js": 'import { x } from "./helper.ts";\nexport function bootGame(port) { return x; }\n',
                "src/helper.ts": "export const x: number = 1;\n",
            },
            {
                "src/main.js": "export function bootGame(port: any): void {}\n",
            },
            {
                "src/main.js": "interface GameCfg { fps: number; }\nexport function bootGame(port) { return port; }\n",
            },
            {
                "src/main.js": "export const CFG = { fps: 60 } as const;\nexport function bootGame(port) { return CFG; }\n",
            },
            {
                "src/main.js": 'import { View } from "./view.jsx";\nexport function bootGame(port) { return View; }\n',
                "src/view.jsx": "export const View = () => null;\n",
            },
        ]
        for idx, files in enumerate(cases):
            with self.subTest(ts_case=idx), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                for rel, content in files.items():
                    _write(root, rel, content)
                chk = inspect_portable_compatibility(root)
                exp = export_minigame_project(root, platform="mini_wx")
                self.assertFalse(chk["ok"], (idx, chk))
                self.assertEqual(chk["code"], "UNCOMPILED_TS", (idx, chk))
                self.assertFalse(exp["ok"], (idx, exp))
                self.assertEqual(exp["code"], "UNCOMPILED_TS", (idx, exp))

    def test_e01_missing_local_asset_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(
                root,
                "src/main.js",
                'export function bootGame(port) { const img = { src: "" }; img.src = "./assets/缺失图标.png"; return img; }\n',
            )
            chk = inspect_portable_compatibility(root)
            exp = export_minigame_project(root, platform="mini_tt")
            self.assertFalse(chk["ok"])
            self.assertEqual(chk["code"], "MISSING_ASSET")
            self.assertFalse(exp["ok"])
            self.assertEqual(exp["code"], "MISSING_ASSET")

    # ------------------------------------------------------------------
    # E-02: Custom ports scan, blockers, reachable-only copy, dual targets
    # ------------------------------------------------------------------

    def test_e02_custom_ports_window_blocker_caught_and_export_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(
                root,
                "src/main.js",
                "import { size } from './ports/controls.js';\nexport function bootGame(port) { return size(); }\n",
            )
            _write(root, "src/ports/controls.js", "export function size() { return window.innerWidth; }\n")
            _write(root, "src/not-used.txt", "fixture-unused")

            scan = inspect_portable_compatibility(root)
            self.assertGreaterEqual(scan["scannedFiles"], 2)
            self.assertFalse(scan["portableReady"])
            self.assertGreaterEqual(scan["blockerCount"], 1)
            b = scan["blockers"][0]
            self.assertEqual(b["path"], "src/ports/controls.js")
            self.assertEqual(b["line"], 1)
            self.assertTrue(b["reason"])
            self.assertTrue(b["target"])
            self.assertTrue(b["suggestion"])

            exp = export_minigame_project(root, platform="mini_tt", project_id="QA")
            self.assertFalse(exp["ok"])
            self.assertEqual(exp["code"], "BUILD_FAILED")

    def test_e02_custom_ports_dom_storage_dynamic_import_unknown_sdk_caught(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(
                root,
                "src/main.js",
                'import { adapt } from "./ports/custom.js";\nexport function bootGame(port) { return adapt(); }\n',
            )
            _write(
                root,
                "src/ports/custom.js",
                'import sdk from "mystery-vendor-sdk";\n'
                "export function adapt(name) {\n"
                '  document.querySelector("#x");\n'
                '  localStorage.setItem("k", "v");\n'
                "  wx.createCanvas();\n"
                "  return import(`./mods/${name}.js`);\n"
                "}\n",
            )
            scan = inspect_portable_compatibility(root, platform="mini_tt")
            self.assertFalse(scan["portableReady"])
            reasons = {b["reason"] for b in scan["blockers"]}
            self.assertIn("UNKNOWN_SDK", reasons)
            self.assertIn("DOM_API", reasons)
            self.assertIn("BROWSER_STORAGE", reasons)
            self.assertIn("DYNAMIC_IMPORT", reasons)
            self.assertIn("PLATFORM_SDK_MISMATCH", reasons)
            for b in scan["blockers"]:
                self.assertEqual(b["path"], "src/ports/custom.js")
                self.assertGreater(b["line"], 0)
                self.assertTrue(b["reason"])
                self.assertTrue(b["target"])

    def test_e02_only_reachable_and_declared_assets_copied_no_unused_or_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "src/ports/browserPort.js", BROWSER_PORT_JS)
            _write(root, "src/ports/input.js", "export const deadzone = 0.15;\n")
            _write(root, "src/core/engine.js", 'export function tick() { return fetch("./assets/关卡配置.json"); }\n')
            _write(root, "src/core/assets/关卡配置.json", json.dumps({"level": 1}, ensure_ascii=False))
            _write(root, "src/main.js", 'import { deadzone } from "./ports/input.js";\nimport { tick } from "./core/engine.js";\nexport function bootGame(port) { return { deadzone, tick }; }\n')
            _write(root, "assets/角色图标.png", b"\x89PNG\r\n\x1a\nfake")
            _write(root, "gamecraft.assets.json", json.dumps({"assets": ["assets/角色图标.png"]}, ensure_ascii=False))

            # Unrelated / sensitive files that MUST NEVER be copied
            _write(root, "src/not-used.txt", "unused note")
            _write(root, "src/unused_module.js", "export const unused = true;\n")
            _write(root, "src/notes.md", "# private notes")
            _write(root, "src/.env", "SECRET=123")
            _write(root, "src/debug.log", "log line")
            _write(root, "src/private.key", "KEY")
            _write(root, ".gamecraft/internal.sqlite3", b"sqlite")

            wx = export_minigame_project(root, platform="mini_wx", project_id="DUAL")
            tt = export_minigame_project(root, platform="mini_tt", project_id="DUAL")
            self.assertTrue(wx["ok"], wx)
            self.assertTrue(tt["ok"], tt)

            # Shared coreRevision, independent target metadata & digests
            self.assertEqual(wx["coreRevision"], tt["coreRevision"])
            self.assertNotEqual(wx["targetBuildId"], tt["targetBuildId"])
            self.assertEqual(wx["adapterVersion"], WX_ADAPTER_VERSION)
            self.assertEqual(tt["adapterVersion"], TT_ADAPTER_VERSION)
            self.assertNotEqual(wx["adapterVersion"], tt["adapterVersion"])
            self.assertNotEqual(wx["configDigest"], tt["configDigest"])
            self.assertNotEqual(wx["artifactDigest"], tt["artifactDigest"])
            self.assertEqual(wx["verifiedLevel"], "static_export")
            self.assertFalse(wx["runtimeVerified"])
            self.assertEqual(wx["simulator"], "not_run")
            self.assertEqual(wx["device"], "not_run")
            self.assertEqual(wx["coverage"]["customPorts"], 1)
            self.assertEqual(wx["coverage"]["assetsCopied"], 2)
            self.assertGreaterEqual(wx["coverage"]["skippedUnreachable"], 4)

            wx_dir = Path(wx["exportDir"])
            tt_dir = Path(tt["exportDir"])
            # Reachable & declared files present (including Chinese paths)
            self.assertTrue((wx_dir / "src/ports/input.js").is_file())
            self.assertTrue((wx_dir / "src/core/assets/关卡配置.json").is_file())
            self.assertTrue((wx_dir / "assets/角色图标.png").is_file())
            self.assertTrue((wx_dir / "src/ports/wxPort.js").is_file())
            self.assertFalse((wx_dir / "src/ports/ttPort.js").exists())
            self.assertFalse((wx_dir / "src/ports/browserPort.js").exists())
            self.assertTrue((tt_dir / "src/ports/ttPort.js").is_file())
            self.assertFalse((tt_dir / "src/ports/wxPort.js").exists())
            self.assertFalse((tt_dir / "src/ports/browserPort.js").exists())

            # Unrelated / sensitive files MUST NOT be copied
            for forbidden in (
                "src/not-used.txt",
                "src/unused_module.js",
                "src/notes.md",
                "src/.env",
                "src/debug.log",
                "src/private.key",
                ".gamecraft/internal.sqlite3",
            ):
                self.assertFalse((wx_dir / forbidden).exists(), f"leaked {forbidden} to wx")
                self.assertFalse((tt_dir / forbidden).exists(), f"leaked {forbidden} to tt")

            # Manifest written and sanitized config has no token keys
            wx_manifest = json.loads((wx_dir / "gamecraft.manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(wx_manifest["artifactDigest"], wx["artifactDigest"])
            self.assertEqual(wx_manifest["coreRevision"], wx["coreRevision"])
            self.assertEqual(wx_manifest["verifiedLevel"], "static_export")
            self.assertFalse(wx_manifest["runtimeVerified"])
            wx_cfg = json.loads((wx_dir / "project.config.json").read_text(encoding="utf-8"))
            self.assertNotIn("token", wx_cfg)
            self.assertNotIn("secret", wx_cfg)

            # Updating platform-specific appId changes configDigest & artifactDigest without changing coreRevision
            wx2 = export_minigame_project(root, platform="mini_wx", project_id="DUAL", app_id="wx1234567890")
            self.assertTrue(wx2["ok"])
            self.assertEqual(wx2["coreRevision"], wx["coreRevision"])
            self.assertNotEqual(wx2["configDigest"], wx["configDigest"])
            self.assertNotEqual(wx2["artifactDigest"], wx["artifactDigest"])

    def test_e02_explicitly_referenced_secret_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "src/.env", "API_KEY=secret")
            _write(root, "src/main.js", 'export function bootGame(port) { return fetch("./.env"); }\n')
            exp = export_minigame_project(root, platform="mini_wx")
            self.assertFalse(exp["ok"])
            self.assertEqual(exp["code"], "UNSUPPORTED_PROFILE")

    # ------------------------------------------------------------------
    # E-03: Read-only platform target probe (mini.inspect_target)
    # ------------------------------------------------------------------

    def test_e03_inspect_target_missing_ide_and_device_honesty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "src/main.js", "export function bootGame(port) { return port; }\n")
            missing_dir = root / "nonexistent_ide_dir"
            with mock.patch.dict(
                os.environ,
                {
                    "GAMECRAFT_WX_DEVTOOLS_PATH": str(missing_dir),
                    "GAMECRAFT_TT_DEVTOOLS_PATH": str(missing_dir),
                },
            ), mock.patch("gas.engines.portable2d.target_probe._candidate_ide_paths", return_value=[(missing_dir, missing_dir / "cli.bat")]):
                res = inspect_minigame_target(root, platform="mini_wx")
            self.assertTrue(res["ok"])
            self.assertEqual(res["status"], "blocked")
            self.assertEqual(res["reason"], "MISSING_IDE")
            self.assertIn("MISSING_IDE", res["reasons"])
            self.assertIn("PLATFORM_CONFIG_REQUIRED", res["reasons"])
            self.assertIn("DEVICE_REQUIRED", res["reasons"])
            self.assertFalse(res["ide"]["installed"])
            self.assertFalse(res["runtimeVerified"])
            self.assertEqual(res["verifiedLevel"], "none")
            self.assertEqual(res["sideEffects"], "none")

    def test_e03_inspect_target_with_fake_ide_and_subdir_layout_still_requires_device(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_ide = root / "fake_wx_ide"
            _write(fake_ide, "package.json", json.dumps({"version": "1.06.250"}))
            _write(fake_ide, "cli.bat", "@echo off\n")
            _write(root, "project.config.json", json.dumps({"appid": "wx9999999999", "compileType": "game", "minigameRoot": "dist_wx"}))
            _write(root, "dist_wx/game.json", json.dumps({"deviceOrientation": "landscape"}))
            _write(root, "dist_wx/game.js", "console.log('hi');\n")

            with mock.patch("gas.engines.portable2d.target_probe._candidate_ide_paths", return_value=[(fake_ide, fake_ide / "cli.bat")]):
                res = inspect_minigame_target(root, platform="mini_wx")
            self.assertTrue(res["ok"])
            self.assertEqual(res["status"], "blocked")
            self.assertEqual(res["reason"], "DEVICE_REQUIRED")
            self.assertTrue(res["ide"]["installed"])
            self.assertEqual(res["ide"]["version"], "1.06.250")
            self.assertTrue(res["ide"]["cliAvailable"])
            self.assertTrue(res["layout"]["valid"])
            self.assertEqual(res["layout"]["layoutKind"], "subdir")
            self.assertTrue(res["account"]["appIdConfigured"])
            self.assertEqual(res["account"]["status"], "configured_unverified")
            self.assertFalse(res["runtimeVerified"])
            self.assertEqual(res["verifiedLevel"], "none")

    def test_e03_inspect_target_rejects_bad_platform_and_out_of_scope_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as other:
            bad = inspect_minigame_target(tmp, platform="roblox")
            self.assertFalse(bad["ok"])
            self.assertEqual(bad["code"], "UNSUPPORTED_PROFILE")

            oos = inspect_minigame_target(tmp, platform="mini_tt", export_dir=other)
            self.assertTrue(oos["ok"])
            self.assertEqual(oos["status"], "blocked")
            self.assertFalse(oos["layout"]["valid"])
            self.assertEqual(oos["layout"]["layoutKind"], "out_of_scope")

    def test_e03_mini_runtime_invoke_contracts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "src/main.js", "export function bootGame(port) { return port; }\n")
            ctx = {"projectId": "proj_e", "projectRoot": str(root), "engineKind": "web"}

            # Missing scope fails closed
            no_scope = asyncio.run(mini.invoke(None, "mini.inspect_target", {"platform": "mini_wx"}, {}))
            self.assertFalse(no_scope["ok"])
            self.assertEqual(no_scope["code"], "SCOPE_CHANGED")

            chk = asyncio.run(mini.invoke(None, "mini.check_portable", {"platform": "mini_wx"}, ctx))
            self.assertTrue(chk["ok"])
            self.assertTrue(chk["verified"])
            self.assertEqual(chk["status"], "static_clean")

            exp = asyncio.run(mini.invoke(None, "mini.export", {"platform": "mini_wx"}, ctx))
            self.assertTrue(exp["ok"])
            self.assertTrue(exp["mutated"])
            self.assertFalse(exp["verified"])  # static export != runtime verified
            self.assertEqual(exp["status"], "static_export")
            self.assertEqual(exp["data"]["verifiedLevel"], "static_export")
            self.assertFalse(exp["data"]["runtimeVerified"])

            probe = asyncio.run(mini.invoke(None, "mini.inspect_target", {"platform": "mini_wx", "exportDir": exp["exportDir"]}, ctx))
            self.assertTrue(probe["ok"])
            self.assertFalse(probe["mutated"])
            self.assertFalse(probe["verified"])
            self.assertEqual(probe["status"], "blocked")
            self.assertIn("DEVICE_REQUIRED", probe["reasons"])


if __name__ == "__main__":
    unittest.main()
