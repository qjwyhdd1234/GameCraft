"""Wave 1.4 Milestone 1 + P0 Audit Remediation tests (L0/L1):
- P0-01: Opaque-origin CORS (Origin: null -> ACAO: null + Vary: Origin; external origin rejected),
         clean CSP (no unsafe-eval / no [::1]), /__gc_preview_bridge.js injection in preview only
- P0-02: reload/start resets inputOwner to none & bumps inputEpoch
- P0-03: explicit stop() (running or idle) invalidates in-flight start() via control_epoch
- P0-04: exporting running stale version binds artifactId, saves under root/exports, matches /api/web/state
- Q05/Q06: build error preserves working preview, out-of-order buildSeq rejected, 10x lifecycle
"""

from __future__ import annotations

import os
import socket
import tempfile
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from gas.app import create_app
from gas.engines.web import build_web_project, initialize_web_project
from gas.engines.web.preview import WebPreviewManager


def _port_open(port: int) -> bool:
    if port <= 0:
        return False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.25)
        return s.connect_ex(("127.0.0.1", port)) == 0


class Wave14WebPreviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="gc_w14_preview_")
        self.root = Path(self._tmp.name) / "web_proj"
        self.root.mkdir(parents=True, exist_ok=True)
        initialize_web_project(self.root, title="Wave14 Test Game", project_id="proj_w14")
        self.mgr = WebPreviewManager()

    def tearDown(self) -> None:
        self.mgr.stop_all()
        self._tmp.cleanup()

    def test_q06_and_p0_01_security_headers_opaque_cors_bridge_and_10x_lifecycle(self) -> None:
        built = build_web_project(self.root, project_id="proj_w14")
        self.assertTrue(built["ok"], built)
        snap_dir = Path(built["snapshotDir"])
        self.assertTrue((snap_dir / ".build_manifest.json").is_file())

        ports: list[int] = []
        for i in range(10):
            res = self.mgr.start(
                project_id="proj_w14",
                serve_dir=snap_dir,
                artifact_id=built["artifactId"],
                source_revision=built["sourceRevision"],
                artifact_digest=built["artifactDigest"],
            )
            self.assertTrue(res["ok"], res)
            port = int(res["port"])
            ports.append(port)
            self.assertTrue(_port_open(port))

            if i == 0:
                # 1) Strict isolation headers + clean CSP (no unsafe-eval, no [::1]) + bridge injection
                with urllib.request.urlopen(res["url"], timeout=3.0) as resp:
                    self.assertEqual(resp.status, 200)
                    csp = resp.headers.get("Content-Security-Policy", "")
                    self.assertIn("default-src 'self'", csp)
                    self.assertIn("connect-src 'self'", csp)
                    self.assertIn("frame-ancestors", csp)
                    self.assertNotIn("unsafe-eval", csp)
                    self.assertNotIn("[::1]", csp)
                    self.assertEqual(resp.headers.get("Referrer-Policy"), "no-referrer")
                    self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")
                    self.assertEqual(resp.headers.get("X-GameCraft-Preview"), "1")
                    body = resp.read().decode("utf-8")
                    self.assertIn("/__gc_preview_bridge.js", body)

                # 2) Opaque-origin CORS (Origin: null) allowed for sandboxed ES Module loading
                req_null = urllib.request.Request(
                    f"http://127.0.0.1:{port}/__gc_preview_bridge.js",
                    headers={"Origin": "null"},
                )
                with urllib.request.urlopen(req_null, timeout=3.0) as resp_null:
                    self.assertEqual(resp_null.status, 200)
                    self.assertEqual(resp_null.headers.get("Access-Control-Allow-Origin"), "null")
                    self.assertEqual(resp_null.headers.get("Vary"), "Origin")
                    self.assertIsNone(resp_null.headers.get("Access-Control-Allow-Credentials"))

                # 3) External origin must NOT receive ACAO
                req_ext = urllib.request.Request(
                    f"http://127.0.0.1:{port}/__gc_preview_bridge.js",
                    headers={"Origin": "https://evil.example"},
                )
                with urllib.request.urlopen(req_ext, timeout=3.0) as resp_ext:
                    self.assertEqual(resp_ext.status, 200)
                    self.assertIsNone(resp_ext.headers.get("Access-Control-Allow-Origin"))

                # 4) Dot/hidden files (.build_manifest.json) blocked with 403
                manifest_url = f"http://127.0.0.1:{port}/.build_manifest.json"
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(manifest_url, timeout=3.0)
                self.assertEqual(ctx.exception.code, 403)

            stopped = self.mgr.stop(project_id="proj_w14")
            self.assertTrue(stopped["ok"])
            self.assertFalse(stopped["running"])
            self.assertFalse(_port_open(port), f"Port {port} remained open after stop()")

        st = self.mgr.status(project_id="proj_w14")
        self.assertFalse(st["running"])
        self.assertEqual(st["lifecycleGen"], 20)

    def test_p0_03_stop_invalidates_inflight_start_even_when_idle(self) -> None:
        built = build_web_project(self.root, project_id="proj_w14")
        self.assertTrue(built["ok"])

        # Capture start intent BEFORE build finishes
        seq, ctrl_epoch = self.mgr.begin_start_intent(project_id="proj_w14")

        # User clicks Stop while server is still NOT running
        stopped = self.mgr.stop(project_id="proj_w14")
        self.assertTrue(stopped["ok"])
        self.assertFalse(stopped["running"])

        # Late start() from the earlier in-flight build must be rejected
        late = self.mgr.start(
            project_id="proj_w14",
            serve_dir=built["snapshotDir"],
            artifact_id=built["artifactId"],
            source_revision=built["sourceRevision"],
            build_seq=seq,
            expected_control_epoch=ctrl_epoch,
        )
        self.assertFalse(late["ok"])
        self.assertEqual(late["code"], "CANCELLED_BY_STOP")
        self.assertFalse(self.mgr.status(project_id="proj_w14")["running"])

    def test_q05_build_error_preserves_working_preview_and_rejects_out_of_order_seq(self) -> None:
        seq1, ep1 = self.mgr.begin_start_intent(project_id="proj_w14")
        b1 = build_web_project(self.root, project_id="proj_w14")
        self.assertTrue(b1["ok"])
        self.assertTrue(self.mgr.record_build(project_id="proj_w14", build_result=b1, build_seq=seq1))

        started = self.mgr.start(
            project_id="proj_w14",
            serve_dir=b1["snapshotDir"],
            artifact_id=b1["artifactId"],
            source_revision=b1["sourceRevision"],
            build_seq=seq1,
            expected_control_epoch=ep1,
        )
        self.assertTrue(started["ok"])
        running_port = started["port"]

        # Simulate a newer build failing (broken HTML/script reference)
        (self.root / "index.html").write_text(
            "<!doctype html><html><body><script src='./missing_file_xyz.js'></script></body></html>",
            encoding="utf-8",
        )
        seq2 = self.mgr.next_build_seq(project_id="proj_w14")
        b2 = build_web_project(self.root, project_id="proj_w14")
        self.assertFalse(b2["ok"])
        self.assertTrue(self.mgr.record_build(project_id="proj_w14", build_result=b2, build_seq=seq2))

        # Running preview must still be alive on working build b1, while lastBuildError is exposed
        st = self.mgr.status(project_id="proj_w14")
        self.assertTrue(st["running"])
        self.assertEqual(st["port"], running_port)
        self.assertEqual(st["artifactId"], b1["artifactId"])
        self.assertTrue(bool(st["lastBuildError"]))
        self.assertTrue(_port_open(running_port))

        # Out-of-order older build_seq (seq1 < seq2) must be rejected
        self.assertFalse(self.mgr.record_build(project_id="proj_w14", build_result=b1, build_seq=seq1))
        stale_start = self.mgr.start(
            project_id="proj_w14",
            serve_dir=b1["snapshotDir"],
            artifact_id=b1["artifactId"],
            build_seq=seq1,
        )
        self.assertFalse(stale_start["ok"])
        self.assertEqual(stale_start["code"], "STALE_REVISION")

    def test_p0_02_takeover_input_epoch_and_reset_on_reload(self) -> None:
        r1 = self.mgr.takeover(project_id="proj_w14", owner="user")
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["inputOwner"], "user")
        ep1 = r1["inputEpoch"]

        # Starting/reloading preview must invalidate prior input lease
        b1 = build_web_project(self.root, project_id="proj_w14")
        st = self.mgr.start(
            project_id="proj_w14",
            serve_dir=b1["snapshotDir"],
            artifact_id=b1["artifactId"],
            source_revision=b1["sourceRevision"],
        )
        self.assertTrue(st["ok"])
        self.assertEqual(st["inputOwner"], "none")
        self.assertGreater(st["inputEpoch"], ep1)

        # Stale release with ep1 must NOT clobber newer epoch
        r2 = self.mgr.takeover(project_id="proj_w14", owner="ai")
        rel_stale = self.mgr.release_input(project_id="proj_w14", expected_epoch=ep1)
        self.assertFalse(rel_stale["released"])
        self.assertEqual(rel_stale["inputOwner"], "ai")

        rel_ok = self.mgr.release_input(project_id="proj_w14", expected_epoch=r2["inputEpoch"])
        self.assertTrue(rel_ok["released"])
        self.assertEqual(rel_ok["inputOwner"], "none")

    def test_p0_04_fastapi_web_endpoints_stale_export_binding_and_unified_dir(self) -> None:
        data_dir = Path(self._tmp.name) / "data_dir"
        prev = os.environ.get("GAMECRAFT_DATA_DIR")
        os.environ["GAMECRAFT_DATA_DIR"] = str(data_dir)
        try:
            app = create_app()
            with TestClient(app) as client:
                add_resp = client.post(
                    "/api/projects",
                    json={"root": str(self.root), "name": "Wave14 Web Game", "kind": "web"},
                )
                self.assertEqual(add_resp.status_code, 200, add_resp.text)
                data = add_resp.json()
                proj = data.get("project") if isinstance(data.get("project"), dict) else data
                pid = proj.get("id") or data.get("activeProjectId")
                self.assertTrue(pid, data)

                # Start preview on version A
                start_r = client.post("/api/web/preview/start", json={"projectId": pid, "autoBuild": True})
                self.assertEqual(start_r.status_code, 200, start_r.text)
                start_data = start_r.json()
                self.assertTrue(start_data["ok"])
                aid_a = start_data["state"]["artifactId"]
                self.assertTrue(aid_a)

                # Takeover user before reload -> reload must reset inputOwner to none
                tk_r = client.post("/api/web/preview/takeover", json={"projectId": pid, "owner": "user"}).json()
                self.assertEqual(tk_r["state"]["inputOwner"], "user")
                ep_before_reload = tk_r["state"]["inputEpoch"]

                # Modify source to version B ("QA-v2") -> preview becomes stale
                html_orig = (self.root / "index.html").read_text(encoding="utf-8")
                (self.root / "index.html").write_text(
                    html_orig.replace("<title>", "<title>QA-v2 "),
                    encoding="utf-8",
                )
                st_stale = client.get(f"/api/web/state?projectId={pid}").json()
                self.assertTrue(st_stale["running"])
                self.assertTrue(st_stale["stale"])

                # P0-04: Export explicitly bound to running artifactId (version A)
                exp_a = client.post("/api/web/export", json={"projectId": pid, "artifactId": aid_a}).json()
                self.assertTrue(exp_a["ok"], exp_a)
                zip_a = Path(exp_a["export"]["exportZipPath"])
                self.assertTrue(zip_a.is_file())
                # Unified export directory: root/exports
                self.assertEqual(Path(exp_a["export"]["exportDirPath"]).resolve(), (self.root / "exports").resolve())
                self.assertEqual(zip_a.parent.resolve(), (self.root / "exports").resolve())
                with zipfile.ZipFile(zip_a, "r") as zf:
                    exported_html = zf.read("index.html").decode("utf-8")
                    self.assertNotIn("QA-v2", exported_html)
                    self.assertNotIn("__gc_preview_bridge", exported_html)

                # /api/web/state recentExports must list the exported ZIP from root/exports
                st_after_exp = client.get(f"/api/web/state?projectId={pid}").json()
                recent_paths = [
                    Path(x["path"] if isinstance(x, dict) else str(x)).resolve()
                    for x in st_after_exp.get("recentExports", [])
                ]
                self.assertIn(zip_a.resolve(), recent_paths)

                # Reload -> builds version B, clears stale, resets inputOwner to none & bumps inputEpoch
                rel_r = client.post("/api/web/preview/reload", json={"projectId": pid}).json()
                self.assertTrue(rel_r["ok"])
                self.assertFalse(rel_r["state"]["stale"])
                self.assertEqual(rel_r["state"]["inputOwner"], "none")
                self.assertGreater(rel_r["state"]["inputEpoch"], ep_before_reload)

                # Stop preview
                stop_r = client.post("/api/web/preview/stop", json={"projectId": pid}).json()
                self.assertTrue(stop_r["ok"])
                self.assertFalse(stop_r["state"]["running"])
        finally:
            if prev is None:
                os.environ.pop("GAMECRAFT_DATA_DIR", None)
            else:
                os.environ["GAMECRAFT_DATA_DIR"] = prev

    def test_m3_p0_project_switch_stops_preview_releases_input_and_blocks_delayed_start(self) -> None:
        from gas.agent.runtime.web import get_preview_manager

        data_dir = Path(self._tmp.name) / "data_dir_switch"
        root_b = Path(self._tmp.name) / "web_proj_b"
        root_b.mkdir(parents=True, exist_ok=True)
        initialize_web_project(root_b, title="Wave14 Project B", project_id="proj_w14_b")
        prev = os.environ.get("GAMECRAFT_DATA_DIR")
        os.environ["GAMECRAFT_DATA_DIR"] = str(data_dir)
        try:
            app = create_app()
            with TestClient(app) as client:
                pid_b = client.post("/api/projects", json={"root": str(root_b), "name": "ProjB", "kind": "web"}).json()["activeProjectId"]
                pid_a = client.post("/api/projects", json={"root": str(self.root), "name": "ProjA", "kind": "web"}).json()["activeProjectId"]

                st_start = client.post("/api/web/preview/start", json={"projectId": pid_a, "autoBuild": True}).json()["state"]
                self.assertTrue(st_start["running"])
                aid_a = st_start["artifactId"]

                tk = client.post("/api/web/preview/takeover", json={"projectId": pid_a, "owner": "user"}).json()["state"]
                self.assertEqual(tk["inputOwner"], "user")
                ep_before = tk["inputEpoch"]

                # Switch active project A -> B via PATCH /api/config
                sw = client.patch("/api/config", json={"activeProjectId": pid_b}).json()
                self.assertEqual(sw["activeProjectId"], pid_b)

                st_a_after = client.get("/api/web/state", params={"projectId": pid_a}).json()
                self.assertFalse(st_a_after["running"])
                self.assertEqual(st_a_after["inputOwner"], "none")
                self.assertGreater(st_a_after["inputEpoch"], ep_before)
                self.assertGreater(st_a_after["controlEpoch"], 0)

                # Delayed start intent captured before switching away must be rejected
                client.patch("/api/config", json={"activeProjectId": pid_a})
                mgr = get_preview_manager()
                seq, ctrl_ep = mgr.begin_start_intent(project_id=pid_a)
                client.patch("/api/config", json={"activeProjectId": pid_b})
                late = mgr.start(
                    project_id=pid_a,
                    serve_dir=self.root / ".gamecraft" / "builds" / aid_a,
                    artifact_id=aid_a,
                    build_seq=seq,
                    expected_control_epoch=ctrl_ep,
                )
                self.assertFalse(late["ok"])
                self.assertEqual(late["code"], "CANCELLED_BY_STOP")
                self.assertFalse(client.get("/api/web/state", params={"projectId": pid_a}).json()["running"])
        finally:
            if prev is None:
                os.environ.pop("GAMECRAFT_DATA_DIR", None)
            else:
                os.environ["GAMECRAFT_DATA_DIR"] = prev


    def test_universal_dom_delta_and_expect_helpers(self) -> None:
        from gas.engines.web.preview import (
            _detect_dom_input_delta,
            _parse_numeric,
            _valid_expect,
        )

        self.assertEqual(_parse_numeric("120"), 120.0)
        self.assertEqual(_parse_numeric("-3.5"), -3.5)
        self.assertEqual(_parse_numeric(42), 42.0)
        self.assertIsNone(_parse_numeric("no digits here"))

        self.assertTrue(_valid_expect({"path": "player.x", "op": "increase"}))
        self.assertTrue(_valid_expect({"selector": "#counter", "op": "increase"}))
        self.assertFalse(_valid_expect({"op": "increase"}))
        self.assertFalse(_valid_expect({"selector": "#counter", "op": "invalid"}))

        # Blank page -> no delta
        self.assertEqual(_detect_dom_input_delta({}, {}, {}, {}), ([], []))

        # Timer-only passive page (drifts between s0 and s1) -> excluded!
        self.assertEqual(
            _detect_dom_input_delta(
                {"#clock": "1"},
                {"#clock": "2"},
                {"#clock": "2"},
                {"#clock": "3"},
            ),
            ([], []),
        )

        # Pure interactive DOM game (stable during idle, changes on keyDown) -> detected!
        possible, imm = _detect_dom_input_delta(
            {"#counter": "0", "#clock": "1"},
            {"#counter": "0", "#clock": "2"},
            {"#counter": "1", "#clock": "2"},
            {"#counter": "1", "#clock": "3"},
        )
        self.assertEqual(possible, ["#counter"])
        self.assertEqual(imm, ["#counter"])

    def test_verify_web_preview_universal_six_scenarios(self) -> None:
        import json
        from unittest import mock
        from gas.engines.web import preview as web_preview

        fake_preview_url = "/".join(["http:", "", "127.0.0.1:51234", "index.html"])
        fake_cdp_ws = "/".join(["ws:", "", "127.0.0.1:9999", "devtools", "page", "1"])

        def _run_scenario(
            *,
            has_canvas: bool,
            canvas_non_blank: bool,
            has_svg: bool = False,
            state_seq: list[dict | None],
            dom_seq: list[dict[str, str]],
            console_errors: list[str] | None = None,
            observe_selector: str | None = None,
            expect: dict | None = None,
        ) -> dict:
            idx = {"n": 0}

            class _FakeCDP:
                def __init__(self, _ws_url: str, timeout: float = 10.0) -> None:
                    self.events = [
                        {
                            "method": "Runtime.consoleAPICalled",
                            "params": {"type": "error", "args": [{"value": msg}]},
                        }
                        for msg in (console_errors or [])
                    ]

                def call(self, method: str, params: dict | None = None, timeout: float = 10.0) -> dict:
                    if method == "Runtime.evaluate":
                        i = idx["n"]
                        idx["n"] += 1
                        st = state_seq[min(i, len(state_seq) - 1)]
                        dm = dom_seq[min(i, len(dom_seq) - 1)]
                        if i == 0:
                            return {
                                "result": {
                                    "result": {
                                        "value": {
                                            "hasCanvas": has_canvas,
                                            "hasSvg": has_svg,
                                            "canvasOk": has_canvas,
                                            "nonBlank": canvas_non_blank,
                                            "width": 640 if has_canvas else 0,
                                            "height": 480 if has_canvas else 0,
                                            "bodyElCount": len(dm) + (1 if has_canvas else 0),
                                            "state": st,
                                            "dom": dm,
                                            "title": "Test Game",
                                        }
                                    }
                                }
                            }
                        return {"result": {"result": {"value": {"state": st, "dom": dm}}}}
                    return {"result": {}}

                def drain_events(self, duration: float = 0.25) -> None:
                    return None

                def close(self) -> None:
                    return None

            class _FakeProc:
                returncode = 0
                stderr = None

                def poll(self):
                    return None

                def terminate(self) -> None:
                    return None

                def wait(self, timeout: float = 3.0) -> int:
                    return 0

                def kill(self) -> None:
                    return None

            class _FakeResp:
                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def read(self) -> bytes:
                    return json.dumps(
                        [{"type": "page", "webSocketDebuggerUrl": fake_cdp_ws}]
                    ).encode("utf-8")

            class _FakeOpener:
                def open(self, _url: str, timeout: float = 1.0):
                    return _FakeResp()

            with (
                mock.patch.object(web_preview, "_find_chromium_binary", return_value="/usr/bin/fake-chrome"),
                mock.patch.object(web_preview.subprocess, "Popen", return_value=_FakeProc()),
                mock.patch.object(web_preview.urllib.request, "build_opener", return_value=_FakeOpener()),
                mock.patch.object(web_preview, "_MinimalCDPClient", _FakeCDP),
                mock.patch.object(web_preview.time, "sleep", return_value=None),
            ):
                return web_preview.verify_web_preview(
                    url=fake_preview_url,
                    input_key="ArrowRight",
                    hold_ms=100,
                    observe_selector=observe_selector,
                    expect=expect,
                )

        # 1. Blank HTML -> browser_loaded, ok=False
        r_blank = _run_scenario(
            has_canvas=False,
            canvas_non_blank=False,
            state_seq=[None, None, None, None, None],
            dom_seq=[{}, {}, {}, {}, {}],
        )
        self.assertFalse(r_blank["ok"], r_blank)
        self.assertEqual(r_blank["verifiedLevel"], "browser_loaded")
        self.assertEqual(r_blank["evidenceSource"], "none")

        # 2. Static Canvas -> render_verified, ok=False
        r_static_canvas = _run_scenario(
            has_canvas=True,
            canvas_non_blank=True,
            state_seq=[None, None, None, None, None],
            dom_seq=[{}, {}, {}, {}, {}],
        )
        self.assertFalse(r_static_canvas["ok"], r_static_canvas)
        self.assertEqual(r_static_canvas["verifiedLevel"], "render_verified")

        # 3. Timer-only DOM page -> browser_loaded, ok=False (passive drift excluded)
        r_timer = _run_scenario(
            has_canvas=False,
            canvas_non_blank=False,
            state_seq=[None, None, None, None, None],
            dom_seq=[
                {"#clock": "1"},
                {"#clock": "2"},
                {"#clock": "2"},
                {"#clock": "3"},
                {"#clock": "4"},
            ],
        )
        self.assertFalse(r_timer["ok"], r_timer)
        self.assertEqual(r_timer["verifiedLevel"], "browser_loaded")
        self.assertEqual(r_timer["domChangedKeys"], [])

        # 4. Pure interactive DOM game (no canvas, no __GAMECRAFT_WEB_STATE__) -> interaction_verified, ok=True!
        r_dom = _run_scenario(
            has_canvas=False,
            canvas_non_blank=False,
            state_seq=[None, None, None, None, None],
            dom_seq=[
                {"#counter": "0"},
                {"#counter": "0"},
                {"#counter": "1"},
                {"#counter": "1"},
                {"#counter": "1"},
            ],
            observe_selector="#counter",
            expect={"selector": "#counter", "op": "increase"},
        )
        self.assertTrue(r_dom["ok"], r_dom)
        self.assertEqual(r_dom["verifiedLevel"], "interaction_verified")
        self.assertEqual(r_dom["evidenceSource"], "dom")
        self.assertIn("#counter", r_dom["domChangedKeys"])

        # 5. Legacy Canvas + __GAMECRAFT_WEB_STATE__ game -> interaction_verified, ok=True
        r_canvas_hook = _run_scenario(
            has_canvas=True,
            canvas_non_blank=True,
            state_seq=[
                {"player": {"x": 100}},
                {"player": {"x": 100}},
                {"player": {"x": 110}},
                {"player": {"x": 140}},
                {"player": {"x": 140}},
            ],
            dom_seq=[{}, {}, {}, {}, {}],
            expect={"path": "player.x", "op": "increase"},
        )
        self.assertTrue(r_canvas_hook["ok"], r_canvas_hook)
        self.assertEqual(r_canvas_hook["verifiedLevel"], "interaction_verified")
        self.assertEqual(r_canvas_hook["evidenceSource"], "state_hook")

        # 6. JS runtime / console error -> none, ok=False even if DOM changed
        r_err = _run_scenario(
            has_canvas=False,
            canvas_non_blank=False,
            state_seq=[None, None, None, None, None],
            dom_seq=[
                {"#counter": "0"},
                {"#counter": "0"},
                {"#counter": "1"},
                {"#counter": "1"},
                {"#counter": "1"},
            ],
            console_errors=["Uncaught ReferenceError: foo is not defined"],
        )
        self.assertFalse(r_err["ok"], r_err)
        self.assertEqual(r_err["verifiedLevel"], "none")
        self.assertTrue(r_err["consoleErrors"])

        # 7. Invalid expect schema -> INVALID_ARGUMENT
        r_bad_expect = web_preview.verify_web_preview(
            url=fake_preview_url,
            expect={"op": "increase"},
        )
        self.assertFalse(r_bad_expect["ok"])
        self.assertEqual(r_bad_expect["code"], "INVALID_ARGUMENT")


if __name__ == "__main__":
    unittest.main()
