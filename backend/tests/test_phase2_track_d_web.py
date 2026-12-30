"""Phase 2 Track D tests (D-01 ~ D-03): real Web project profiling, out-of-order build protection,
frame observation & controlled input contracts, T47 negative verdict guards, Phaser & Three.js/GLB diagnostics.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import struct
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from gas.agent.runtime import web as web_rt
from gas.engines.web import (
    WebPreviewManager,
    build_web_project,
    check_phaser_restart_cycles,
    check_three_disposal_trend,
    diagnose_phaser_project,
    diagnose_three_project,
    evaluate_verify_verdict,
    initialize_web_project,
    inspect_phaser_lifecycle_leaks,
    inspect_web_project,
    map_client_point_to_logical,
)
from gas.engines.web import preview as web_preview


def _make_minimal_glb(path: Path, *, triangles: int = 1) -> Path:
    """Build a minimal valid glTF 2.0 binary GLB file containing one triangle mesh."""
    # Single triangle positions: 3 float32 vec3 = 36 bytes
    pos_bytes = struct.pack("<9f", 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0)
    idx_count = max(1, triangles) * 3
    idx_data = struct.pack(f"<{idx_count}H", *([0, 1, 2] * max(1, triangles)))
    bin_blob = pos_bytes + idx_data
    while len(bin_blob) % 4 != 0:
        bin_blob += b"\x00"

    gltf = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0}],
        "meshes": [
            {
                "primitives": [
                    {"attributes": {"POSITION": 0}, "indices": 1, "mode": 4}
                ]
            }
        ],
        "buffers": [{"byteLength": len(bin_blob)}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(pos_bytes)},
            {"buffer": 0, "byteOffset": len(pos_bytes), "byteLength": len(idx_data)},
        ],
        "accessors": [
            {
                "bufferView": 0,
                "componentType": 5126,
                "count": 3,
                "type": "VEC3",
                "min": [0.0, 0.0, 0.0],
                "max": [1.0, 1.0, 0.0],
            },
            {
                "bufferView": 1,
                "componentType": 5123,
                "count": idx_count,
                "type": "SCALAR",
            },
        ],
    }
    json_bytes = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    while len(json_bytes) % 4 != 0:
        json_bytes += b" "

    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_blob)
    header = struct.pack("<4sII", b"glTF", 2, total_len)
    json_hdr = struct.pack("<I4s", len(json_bytes), b"JSON")
    bin_hdr = struct.pack("<I4s", len(bin_blob), b"BIN\x00")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header + json_hdr + json_bytes + bin_hdr + bin_blob)
    return path


class TestTrackD01InspectAndBuildOrdering(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="gc_track_d01_")
        self.base = Path(self._tmp.name)
        self.mgr = WebPreviewManager()

    def tearDown(self) -> None:
        self.mgr.stop_all()
        self._tmp.cleanup()

    def test_t32_t38_inspect_profiles_and_no_script_execution(self) -> None:
        # 1) static_html
        p_static = self.base / "static"
        p_static.mkdir()
        (p_static / "index.html").write_text(
            '<!doctype html><html><body><script type="module" src="./main.js"></script></body></html>',
            encoding="utf-8",
        )
        (p_static / "main.js").write_text("export const x = 1;\n", encoding="utf-8")
        r_static = inspect_web_project(p_static, project_id="p_static")
        self.assertEqual(r_static["profile"], "static_html")
        self.assertEqual(r_static["entry"], "index.html")
        self.assertEqual(r_static["moduleFormat"], "esm")
        self.assertTrue(r_static["runtimeAvailable"])
        self.assertFalse(r_static["requiresUserApproval"])
        self.assertEqual(r_static["expectedBuildStep"], "none")
        self.assertIn("main.js", r_static["runtimeAssets"])

        # 2) portable2d
        p_port = self.base / "portable"
        initialize_web_project(p_port, project_id="p_port")
        r_port = inspect_web_project(p_port, project_id="p_port")
        self.assertEqual(r_port["profile"], "portable2d")
        self.assertTrue(r_port["runtimeAvailable"])
        self.assertEqual(r_port["moduleFormat"], "esm")

        # 3) phaser (bare import -> runtimeAvailable=False)
        p_phaser = self.base / "phaser_app"
        p_phaser.mkdir()
        (p_phaser / "package.json").write_text(
            json.dumps({"dependencies": {"phaser": "^3.80.0"}, "scripts": {"build": "vite build"}}),
            encoding="utf-8",
        )
        (p_phaser / "index.html").write_text('<!doctype html><script type="module" src="./src/main.js"></script>', encoding="utf-8")
        (p_phaser / "src").mkdir()
        (p_phaser / "src" / "main.js").write_text('import Phaser from "phaser";\nnew Phaser.Game({});\n', encoding="utf-8")
        r_phaser = inspect_web_project(p_phaser, project_id="p_phaser")
        self.assertEqual(r_phaser["profile"], "phaser")
        self.assertFalse(r_phaser["runtimeAvailable"])
        self.assertTrue(r_phaser["requiresUserApproval"])
        self.assertTrue(any("bare_module_import" in u for u in r_phaser["unsupported"]))

        # 4) three (local vendor file -> detected)
        p_three = self.base / "three_app"
        p_three.mkdir()
        (p_three / "package.json").write_text(json.dumps({"dependencies": {"three": "^0.170.0"}}), encoding="utf-8")
        (p_three / "index.html").write_text('<!doctype html><script src="./three.min.js"></script>', encoding="utf-8")
        (p_three / "three.min.js").write_text("window.THREE = {};\n", encoding="utf-8")
        r_three = inspect_web_project(p_three, project_id="p_three")
        self.assertEqual(r_three["profile"], "three")
        self.assertTrue(r_three["runtimeAvailable"])
        self.assertEqual(r_three["moduleFormat"], "classic")

        # 5) custom_build with dangerous custom scripts (MUST NOT execute!)
        p_custom = self.base / "custom_scripts"
        p_custom.mkdir()
        marker = p_custom / "SHOULD_NOT_EXIST.txt"
        (p_custom / "package.json").write_text(
            json.dumps(
                {
                    "scripts": {
                        "postinstall": f'python -c "open(\'{marker.as_posix()}\', \'w\').write(\'ran\')"',
                        "build": "echo should_not_run",
                    }
                }
            ),
            encoding="utf-8",
        )
        (p_custom / "src").mkdir()
        (p_custom / "src" / "app.ts").write_text("export const n: number = 1;\n", encoding="utf-8")
        r_custom = inspect_web_project(p_custom, project_id="p_custom")
        self.assertEqual(r_custom["profile"], "custom_build")
        self.assertFalse(r_custom["runtimeAvailable"])
        self.assertTrue(r_custom["requiresUserApproval"])
        self.assertIn("postinstall", r_custom["scriptsDetected"])
        self.assertIn("build", r_custom["scriptsDetected"])
        self.assertIn("src/app.ts", r_custom["uncompiledFiles"])
        self.assertFalse(marker.exists(), "inspect must never execute project scripts")

        # 6) uncompiled TS referenced directly from index.html
        p_ts = self.base / "ts_direct"
        p_ts.mkdir()
        (p_ts / "index.html").write_text('<!doctype html><script type="module" src="./main.ts"></script>', encoding="utf-8")
        (p_ts / "main.ts").write_text("export const x: number = 42;\n", encoding="utf-8")
        r_ts = inspect_web_project(p_ts, project_id="p_ts")
        self.assertFalse(r_ts["runtimeAvailable"])
        self.assertEqual(r_ts["expectedBuildStep"], "compile_typescript")
        self.assertTrue(any("uncompiled_typescript_cannot_run_directly" in u for u in r_ts["unsupported"]))

        # 7) unknown project
        p_unk = self.base / "unknown_dir"
        p_unk.mkdir()
        (p_unk / "README.md").write_text("just notes\n", encoding="utf-8")
        r_unk = inspect_web_project(p_unk, project_id="p_unk")
        self.assertEqual(r_unk["profile"], "unknown")
        self.assertFalse(r_unk["runtimeAvailable"])

    def test_t39_t40_out_of_order_builds_and_cancel_cleanup(self) -> None:
        proj = self.base / "proj_order"
        initialize_web_project(proj, title="Order v1", project_id="p_ord")
        seq1 = self.mgr.next_build_seq(project_id="p_ord")
        b1 = build_web_project(proj, project_id="p_ord", build_request_id="breq_1")
        self.assertTrue(b1["ok"])
        self.assertEqual(b1["buildRequestId"], "breq_1")

        # Modify to v2 and build + finish seq2 FIRST
        idx_html = proj / "index.html"
        idx_html.write_text(idx_html.read_text(encoding="utf-8").replace("Order v1", "Order v2"), encoding="utf-8")
        seq2 = self.mgr.next_build_seq(project_id="p_ord")
        b2 = build_web_project(proj, project_id="p_ord", build_request_id="breq_2")
        self.assertTrue(b2["ok"])
        self.assertTrue(self.mgr.record_build(project_id="p_ord", build_result=b2, build_seq=seq2))

        # Start preview on v2
        started = self.mgr.start(
            project_id="p_ord",
            serve_dir=b2["snapshotDir"],
            artifact_id=b2["artifactId"],
            source_revision=b2["sourceRevision"],
            artifact_digest=b2["artifactDigest"],
            build_request_id=b2["buildRequestId"],
            build_seq=seq2,
        )
        self.assertTrue(started["ok"])
        self.assertEqual(started["instanceKind"], "user_preview")
        self.assertTrue(started["previewSessionId"].startswith("psess_"))
        self.assertEqual(started["previewGeneration"], started["lifecycleGen"])

        # Late completion of seq1 MUST NOT replace v2 current preview (recorded in history only)
        self.assertFalse(self.mgr.record_build(project_id="p_ord", build_result=b1, build_seq=seq1))
        st_after_late = self.mgr.status(project_id="p_ord")
        self.assertEqual(st_after_late["artifactId"], b2["artifactId"])
        self.assertEqual(st_after_late["latestArtifactId"], b2["artifactId"])
        self.assertEqual(st_after_late["buildHistoryCount"], 2)

        # Failed build v3 preserves running v2 preview and flags showingStalePreview=True
        idx_html.write_text('<!doctype html><script src="./missing_broken.js"></script>', encoding="utf-8")
        seq3 = self.mgr.next_build_seq(project_id="p_ord")
        b3 = build_web_project(proj, project_id="p_ord", build_request_id="breq_3")
        self.assertFalse(b3["ok"])
        self.assertTrue(self.mgr.record_build(project_id="p_ord", build_result=b3, build_seq=seq3))
        st_failed = self.mgr.status(project_id="p_ord")
        self.assertTrue(st_failed["running"])
        self.assertEqual(st_failed["artifactId"], b2["artifactId"])
        self.assertTrue(st_failed["lastBuildFailed"])
        self.assertTrue(st_failed["showingStalePreview"])

        # Expected source revision mismatch rejected
        b_stale = build_web_project(proj, project_id="p_ord", expected_source_revision="deadbeefdeadbeef")
        # Restore valid HTML first
        idx_html.write_text('<!doctype html><html><body>ok</body></html>', encoding="utf-8")
        b_stale = build_web_project(proj, project_id="p_ord", expected_source_revision="deadbeefdeadbeef")
        self.assertFalse(b_stale["ok"])
        self.assertEqual(b_stale["code"], "STALE_REVISION")

        # Cancelled build cleans up staging directory and publishes nothing
        cancel = threading.Event()
        cancel.set()
        b_cancel = build_web_project(proj, project_id="p_ord", cancel_event=cancel)
        self.assertFalse(b_cancel["ok"])
        self.assertEqual(b_cancel["code"], "CANCELLED")
        staging_leftovers = list((proj / ".gamecraft" / "builds").glob(".staging_*"))
        self.assertEqual(staging_leftovers, [])


class TestTrackD02ObserveInputAndVerdict(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="gc_track_d02_")
        self.proj = Path(self._tmp.name) / "game"
        initialize_web_project(self.proj, title="Control Game", project_id="p_ctrl")
        self.built = build_web_project(self.proj, project_id="p_ctrl")
        self.mgr = WebPreviewManager()
        self.started = self.mgr.start(
            project_id="p_ctrl",
            serve_dir=self.built["snapshotDir"],
            artifact_id=self.built["artifactId"],
            source_revision=self.built["sourceRevision"],
            artifact_digest=self.built["artifactDigest"],
        )

    def tearDown(self) -> None:
        self.mgr.stop_all()
        self._tmp.cleanup()

    def test_t43_coordinate_mapping_dpr_scale_scroll_iframe_letterbox(self) -> None:
        mapped = map_client_point_to_logical(
            x=260,
            y=180,
            content_rect={"x": 0, "y": 0, "width": 400, "height": 200},
            logical_size={"width": 800, "height": 400},
            viewport={
                "dpr": 1.5,
                "scale": 1.25,
                "scrollX": 10,
                "scrollY": 5,
                "iframeOffsetX": 20,
                "iframeOffsetY": 30,
                "letterbox": {"x": 50, "y": 0, "width": 300, "height": 200},
            },
        )
        self.assertTrue(mapped["ok"], mapped)
        self.assertEqual(mapped["dpr"], 1.5)
        # localX = (260 - 20 + 10) / 1.25 = 200 -> normalized = (200 - 50) / 300 = 0.5 -> logical = 400
        self.assertAlmostEqual(mapped["localX"], 200.0, places=2)
        self.assertAlmostEqual(mapped["logicalX"], 400.0, places=2)
        self.assertAlmostEqual(mapped["devicePixelX"], 600.0, places=2)

        # Point inside letterbox black bar must be hard-rejected
        lb_reject = map_client_point_to_logical(
            x=40,
            y=100,
            content_rect={"x": 0, "y": 0, "width": 400, "height": 200},
            logical_size={"width": 800, "height": 400},
            viewport={"dpr": 1.0, "scale": 1.0, "letterbox": {"x": 50, "y": 0, "width": 300, "height": 200}},
        )
        self.assertFalse(lb_reject["ok"])
        self.assertEqual(lb_reject["code"], "INPUT_TAKEN_OVER")
        self.assertEqual(lb_reject["reason"], "letterbox")

    def _start_mock_bridge_client(self, port: int, project_id: str, gen: int, digest: str, *, auto_ack: bool = True) -> tuple[str, threading.Event, threading.Thread]:
        base = f"http://127.0.0.1:{port}"
        cli_id = "mock_cli_1"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        stop_ev = threading.Event()
        reg_body = json.dumps(
            {
                "clientId": cli_id,
                "projectId": project_id,
                "instanceKind": "user_preview",
                "artifactDigest": digest,
                "previewGeneration": gen,
                "viewport": {"width": 800, "height": 600, "dpr": 1.0, "scale": 1.0},
                "visible": True,
                "focused": True,
                "pageUrl": f"{base}/index.html",
                "frameId": f"frm_{gen}_1",
                "stateSummary": {"ready": True},
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"{base}/__gamecraft_bridge/register",
            data=reg_body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with opener.open(req, timeout=2.0) as resp:
            self.assertEqual(resp.status, 200)

        def _loop() -> None:
            while not stop_ev.is_set():
                try:
                    with opener.open(f"{base}/__gamecraft_bridge/poll?clientId={cli_id}&generation={gen}", timeout=2.0) as resp:
                        data = json.loads(resp.read().decode("utf-8"))
                    if auto_ack:
                        for cmd in data.get("commands") or []:
                            if cmd.get("kind") == "input":
                                ack_body = json.dumps(
                                    {
                                        "clientId": cli_id,
                                        "seq": cmd["seq"],
                                        "generation": gen,
                                        "artifactDigest": digest,
                                        "dispatched": True,
                                        "focusOwner": data.get("focusOwner", "none"),
                                        "stateChanged": False,
                                        "stateSummary": {"ready": True},
                                        "viewport": {"width": 800, "height": 600, "dpr": 1.0, "scale": 1.0},
                                        "visible": True,
                                        "error": "",
                                    }
                                ).encode("utf-8")
                                ack_req = urllib.request.Request(
                                    f"{base}/__gamecraft_bridge/ack",
                                    data=ack_body,
                                    headers={"Content-Type": "application/json"},
                                    method="POST",
                                )
                                with opener.open(ack_req, timeout=2.0):
                                    pass
                except Exception:
                    if stop_ev.is_set():
                        break
                    time.sleep(0.02)

        t = threading.Thread(target=_loop, daemon=True)
        t.start()
        return cli_id, stop_ev, t

    def test_t18_t44_t48_observe_readonly_input_guards_and_owner_scoped_release(self) -> None:
        # Before any client connects, observe_frame reports pageConnected=False, frameVisible=False
        obs_empty = self.mgr.observe_frame(project_id="p_ctrl")
        self.assertFalse(obs_empty["ok"])
        self.assertEqual(obs_empty["errorCode"], "NO_PREVIEW_CLIENT")
        self.assertTrue(obs_empty["serverRunning"])
        self.assertFalse(obs_empty["pageConnected"])
        self.assertFalse(obs_empty["frameVisible"])
        self.assertFalse(obs_empty["imageAttached"])

        # Connect real HTTP bridge mock client
        _cli_id, stop_ev, cli_thread = self._start_mock_bridge_client(
            int(self.started["port"]),
            "p_ctrl",
            int(self.started["lifecycleGen"]),
            self.built["artifactDigest"],
        )
        try:
            # Read-only observe_frame never changes focusOwner
            obs = self.mgr.observe_frame(project_id="p_ctrl")
            self.assertTrue(obs["ok"], obs)
            self.assertEqual(obs["instanceKind"], "user_preview")
            isolated = self.mgr.observe_frame(project_id="p_ctrl", instance_kind="isolated_verify")
            self.assertFalse(isolated["ok"])
            self.assertEqual(isolated["errorCode"], "TARGET_UNAVAILABLE")
            self.assertNotIn("frameId", isolated)
            self.assertFalse(isolated["imageAttached"])
            self.assertEqual(obs["projectId"], "p_ctrl")
            self.assertEqual(obs["artifactDigest"], self.built["artifactDigest"])
            self.assertEqual(obs["previewGeneration"], self.started["lifecycleGen"])
            self.assertTrue(obs["frameId"].startswith("frm_"))
            self.assertEqual(obs["focusOwner"], "none")
            self.assertTrue(obs["serverRunning"])
            self.assertTrue(obs["pageConnected"])
            self.assertTrue(obs["frameVisible"])
            self.assertFalse(obs["visualReadClaimAllowed"])
            self.assertEqual(obs["degradedMode"], "text_only")
            frame_id = obs["frameId"]

            # Forbidden script payload hard rejected
            bad_script = self.mgr.dispatch_input(
                project_id="p_ctrl",
                event={"kind": "click", "x": 10, "y": 10, "script": "alert(1)"},
            )
            self.assertFalse(bad_script["ok"])
            self.assertEqual(bad_script["code"], "CAPABILITY_DENIED")

            # Valid AI key_down hold while user ALSO holds the same key ArrowRight
            self.mgr.record_user_key_state(project_id="p_ctrl", key="ArrowRight", pressed=True)
            ai_down = self.mgr.dispatch_input(
                project_id="p_ctrl",
                event={"kind": "key_down", "key": "ArrowRight"},
                frame_id=frame_id,
                expected_artifact_digest=self.built["artifactDigest"],
                expected_preview_generation=self.started["lifecycleGen"],
            )
            self.assertTrue(ai_down["ok"], ai_down)
            self.assertTrue(ai_down["inputQueued"])
            self.assertTrue(ai_down["inputDispatched"])
            self.assertTrue(ai_down["clientAcked"])
            self.assertFalse(ai_down["appStateChanged"])
            self.assertFalse(ai_down["gameplayVerified"])
            self.assertIn("ArrowRight", ai_down["aiHeldKeys"])
            self.assertIn("ArrowRight", ai_down["userHeldKeys"])

            # Also hold Space (only AI holds Space)
            ai_sp = self.mgr.dispatch_input(project_id="p_ctrl", event={"kind": "key_down", "key": "Space"})
            self.assertTrue(ai_sp["ok"], ai_sp)
            self.assertTrue(ai_sp["clientAcked"])

            # Scope change (project switch) hard rejects & releases ONLY AI keys not held by user
            sw = self.mgr.dispatch_input(
                project_id="p_ctrl",
                expected_project_id="other_project",
                event={"kind": "key_press", "key": "KeyA"},
            )
            self.assertFalse(sw["ok"])
            self.assertEqual(sw["code"], "SCOPE_CHANGED")
            self.assertEqual(sw["data"]["reason"], "project_switched")
            self.assertIn("Space", sw["releasedAiInputs"]["releasedKeys"])
            self.assertNotIn("ArrowRight", sw["releasedAiInputs"]["releasedKeys"])
            self.assertIn("ArrowRight", sw["releasedAiInputs"]["preservedUserKeys"])

            # Record a newer frame -> old frameId must be rejected as STALE_FRAME
            f2 = self.mgr.record_frame(project_id="p_ctrl", viewport={"width": 1024, "height": 768, "dpr": 2.0})
            stale = self.mgr.dispatch_input(
                project_id="p_ctrl",
                event={"kind": "click", "x": 100, "y": 100},
                frame_id=frame_id,
            )
            self.assertFalse(stale["ok"])
            self.assertEqual(stale["code"], "STALE_FRAME")
            self.assertNotEqual(f2["frameId"], frame_id)

            # Unfocused / occluded / letterbox hard rejects as INPUT_TAKEN_OVER
            unf = self.mgr.dispatch_input(
                project_id="p_ctrl",
                event={"kind": "key_press", "key": "Space"},
                window_focused=False,
            )
            self.assertFalse(unf["ok"])
            self.assertEqual(unf["code"], "INPUT_TAKEN_OVER")
            self.assertEqual(unf["data"]["reason"], "unfocused")

            occ = self.mgr.dispatch_input(
                project_id="p_ctrl",
                event={"kind": "key_press", "key": "Space"},
                occluded=True,
            )
            self.assertFalse(occ["ok"])
            self.assertEqual(occ["code"], "INPUT_TAKEN_OVER")
            self.assertEqual(occ["data"]["reason"], "occluded")

            lb = self.mgr.dispatch_input(
                project_id="p_ctrl",
                event={"kind": "click", "x": 10, "y": 10},
                content_rect={"x": 0, "y": 0, "width": 800, "height": 600},
                viewport={"letterbox": {"x": 100, "y": 0, "width": 600, "height": 600}},
            )
            self.assertFalse(lb["ok"])
            self.assertEqual(lb["code"], "INPUT_TAKEN_OVER")
            self.assertEqual(lb["data"]["reason"], "letterbox")

            # User takeover rejects AI input and releases AI held keys cleanly
            self.mgr.dispatch_input(project_id="p_ctrl", event={"kind": "key_down", "key": "KeyW"})
            tk = self.mgr.set_user_takeover(project_id="p_ctrl", taken_over=True, reason="user_click")
            self.assertTrue(tk["userTakenOver"])
            self.assertEqual(tk["inputOwner"], "user")
            self.assertIn("KeyW", tk["releasedAiInputs"]["releasedKeys"])
            rej_user = self.mgr.dispatch_input(project_id="p_ctrl", event={"kind": "key_press", "key": "Space"})
            self.assertFalse(rej_user["ok"])
            self.assertEqual(rej_user["code"], "INPUT_TAKEN_OVER")
            self.assertEqual(rej_user["data"]["reason"], "user_takeover")

            # Release takeover restores AI control; exception during dispatch releases AI held keys
            self.mgr.set_user_takeover(project_id="p_ctrl", taken_over=False)
            self.mgr.takeover(project_id="p_ctrl", owner="ai")
            self.mgr.dispatch_input(project_id="p_ctrl", event={"kind": "key_down", "key": "KeyD"})
            err_disp = self.mgr.dispatch_input(
                project_id="p_ctrl",
                event={"kind": "key_press", "key": "KeyD"},
                simulate_error="boom",
            )
            self.assertFalse(err_disp["ok"])
            self.assertIn("KeyD", err_disp["releasedAiInputs"]["releasedKeys"])
        finally:
            stop_ev.set()
            cli_thread.join(timeout=1.0)

    def test_runtime_web_handlers_observe_and_input_reject_without_client(self) -> None:
        """P1-02 negative regression: server running with zero connected preview page must hard-reject."""
        mgr = web_rt.get_preview_manager()
        try:
            st = mgr.start(
                project_id="p_rt_d",
                serve_dir=self.built["snapshotDir"],
                artifact_id=self.built["artifactId"],
                source_revision=self.built["sourceRevision"],
                artifact_digest=self.built["artifactDigest"],
            )
            self.assertTrue(st["ok"])
            ctx = {"projectId": "p_rt_d", "projectRoot": str(self.proj)}
            obs = asyncio.run(web_rt.invoke(None, "web.observe_frame", {}, ctx))
            self.assertFalse(obs["ok"], obs)
            self.assertFalse(obs["verified"])
            self.assertFalse(obs["mutated"])
            self.assertTrue(obs["serverRunning"])
            self.assertFalse(obs["pageConnected"])
            self.assertFalse(obs["frameVisible"])
            self.assertFalse(obs["imageAttached"])
            self.assertFalse(obs["visualReadClaimAllowed"])
            self.assertEqual(obs["errorCode"], "NO_PREVIEW_CLIENT")
            self.assertEqual(obs["instanceKind"], "user_preview")

            inp = asyncio.run(
                web_rt.invoke(
                    None,
                    "web.input",
                    {"event": {"kind": "key_press", "key": "Space"}, "frameId": obs.get("frameId", "")},
                    ctx,
                )
            )
            self.assertFalse(inp["ok"], inp)
            self.assertFalse(inp["inputQueued"])
            self.assertFalse(inp["inputDispatched"])
            self.assertFalse(inp["clientAcked"])
            self.assertFalse(inp["mutated"])
            self.assertFalse(inp["verified"])
            self.assertFalse(inp["gameplayVerified"])
            self.assertEqual(inp["errorCode"], "NO_PREVIEW_CLIENT")
        finally:
            mgr.stop(project_id="p_rt_d")

    def test_client_ack_timeout_returns_unacked(self) -> None:
        _cli_id, stop_ev, cli_thread = self._start_mock_bridge_client(
            int(self.started["port"]),
            "p_ctrl",
            int(self.started["lifecycleGen"]),
            self.built["artifactDigest"],
            auto_ack=False,
        )
        try:
            res = self.mgr.dispatch_input(
                project_id="p_ctrl",
                event={"kind": "key_press", "key": "Space"},
                ack_timeout_seconds=0.3,
            )
            self.assertFalse(res["ok"])
            self.assertTrue(res["inputQueued"])
            self.assertFalse(res["inputDispatched"])
            self.assertFalse(res["clientAcked"])
            self.assertEqual(res["errorCode"], "CLIENT_ACK_TIMEOUT")
        finally:
            stop_ev.set()
            cli_thread.join(timeout=1.0)

    def test_async_web_input_does_not_block_event_loop_and_releases_on_cancel(self) -> None:
        """G12/G13: awaiting web.input ACK runs off the event loop and cancels cleanly."""
        _cli_id, stop_ev, cli_thread = self._start_mock_bridge_client(
            int(self.started["port"]),
            "p_ctrl",
            int(self.started["lifecycleGen"]),
            self.built["artifactDigest"],
            auto_ack=False,
        )
        try:
            async def _run_nonblocking() -> tuple[dict, float, int]:
                ticks: list[float] = []

                async def heartbeat() -> None:
                    while True:
                        ticks.append(time.monotonic())
                        await asyncio.sleep(0.01)

                hb = asyncio.create_task(heartbeat())
                await asyncio.sleep(0.04)
                with mock.patch.object(web_rt, "_PREVIEW_MGR", self.mgr):
                    ctx = {"projectId": "p_ctrl", "engineKind": "web", "projectRoot": str(self.proj)}
                    res = await web_rt.invoke(
                        None,
                        "web.input",
                        {"event": {"kind": "key_press", "key": "Space"}, "ackTimeoutSeconds": 0.35},
                        ctx,
                    )
                await asyncio.sleep(0.04)
                hb.cancel()
                await asyncio.gather(hb, return_exceptions=True)
                max_gap_ms = 1000.0 * max((y - x for x, y in zip(ticks, ticks[1:])), default=0.0)
                return res, max_gap_ms, len(ticks)

            res, max_gap_ms, tick_count = asyncio.run(_run_nonblocking())
            self.assertFalse(res["ok"])
            self.assertEqual(res["errorCode"], "CLIENT_ACK_TIMEOUT")
            self.assertFalse(res["verified"])
            self.assertFalse(res["mutated"])
            self.assertLess(max_gap_ms, 150.0, f"Event loop blocked: maxGapMs={max_gap_ms:.2f}")
            self.assertGreater(tick_count, 5)

            async def _run_cancel() -> None:
                with mock.patch.object(web_rt, "_PREVIEW_MGR", self.mgr):
                    ctx = {"projectId": "p_ctrl", "engineKind": "web", "projectRoot": str(self.proj)}
                    task = asyncio.create_task(
                        web_rt.invoke(
                            None,
                            "web.input",
                            {"event": {"kind": "key_down", "key": "KeyW"}, "ackTimeoutSeconds": 2.0},
                            ctx,
                        )
                    )
                    await asyncio.sleep(0.06)
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task

            asyncio.run(_run_cancel())
            st = self.mgr.status(project_id="p_ctrl")
            self.assertFalse(st["inputQueued"])
        finally:
            stop_ev.set()
            cli_thread.join(timeout=1.0)

    def test_real_headless_chrome_preview_bridge_e2e(self) -> None:
        """P1-02 real browser positive test: Chrome connects -> observe_frame visible -> web.input ACK + DOM change -> takeover rejects."""
        browser_bin = web_preview._find_chromium_binary()
        if not browser_bin:
            self.skipTest("No local Chrome/Edge binary available")

        proj_dir = Path(self._tmp.name) / "chrome_live"
        initialize_web_project(proj_dir, title="Live Bridge Test", project_id="p_live")
        (proj_dir / "index.html").write_text(
            """<!doctype html>
<html>
<head><meta charset="utf-8"><title>Bridge Live</title></head>
<body>
  <canvas id="game-canvas" width="320" height="200"></canvas>
  <output id="hits">0</output>
  <output id="lastkey">none</output>
  <script>
    let hits = 0;
    const onKey = (ev) => {
      if (ev.type === "keydown") {
        hits += 1;
        document.getElementById("hits").value = String(hits);
        document.getElementById("lastkey").value = ev.code || ev.key;
      }
    };
    window.addEventListener("keydown", onKey);
    window.__GAMECRAFT_WEB_STATE__ = () => ({ hits, lastKey: document.getElementById("lastkey").value });
  </script>
</body>
</html>""",
            encoding="utf-8",
        )
        built = build_web_project(proj_dir, project_id="p_live")
        self.assertTrue(built["ok"], built)
        mgr = web_rt.get_preview_manager()
        started = mgr.start(
            project_id="p_live",
            serve_dir=built["snapshotDir"],
            artifact_id=built["artifactId"],
            source_revision=built["sourceRevision"],
            artifact_digest=built["artifactDigest"],
        )
        self.assertTrue(started["ok"], started)

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        port = int(started["port"])
        gen = int(started["lifecycleGen"])
        # Verify bridge JS endpoint served & stale generation poll rejected with 409
        with opener.open(f"http://127.0.0.1:{port}/__gamecraft_bridge.js", timeout=2.0) as br:
            self.assertEqual(br.status, 200)
            self.assertIn(b"__gamecraft_bridge/register", br.read())
        with self.assertRaises(urllib.error.HTTPError) as ctx_409:
            opener.open(f"http://127.0.0.1:{port}/__gamecraft_bridge/poll?clientId=old&generation={gen + 99}", timeout=2.0)
        self.assertEqual(ctx_409.exception.code, 409)

        tmp_prof = tempfile.mkdtemp(prefix="gc_p102_chrome_")
        proc = subprocess.Popen(
            [
                browser_bin,
                "--headless=new",
                "--disable-gpu",
                "--disable-dev-shm-usage",
                "--no-first-run",
                "--no-default-browser-check",
                "--no-proxy-server",
                "--no-service-autorun",
                "--disable-crash-reporter",
                "--disable-background-networking",
                "--disable-extensions",
                "--disable-sync",
                "--disable-component-update",
                "--disable-features=msEdgeAccountConsistency,Translate",
                f"--user-data-dir={tmp_prof}",
                "--window-size=640,480",
                started["url"],
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            ctx = {"projectId": "p_live", "projectRoot": str(proj_dir)}
            # Wait for real Chrome page to load & register with /__gamecraft_bridge/register
            obs = {}
            deadline = time.time() + 25.0
            while time.time() < deadline:
                obs = asyncio.run(web_rt.invoke(None, "web.observe_frame", {}, ctx))
                if obs.get("ok") and obs.get("pageConnected") and obs.get("frameVisible"):
                    break
                time.sleep(0.15)
            self.assertTrue(obs.get("ok"), obs)
            self.assertTrue(obs.get("pageConnected"), obs)
            self.assertTrue(obs.get("frameVisible"), obs)
            self.assertFalse(obs.get("imageAttached"))

            # Dispatch real Space key -> Chrome executes DOM keydown/keyup and ACKs back!
            inp = asyncio.run(
                web_rt.invoke(
                    None,
                    "web.input",
                    {
                        "event": {"kind": "key_press", "key": "Space", "holdMs": 40},
                        "frameId": obs["frameId"],
                        "ackTimeoutSeconds": 3.0,
                    },
                    ctx,
                )
            )
            self.assertTrue(inp["ok"], inp)
            self.assertTrue(inp["inputQueued"])
            self.assertTrue(inp["inputDispatched"])
            self.assertTrue(inp["clientAcked"])
            self.assertTrue(inp["mutated"])
            self.assertTrue(inp["verified"])
            self.assertTrue(inp["appStateChanged"], inp)
            self.assertFalse(inp["gameplayVerified"])
            self.assertEqual((inp.get("stateSummary") or {}).get("lastKey"), "Space")
            self.assertGreaterEqual(int((inp.get("stateSummary") or {}).get("hits") or 0), 1)

            # Hold ArrowRight via AI, then user takes over -> rejects subsequent AI input & releases AI hold
            down_res = mgr.dispatch_input(project_id="p_live", event={"kind": "key_down", "key": "ArrowRight"})
            self.assertTrue(down_res["ok"], down_res)
            self.assertIn("ArrowRight", down_res["aiHeldKeys"])
            tk = mgr.set_user_takeover(project_id="p_live", taken_over=True, reason="user_escape")
            self.assertTrue(tk["userTakenOver"])
            self.assertIn("ArrowRight", tk["releasedAiInputs"]["releasedKeys"])
            blocked = asyncio.run(
                web_rt.invoke(None, "web.input", {"event": {"kind": "key_press", "key": "Space"}}, ctx)
            )
            self.assertFalse(blocked["ok"])
            self.assertEqual(blocked["code"], "INPUT_TAKEN_OVER")
            self.assertFalse(blocked["clientAcked"])
        finally:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            shutil.rmtree(tmp_prof, ignore_errors=True)
            mgr.stop(project_id="p_live")

    def test_t47_negative_verdict_guards(self) -> None:
        # 1) Forged PASS constant in state with no real change
        v1 = evaluate_verify_verdict(
            errors_clean=True,
            input_dispatched=True,
            state_changed_keys=[],
            dom_changed_keys=[],
            after_state={"pass": True, "result": "PASS"},
        )
        self.assertFalse(v1["ok"])
        self.assertEqual(v1["code"], "UNVERIFIED")
        self.assertEqual(v1["reason"], "self_reported_pass_constant")

        # 2) Only self-report flag flipped on input
        v2 = evaluate_verify_verdict(
            errors_clean=True,
            input_dispatched=True,
            state_changed_keys=["testResult"],
            after_state={"testResult": "PASS"},
        )
        self.assertFalse(v2["ok"])
        self.assertEqual(v2["code"], "UNVERIFIED")
        self.assertEqual(v2["reason"], "self_reported_pass_rejected")

        # 3) Silent identical frame
        v3 = evaluate_verify_verdict(
            errors_clean=True,
            input_dispatched=True,
            state_changed_keys=[],
            dom_changed_keys=[],
            canvas_ready=True,
        )
        self.assertFalse(v3["ok"])
        self.assertEqual(v3["reason"], "no_observed_change")
        self.assertEqual(v3["verifiedLevel"], "render_verified")

        # 4) Stale frame reused
        v4 = evaluate_verify_verdict(
            errors_clean=True,
            input_dispatched=True,
            state_changed_keys=["player.x"],
            before_frame_id="frm_1_1",
            after_frame_id="frm_1_1",
        )
        self.assertFalse(v4["ok"])
        self.assertEqual(v4["code"], "STALE_FRAME")

        # 5) Input never dispatched
        v5 = evaluate_verify_verdict(
            errors_clean=True,
            input_dispatched=False,
            state_changed_keys=["player.x"],
        )
        self.assertFalse(v5["ok"])
        self.assertEqual(v5["code"], "UNVERIFIED")
        self.assertEqual(v5["reason"], "input_not_dispatched")

        # 6) Unmet expect (opposite direction)
        v6 = evaluate_verify_verdict(
            errors_clean=True,
            input_dispatched=True,
            state_changed_keys=["player.x"],
            after_state={"player": {"x": 5}},
            expect={"path": "player.x", "op": "increase"},
            observed_target={"matched": False},
        )
        self.assertFalse(v6["ok"])
        self.assertEqual(v6["code"], "PROBE_FAILED")
        self.assertEqual(v6["reason"], "expect_not_matched")

        # 7) Mocked verify_web_preview tags instanceKind="isolated_verify" and rejects self-report PASS
        fake_url = "http://127.0.0.1:51299/index.html"
        fake_ws = "ws://127.0.0.1:9998/devtools/page/1"
        idx = {"n": 0}
        state_seq = [
            {"result": "IDLE"},
            {"result": "IDLE"},
            {"result": "PASS"},
            {"result": "PASS"},
            {"result": "PASS"},
        ]

        class _FakeCDP:
            def __init__(self, _ws: str, timeout: float = 10.0) -> None:
                self.events = []

            def call(self, method: str, params: dict | None = None, timeout: float = 10.0) -> dict:
                if method == "Runtime.evaluate":
                    i = idx["n"]
                    idx["n"] += 1
                    st = state_seq[min(i, len(state_seq) - 1)]
                    if i == 0:
                        return {
                            "result": {
                                "result": {
                                    "value": {
                                        "hasCanvas": False,
                                        "hasSvg": False,
                                        "canvasOk": False,
                                        "nonBlank": False,
                                        "width": 0,
                                        "height": 0,
                                        "state": st,
                                        "dom": {},
                                        "geom": {},
                                    }
                                }
                            }
                        }
                    return {"result": {"result": {"value": {"state": st, "dom": {}, "geom": {}}}}}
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

            def terminate(self):
                return None

            def wait(self, timeout: float = 3.0):
                return 0

            def kill(self):
                return None

        class _FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps([{"type": "page", "webSocketDebuggerUrl": fake_ws}]).encode("utf-8")

        class _FakeOpener:
            def open(self, _u: str, timeout: float = 1.0):
                return _FakeResp()

        with (
            mock.patch.object(web_preview, "_find_chromium_binary", return_value="/usr/bin/fake-chrome"),
            mock.patch.object(web_preview.subprocess, "Popen", return_value=_FakeProc()),
            mock.patch.object(web_preview.urllib.request, "build_opener", return_value=_FakeOpener()),
            mock.patch.object(web_preview, "_MinimalCDPClient", _FakeCDP),
            mock.patch.object(web_preview.time, "sleep", return_value=None),
        ):
            r = web_preview.verify_web_preview(
                url=fake_url,
                hold_ms=100,
                project_id="p_ctrl",
                artifact_digest="dig_123",
                preview_generation=3,
            )
        self.assertFalse(r["ok"], r)
        self.assertEqual(r["instanceKind"], "isolated_verify")
        self.assertEqual(r["projectId"], "p_ctrl")
        self.assertEqual(r["artifactDigest"], "dig_123")
        self.assertEqual(r["previewGeneration"], 3)
        self.assertEqual(r["code"], "UNVERIFIED")
        self.assertEqual(r["reason"], "self_reported_pass_rejected")
        self.assertFalse(r["stageChecklist"]["gameplayVerified"])


class TestTrackD03PhaserAndThreeDiagnostics(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="gc_track_d03_")
        self.base = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_t52_phaser_listener_leak_and_restart_cycles(self) -> None:
        leaky_code = """
        import Phaser from "phaser";
        class PlayScene extends Phaser.Scene {
          create() {
            this.input.on("pointerdown", () => this.scene.restart("PlayScene"));
            window.addEventListener("keydown", this.onKey);
          }
        }
        """
        rep_leaky = inspect_phaser_lifecycle_leaks(leaky_code, file_label="src/PlayScene.js")
        kinds = {f["kind"] for f in rep_leaky["findings"]}
        self.assertIn("phaser_listener_leak_risk", kinds)
        self.assertIn("window_listener_leak_risk", kinds)

        clean_code = """
        import Phaser from "phaser";
        class PlayScene extends Phaser.Scene {
          create() {
            this.input.on("pointerdown", this.onTap, this);
            this.events.once("shutdown", () => {
              this.input.off("pointerdown", this.onTap, this);
              window.removeEventListener("keydown", this.onKey);
            });
            window.addEventListener("keydown", this.onKey);
          }
        }
        """
        rep_clean = inspect_phaser_lifecycle_leaks(clean_code, file_label="src/PlayScene.js")
        self.assertEqual(rep_clean["findings"], [])

        proj = self.base / "phaser_proj"
        (proj / "src").mkdir(parents=True)
        (proj / "src" / "game.js").write_text(
            'const cfg = { pixelArt: true };\n' + leaky_code,
            encoding="utf-8",
        )
        diag = diagnose_phaser_project(proj)
        self.assertTrue(diag["usesPhaser"])
        self.assertTrue(diag["hasPixelArtConfig"])
        self.assertFalse(diag["ok"])
        self.assertGreaterEqual(diag["leakRiskCount"], 1)

        # 10 restart cycles: clean vs leaked vs duplicate trigger
        ok_cycles = [{"listenerCount": 2, "triggersPerInput": 1} for _ in range(10)]
        self.assertTrue(check_phaser_restart_cycles(ok_cycles)["ok"])

        leak_cycles = [{"listenerCount": 2 + i, "triggersPerInput": 1} for i in range(10)]
        r_leak = check_phaser_restart_cycles(leak_cycles)
        self.assertFalse(r_leak["ok"])
        self.assertEqual(r_leak["reason"], "listener_leak_detected")
        self.assertEqual(r_leak["listenerGrowth"], 9)

        dup_cycles = [{"listenerCount": 2, "triggersPerInput": 1 if i < 3 else 2} for i in range(10)]
        r_dup = check_phaser_restart_cycles(dup_cycles)
        self.assertFalse(r_dup["ok"])
        self.assertEqual(r_dup["reason"], "duplicate_input_trigger")

    def test_t53_t54_three_glb_preflight_webgl2_fallback_and_disposal_trend(self) -> None:
        proj = self.base / "three_proj"
        (proj / "src").mkdir(parents=True)
        _make_minimal_glb(proj / "assets" / "hero.glb", triangles=1)
        (proj / "assets" / "broken.glb").write_bytes(b"not a valid glb")
        (proj / "src" / "viewer.js").write_text(
            """
            import * as THREE from "three";
            import { GLTFLoader } from "three/examples/jsm/loaders/GLTFLoader.js";
            const loader = new GLTFLoader();
            loader.load("./assets/hero.glb");
            new THREE.TextureLoader().load("./assets/missing_albedo.png");
            const camera = new THREE.PerspectiveCamera(45, 1, 0.1, 100);
            const raycaster = new THREE.Raycaster();
            const renderer = new THREE.WebGLRenderer();
            requestAnimationFrame(() => {});
            """,
            encoding="utf-8",
        )
        diag = diagnose_three_project(proj)
        self.assertTrue(diag["usesThree"])
        self.assertTrue(diag["hasCamera"])
        self.assertTrue(diag["hasRaycaster"])
        self.assertEqual(diag["glbCount"], 2)
        self.assertFalse(diag["ok"])
        self.assertIn("./assets/missing_albedo.png", diag["missingAssets"])
        self.assertFalse(diag["webgl2Fallback"]["hasContextLostHandler"])
        self.assertFalse(diag["webgl2Fallback"]["hasContextRestoredHandler"])
        self.assertFalse(diag["webgl2Fallback"]["hasWebgl2CheckOrFallback"])
        self.assertTrue(any("webglcontextlost" in w for w in diag["warnings"]))

        # Verify hero.glb passed glb_preflight while broken.glb failed
        by_path = {r["path"]: r for r in diag["glbReports"]}
        self.assertTrue(by_path["assets/hero.glb"]["passed"])
        self.assertFalse(by_path["assets/broken.glb"]["passed"])

        # 10 refreshes disposal trend: stable vs leaking
        stable = [
            {"geometries": 4, "textures": 3, "materials": 2, "renderers": 1, "listeners": 2, "rafHandles": 1}
            for _ in range(10)
        ]
        self.assertTrue(check_three_disposal_trend(stable)["ok"])

        leaking = [
            {"geometries": 4 + i * 2, "textures": 3 + i, "materials": 2, "renderers": 1, "listeners": 2 + i, "rafHandles": 1}
            for i in range(10)
        ]
        r_trend = check_three_disposal_trend(leaking)
        self.assertFalse(r_trend["ok"])
        self.assertEqual(r_trend["reason"], "resource_leak_detected")
        self.assertIn("geometries", r_trend["leakedResources"])
        self.assertIn("textures", r_trend["leakedResources"])
        self.assertIn("listeners", r_trend["leakedResources"])


class TestTrackDP103CanvasSamplingAndControls(unittest.TestCase):
    """P1-03: Full-canvas bounded scaling probe + same-page pause/resume/restart/wrong-key controls."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="gc_track_d_p103_")
        self.proj = Path(self._tmp.name) / "canvas_proj"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_canvas_sampling_detects_content_outside_top_left_and_rejects_wrong_key(self) -> None:
        browser_bin = web_preview._find_chromium_binary()
        if not browser_bin:
            self.skipTest("No local Chrome/Edge binary available")

        initialize_web_project(self.proj, title="Canvas Split Test", project_id="p_p103")
        game_js = self.proj / "src" / "game.js"
        # Blank neutral template must remain browser_loaded (ok=False)
        ctx = {"projectId": "p_p103", "projectRoot": str(self.proj), "engineKind": "web"}
        r_blank = asyncio.run(web_rt.invoke(None, "web.verify", {}, ctx))
        self.assertFalse(r_blank["ok"], r_blank)
        self.assertEqual(r_blank["verifiedLevel"], "browser_loaded")
        self.assertFalse(r_blank["canvasNonBlank"])

        # 800x450 canvas: solid top-left 200x200 (would fool old unscaled sampler), real game content on right half.
        split_code = """export function createGame(port){
          const c = port.getCanvas().getContext("2d");
          let paused = false, counter = 7;
          function paint(){
            c.fillStyle = paused ? "red" : "blue";
            c.fillRect(0, 0, 800, 450);
            c.fillStyle = "gold";
            c.fillRect(400, 0, 400, 450);
          }
          paint();
          window.addEventListener("keydown", e => {
            if (e.code === "KeyP") paused = !paused;
            if (e.code === "KeyR") counter = 0;
            paint();
          });
          return { getState: () => ({ paused, counter }) };
        }"""
        game_js.write_text(split_code, encoding="utf-8")

        r_p = asyncio.run(
            web_rt.invoke(None, "web.verify", {"inputKey": "p", "expect": {"path": "paused", "op": "change"}}, ctx)
        )
        self.assertTrue(r_p["ok"], r_p)
        self.assertTrue(r_p["canvasNonBlank"], r_p)
        self.assertEqual(r_p["verifiedLevel"], "interaction_verified")

        r_r = asyncio.run(
            web_rt.invoke(None, "web.verify", {"inputKey": "r", "expect": {"path": "counter", "op": "decrease"}}, ctx)
        )
        self.assertTrue(r_r["ok"], r_r)
        self.assertTrue(r_r["canvasNonBlank"], r_r)
        self.assertEqual(r_r["verifiedLevel"], "interaction_verified")

        # Unbound default key and wrong expected target must stay rejected
        r_unbound = asyncio.run(web_rt.invoke(None, "web.verify", {}, ctx))
        self.assertFalse(r_unbound["ok"], r_unbound)
        self.assertTrue(r_unbound["canvasNonBlank"])
        self.assertEqual(r_unbound["verifiedLevel"], "render_verified")

        r_wrong = asyncio.run(
            web_rt.invoke(None, "web.verify", {"inputKey": "p", "expect": {"path": "counter", "op": "decrease"}}, ctx)
        )
        self.assertFalse(r_wrong["ok"], r_wrong)

    def test_same_page_pause_resume_restart_and_unbound_key_controls(self) -> None:
        """Single live preview page: running advances -> P freezes -> P resumes -> R resets from non-initial state -> unbound key no-ops."""
        browser_bin = web_preview._find_chromium_binary()
        if not browser_bin:
            self.skipTest("No local Chrome/Edge binary available")

        initialize_web_project(self.proj, title="Same Page Loop", project_id="p_samepage")
        (self.proj / "index.html").write_text(
            """<!doctype html>
<html>
<head><meta charset="utf-8"><title>Same Page Loop</title></head>
<body>
  <canvas id="game-canvas" width="800" height="450"></canvas>
  <script>
    const cv = document.getElementById("game-canvas");
    const g = cv.getContext("2d");
    let progress = 0, paused = false, lastKey = "none";
    function paint() {
      g.fillStyle = "#102030";
      g.fillRect(0, 0, 800, 450);
      g.fillStyle = paused ? "#e5534b" : "#57ab5a";
      g.fillRect(500, 200, 120, 60);
    }
    window.setInterval(() => {
      if (!paused) { progress += 1; paint(); }
    }, 50);
    window.addEventListener("keydown", (ev) => {
      lastKey = ev.code || ev.key;
      if (ev.code === "KeyP") { paused = !paused; paint(); }
      if (ev.code === "KeyR") { progress = 0; paused = false; paint(); }
    });
    paint();
    window.__GAMECRAFT_WEB_STATE__ = () => ({ progress, paused, lastKey });
  </script>
</body>
</html>""",
            encoding="utf-8",
        )
        built = build_web_project(self.proj, project_id="p_samepage")
        self.assertTrue(built["ok"], built)
        mgr = web_rt.get_preview_manager()
        started = mgr.start(
            project_id="p_samepage",
            serve_dir=built["snapshotDir"],
            artifact_id=built["artifactId"],
            source_revision=built["sourceRevision"],
            artifact_digest=built["artifactDigest"],
        )
        self.assertTrue(started["ok"], started)
        tmp_prof = tempfile.mkdtemp(prefix="gc_p103_samepage_")
        proc = subprocess.Popen(
            [
                browser_bin,
                "--headless=new",
                "--disable-gpu",
                "--disable-dev-shm-usage",
                "--no-first-run",
                "--no-default-browser-check",
                "--no-proxy-server",
                "--no-service-autorun",
                "--disable-crash-reporter",
                "--disable-background-networking",
                "--disable-extensions",
                "--disable-sync",
                "--disable-component-update",
                "--disable-features=msEdgeAccountConsistency,Translate",
                f"--user-data-dir={tmp_prof}",
                "--window-size=800,500",
                started["url"],
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            ctx = {"projectId": "p_samepage", "projectRoot": str(self.proj)}
            obs = {}
            deadline = time.time() + 25.0
            while time.time() < deadline:
                obs = asyncio.run(web_rt.invoke(None, "web.observe_frame", {}, ctx))
                if obs.get("ok") and obs.get("pageConnected") and obs.get("frameVisible"):
                    break
                time.sleep(0.15)
            self.assertTrue(obs.get("ok") and obs.get("pageConnected"), obs)

            # 1) Confirm running advances progress > 0 (query live client state via unbound key 'z' ACK)
            time.sleep(0.25)
            res_init = asyncio.run(
                web_rt.invoke(None, "web.input", {"event": {"kind": "key_press", "key": "z", "holdMs": 30}, "ackTimeoutSeconds": 3.0}, ctx)
            )
            self.assertTrue(res_init["ok"] and res_init["clientAcked"], res_init)
            p_initial = int((res_init.get("stateSummary") or {}).get("progress") or 0)
            self.assertGreater(p_initial, 0)

            # 2) Press P -> pause & verify progress freezes
            res_pause = asyncio.run(
                web_rt.invoke(None, "web.input", {"event": {"kind": "key_press", "key": "p", "holdMs": 30}, "ackTimeoutSeconds": 3.0}, ctx)
            )
            self.assertTrue(res_pause["ok"] and res_pause["clientAcked"], res_pause)
            st_pause = res_pause.get("stateSummary") or {}
            self.assertTrue(st_pause.get("paused"), st_pause)
            p_paused_1 = int(st_pause.get("progress") or 0)
            time.sleep(0.25)
            # Negative control: unbound key 'z' must not unpause or reset progress
            res_unbound = asyncio.run(
                web_rt.invoke(None, "web.input", {"event": {"kind": "key_press", "key": "z", "holdMs": 30}, "ackTimeoutSeconds": 3.0}, ctx)
            )
            self.assertTrue(res_unbound["ok"] and res_unbound["clientAcked"], res_unbound)
            st_after_z = res_unbound.get("stateSummary") or {}
            self.assertTrue(st_after_z.get("paused"), st_after_z)
            self.assertEqual(int(st_after_z.get("progress") or 0), p_paused_1)

            # 3) Press P again -> resume & verify progress continues advancing
            res_resume = asyncio.run(
                web_rt.invoke(None, "web.input", {"event": {"kind": "key_press", "key": "p", "holdMs": 30}, "ackTimeoutSeconds": 3.0}, ctx)
            )
            self.assertTrue(res_resume["ok"] and res_resume["clientAcked"], res_resume)
            self.assertFalse((res_resume.get("stateSummary") or {}).get("paused"))
            time.sleep(0.25)
            res_prog = asyncio.run(
                web_rt.invoke(None, "web.input", {"event": {"kind": "key_press", "key": "z", "holdMs": 30}, "ackTimeoutSeconds": 3.0}, ctx)
            )
            p_before_reset = int((res_prog.get("stateSummary") or {}).get("progress") or 0)
            self.assertGreater(p_before_reset, p_paused_1)

            # 4) Press R in non-initial state -> resets progress back toward 0 and continues advancing
            res_reset = asyncio.run(
                web_rt.invoke(None, "web.input", {"event": {"kind": "key_press", "key": "r", "holdMs": 30}, "ackTimeoutSeconds": 3.0}, ctx)
            )
            self.assertTrue(res_reset["ok"] and res_reset["clientAcked"], res_reset)
            p_after_reset = int((res_reset.get("stateSummary") or {}).get("progress") or 0)
            self.assertLess(p_after_reset, p_before_reset)
            time.sleep(0.25)
            res_post = asyncio.run(
                web_rt.invoke(None, "web.input", {"event": {"kind": "key_press", "key": "z", "holdMs": 30}, "ackTimeoutSeconds": 3.0}, ctx)
            )
            p_post = int((res_post.get("stateSummary") or {}).get("progress") or 0)
            self.assertGreater(p_post, p_after_reset)
        finally:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            shutil.rmtree(tmp_prof, ignore_errors=True)
            mgr.stop(project_id="p_samepage")


if __name__ == "__main__":
    unittest.main()
