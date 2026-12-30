"""Wave 2 W2-G3 regression tests for desktop.py, Electron shell, launchers, and CSS drag/tokens."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from gas import desktop  # noqa: E402


class _FakeServer:
    def __init__(self, started: bool = False) -> None:
        self.started = started
        self.should_exit = False


class TestW2G3DesktopLifecycle(unittest.TestCase):
    def test_rotate_log_if_needed_rotates_oversized_log(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            log_path = Path(td) / "desktop.log"
            log_path.write_bytes(b"a" * 1024)
            self.assertFalse(desktop._rotate_log_if_needed(log_path, max_bytes=2048))
            self.assertTrue(log_path.is_file())
            self.assertFalse((Path(td) / "desktop.log.1").exists())

            log_path.write_bytes(b"b" * 2048)
            self.assertTrue(desktop._rotate_log_if_needed(log_path, max_bytes=2048))
            self.assertFalse(log_path.exists())
            backup = Path(td) / "desktop.log.1"
            self.assertTrue(backup.is_file())
            self.assertEqual(backup.stat().st_size, 2048)

    @unittest.skipUnless(sys.platform == "win32", "Windows-only ctypes typing check")
    def test_win_user32_and_kernel32_ctypes_signatures(self) -> None:
        u32 = desktop._win_user32()
        self.assertIsNotNone(u32)
        self.assertIsNotNone(u32.ShowWindow.argtypes)
        self.assertEqual(len(u32.ShowWindow.argtypes), 2)
        self.assertIsNotNone(u32.SetForegroundWindow.argtypes)
        self.assertEqual(len(u32.SetForegroundWindow.argtypes), 1)
        self.assertIsNotNone(u32.FindWindowW.argtypes)
        self.assertEqual(len(u32.FindWindowW.argtypes), 2)

        k32 = desktop._win_kernel32()
        self.assertIsNotNone(k32)
        self.assertEqual(len(k32.CreateMutexW.argtypes), 3)
        self.assertEqual(len(k32.CloseHandle.argtypes), 1)

    def test_single_instance_lock_blocks_second_holder_until_released(self) -> None:
        unique_name = f"Local\\GameCraft_UnitTest_Lock_{os.getpid()}_{time.time_ns()}"
        with tempfile.TemporaryDirectory() as td:
            lock_dir = Path(td)
            first = desktop._acquire_single_instance_lock(lock_dir=lock_dir, mutex_name=unique_name)
            self.assertIsNotNone(first)
            try:
                second = desktop._acquire_single_instance_lock(lock_dir=lock_dir, mutex_name=unique_name)
                self.assertIsNone(second, "Second acquisition must fail while first instance holds lock")
            finally:
                desktop._release_single_instance_lock(first)

            third = desktop._acquire_single_instance_lock(lock_dir=lock_dir, mutex_name=unique_name)
            self.assertIsNotNone(third, "Lock must be re-acquirable after release")
            desktop._release_single_instance_lock(third)

    def test_write_and_cleanup_server_info_pid_scoped(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "server.json"
            desktop._write_server_info(47899, 12345, path=target)
            self.assertTrue(target.is_file())
            payload = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(payload["port"], 47899)
            self.assertEqual(payload["pid"], 12345)
            self.assertEqual(payload["url"], "http://127.0.0.1:47899")
            self.assertTrue(payload["token"])

            # Different PID must not delete current owner's server.json
            desktop._cleanup_server_info(99999, path=target)
            self.assertTrue(target.is_file())

            # Matching PID deletes server.json cleanly
            desktop._cleanup_server_info(12345, path=target)
            self.assertFalse(target.exists())

    def test_webview_start_failure_does_not_hang_windowed_build(self) -> None:
        fake_server = _FakeServer(started=True)
        stop_ev = threading.Event()
        fake_thread = threading.Thread(target=lambda: stop_ev.wait(5.0), daemon=True)
        fake_thread.start()
        t0 = time.monotonic()
        try:
            kept = desktop._handle_webview_start_failure(
                url="http://127.0.0.1:47890/",
                server=fake_server,
                server_thread=fake_thread,
                interactive=False,
            )
            elapsed = time.monotonic() - t0
            self.assertFalse(kept)
            self.assertTrue(fake_server.should_exit)
            self.assertLess(elapsed, 0.5, "Non-interactive WebView failure must not block in t.join()")
        finally:
            stop_ev.set()
            fake_thread.join(timeout=1.0)

    def test_desktop_source_hardening_invariants(self) -> None:
        src = (REPO_ROOT / "backend" / "gas" / "desktop.py").read_text(encoding="utf-8")
        self.assertIn("_SWP_ASYNCWINDOWPOS = 0x4000", src)
        self.assertIn("splash = (not args.browser) and not server.started", src)
        self.assertIn("set_shutdown_hook(_request_graceful_shutdown)", src)
        self.assertIn("_mac_mouse_monitor_installed", src)


class TestW2G3ElectronAndLaunchers(unittest.TestCase):
    def test_electron_js_syntax_and_contracts(self) -> None:
        preload_path = REPO_ROOT / "electron" / "preload.js"
        main_path = REPO_ROOT / "electron" / "main.js"
        preload = preload_path.read_text(encoding="utf-8")
        main_js = main_path.read_text(encoding="utf-8")

        # Preload must expose platform & desktop flags for macOS unified titlebar + App.tsx
        self.assertIn("get_platform:", preload)
        self.assertIn("is_desktop:", preload)

        # Main must send auth token, support dynamic port via server.json, preventDefault before-quit,
        # prefer explicit GAMECRAFT_REPO_ROOT over installed exe, and kill process tree on Windows.
        self.assertIn("X-GameCraft-Token", main_js)
        self.assertIn("readServerInfo", main_js)
        self.assertIn("getBackendUrl()", main_js)
        self.assertIn("event.preventDefault()", main_js)
        self.assertIn("hasExplicitRepoRoot", main_js)
        self.assertIn("taskkill", main_js)

        node_bin = shutil.which("node")
        if node_bin:
            for js_file in (preload_path, main_path):
                proc = subprocess.run(
                    [node_bin, "--check", str(js_file)],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(proc.returncode, 0, f"node --check failed for {js_file}: {proc.stderr}")

    def test_launchers_and_mac_pack_script(self) -> None:
        start_cmd = (REPO_ROOT / "start.cmd").read_text(encoding="utf-8")
        self.assertIn("gamecraft_entry.py", start_cmd)

        mac_cmd = (REPO_ROOT / "macos" / "启动单窗一体版_Mac.command").read_text(encoding="utf-8")
        self.assertIn("/opt/homebrew/bin", mac_cmd)
        self.assertIn('if [ -d "$SCRIPT_DIR/electron" ]; then', mac_cmd)

        pack_py = (REPO_ROOT / "macos" / "pack_mac_bundle.py").read_text(encoding="utf-8")
        self.assertIn("agent_runtime_policy.json", pack_py)

    def test_electron_frameless_drag_and_zero_undefined_css_tokens(self) -> None:
        styles_css = (REPO_ROOT / "frontend" / "src" / "styles.css").read_text(encoding="utf-8")
        self.assertIn("html.electron-shell .topbar", styles_css)

        bad_pattern = re.compile(r"var\(--(?:bg|line|panel|red|surface|surface-2|ink-1)\)")
        offenders: list[str] = []
        src_root = REPO_ROOT / "frontend" / "src"
        for fp in src_root.rglob("*"):
            if fp.suffix.lower() not in (".css", ".ts", ".tsx"):
                continue
            if "__tests__" in fp.parts:
                continue
            text = fp.read_text(encoding="utf-8")
            if bad_pattern.search(text):
                offenders.append(str(fp.relative_to(REPO_ROOT)))
        self.assertEqual(offenders, [], f"Undefined CSS tokens remain in: {offenders}")

        dist_index = REPO_ROOT / "frontend" / "dist" / "index.html"
        if dist_index.is_file():
            html = dist_index.read_text(encoding="utf-8")
            self.assertNotIn("three-core", html)
            self.assertNotIn("three-vendor", html)
            self.assertNotIn("CreatorWorkbenchPane", html)
            self.assertNotIn("creator-workbench", html)


if __name__ == "__main__":
    unittest.main()
