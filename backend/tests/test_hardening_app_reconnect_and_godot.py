"""Tests for RunStreamHub WebSocket reconnect/replay integration and first-class Godot 4 project support."""

from __future__ import annotations

import asyncio
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient

from gas.app import create_app
from gas.config import ConfigStore
from gas.db import StudioDB
from gas.engines.godot4 import inspect_godot_project, lint_godot_project_static


class _FakeSteerBroker:
    def __init__(self) -> None:
        self._notes: dict[str, list[dict[str, Any]]] = {}

    def push(self, session_id: str, text: str) -> dict[str, Any]:
        entry = {"id": f"n_{len(self._notes.get(session_id, [])) + 1}", "text": text}
        self._notes.setdefault(session_id, []).append(entry)
        return entry

    def peek(self, session_id: str) -> list[dict[str, Any]]:
        return list(self._notes.get(session_id, []))

    def has_pending(self, session_id: str) -> bool:
        return bool(self._notes.get(session_id))

    def drain(self, session_id: str) -> list[dict[str, Any]]:
        return self._notes.pop(session_id, [])

    def clear(self, session_id: str) -> None:
        self._notes.pop(session_id, None)


class _ControlledOrchestrator:
    """Minimal orchestrator double with deterministic event gating for WS reconnect tests."""

    def __init__(self, handler: Any = None) -> None:
        self.steer_broker = _FakeSteerBroker()
        self.checkpoints = None
        self.running = False
        self.cancelled_sessions: list[str] = []
        self._handler = handler

    async def run_turn(self, **kwargs: Any) -> dict[str, Any]:
        self.running = True
        session_id = str(kwargs.get("session_id") or "")
        emit = kwargs.get("emit")
        try:
            if self._handler is not None:
                return await self._handler(**kwargs)
            if emit is not None:
                await emit({"type": "done", "ok": True, "reply": "ok"})
            return {"ok": True, "reply": "ok"}
        except asyncio.CancelledError:
            self.cancelled_sessions.append(session_id)
            raise
        finally:
            self.running = False


class TestHardeningAppReconnectAndGodot(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name).resolve()
        self.data_dir = self.tmp / "data"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.seed_proj = self.tmp / "seed_web"
        self.seed_proj.mkdir(parents=True, exist_ok=True)

        self.cfg_store = ConfigStore(self.data_dir / "config.json")
        self.cfg_store.add_project(str(self.seed_proj), name="SeedWeb", kind="web")
        self.seed_pid = self.cfg_store.load()["activeProjectId"]
        self.db = StudioDB(self.data_dir / "studio.sqlite3")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _make_app_client(self, orchestrator: Any = None) -> TestClient:
        if orchestrator is not None:
            with patch("gas.app.AgentOrchestrator", return_value=orchestrator):
                app = create_app(config_store=self.cfg_store, db=self.db)
        else:
            app = create_app(config_store=self.cfg_store, db=self.db)
        return TestClient(app)

    def _create_session(self, project_id: str | None = None) -> str:
        pid = project_id or self.seed_pid
        sess = self.db.create_session(pid, title="reconnect test")
        return str(sess["id"])

    def _receive_until_type(self, ws: Any, target_type: str, max_msgs: int = 20) -> list[dict[str, Any]]:
        seen: list[dict[str, Any]] = []
        for _ in range(max_msgs):
            ev = ws.receive_json()
            seen.append(ev)
            if ev.get("type") == target_type:
                return seen
        raise AssertionError(f"Did not receive event type={target_type!r}; saw={[e.get('type') for e in seen]}")

    # ------------------------------------------------------------------
    # Godot 4 first-class project creation & protection
    # ------------------------------------------------------------------

    def test_new_godot_project_creates_valid_starter_skeleton(self) -> None:
        with self._make_app_client() as client:
            resp = client.post(
                "/api/projects/new-game",
                json={"expectedProjectId": self.seed_pid, "kind": "godot"},
            )
            self.assertEqual(resp.status_code, 200, resp.text)
            data = resp.json()
            new_pid = data["activeProjectId"]
            proj = next(p for p in data["projects"] if p["id"] == new_pid)
            self.assertEqual(proj["kind"], "godot")
            self.assertIn("Godot 4 游戏", proj["name"])
            root = Path(proj["root"])
            self.assertTrue(root.name.startswith("Godot-"))
            self.assertTrue((root / "project.godot").is_file())
            self.assertTrue((root / "scenes" / "main.tscn").is_file())

            info = inspect_godot_project(root)
            self.assertTrue(info["isGodotProject"])
            self.assertEqual(info["project"]["mainScene"], "res://scenes/main.tscn")
            lint = lint_godot_project_static(root)
            self.assertTrue(lint["ok"], lint)
            self.assertEqual(lint["errorCount"], 0)

    def test_add_existing_godot_project_preserves_original_files(self) -> None:
        existing_dir = self.tmp / "existing_godot"
        (existing_dir / "scenes").mkdir(parents=True)
        custom_proj = (
            "; Custom project\n"
            "config_version=5\n\n"
            "[application]\n"
            'config/name="DoNotOverwrite"\n'
            'run/main_scene="res://scenes/custom.tscn"\n'
        )
        custom_scene = '[gd_scene format=3]\n\n[node name="CustomRoot" type="Node3D"]\n'
        (existing_dir / "project.godot").write_text(custom_proj, encoding="utf-8")
        (existing_dir / "scenes" / "custom.tscn").write_text(custom_scene, encoding="utf-8")

        with self._make_app_client() as client:
            resp = client.post(
                "/api/projects",
                json={"root": str(existing_dir), "name": "ExistingGodot", "kind": "godot"},
            )
            self.assertEqual(resp.status_code, 200, resp.text)
            self.assertEqual((existing_dir / "project.godot").read_text(encoding="utf-8"), custom_proj)
            self.assertEqual((existing_dir / "scenes" / "custom.tscn").read_text(encoding="utf-8"), custom_scene)
            self.assertFalse((existing_dir / "scenes" / "main.tscn").exists())

    def test_add_empty_godot_dir_and_session_expected_kind(self) -> None:
        empty_godot = self.tmp / "empty_godot"
        empty_godot.mkdir(parents=True)
        with self._make_app_client() as client:
            resp = client.post(
                "/api/projects",
                json={"root": str(empty_godot), "name": "EmptyGodot", "kind": "godot"},
            )
            self.assertEqual(resp.status_code, 200, resp.text)
            pid = resp.json()["activeProjectId"]
            self.assertTrue((empty_godot / "project.godot").is_file())
            self.assertTrue((empty_godot / "scenes" / "main.tscn").is_file())

            sess_resp = client.post(
                "/api/sessions",
                json={"project_id": pid, "expectedKind": "godot", "title": "Godot Session"},
            )
            self.assertEqual(sess_resp.status_code, 200, sess_resp.text)
            self.assertEqual(sess_resp.json()["project_id"], pid)

    # ------------------------------------------------------------------
    # active-run snapshot endpoint
    # ------------------------------------------------------------------

    def test_active_run_snapshot_endpoint_and_after_seq(self) -> None:
        with self._make_app_client() as client:
            app = client.app
            hub = app.state.run_stream_hub
            self.assertIsNotNone(hub)

            empty = client.get("/api/chat/sessions/missing_sess/active-run")
            self.assertEqual(empty.status_code, 200)
            self.assertFalse(empty.json()["running"])
            self.assertEqual(empty.json()["events"], [])

            sid = self._create_session()
            hub.start_run(sid, "req_snap", project_id=self.seed_pid)
            hub.publish(sid, {"type": "token", "text": "one"}, request_id="req_snap")
            hub.publish(sid, {"type": "token", "text": "two"}, request_id="req_snap")
            hub.publish(sid, {"type": "token", "text": "three"}, request_id="req_snap")

            r_all = client.get(f"/api/chat/sessions/{sid}/active-run?after_seq=0")
            self.assertEqual(r_all.status_code, 200)
            d_all = r_all.json()
            self.assertTrue(d_all["running"])
            self.assertEqual(d_all["requestId"], "req_snap")
            self.assertEqual(d_all["lastSeq"], 3)
            self.assertEqual([e["streamSeq"] for e in d_all["events"]], [1, 2, 3])

            r_after = client.get(f"/api/chat/sessions/{sid}/active-run?after_seq=2")
            self.assertEqual(r_after.status_code, 200)
            self.assertEqual([e["text"] for e in r_after.json()["events"]], ["three"])
            self.assertEqual([e["streamSeq"] for e in r_after.json()["events"]], [3])

    # ------------------------------------------------------------------
    # WebSocket disconnect survival, attach replay + live catch-up
    # ------------------------------------------------------------------

    def test_ws_disconnect_keeps_run_alive_and_attach_replays_then_streams_live(self) -> None:
        gate_after_ev1 = threading.Event()
        gate_before_live = threading.Event()
        ev1_sent = threading.Event()
        ev2_sent = threading.Event()

        async def _handler(**kwargs: Any) -> dict[str, Any]:
            emit = kwargs["emit"]
            await emit({"type": "token", "text": "chunk-1"})
            ev1_sent.set()
            # Wait until WS1 has disconnected before emitting chunk-2 (missed event).
            while not gate_after_ev1.is_set():
                await asyncio.sleep(0.01)
            await emit({"type": "token", "text": "chunk-2-missed"})
            ev2_sent.set()
            # Wait until WS2 has attached so chunk-3 and done arrive as live events.
            while not gate_before_live.is_set():
                await asyncio.sleep(0.01)
            await emit({"type": "token", "text": "chunk-3-live"})
            await emit({"type": "done", "ok": True, "reply": "all-done"})
            return {"ok": True, "reply": "all-done"}

        orch = _ControlledOrchestrator(_handler)
        sid = self._create_session()
        with self._make_app_client(orch) as client:
            with client.websocket_connect(f"/ws/chat/{sid}") as ws1:
                ws1.send_json({"message": "run long task", "request_id": "req_reconnect", "project_id": self.seed_pid})
                seen_ws1 = self._receive_until_type(ws1, "token")
                self.assertEqual(seen_ws1[-1]["text"], "chunk-1")
                seq_after_chunk1 = int(seen_ws1[-1]["streamSeq"])
                self.assertGreater(seq_after_chunk1, 0)
                self.assertTrue(ev1_sent.wait(timeout=2.0))
            # WS1 is now disconnected! Task MUST remain alive.
            gate_after_ev1.set()
            self.assertTrue(ev2_sent.wait(timeout=2.0))

            snap = client.get(f"/api/chat/sessions/{sid}/active-run?after_seq={seq_after_chunk1}").json()
            self.assertTrue(snap["running"])
            self.assertEqual(snap["requestId"], "req_reconnect")
            self.assertEqual([e["text"] for e in snap["events"]], ["chunk-2-missed"])

            with client.websocket_connect(f"/ws/chat/{sid}") as ws2:
                ws2.send_json({"type": "attach", "afterSeq": seq_after_chunk1})
                attached = ws2.receive_json()
                self.assertEqual(attached["type"], "stream_attached")
                self.assertEqual(attached["sessionId"], sid)
                self.assertTrue(attached["running"])
                self.assertEqual(attached["requestId"], "req_reconnect")

                replayed = ws2.receive_json()
                self.assertEqual(replayed["type"], "token")
                self.assertEqual(replayed["text"], "chunk-2-missed")

                # Release live events after attach.
                gate_before_live.set()
                tail = self._receive_until_type(ws2, "done")
                received = [replayed] + tail
                seqs = [int(e["streamSeq"]) for e in received]
                self.assertEqual(seqs, sorted(set(seqs)))
                self.assertGreater(seqs[0], seq_after_chunk1)
                self.assertEqual([e.get("text") for e in received if e.get("type") == "token"], ["chunk-2-missed", "chunk-3-live"])
                self.assertEqual(received[-1]["reply"], "all-done")

            self.assertEqual(orch.cancelled_sessions, [])

    def test_ws_attach_snake_case_after_seq_on_finished_run(self) -> None:
        async def _handler(**kwargs: Any) -> dict[str, Any]:
            emit = kwargs["emit"]
            await emit({"type": "token", "text": "p1"})
            await emit({"type": "done", "ok": True, "reply": "finished"})
            return {"ok": True, "reply": "finished"}

        orch = _ControlledOrchestrator(_handler)
        sid = self._create_session()
        with self._make_app_client(orch) as client:
            with client.websocket_connect(f"/ws/chat/{sid}") as ws1:
                ws1.send_json({"message": "quick task", "request_id": "req_fin", "project_id": self.seed_pid})
                seen = self._receive_until_type(ws1, "done")
                token_seq = int(next(e for e in seen if e.get("type") == "token")["streamSeq"])

            with client.websocket_connect(f"/ws/chat/{sid}") as ws2:
                ws2.send_json({"type": "attach", "after_seq": token_seq})
                attached = ws2.receive_json()
                self.assertEqual(attached["type"], "stream_attached")
                self.assertFalse(attached["running"])
                self.assertEqual(attached["requestId"], "req_fin")

                replayed_done = ws2.receive_json()
                self.assertEqual(replayed_done["type"], "done")
                self.assertEqual(replayed_done["reply"], "finished")
                self.assertGreater(int(replayed_done["streamSeq"]), token_seq)

    def test_ws_explicit_cancel_from_reconnected_socket_aborts_run(self) -> None:
        started = threading.Event()

        async def _handler(**kwargs: Any) -> dict[str, Any]:
            emit = kwargs["emit"]
            await emit({"type": "token", "text": "working"})
            started.set()
            await asyncio.sleep(30.0)
            return {"ok": True, "reply": "should-not-finish"}

        orch = _ControlledOrchestrator(_handler)
        sid = self._create_session()
        with self._make_app_client(orch) as client:
            with client.websocket_connect(f"/ws/chat/{sid}") as ws1:
                ws1.send_json({"message": "hang", "request_id": "req_cancel", "project_id": self.seed_pid})
                seen = self._receive_until_type(ws1, "token")
                tok_seq = int(seen[-1]["streamSeq"])
                self.assertTrue(started.wait(timeout=2.0))

            with client.websocket_connect(f"/ws/chat/{sid}") as ws2:
                ws2.send_json({"type": "attach", "afterSeq": tok_seq})
                attached = ws2.receive_json()
                self.assertEqual(attached["type"], "stream_attached")
                self.assertTrue(attached["running"])

                ws2.send_json({"type": "cancel"})
                after_cancel = self._receive_until_type(ws2, "cancelled")
                self.assertGreater(int(after_cancel[-1]["streamSeq"]), tok_seq)

            self.assertIn(sid, orch.cancelled_sessions)
            snap = client.get(f"/api/chat/sessions/{sid}/active-run").json()
            self.assertFalse(snap["running"])
            self.assertTrue(snap["terminal"])

    def test_ws_request_ack_and_model_frame_ack_preserved(self) -> None:
        ack_received: dict[str, Any] = {}
        hold_turn = threading.Event()

        async def _handler(**kwargs: Any) -> dict[str, Any]:
            emit = kwargs["emit"]
            reply = await emit({"type": "model_frame", "frameId": "f_123", "image": "data:image/png;base64,AA=="})
            ack_received.update(reply or {})
            while not hold_turn.is_set():
                await asyncio.sleep(0.01)
            await emit({"type": "done", "ok": True, "reply": "frame-ok"})
            return {"ok": True, "reply": "frame-ok"}

        orch = _ControlledOrchestrator(_handler)
        sid = self._create_session()
        with self._make_app_client(orch) as client:
            with client.websocket_connect(f"/ws/chat/{sid}") as ws:
                req = {
                    "message": "render frame",
                    "request_id": "req_mf",
                    "project_id": self.seed_pid,
                    "model_frames": True,
                }
                ws.send_json(req)
                seen = self._receive_until_type(ws, "model_frame")
                self.assertEqual(seen[-1]["frameId"], "f_123")
                # model_frame must not consume streamSeq or pollute replay buffer.
                self.assertNotIn("streamSeq", seen[-1])

                ws.send_json({"type": "model_frame_ack", "frameId": "f_123", "ok": True, "width": 64})
                # Duplicate in-flight submission should return request_ack without replacing the turn.
                ws.send_json(req)
                ack_ev = ws.receive_json()
                self.assertEqual(ack_ev["type"], "request_ack")
                self.assertEqual(ack_ev["code"], "REQUEST_IN_FLIGHT")
                self.assertEqual(ack_ev["request_id"], "req_mf")

                hold_turn.set()
                done_seen = self._receive_until_type(ws, "done")
                self.assertEqual(done_seen[-1]["reply"], "frame-ok")
                self.assertTrue(ack_received.get("ok"))
                self.assertEqual(ack_received.get("width"), 64)

    def test_godot_engine_kind_normalized_and_capabilities_isolated(self) -> None:
        from gas.agent.runtime.g0_contracts import (
            VALID_ENGINE_KINDS,
            normalize_engine_kind,
            resolve_engine_feature_flags,
        )
        from gas.agent.runtime import tools as rtools

        self.assertIn("godot", VALID_ENGINE_KINDS)
        self.assertEqual(normalize_engine_kind("godot"), "godot")
        self.assertEqual(normalize_engine_kind("GODOT"), "godot")
        flags = resolve_engine_feature_flags("godot", {"webEnabled": True, "miniEnabled": True, "miniExportEnabled": True})
        self.assertFalse(flags["webEnabled"])
        self.assertFalse(flags["miniEnabled"])
        self.assertFalse(flags["miniExportEnabled"])

        snap = rtools.runtime_capabilities_snapshot(
            {"projectId": "godot-proj", "engineKind": "godot", "mode": "agent", "allowStudio": True, "studioId": "s1"},
            include_unavailable=False,
        )
        self.assertEqual(snap["engineKind"], "godot")
        self.assertFalse(snap["allowStudio"])
        self.assertFalse(snap["studioBound"])
        names = {t["name"] for t in snap["tools"] if t["available"]}
        self.assertTrue(any(n.startswith("godot.") for n in names))
        self.assertFalse(any(n.startswith(("scene.", "script.", "playtest.", "web.", "mini.")) for n in names))


if __name__ == "__main__":
    unittest.main()
