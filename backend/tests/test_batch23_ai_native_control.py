"""Batch 2.3 regression tests: AI-native execution reliability & user control."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from gas.agent.runtime import intake, loop, scene, tools, transactions
from gas.agent.runtime.contracts import Binding, Decision
from gas.agent.runtime.journal import Journal as AgentJournal
from gas.engines.viewport_stream import ViewportStreamManager
from gas.engines.voice_realtime import VoiceRealtimeEngine, match_sleep_word


def _make_journal(td: str) -> AgentJournal:
    db_path = str(Path(td) / "j.sqlite")

    def _connect():
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    return AgentJournal(SimpleNamespace(_connect=_connect))


class _FakeConfigStore:
    def __init__(self, data: dict):
        self._data = data

    def load(self) -> dict:
        return self._data

    def update(self, patch: dict) -> dict:
        self._data.update(patch)
        return self._data

    def get_project(self, _pid: str) -> dict:
        return {"id": _pid, "name": "TestProject"}


class _FakeViewportStream:
    def __init__(self, *, generation: int = 1, highlight: dict | None = None, hl_version: int = 1):
        self._generation = generation
        self._highlight = dict(highlight) if isinstance(highlight, dict) else None
        self._hl_version = hl_version
        self._last_hl_event = {"action": "set" if highlight else "clear", "highlightVersion": hl_version, "at": time.time()}
        self._frames: dict[int, dict] = {}

    def get_local_highlight(self):
        return dict(self._highlight) if isinstance(self._highlight, dict) else None

    def get_highlight_version(self) -> int:
        return self._hl_version

    def get_last_highlight_event(self):
        return dict(self._last_hl_event) if isinstance(self._last_hl_event, dict) else None

    def set_highlight(self, hl: dict | None):
        self._highlight = dict(hl) if isinstance(hl, dict) else None
        self._hl_version += 1
        self._last_hl_event = {"action": "set" if hl else "clear", "highlightVersion": self._hl_version, "at": time.time()}

    def get_frame(self, frame_id: int, generation: int | None = None):
        rec = self._frames.get(int(frame_id))
        if rec is None:
            return None
        if generation is not None and rec.get("generation") != generation:
            return None
        return dict(rec)


class _DummyPolicy:
    max_steps_per_turn = 6

    def check_turn_budget(self, step: int, tokens: int):
        return (step <= 6, "")


class _DummyDB:
    def __init__(self):
        self.messages = []

    def list_messages(self, sid: str, limit: int = 16):
        return list(self.messages)

    def add_message(self, sid: str, role: str, content: str, **kwargs):
        msg = {"id": f"m_{len(self.messages) + 1}", "role": role, "content": content, "meta": kwargs.get("meta") or {}}
        self.messages.append(msg)
        return msg

    def update_session(self, sid: str, **kwargs):
        return None

    def get_session_memory(self, sid: str):
        return None


class _DummySteerBroker:
    def drain(self, sid: str):
        return []

    def has_pending(self, sid: str):
        return False


class _DummyRulesStore:
    def build_prompt_block(self, **kwargs):
        return ("", [])


def _make_loop_agent(td: str, vp=None):
    return SimpleNamespace(
        journal=_make_journal(td),
        db=_DummyDB(),
        steer_broker=_DummySteerBroker(),
        rules_store=_DummyRulesStore(),
        policy_store=SimpleNamespace(load=lambda: _DummyPolicy()),
        config_store=_FakeConfigStore({}),
        viewport_stream=vp,
        studio_bridge=None,
        running={},
        write_lock=asyncio.Lock(),
        broadcast=AsyncMock(),
        usage_ledger=SimpleNamespace(record_turn=lambda *a, **kw: None),
    )


def _make_loop_ctx(td: str, run_id: str = "r1") -> dict:
    return {
        "runId": run_id,
        "sessionId": "s1",
        "projectId": "p1",
        "worker": "main",
        "mode": "build",
        "origin": "chat",
        "requestId": "req1",
        "allowStudio": False,
        "selection": [],
        "sceneSelection": [],
        "selectionDetails": [],
        "focusedPartPaths": [],
        "modelContext": {},
        "dataDir": td,
        "context_ok": lambda: True,
    }


class TestBatch23AINativeControl(unittest.TestCase):
    # --- P0-01 & P0-02: Highlight version guard in transactions & loop recovery ---
    def test_p0_01_transaction_blocks_write_when_highlight_version_changed(self):
        with tempfile.TemporaryDirectory() as td:
            journal = _make_journal(td)
            vp = _FakeViewportStream(highlight={"instanceId": "gc_old", "name": "Pine_A"}, hl_version=1)
            agent = SimpleNamespace(journal=journal, viewport_stream=vp, write_lock=asyncio.Lock())
            called = {"fn": 0}

            async def _fake_write(_agent, _tool, _args, _ctx):
                called["fn"] += 1
                return {"ok": True, "mutated": True, "verified": True, "status": "verified", "summary": "ok"}

            # Simulate user changing target before execution begins
            vp.set_highlight({"instanceId": "gc_new", "name": "Pine_B"})
            ctx = {
                "runId": "r1",
                "sessionId": "s1",
                "projectId": "p1",
                "expectedHighlightVersion": 1,
                "context_ok": lambda: True,
            }
            decision = Decision(kind="call", message="", tool="scene.patch", args={"changes": []})
            res = asyncio.run(
                transactions.execute(agent, ctx, decision, {"scene.patch": ({"desc": "patch"}, _fake_write)}, 1)
            )
            self.assertEqual(called["fn"], 0)
            self.assertFalse(res["ok"])
            self.assertEqual(res["status"], "stale_target")
            self.assertEqual(res.get("code"), "TARGET_CHANGED")
            self.assertFalse(res.get("mutated"))
            self.assertIn("目标高亮", res.get("summary", ""))

    def test_p0_02_loop_recovers_on_stale_target_instead_of_failing_turn(self):
        with tempfile.TemporaryDirectory() as td:
            vp = _FakeViewportStream(highlight={"instanceId": "gc_old", "name": "Pine_A"}, hl_version=1)
            agent = _make_loop_agent(td, vp=vp)
            ctx = _make_loop_ctx(td, run_id="r_stale")
            client = SimpleNamespace(binding=Binding("google", "gemini-test", "low"))
            req = {"user_text": "修改这棵树", "session_id": "s1", "project_id": "p1"}

            prompts: list[dict] = []
            step_calls = {"n": 0}

            async def _fake_decide(_client, prompt_json, _acc, _ctx, _agent):
                step_calls["n"] += 1
                prompts.append(json.loads(prompt_json))
                if step_calls["n"] == 1:
                    return json.dumps({"kind": "call", "tool": "fake.write", "args": {"id": "gc_old"}})
                return json.dumps({"kind": "finish", "message": "已切换到最新目标 gc_new"})

            async def _fake_exec(_agent, _ctx, _decision, _registry, _step, *, approval=None):
                if step_calls["n"] == 1:
                    vp.set_highlight({"instanceId": "gc_new", "name": "Pine_B"})
                    return {
                        "ok": False,
                        "mutated": False,
                        "verified": False,
                        "status": "stale_target",
                        "errorCode": "STALE_TARGET",
                        "summary": "目标已变更",
                    }
                return {"ok": True, "mutated": False, "verified": True, "status": "verified", "summary": "ok"}

            orig_resolve = intake.resolve
            orig_decide = loop.decide
            orig_reg = tools.registry
            orig_exec = transactions.execute
            try:
                intake.resolve = lambda _a, _r: (ctx, client)
                loop.decide = _fake_decide
                tools.registry = lambda _ctx: {"fake.write": ({"desc": "write"}, AsyncMock())}
                transactions.execute = _fake_exec
                out = asyncio.run(loop.run(agent, req))
            finally:
                intake.resolve = orig_resolve
                loop.decide = orig_decide
                tools.registry = orig_reg
                transactions.execute = orig_exec

            self.assertEqual(step_calls["n"], 2)
            self.assertIn("gc_new", out["reply"])
            self.assertEqual(prompts[1]["localHighlight"]["instanceId"], "gc_new")
            self.assertTrue(any(r.get("errorCode") == "STALE_TARGET" or r.get("status") == "stale_target" for r in prompts[1]["results"]))

    # --- P0-03 & P0-04: Voice sleep whitelist & no partial-fragment interception ---
    def test_p0_03_04_voice_sleep_whitelist_and_no_live_fragment_interception(self):
        for phrase in ("休眠", "待机", "退下吧", "退出语音", "关闭语音", "拜拜", "Stop listening", "standby"):
            self.assertIsNotNone(match_sleep_word(phrase), phrase)
        for phrase in ("不要停止", "停一下", "停下", "先别停", "stop", "cancel", "暂停", "好了", "打住", "别说了"):
            self.assertIsNone(match_sleep_word(phrase), phrase)

        adapter = SimpleNamespace(
            call_tool=AsyncMock(return_value={"ok": True, "summary": "done"}),
            status=lambda: {"activeJobs": [{"id": "j1"}], "pendingApprovals": []},
            touch_client=lambda **kwargs: None,
            external_voice_active=lambda: False,
            viewport_stream=None,
        )
        eng = VoiceRealtimeEngine(
            config_store=_FakeConfigStore({"engine": {"geminiApiKeys": []}, "voiceRealtime": {"useDecisionGate": False}}),
            voice_adapter=adapter,
            broadcast=AsyncMock(),
        )
        self.assertFalse(hasattr(eng, "_maybe_handle_stop_instead_of_sleep"))

        ws_live = SimpleNamespace(close=AsyncMock())
        sent: list[dict] = []

        async def _send(msg: dict):
            sent.append(msg)

        turn = SimpleNamespace(fragments=[])
        for frag in ("不要", "退下", "停下", "继续帮我改"):
            asyncio.run(
                eng._handle_live_upstream_payload(
                    {"serverContent": {"inputTranscription": {"text": frag}}},
                    active_model="gemini-live-test",
                    proto="bidi",
                    kidx=0,
                    settings={},
                    client_name="test",
                    client_id="c1",
                    ws_live=ws_live,
                    send_ws=_send,
                    turn=turn,
                    refresh_hot=False,
                )
            )
        ws_live.close.assert_not_awaited()
        adapter.call_tool.assert_not_awaited()
        self.assertFalse(any(m.get("type") == "sleep_triggered" for m in sent))
        self.assertEqual([m["text"] for m in sent if m.get("type") == "transcript"], ["不要", "退下", "停下", "继续帮我改"])

    # --- P0-05 & P0-06: Strict observation scope & generation bump clearing ---
    def test_p0_05_06_generation_bump_and_strict_observation_scope(self):
        vp_engine = ViewportStreamManager(studio_bridge=SimpleNamespace())
        vp_engine._local_highlight = {"instanceId": "gc_old"}
        vp_engine._active_focus = {"name": "Old"}
        vp_engine._last_candidates = [{"instanceId": "gc_old"}]
        vp_engine._highlight_version = 3
        vp_engine._last_highlight_event = None

        old_gen = vp_engine._generation
        new_gen = vp_engine._bump_generation_locked()
        self.assertEqual(new_gen, old_gen + 1)
        self.assertIsNone(vp_engine._local_highlight)
        self.assertEqual(vp_engine._active_focus, {})
        self.assertEqual(vp_engine._last_candidates, [])
        self.assertEqual(vp_engine._highlight_version, 4)
        self.assertEqual(vp_engine._last_highlight_event["reason"], "generation_bump")

        # Strict scene.resolve checks
        vp_fake = _FakeViewportStream(generation=2, highlight={"instanceId": "gc_live", "name": "LivePine", "generation": 2})
        ctx = {
            "projectId": "p1",
            "sessionId": "s1",
            "studioId": "st1",
            "studioFile": "map.rbxl",
            "studioTarget": "st1",
            "sceneIdentity": {"placeId": 1},
            "sceneSelection": [],
            "context_ok": lambda: True,
            "_observations": {
                "obs_old": {
                    "observationId": "obs_old",
                    "studioId": "st1",
                    "sceneIdentityKey": scene._digest({"placeId": 1}),
                    "frameId": 10,
                    "generation": 1,
                    "streamGeneration": 1,
                    "candidates": [{"instanceId": "gc_live", "name": "LivePine"}],
                }
            },
            "_targetRefs": {
                "tref_old": {
                    "targetRef": "tref_old",
                    "studioId": "st1",
                    "sceneIdentityKey": scene._digest({"placeId": 1}),
                    "frameId": 10,
                    "generation": 1,
                    "streamGeneration": 1,
                    "primary": {"instanceId": "gc_old", "name": "OldPine"},
                }
            },
        }
        sc = scene._Scene(bridge=SimpleNamespace(), ctx=ctx)
        agent_stub = SimpleNamespace(viewport_stream=vp_fake)

        r_missing = asyncio.run(sc.resolve({"candidate": "gc_live", "observationId": "obs_nope"}, agent=agent_stub))
        self.assertFalse(r_missing["ok"])
        self.assertEqual(r_missing["errorCode"], "OBSERVATION_NOT_FOUND")

        r_stale = asyncio.run(sc.resolve({"candidate": "gc_live", "observationId": "obs_old"}, agent=agent_stub))
        self.assertFalse(r_stale["ok"])
        self.assertEqual(r_stale["errorCode"], "STALE_OBSERVATION")

        r_old_ref = asyncio.run(sc.resolve({"candidate": "tref_old"}, agent=agent_stub))
        self.assertFalse(r_old_ref["ok"])
        self.assertEqual(r_old_ref["errorCode"], "CANDIDATE_NOT_FOUND")

    # --- P0-07 & P0-08: Strict visualAssessment verification (no assumed_from_response) ---
    def test_p0_07_08_visual_assessment_strict_verification(self):
        d = Decision.parse(
            json.dumps(
                {
                    "kind": "finish",
                    "message": "看到了松树",
                    "visualAssessment": {
                        "evidenceId": "ev_1",
                        "status": "reviewed",
                        "visibility": "full",
                        "observations": ["松树位于画面中央"],
                    },
                }
            )
        )
        self.assertEqual(d.visualAssessment["evidenceId"], "ev_1")
        self.assertEqual(d.visualAssessment["status"], "reviewed")

        def _run_with_decision(decision_payload: dict):
            with tempfile.TemporaryDirectory() as td:
                agent = _make_loop_agent(td)
                ctx = _make_loop_ctx(td, run_id="r_vis")
                client = SimpleNamespace(binding=Binding("google", "gemini-test", "low"))
                req = {"user_text": "看看画面", "session_id": "s1", "project_id": "p1"}

                async def _fake_decide(_client, _prompt, _acc, c, _agent):
                    c["_lastVisualAttemptImages"] = [{"evidenceId": "ev_123", "mimeType": "image/jpeg"}]
                    return json.dumps(decision_payload)

                orig_resolve = intake.resolve
                orig_decide = loop.decide
                orig_reg = tools.registry
                try:
                    intake.resolve = lambda _a, _r: (ctx, client)
                    loop.decide = _fake_decide
                    tools.registry = lambda _ctx: {}
                    asyncio.run(loop.run(agent, req))
                finally:
                    intake.resolve = orig_resolve
                    loop.decide = orig_decide
                    tools.registry = orig_reg
                return ctx["visualState"]

        vs_omit = _run_with_decision({"kind": "finish", "message": "好了"})
        self.assertFalse(vs_omit["visualReviewed"])
        self.assertEqual(vs_omit["reviewStatus"], "unconfirmed")

        vs_mismatch = _run_with_decision(
            {"kind": "finish", "message": "好了", "visualAssessment": {"evidenceId": "ev_wrong", "status": "reviewed", "visibility": "full"}}
        )
        self.assertFalse(vs_mismatch["visualReviewed"])
        self.assertEqual(vs_mismatch["reviewStatus"], "evidence_mismatch")

        vs_ok = _run_with_decision(
            {"kind": "finish", "message": "好了", "visualAssessment": {"evidenceId": "ev_123", "status": "reviewed", "visibility": "full"}}
        )
        self.assertTrue(vs_ok["visualReviewed"])
        self.assertEqual(vs_ok["reviewStatus"], "reviewed")

    # --- P1-03 & P1-04: Preserved summary keys & read-only partial continues loop ---
    def test_p1_03_04_preserved_keys_and_readonly_partial_continues_loop(self):
        for k in ("failedItems", "failedSections", "items", "status"):
            self.assertIn(k, loop._PRESERVED_SUMMARY_KEYS)

        with tempfile.TemporaryDirectory() as td:
            agent = _make_loop_agent(td)
            ctx = _make_loop_ctx(td, run_id="r_part")
            client = SimpleNamespace(binding=Binding("google", "gemini-test", "low"))
            req = {"user_text": "检查场景", "session_id": "s1", "project_id": "p1"}
            calls = {"n": 0}
            read_tool = next(iter(tools.READS))

            async def _fake_decide(_client, _prompt, _acc, _ctx, _agent):
                calls["n"] += 1
                if calls["n"] == 1:
                    return json.dumps({"kind": "observe", "tool": read_tool, "args": {}})
                return json.dumps({"kind": "finish", "message": "已基于部分读取继续完成"})

            async def _fake_exec(_agent, _ctx, _decision, _registry, _step, *, approval=None):
                return {
                    "ok": True,
                    "mutated": False,
                    "verified": True,
                    "status": "partial",
                    "data": {"failedSections": ["lighting"], "items": [{"id": "1"}]},
                    "summary": "部分读取成功",
                }

            orig_resolve = intake.resolve
            orig_decide = loop.decide
            orig_reg = tools.registry
            orig_exec = transactions.execute
            try:
                intake.resolve = lambda _a, _r: (ctx, client)
                loop.decide = _fake_decide
                tools.registry = lambda _ctx: {read_tool: ({"desc": "read"}, AsyncMock())}
                transactions.execute = _fake_exec
                out = asyncio.run(loop.run(agent, req))
            finally:
                intake.resolve = orig_resolve
                loop.decide = orig_decide
                tools.registry = orig_reg
                transactions.execute = orig_exec

            self.assertEqual(calls["n"], 2)
            self.assertIn("已基于部分读取继续完成", out["reply"])

    # --- P1-05: Tighter 0.35s camera freshness threshold & cameraCapturedAt ---
    def test_p1_05_camera_freshness_threshold_and_timestamp(self):
        vp = ViewportStreamManager(studio_bridge=SimpleNamespace())
        vp._crop_mode = "full"
        vp._adaptive_hd = False
        vp._backend = "test"

        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        # Stale camera (0.50s old > 0.35s threshold)
        vp._latest_camera = {"pos": [1, 2, 3]}
        vp._latest_camera_ts = time.monotonic() - 0.50
        vp._ingest_bgr_frame(frame, time.perf_counter())
        snap_stale = vp.get_frame(1)
        self.assertIsNotNone(snap_stale)
        self.assertIsNone(snap_stale["camera"])
        self.assertEqual(snap_stale["alignment"], "image_only")
        self.assertIsNone(snap_stale["cameraCapturedAt"])

        # Fresh camera (0.05s old <= 0.35s threshold)
        ts_fresh = time.monotonic() - 0.05
        wall_fresh = time.time() - 0.05
        fresh_cam = {"position": [4, 5, 6], "lookVector": [0, 0, -1], "fov": 70}
        vp._latest_camera = fresh_cam
        vp._latest_camera_ts = ts_fresh
        vp._latest_camera_wall_ts = wall_fresh
        vp._ingest_bgr_frame(frame, time.perf_counter())
        snap_fresh = vp.get_frame(2)
        self.assertIsNotNone(snap_fresh)
        self.assertEqual(snap_fresh["camera"], fresh_cam)
        self.assertEqual(snap_fresh["alignment"], "camera_aligned")
        self.assertIsNotNone(snap_fresh["cameraCapturedAt"])
        self.assertLess(abs(snap_fresh["capturedAt"] - snap_fresh["cameraCapturedAt"]), 1.0)
        self.assertIsNotNone(snap_fresh["cameraAgeMs"])
        self.assertGreaterEqual(snap_fresh["cameraAgeMs"], 0.0)
        self.assertLessEqual(snap_fresh["cameraAgeMs"], 350.0)


if __name__ == "__main__":
    unittest.main()
