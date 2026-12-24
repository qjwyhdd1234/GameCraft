"""Batch 1 (Three Master Plans + ba00fc5 Review Remediation) end-to-end regression tests.

Covers:
- P0-01 / G1: Strict selective undo validation (empty/whitespace/null/type/alias conflicts rejected with zero writes)
- P1-01 / G1 + P2: Ordinary multi-op run_turn() populates operationReceipt.recoveries & no KeyError: 'provider'
- P1-02 / V2: Honest separated visual states; failed/unparseable ask never sets providerReceivedImages or visualReviewed
- P1-03 / V2: cli_agy supports_images() == False & surfaces VISION_UNAVAILABLE without relaxing isolation
- P1-04 / V1: api_viewport_stream_snapshot_freeze succeeds with real JPEG dimensions & cleans up file on DB failure
- P1-05 / V1/V6: Real PNG/JPEG/WebP dimensions, unknown dimensions -> comparable=False, requestedCamera vs measured camera
- P1-06 / S1: Single-source outbound tool schemas + opt-in skills.search(include="first")
- P1-07 / G4: JSON-escaped length budget in project.read_range + preserved pagination keys in loop.summarize
"""

from __future__ import annotations

import asyncio
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from gas.agent import models as m_mod
from gas.agent.orchestrator import AgentOrchestrator
from gas.agent.runtime import evidence, loop, project, providers, scene, tools
from gas.agent.runtime.contracts import Binding
from gas.config import ConfigStore
from gas.db import StudioDB


def _make_png(width: int, height: int) -> bytes:
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr + b"\x00\x00\x00\x00"


def _make_jpeg(width: int, height: int) -> bytes:
    # Minimal valid SOI + SOF0 segment with exact width/height + EOI
    sof0_payload = struct.pack(">BHHB", 8, height, width, 3) + b"\x01\x11\x00\x02\x11\x00\x03\x11\x00"
    sof0 = b"\xff\xc0" + struct.pack(">H", len(sof0_payload) + 2) + sof0_payload
    return b"\xff\xd8" + sof0 + b"\xff\xd9"


def _make_webp_vp8x(width: int, height: int) -> bytes:
    w_minus = (width - 1).to_bytes(3, "little")
    h_minus = (height - 1).to_bytes(3, "little")
    vp8x_data = b"\x00\x00\x00\x00" + w_minus + h_minus
    chunk = b"VP8X" + struct.pack("<I", len(vp8x_data)) + vp8x_data
    return b"RIFF" + struct.pack("<I", 4 + len(chunk)) + b"WEBP" + chunk


def _make_agent(td_p: Path, *, provider: str = "openai_compat", model: str = "gpt-4.1"):
    proj = td_p / "proj"
    proj.mkdir(exist_ok=True)
    data_dir = td_p / "data"
    data_dir.mkdir(exist_ok=True)
    cfg = ConfigStore(data_dir / "config.json")
    cfg.save(
        {
            "activeProjectId": "p1",
            "projects": [{"id": "p1", "name": "P1", "root": str(proj), "kind": "roblox"}],
            "engine": {
                "provider": provider,
                "openaiApiKey": "sk-test",
                "openaiBaseUrl": "http://127.0.0.1:9/v1",
                "model": model,
                "openaiModel": model,
            },
            "ui": {"theme": "dark", "splitRatio": 0.34},
        }
    )
    db = StudioDB(data_dir / "studio.db")
    sess = db.create_session("p1", "batch1-test")
    agent = AgentOrchestrator(cfg, db, None)  # type: ignore[arg-type]
    return proj, data_dir, cfg, db, sess, agent


class Batch1ThreePlansTests(unittest.TestCase):
    def test_p0_01_and_p1_01_ordinary_multi_file_recoveries_and_strict_undo(self) -> None:
        import gas.app as app_mod

        with tempfile.TemporaryDirectory() as td:
            proj, _data_dir, cfg, db, sess, _agent = _make_agent(Path(td))
            app = app_mod.create_app(config_store=cfg, db=db)
            client = TestClient(app)

            step = {"n": 0}

            async def _fake_chat(self_adapter, *, messages, tools=None, timeout=240.0, max_429_retries=0):
                step["n"] += 1
                if step["n"] == 1:
                    d = {"kind": "call", "tool": "project.create", "args": {"path": "a.txt", "content": "alpha"}}
                elif step["n"] == 2:
                    d = {"kind": "call", "tool": "project.create", "args": {"path": "b.txt", "content": "beta"}}
                else:
                    d = {"kind": "finish", "message": "已创建 a.txt 和 b.txt"}
                return {"model": self_adapter.model, "choices": [{"message": {"content": json.dumps(d)}}]}

            with mock.patch.object(m_mod.OpenAICompatAdapter, "chat", new=_fake_chat):
                turn_resp = client.post(
                    "/api/chat/turn",
                    json={
                        "session_id": sess["id"],
                        "project_id": "p1",
                        "message": "创建 a.txt 和 b.txt",
                        "request_id": "req_p0_01_multi",
                    },
                )

            self.assertEqual(turn_resp.status_code, 200, turn_resp.text)
            res = turn_resp.json()
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["status"], "completed")
            self.assertTrue((proj / "a.txt").is_file())
            self.assertTrue((proj / "b.txt").is_file())

            # P1-01: Ordinary completed multi-op turn MUST populate receipt.recoveries
            receipt = res["operationReceipt"]
            recoveries = receipt.get("recoveries")
            self.assertIsInstance(recoveries, list)
            self.assertEqual(len(recoveries), 2)
            self.assertEqual({r["target"] for r in recoveries}, {"a.txt", "b.txt"})
            self.assertTrue(all(r["kind"] == "undo" and r["operationId"] and r["undoable"] for r in recoveries))

            run_id = res["runId"]
            op_b = next(r["operationId"] for r in recoveries if r["target"] == "b.txt")

            # P0-01: Explicit invalid operationId / operation_id / scope conflicts MUST be rejected with ZERO writes
            for payload in (
                {"projectId": "p1", "sessionId": sess["id"], "undoToken": run_id, "operationId": ""},
                {"projectId": "p1", "sessionId": sess["id"], "undoToken": run_id, "operationId": "   "},
                {"projectId": "p1", "sessionId": sess["id"], "undoToken": run_id, "operationId": None},
                {"projectId": "p1", "sessionId": sess["id"], "undoToken": run_id, "operationId": 123},
                {"projectId": "p1", "sessionId": sess["id"], "undoToken": run_id, "operation_id": ""},
                {"projectId": "p1", "sessionId": sess["id"], "undoToken": run_id, "operationId": "nonexistent_op"},
                {
                    "projectId": "p1",
                    "sessionId": sess["id"],
                    "undoToken": run_id,
                    "operationId": op_b,
                    "operation_id": "other_op",
                },
                {
                    "projectId": "p1",
                    "sessionId": sess["id"],
                    "undoToken": run_id,
                    "scope": "turn",
                    "operationId": op_b,
                },
                {
                    "projectId": "p1",
                    "sessionId": sess["id"],
                    "undoToken": run_id,
                    "scope": "operation",
                },
            ):
                resp = client.post("/api/agent/undo", json=payload)
                self.assertEqual(resp.status_code, 200, resp.text)
                body = resp.json()
                self.assertFalse(body["ok"], f"Expected rejection for {payload}, got {body}")
                self.assertTrue((proj / "a.txt").is_file(), f"a.txt deleted on invalid payload {payload}")
                self.assertTrue((proj / "b.txt").is_file(), f"b.txt deleted on invalid payload {payload}")

            # Valid single-op undo via HTTP deletes ONLY b.txt
            ok_resp = client.post(
                "/api/agent/undo",
                json={"projectId": "p1", "sessionId": sess["id"], "undoToken": run_id, "operationId": op_b},
            )
            self.assertEqual(ok_resp.status_code, 200, ok_resp.text)
            body = ok_resp.json()
            self.assertTrue(body["ok"], body)
            self.assertEqual(body["undone"], [op_b])
            self.assertTrue((proj / "a.txt").is_file())
            self.assertFalse((proj / "b.txt").is_file())

            # Legacy full-turn undo (neither scope nor operationId passed) undoes remaining a.txt
            legacy_resp = client.post(
                "/api/agent/undo",
                json={"projectId": "p1", "sessionId": sess["id"], "undoToken": run_id},
            )
            self.assertEqual(legacy_resp.status_code, 200, legacy_resp.text)
            self.assertTrue(legacy_resp.json()["ok"], legacy_resp.json())
            self.assertFalse((proj / "a.txt").is_file())

    def test_p1_02_honest_visual_states_on_failed_and_unparseable_ask(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            _proj, data_dir, _cfg, _db, sess, agent = _make_agent(td_p)
            ev = evidence.save_screenshot_evidence(
                data_dir, "p1", sess["id"], "run_prev", _make_png(320, 240), label="shot"
            )

            # Case 1: client.ask raises on the multimodal turn -> providerReceivedImages empty & visualReviewed False
            step = {"n": 0}

            async def _failing_ask(self_adapter, *, messages, tools=None, timeout=240.0, max_429_retries=0):
                step["n"] += 1
                if step["n"] == 1:
                    d = {
                        "kind": "observe",
                        "tool": "evidence.read",
                        "args": {"evidenceId": ev["evidenceId"], "visual": True},
                    }
                    return {"model": self_adapter.model, "choices": [{"message": {"content": json.dumps(d)}}]}
                raise RuntimeError("upstream 502 vision timeout")

            with mock.patch.object(m_mod.OpenAICompatAdapter, "chat", new=_failing_ask):
                res_fail = asyncio.run(
                    agent.run_turn(
                        session_id=sess["id"],
                        user_text="查看上次截图",
                        request_id="req_vis_fail",
                        allow_studio=False,
                    )
                )

            self.assertFalse(res_fail["ok"])
            wf_fail = res_fail["workflow"]
            self.assertNotIn("providerReceivedImages", wf_fail)
            self.assertFalse(wf_fail["gate"]["visualReviewed"])
            vs_fail = wf_fail["visualState"]
            self.assertTrue(vs_fail["imagePrepared"])
            self.assertTrue(vs_fail["imageSubmitted"])
            self.assertFalse(vs_fail["imageResponseReceived"])
            self.assertFalse(vs_fail["visualReviewed"])

            # Case 2: client.ask returns unparseable text -> imageResponseReceived True, visualReviewed False
            step2 = {"n": 0}

            async def _unparseable_ask(self_adapter, *, messages, tools=None, timeout=240.0, max_429_retries=0):
                step2["n"] += 1
                if step2["n"] == 1:
                    d = {
                        "kind": "observe",
                        "tool": "evidence.read",
                        "args": {"evidenceId": ev["evidenceId"], "visual": True},
                    }
                    return {"model": self_adapter.model, "choices": [{"message": {"content": json.dumps(d)}}]}
                return {"model": self_adapter.model, "choices": [{"message": {"content": "NOT VALID JSON"}}]}

            with mock.patch.object(m_mod.OpenAICompatAdapter, "chat", new=_unparseable_ask):
                res_bad = asyncio.run(
                    agent.run_turn(
                        session_id=sess["id"],
                        user_text="查看上次截图2",
                        request_id="req_vis_unparseable",
                        allow_studio=False,
                    )
                )

            self.assertFalse(res_bad["ok"])
            wf_bad = res_bad["workflow"]
            self.assertFalse(wf_bad["gate"]["visualReviewed"])
            self.assertTrue(wf_bad["visualState"]["imageResponseReceived"])
            self.assertFalse(wf_bad["visualState"]["visualReviewed"])

            # Case 3: Successful multimodal turn -> visualReviewed True
            step3 = {"n": 0}

            async def _ok_ask(self_adapter, *, messages, tools=None, timeout=240.0, max_429_retries=0):
                step3["n"] += 1
                if step3["n"] == 1:
                    d = {
                        "kind": "observe",
                        "tool": "evidence.read",
                        "args": {"evidenceId": ev["evidenceId"], "visual": True},
                    }
                else:
                    d = {
                        "kind": "finish",
                        "message": "已查看截图",
                        "visualAssessment": {
                            "evidenceId": ev["evidenceId"],
                            "status": "reviewed",
                            "visibility": "full",
                        },
                    }
                return {"model": self_adapter.model, "choices": [{"message": {"content": json.dumps(d)}}]}

            with mock.patch.object(m_mod.OpenAICompatAdapter, "chat", new=_ok_ask):
                res_ok = asyncio.run(
                    agent.run_turn(
                        session_id=sess["id"],
                        user_text="查看上次截图3",
                        request_id="req_vis_ok",
                        allow_studio=False,
                    )
                )

            self.assertTrue(res_ok["ok"])
            wf_ok = res_ok["workflow"]
            self.assertTrue(wf_ok["gate"]["visualReviewed"])
            self.assertTrue(wf_ok["visualState"]["imageResponseReceived"])
            self.assertTrue(wf_ok["visualState"]["visualReviewed"])
            self.assertEqual(len(wf_ok["providerReceivedImages"]), 1)

    def test_p1_03_cli_agy_reports_vision_unavailable_honestly(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            _proj, data_dir, cfg, _db, sess, agent = _make_agent(td_p, provider="cli_agy", model="gemini-3-pro")
            p_agy = providers.Provider(
                cfg.load()["engine"],
                "cli_agy",
                "gemini-3-pro",
                "high",
            )
            self.assertFalse(p_agy.supports_images())

            ev = evidence.save_screenshot_evidence(
                data_dir, "p1", sess["id"], "run_agy", _make_png(160, 120), label="agy"
            )
            step = {"n": 0}

            async def _fake_cli_ask(self_prov, system, prompt, images=()):
                step["n"] += 1
                # Must never receive runtime evidence images under cli_agy
                self.assertEqual(tuple(images), ())
                if step["n"] == 1:
                    d = {
                        "kind": "observe",
                        "tool": "evidence.read",
                        "args": {"evidenceId": ev["evidenceId"], "visual": True},
                    }
                else:
                    payload = json.loads(prompt)
                    last = payload["results"][-1]
                    self.assertEqual(last["data"]["visualStatus"], "VISION_UNAVAILABLE")
                    self.assertFalse(last["data"]["visualAttachedForNextTurn"])
                    d = {"kind": "finish", "message": "当前通道不支持图像输入"}
                return {"text": json.dumps(d), "usage": {"prompt_tokens": 10, "completion_tokens": 10}}

            with mock.patch.object(providers.Provider, "ask", new=_fake_cli_ask):
                res = asyncio.run(
                    agent.run_turn(
                        session_id=sess["id"],
                        user_text="查看截图",
                        request_id="req_agy_vis",
                        allow_studio=False,
                    )
                )

            self.assertTrue(res["ok"])
            self.assertTrue(res["workflow"].get("visualInputUnsupported"))
            self.assertEqual(res["workflow"].get("visualStatus"), "VISION_UNAVAILABLE")
            self.assertFalse(res["workflow"]["gate"]["visualReviewed"])

    def test_p1_04_viewport_snapshot_freeze_succeeds_and_cleans_up_on_db_error(self) -> None:
        import gas.app as app_mod

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            _proj, data_dir, cfg, db, _sess, _agent = _make_agent(td_p)
            snap_dir = data_dir / "snapshots"
            snap_dir.mkdir(parents=True, exist_ok=True)
            jpeg_bytes = _make_jpeg(640, 360)

            class _FakeStream:
                def __init__(self, _bridge):
                    pass

                def get_latest_frame_jpeg(self):
                    return (jpeg_bytes, 640, 360)

                def status(self):
                    return {"activeFocus": None}

                def stop(self):
                    pass

            with (
                mock.patch.object(app_mod, "ViewportStreamManager", _FakeStream),
                mock.patch.object(app_mod, "SNAPSHOTS_DIR", snap_dir),
            ):
                app = app_mod.create_app(config_store=cfg, db=db)
                client = TestClient(app, raise_server_exceptions=False)

                resp = client.post("/api/viewport-stream/snapshot-freeze", json={"projectId": "p1"})
                self.assertEqual(resp.status_code, 200, resp.text)
                body = resp.json()
                self.assertTrue(body["ok"], body)
                snap = body["snapshot"]
                self.assertEqual(snap["meta"]["imageWidth"], 640)
                self.assertEqual(snap["meta"]["imageHeight"], 360)
                self.assertEqual(snap["meta"]["alignment"], "image_only")
                self.assertIsNone(snap["meta"]["camera"])
                self.assertTrue(Path(snap["image_path"]).is_file())

                # DB failure must NOT leave any orphan file in snap_dir
                before_files = set(snap_dir.rglob("*"))
                with mock.patch.object(db, "create_snapshot", side_effect=RuntimeError("db write failed")):
                    fail_resp = client.post("/api/viewport-stream/snapshot-freeze", json={"projectId": "p1"})
                self.assertEqual(fail_resp.status_code, 500)
                after_files = set(snap_dir.rglob("*"))
                self.assertEqual(before_files, after_files, "Orphan snapshot file leaked on DB failure")

    def test_p1_05_image_dimensions_unknown_comparability_and_requested_camera(self) -> None:
        self.assertEqual(evidence._image_dimensions(_make_png(800, 600)), (800, 600, "image/png"))
        self.assertEqual(evidence._image_dimensions(_make_jpeg(1280, 720)), (1280, 720, "image/jpeg"))
        self.assertEqual(evidence._image_dimensions(_make_webp_vp8x(512, 384)), (512, 384, "image/webp"))
        self.assertEqual(evidence._image_dimensions(b"not-an-image"), (None, None, "application/octet-stream"))

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            same_cam = {"position": [0, 10, 20], "lookAt": [0, 0, 0], "fov": 70, "viewportSize": [1280, 720]}
            ev1 = evidence.save_screenshot_evidence(
                td_p,
                "p1",
                "s1",
                "r1",
                b"corrupt-bytes-1",
                studio_id="st1",
                scene_identity_key="id_1",
                generation=1,
                label="u1",
                camera=same_cam,
            )
            ev2 = evidence.save_screenshot_evidence(
                td_p,
                "p1",
                "s1",
                "r1",
                b"corrupt-bytes-2",
                studio_id="st1",
                scene_identity_key="id_1",
                generation=1,
                label="u2",
                camera=same_cam,
            )
            ctx = {"dataDir": str(td_p), "projectId": "p1", "sessionId": "s1", "runId": "r1"}
            cmp_res = asyncio.run(
                evidence.invoke(
                    None,
                    "evidence.compare",
                    {"beforeEvidenceId": ev1["evidenceId"], "afterEvidenceId": ev2["evidenceId"]},
                    ctx,
                )
            )
            self.assertTrue(cmp_res["ok"])
            self.assertFalse(cmp_res["data"]["sameDimensions"])
            self.assertFalse(cmp_res["data"]["comparable"])
            self.assertEqual(cmp_res["data"]["comparabilityReason"], "dimensions_unknown")

            # scene.capture separates requestedCamera from measured camera
            class _FakeBridge:
                async def list_studios(self, **_kw):
                    return [{"id": "st1", "mode": "Edit", "reachable": True, "file": "demo.rbxl", "connected": True}]

                async def capture_edit_viewport(self):
                    return _make_jpeg(640, 480)

            s_ctx = {
                "dataDir": str(td_p),
                "projectId": "p1",
                "sessionId": "s1",
                "runId": "r1",
                "studioId": "st1",
                "studioFile": "demo.rbxl",
                "studioTarget": {"file": "demo.rbxl", "name": None, "placeName": None, "placeId": None, "universeId": None},
                "sceneIdentity": "id_1",
                "sceneSelection": [],
                "context_ok": lambda: True,
            }
            sc = scene._Scene(_FakeBridge(), s_ctx)  # type: ignore[arg-type]
            with mock.patch.object(scene, "_target", new=mock.AsyncMock(return_value=sc.target)):
                cap_res = asyncio.run(
                    sc.capture({"label": "front", "cameraPosition": [0, 10, 20], "lookAtPosition": [0, 0, 0]})
                )
            self.assertTrue(cap_res["ok"])
            cap_data = cap_res["data"]
            self.assertEqual(cap_data["width"], 640)
            self.assertEqual(cap_data["height"], 480)
            self.assertIsNone(cap_data["camera"])
            self.assertEqual(cap_data["requestedCamera"], {"position": [0, 10, 20], "lookAt": [0, 0, 0]})
            self.assertEqual(cap_data["alignment"], "image_only")

    def test_p1_06_outbound_tool_schemas_and_opt_in_skills_search(self) -> None:
        reg = tools.registry({"mode": "agent", "allowStudio": False})
        self.assertIn("sections", reg["skills.read"][0])
        self.assertIn("include", reg["skills.search"][0])
        self.assertIn("sections", reg["skills.search"][0])
        self.assertIn("mode", reg["evidence.read"][0])
        self.assertIn("rebind", reg["evidence.read"][0])
        self.assertIn("attachImage", reg["evidence.read"][0])
        self.assertIn("includeBase64", reg["evidence.read"][0])

        # Default skills.search returns candidates only (no firstSkillContent)
        default_res = asyncio.run(tools.knowledge(None, "skills.search", {"query": "roblox", "limit": 3}, {}))
        self.assertTrue(default_res["ok"])
        self.assertNotIn("firstSkillContent", default_res["data"])

        # Opt-in include='first' attaches top skill content
        if default_res["data"].get("results"):
            opt_res = asyncio.run(
                tools.knowledge(
                    None,
                    "skills.search",
                    {"query": "roblox", "limit": 3, "include": "first", "maxChars": 1200},
                    {},
                )
            )
            self.assertTrue(opt_res["ok"], opt_res)
            self.assertIn("firstSkillContent", opt_res["data"])
            self.assertTrue(opt_res["data"]["firstSkillContent"]["ok"])

    def test_p1_07_escaped_single_line_pagination_and_summarize_preserves_cursor(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            root = td_p / "proj"
            data_dir = td_p / "data"
            root.mkdir()
            data_dir.mkdir()
            raw_content = '"' * 45000
            (root / "quotes.json").write_text(raw_content, encoding="utf-8")

            reconstructed: list[str] = []
            cursor = ""
            steps = 0
            ctx = {"root": root, "dataDir": data_dir, "context_ok": lambda: True}
            while True:
                steps += 1
                self.assertLess(steps, 20, "Pagination did not terminate")
                args = {"path": "quotes.json", "maxChars": 25000}
                if cursor:
                    args["cursor"] = cursor
                r = asyncio.run(project.invoke(None, "project.read_range", args, ctx))
                self.assertTrue(r["ok"], r)
                summarized = loop.summarize(r)
                # Ensure summarize never drops nextCursor or eof
                self.assertIn("eof", summarized)
                if not r["eof"]:
                    self.assertIn("nextCursor", summarized)
                    self.assertEqual(summarized["nextCursor"], r["nextCursor"])
                reconstructed.append(r["content"])
                if r["eof"]:
                    break
                cursor = r["nextCursor"]

            self.assertEqual("".join(reconstructed), raw_content)

            # Direct summarize truncation check: even when payload > 36000, nextCursor/eof/version survive
            oversized = {
                "ok": True,
                "summary": "big",
                "nextCursor": "L1:C100@ver123",
                "eof": False,
                "version": "ver123",
                "path": "huge.txt",
                "content": "x" * 50000,
            }
            s_out = loop.summarize(oversized)
            self.assertTrue(s_out["truncated"])
            self.assertEqual(s_out["nextCursor"], "L1:C100@ver123")
            self.assertFalse(s_out["eof"])
            self.assertEqual(s_out["version"], "ver123")
            self.assertEqual(s_out["path"], "huge.txt")


if __name__ == "__main__":
    unittest.main()
