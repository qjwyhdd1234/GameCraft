"""Wave 3 engine regressions. All projects and bridge handles are isolated."""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from mcp.types import TextContent
from PIL import Image

from gas.agent.runtime import authz, godot4, project, tools
from gas.engines import platforms, viewport_stream
from gas.engines.adapters import EngineRegistry
from gas.engines.adapters.capability_manifest import manifests_from_runtime_ctx
from gas.engines.adapters.roblox import RobloxEngineAdapter
from gas.engines.godot4 import cli_runner
from gas.engines.multi_engine_adapter import MultiEngineCommandRouter, RobloxMoveAdapter
from gas.engines.sprite2d import atlas, mcp_ingest
from gas.engines.studio_bridge import decode_text_result

SCENE = '[gd_scene format=3]\n[node name="Root" type="Node2D"]\n'


class TestEngineHonesty(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "game"
        self.root.mkdir()
        self.data = self.root.parent / "data"
        self.ctx = dict(projectId="p", sessionId="s", runId="r", engineKind="godot",
                        root=self.root, dataDir=self.data, context_ok=lambda: True)

    async def test_unsupported_and_failed_checks_never_pass(self):
        for kind in ("web", "mini_wx", "mini_tt", "godot"):
            with self.subTest(kind=kind):
                adapter = platforms.get_platform_adapter(kind)
                self.assertFalse((await adapter.check_scripts(self.root))["passed"])
                with patch.object(platforms, "check_project_models", side_effect=TimeoutError("timeout")):
                    self.assertFalse((await adapter.check_model(self.root))["passed"])
                self.assertFalse((await adapter.check_ui(None, self.root))["passed"])
                self.assertFalse((await adapter.check_security(None, self.root))["passed"])
        with patch("gas.engines.godot4.lint_godot_project_static", side_effect=TimeoutError("timeout")):
            self.assertFalse((await adapter.check_scripts(self.root))["passed"])

    def test_blender_errors_block_fast_pass_in_single_and_batch(self):
        model = self.root / "demo.glb"
        model.touch()
        for failure in ({"ok": False, "error": "missing"}, TimeoutError("timeout"),
                        {"ok": True, "report": {}}, {"ok": True, "report": {"pass": False}}):
            for path in ("", model.name):
                fast = dict(ok=True, path=model.name, passed=True, issues=[], summary="通过")
                with (self.subTest(failure=failure, path=path),
                      patch.object(platforms, "check_model_preflight", return_value=fast),
                      patch("gas.engines.blender_runner.run_blender_mesh_qa", side_effect=[failure])):
                    result = platforms.check_project_models(self.root, rel_path=path, deep_audit=True)
                    self.assertFalse(result["passed"])
                    self.assertEqual(result["failedCount"], 1)
                    self.assertGreater(result["errorCount"], 0)
                    json.dumps(result)

    async def test_missing_corrupt_and_non_utf8_scenes(self):
        for raw, code in ((None, "NOT_FOUND"), (b"garbage", "INVALID_SCENE"),
                          ((SCENE + '[node name="Child"').encode(), "INVALID_SCENE"),
                          ((SCENE + "position = Vector2(12,").encode(), "INVALID_SCENE"),
                          ((SCENE + "position = Vector2(12, 8]").encode(), "INVALID_SCENE"),
                          ((SCENE + 'text = "unfinished').encode(), "INVALID_SCENE"),
                          ((SCENE + "\0").encode(), "INVALID_SCENE"),
                          (b"[gd_scene format=3]\n[node", "INVALID_SCENE"), (b"\xff", "INVALID_SCENE")):
            if raw is not None:
                (self.root / "bad.tscn").write_bytes(raw)
            result = await godot4.invoke(None, "godot.read_scene", {"path": "bad.tscn"}, self.ctx)
            self.assertFalse(result["ok"] or result["verified"])
            self.assertEqual(result["code"], code)
        scene = SCENE.replace('type="Node2D"', 'type="Node2D" groups=["a", "b"]')
        (self.root / "groups.tscn").write_text(scene + 'text = "line 1\nline 2 [)"\n')
        result = await godot4.invoke(None, "godot.read_scene", {"path": "groups.tscn"}, self.ctx)
        self.assertTrue(result["verified"], result)
        self.assertEqual(result["data"]["nodes"][0]["properties"]["text"], '"line 1\nline 2 [)"')

    async def test_headless_off_loop_and_unavailable_is_not_verified(self):
        threads = []

        def check(root):
            threads.append(threading.get_ident())
            return {"ok": False, "cliRan": True, "exitCode": 7,
                    "diagnostics": [{"severity": "error", "message": "bad syntax"}]}

        with patch.object(godot4, "run_godot4_headless_check", side_effect=check):
            result = await godot4.invoke(None, "godot.verify", {}, self.ctx)
        self.assertNotEqual(threads[0], threading.get_ident())
        self.assertFalse(result["verified"] or result["ok"])
        self.assertEqual(result["exitCode"], 7)
        self.assertIn("bad syntax", result["error"])
        with patch.object(godot4, "run_godot4_headless_check", return_value={"ok": True, "cliRan": False}):
            self.assertFalse((await godot4.invoke(None, "godot.verify", {}, self.ctx))["verified"])
        self.assertFalse((await godot4.invoke(None, "godot.verify", {"headless": False}, self.ctx))["ok"])
        (self.root / "project.godot").write_text('[application]\nconfig/name="test"\n')
        self.assertTrue((await godot4.invoke(None, "godot.verify", {"headless": False}, self.ctx))["verified"])

    def test_cli_encoding_credentials_and_raw_failure(self):
        version = subprocess.CompletedProcess([], 0, "4.3.stable", "")
        failed = subprocess.CompletedProcess([], 9, "", "异常退出")
        with (patch.dict(os.environ, {"OPENAI_API_KEY": "secret", "GODOT_API_KEY": "secret",
                                      "GODOT_SILENCE_ROOT_WARNING": "1"}),
              patch.object(cli_runner.subprocess, "run", side_effect=[version, failed]) as run):
            result = cli_runner.run_godot4_headless_check(self.root, explicit_bin=sys.executable)
        self.assertEqual(run.call_count, 2)
        for call in run.call_args_list:
            kw = call.kwargs
            self.assertEqual((kw["encoding"], kw["errors"]), ("utf-8", "replace"))
            self.assertNotIn("secret", kw["env"].values())
            self.assertEqual(kw["env"]["GODOT_SILENCE_ROOT_WARNING"], "1")
            self.assertIn("PATH", kw["env"])
        self.assertFalse(result["ok"])
        self.assertEqual(result["exitCode"], 9)
        self.assertIn("异常退出", result["diagnostics"][0]["message"])

    async def test_read_only_catalog_and_scoped_project_creation(self):
        for flags in (dict(mode="ask"), dict(previewOnly=True), dict(readOnly=True)):
            ctx = dict(self.ctx, **flags)
            visible = {n for n in tools.registry(ctx) if n.startswith("godot.")}
            self.assertEqual(visible, {"godot.inspect", "godot.read_scene"})
            for name in visible:
                self.assertEqual(authz.operation_effect(name), "read")
            for name in godot4.SCHEMAS:
                self.assertEqual(authz.authorize_operation(ctx, name, {})["allowed"], name in visible)
            self.assertFalse(authz.authorize_operation(ctx, "project.create", {})["allowed"])
        self.assertFalse(authz.authorize_operation(self.ctx, "web.initialize", {})["allowed"])
        self.assertEqual(tools.READS, authz.READS)
        for ext, body in ((".gd", "extends Node\n"), (".tscn", SCENE), (".tres", "[gd_resource format=3]\n")):
            self.assertNotIn(ext, project.create_extensions({"engineKind": "web"}))
            path = "demo" + ext
            r = await project.invoke(None, "project.create", dict(path=path, content=body), dict(self.ctx, callId=path))
            self.assertTrue(r["verified"], r)
            self.assertEqual((self.root / path).read_text(), body)

    def test_bridge_envelopes_and_status(self):
        marker = 'log @@GAS_JSON@@{"ok":true,"name":"树"}@@END_GAS_JSON@@ done'
        for key in ("result", "output", "return_value", "stdout"):
            for ok in (True, False):
                outer = {"ok": ok, key: marker}
                text = json.dumps(outer)
                res = SimpleNamespace(content=[TextContent(type="text", text=text)])
                want = {"ok": True, "name": "树"} if ok else outer
                self.assertEqual(decode_text_result(res), want)
                self.assertEqual(RobloxMoveAdapter._parse_bridge_result(outer), want)
        for live in (True, False):
            bridge = SimpleNamespace(has_live_connection=lambda: live)
            status = RobloxEngineAdapter(bridge).detect_status()
            self.assertEqual(status["connected"], live)
            self.assertEqual(status["ready"], live)

    async def test_explicit_scene_binding_and_fixture_isolation(self):
        router = MultiEngineCommandRouter(self.data)
        self.assertEqual(await router.list_scene_objects("godot"), [])
        self.assertFalse(self.data.exists())
        scene = self.root / "level.tscn"
        scene.write_text(SCENE)
        MultiEngineCommandRouter(self.data, godot_scene_path=scene)
        restored = MultiEngineCommandRouter(self.data)
        self.assertEqual(restored.godot.scene_path, scene)
        self.assertTrue(EngineRegistry(data_dir=self.data).voice_capabilities_catalog()["manifests"]["godot"]["ready"])
        self.assertTrue(manifests_from_runtime_ctx(self.ctx, available_tools=set())[0]["ready"])
        self.assertNotEqual(restored.reset_godot_fixture(), scene)
        self.assertEqual(scene.read_text(), SCENE)

    def test_sprite_resource_path_and_late_cas_conflict(self):
        for name in ("res://icons/sheet.png", "icons\\sheet.png"):
            text = atlas.build_godot_spriteframes_tres(sheet_filename=name, frame_rects=[])
            self.assertIn('path="res://icons/sheet.png"', text)
        Image.new("RGBA", (12, 12), "red").save(self.root / "source.png")
        args = dict(project_root=self.root, project_id="p", data_dir=self.data, source_rel_path="source.png",
                    asset_id="hero", export_dir="assets/hero", export_godot=True, remove_background=False)
        first = mcp_ingest.process_external_image_to_sprite(**args)
        self.assertIn('path="res://assets/hero/sheet.png"', (self.root / "assets/hero/spriteframes.tres").read_text())
        original = mcp_ingest.audit_sprite_frames

        def race(*a, **kw):
            report = original(*a, **kw)
            store = mcp_ingest.Sprite2DAssetStore(self.data)
            rec = store.get_asset("hero")
            store.rollback_asset_version("hero", target_version_id=rec["versionId"],
                                         expected_current_version_id=rec["versionId"], project_id="p")
            return report

        with (patch.object(mcp_ingest, "audit_sprite_frames", side_effect=race),
              patch.object(mcp_ingest, "_publish_staged_files") as publish,
              self.assertRaisesRegex(ValueError, "版本冲突")):
            mcp_ingest.process_external_image_to_sprite(**args, expected_version_id=first["versionId"])
        publish.assert_not_called()

    def test_printwindow_unwinds_even_on_capture_and_cleanup_errors(self):
        for fault in ("capture", "delete", "restore"):
            events = []
            gui, ui, dc, mem, bmp = Mock(), Mock(), Mock(), Mock(), Mock()
            gui.IsIconic.return_value = False
            gui.GetWindowRect.return_value = (0, 0, 120, 120)
            ui.CreateDCFromHandle.return_value = dc
            dc.CreateCompatibleDC.return_value = mem
            ui.CreateBitmap.return_value = bmp

            def record(action):
                def run(*args):
                    events.append(action)
                    if action == fault:
                        raise RuntimeError(action)
                    return False
                return run

            mem.SelectObject.side_effect = lambda obj: "old" if obj is bmp else record("restore")()
            gui.DeleteObject.side_effect = record("delete")
            mem.DeleteDC.side_effect = record("mem")
            dc.Detach.side_effect = record("detach")
            gui.ReleaseDC.side_effect = record("release")
            manager = viewport_stream.ViewportStreamManager.__new__(viewport_stream.ViewportStreamManager)
            manager._lock = threading.Lock()
            manager._stop_event = threading.Event()
            api = SimpleNamespace(user32=SimpleNamespace(PrintWindow=record("capture")))
            with (patch.dict(sys.modules, win32gui=gui, win32ui=ui),
                  patch.object(viewport_stream.ctypes, "windll", api, create=True)):
                manager._run_win_printwindow_session(123)
            self.assertEqual(events, ["capture", "restore", "delete", "mem", "detach", "release"])
            self.assertEqual(mem.SelectObject.call_args.args, ("old",))
