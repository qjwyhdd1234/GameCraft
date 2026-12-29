"""W2 Web verification stability, lease isolation, bounded static streaming, and telemetry tests."""

from __future__ import annotations

import http.client
import json
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from gas.agent.runtime.telemetry import TurnTelemetry
from gas.engines.web import preview as web_preview


class _FakeProcess:
    def __init__(self, *, pid: int = 42424, exit_code: int | None = None, stderr_text: str = "") -> None:
        self.pid = pid
        self.returncode = exit_code
        self._exit_code = exit_code
        self._stderr_text = stderr_text
        self.terminated = False
        self.killed = False

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True
        if self.returncode is None:
            self.returncode = -15

    def kill(self) -> None:
        self.killed = True
        if self.returncode is None:
            self.returncode = -9

    def wait(self, timeout: float | None = None) -> int:
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


class TestW2WebVerificationIsolation(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_setup_failure_releases_lease_before_retry(self) -> None:
        args = dict(url="http://127.0.0.1:49100/index.html", project_id="setup_retry", timeout_seconds=2.0)
        with (
            patch.object(web_preview, "_find_chromium_binary", return_value="C:/fake/msedge.exe"),
            patch.object(web_preview.subprocess, "Popen") as launch,
        ):
            for owner, name in ((web_preview, "_pick_free_port"), (web_preview.tempfile, "mkdtemp")):
                with self.subTest(name=name), patch.object(owner, name, side_effect=OSError("setup unavailable")):
                    result = web_preview.verify_web_preview(**args)
                    self.assertFalse(result["ok"])
                    self.assertEqual(result["phase"], "setup")
                    self.assertEqual(result["cleanupStatus"], "clean")
                    self.assertEqual(web_preview.active_verification_leases(), 0)
            launch.assert_not_called()

    def test_01_browser_exits_early_returns_BROWSER_EXITED_EARLY_and_cleans_profile(self) -> None:
        created_profiles: list[Path] = []
        orig_mkdtemp = tempfile.mkdtemp

        def track_mkdtemp(*args, **kwargs):
            d = orig_mkdtemp(*args, **kwargs)
            created_profiles.append(Path(d))
            return d

        fake_proc = _FakeProcess(pid=51001, exit_code=0)
        with (
            patch.object(web_preview, "_find_chromium_binary", return_value="C:/fake/msedge.exe"),
            patch.object(web_preview.subprocess, "Popen", return_value=fake_proc),
            patch.object(web_preview.tempfile, "mkdtemp", side_effect=track_mkdtemp),
        ):
            res = web_preview.verify_web_preview(
                url="http://127.0.0.1:49100/index.html",
                project_id="proj_early",
                timeout_seconds=2.0,
            )

        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "BROWSER_EXITED_EARLY")
        self.assertEqual(res.get("browserExitCode"), 0)
        self.assertTrue(str(res.get("verificationId") or "").startswith("wv_"))
        self.assertTrue(str(res.get("leaseId") or "").startswith("wvl_"))
        self.assertEqual(res.get("cleanupStatus"), "clean")
        self.assertEqual(web_preview.active_verification_leases(), 0)
        self.assertTrue(created_profiles)
        for p in created_profiles:
            self.assertFalse(p.exists(), f"leaked profile dir {p}")

    def test_02_cdp_target_missing_returns_CDP_TARGET_MISSING_and_terminates_browser(self) -> None:
        fake_proc = _FakeProcess(pid=51002, exit_code=None)
        fake_opener = MagicMock()
        fake_opener.open.side_effect = OSError("connection refused")
        with (
            patch.object(web_preview, "_find_chromium_binary", return_value="C:/fake/msedge.exe"),
            patch.object(web_preview.subprocess, "Popen", return_value=fake_proc),
            patch.object(web_preview.urllib.request, "build_opener", return_value=fake_opener),
            patch.object(web_preview, "_terminate_process_tree", side_effect=lambda proc: proc.terminate()),
        ):
            res = web_preview.verify_web_preview(
                url="http://127.0.0.1:49101/index.html",
                project_id="proj_cdp_missing",
                timeout_seconds=0.35,
            )

        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "CDP_TARGET_MISSING")
        self.assertTrue(fake_proc.terminated or fake_proc.killed)
        self.assertEqual(res.get("cleanupStatus"), "clean")
        self.assertEqual(web_preview.active_verification_leases(), 0)

    def test_03_cancel_event_and_timeout_cleanup_without_leaking_lease(self) -> None:
        fake_proc = _FakeProcess(pid=51003, exit_code=None)
        cancel_ev = threading.Event()
        cancel_ev.set()
        with (
            patch.object(web_preview, "_find_chromium_binary", return_value="C:/fake/msedge.exe"),
            patch.object(web_preview.subprocess, "Popen", return_value=fake_proc),
            patch.object(web_preview, "_terminate_process_tree", side_effect=lambda proc: proc.terminate()),
        ):
            res = web_preview.verify_web_preview(
                url="http://127.0.0.1:49102/index.html",
                project_id="proj_cancel",
                timeout_seconds=3.0,
                cancel_event=cancel_ev,
            )
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "WEB_VERIFY_CANCELLED")
        self.assertEqual(res.get("cleanupStatus"), "clean")
        self.assertEqual(web_preview.active_verification_leases(), 0)

    def test_04_same_project_concurrent_verify_returns_WEB_VERIFY_BUSY_and_distinct_projects_isolate(self) -> None:
        entered = threading.Event()
        release = threading.Event()
        seen_profiles: list[str] = []
        seen_ports: list[int] = []

        def fake_popen(cmd, **kwargs):
            for arg in cmd:
                if isinstance(arg, str) and arg.startswith("--user-data-dir="):
                    seen_profiles.append(arg.split("=", 1)[1])
                if isinstance(arg, str) and arg.startswith("--remote-debugging-port="):
                    seen_ports.append(int(arg.split("=", 1)[1]))
            entered.set()
            release.wait(timeout=3.0)
            return _FakeProcess(pid=52000 + len(seen_ports), exit_code=0)

        results: dict[str, dict] = {}
        with (
            patch.object(web_preview, "_find_chromium_binary", return_value="C:/fake/msedge.exe"),
            patch.object(web_preview.subprocess, "Popen", side_effect=fake_popen),
        ):
            t1 = threading.Thread(
                target=lambda: results.__setitem__(
                    "p1_a",
                    web_preview.verify_web_preview(
                        url="http://127.0.0.1:49110/index.html",
                        project_id="proj_same",
                        timeout_seconds=2.0,
                    ),
                )
            )
            t1.start()
            self.assertTrue(entered.wait(timeout=2.0))

            # Second request for SAME project with busy_policy="reject" immediately gets WEB_VERIFY_BUSY
            busy_res = web_preview.verify_web_preview(
                url="http://127.0.0.1:49110/index.html",
                project_id="proj_same",
                timeout_seconds=2.0,
                busy_policy="reject",
            )
            self.assertFalse(busy_res["ok"])
            self.assertEqual(busy_res["code"], "WEB_VERIFY_BUSY")

            # Another project runs concurrently with its own isolated profile & debug port
            t2 = threading.Thread(
                target=lambda: results.__setitem__(
                    "p2",
                    web_preview.verify_web_preview(
                        url="http://127.0.0.1:49111/index.html",
                        project_id="proj_other",
                        timeout_seconds=2.0,
                    ),
                )
            )
            t2.start()
            time.sleep(0.15)
            release.set()
            t1.join(timeout=4.0)
            t2.join(timeout=4.0)

        self.assertEqual(len(seen_profiles), 2)
        self.assertNotEqual(seen_profiles[0], seen_profiles[1])
        self.assertNotEqual(seen_ports[0], seen_ports[1])
        self.assertNotEqual(results["p1_a"]["verificationId"], results["p2"]["verificationId"])
        self.assertEqual(web_preview.active_verification_leases(), 0)

    def test_05_static_server_enforces_size_limit_streams_bounded_and_handles_abrupt_disconnect(self) -> None:
        (self.root / "index.html").write_text("<!doctype html><html><body>ok</body></html>", encoding="utf-8")
        (self.root / "small.bin").write_bytes(b"A" * (128 * 1024))
        (self.root / "huge.bin").write_bytes(b"B" * (512 * 1024))

        url, srv = web_preview.start_ephemeral_preview(self.root, max_asset_bytes=256 * 1024)
        port = int(srv.server_address[1])
        try:
            # 1. Oversized asset rejected with 413 WEB_ASSET_TOO_LARGE without reading file into memory
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
            conn.request("GET", "/huge.bin")
            resp = conn.getresponse()
            body = json.loads(resp.read().decode("utf-8"))
            conn.close()
            self.assertEqual(resp.status, 413)
            self.assertEqual(body.get("code"), "WEB_ASSET_TOO_LARGE")

            # 2. Normal file streams completely and tracks resourceBytes
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
            conn.request("GET", "/small.bin")
            resp2 = conn.getresponse()
            data = resp2.read()
            conn.close()
            self.assertEqual(resp2.status, 200)
            self.assertEqual(len(data), 128 * 1024)
            self.assertGreaterEqual(int(getattr(srv, "bytes_served", 0)), 128 * 1024)

            # 3. Abrupt client disconnect mid-stream does not leak active request count
            raw_sock = socket.create_connection(("127.0.0.1", port), timeout=2.0)
            raw_sock.sendall(b"GET /small.bin HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
            raw_sock.recv(64)
            raw_sock.close()
            time.sleep(0.15)
        finally:
            web_preview.stop_ephemeral_preview(srv)

        self.assertEqual(web_preview.active_preview_requests(), 0)

    def test_06_telemetry_records_verification_fields_honestly(self) -> None:
        tel = TurnTelemetry(turn_id="t_w2", project_id="proj_w2", request_id="req_w2")
        tel.record_web_verification(
            verification_id="wv_fail1",
            result="none",
            error_code="BROWSER_EXITED_EARLY",
            browser_exit_code=0,
            cleanup_status="clean",
            browser_spawn_sec=0.31,
            cdp_discover_sec=0.14,
            ok=False,
        )
        s1 = tel.summary()
        self.assertTrue(s1["verificationAttempted"])
        self.assertEqual(s1["verificationId"], "wv_fail1")
        self.assertEqual(s1["verificationErrorCode"], "BROWSER_EXITED_EARLY")
        self.assertEqual(s1["browserExitCode"], 0)
        self.assertEqual(s1["cleanupStatus"], "clean")
        self.assertIsNone(s1["firstInteractionVerifiedMs"])

        tel.record_web_verification(
            verification_id="wv_ok2",
            result="interaction_verified",
            error_code=None,
            browser_exit_code=0,
            cleanup_status="clean",
            browser_spawn_sec=0.28,
            cdp_discover_sec=0.12,
            ok=True,
        )
        tel.mark_milestone("interaction_verified")
        s2 = tel.summary()
        self.assertTrue(s2["verificationAttempted"])
        self.assertEqual(s2["verificationId"], "wv_ok2")
        self.assertEqual(s2["verificationResult"], "interaction_verified")
        self.assertIsNone(s2["verificationErrorCode"])
        self.assertIsNotNone(s2["firstInteractionVerifiedMs"])

    def test_07_real_browser_10_consecutive_runs_zero_leak_and_causal_checks(self) -> None:
        if not web_preview._find_chromium_binary():
            self.skipTest("No local Chromium/Edge binary available")

        # Interactive game page
        game_dir = self.root / "game_ok"
        game_dir.mkdir()
        (game_dir / "index.html").write_text(
            """<!doctype html><html><body>
            <div id="pos">0</div>
            <script>
              let x = 0;
              window.__GAMECRAFT_WEB_STATE__ = () => ({ playerX: x });
              window.addEventListener('keydown', (e) => {
                if (e.key === 'ArrowRight') { x += 10; document.getElementById('pos').textContent = String(x); }
              });
            </script></body></html>""",
            encoding="utf-8",
        )
        # 1.1s passive timer page (must be rejected!)
        timer_dir = self.root / "game_passive"
        timer_dir.mkdir()
        (timer_dir / "index.html").write_text(
            """<!doctype html><html><body>
            <div id="score">0</div>
            <script>
              let s = 0;
              setInterval(() => { s += 1; document.getElementById('score').textContent = String(s); }, 1100);
            </script></body></html>""",
            encoding="utf-8",
        )

        url_ok, srv_ok = web_preview.start_ephemeral_preview(game_dir)
        url_passive, srv_passive = web_preview.start_ephemeral_preview(timer_dir)
        try:
            seen_ids: set[str] = set()
            for i in range(10):
                r = web_preview.verify_web_preview(
                    url=url_ok,
                    project_id=f"proj_seq_{i}",
                    input_key="ArrowRight",
                    hold_ms=120,
                    expect={"path": "playerX", "op": "increase"},
                    timeout_seconds=15.0,
                )
                self.assertTrue(r["ok"], f"run #{i} failed: {r}")
                self.assertEqual(r["verifiedLevel"], "interaction_verified")
                self.assertEqual(r["cleanupStatus"], "clean")
                self.assertNotIn(r["verificationId"], seen_ids)
                seen_ids.add(r["verificationId"])

            rp = web_preview.verify_web_preview(
                url=url_passive,
                project_id="proj_passive_check",
                input_key="ArrowRight",
                hold_ms=150,
                expect={"selector": "#score", "op": "increase"},
                timeout_seconds=15.0,
            )
            self.assertFalse(rp["ok"], f"passive timer must not pass: {rp}")
            self.assertEqual(rp["code"], "PASSIVE_DRIFT_EXCLUDED")
            self.assertEqual(rp["cleanupStatus"], "clean")
        finally:
            web_preview.stop_ephemeral_preview(srv_ok)
            web_preview.stop_ephemeral_preview(srv_passive)

        self.assertEqual(web_preview.active_verification_leases(), 0)
        self.assertEqual(web_preview.active_preview_requests(), 0)


if __name__ == "__main__":
    unittest.main()
