"""Batch R5-R7 main-chain runtime integration tests (native + compat + session reuse + cancel + errors)."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from gas.agent.orchestrator import AgentOrchestrator
from gas.agent.runtime import provider_events as pe
from gas.agent.runtime.provider_adapter import ModelSessionHandle
from gas.agent.runtime.provider_capabilities import ProviderCapabilities, ProviderDiscoveryRequest
from gas.agent.runtime.provider_contracts import ModelBinding, ModelRequest, ToolResultEnvelope
from gas.config import ConfigStore
from gas.db import StudioDB
from gas.engines.studio_bridge import StudioBridge


class _ScriptedNativeAdapter:
    """Provider-agnostic fake native adapter emitting real ModelEvent sequences."""

    def __init__(self, turns: list[list[dict]], *, cancel_mid_stream: asyncio.Event | None = None) -> None:
        self.turns = list(turns)
        self.turn_idx = 0
        self.submitted_results: list[ToolResultEnvelope] = []
        self.cancelled_reasons: list[str] = []
        self.open_count = 0
        self.cancel_mid_stream = cancel_mid_stream

    async def discover(self, request: ProviderDiscoveryRequest) -> ProviderCapabilities:
        return ProviderCapabilities(
            native_tool_calls=True,
            streaming=True,
            persistent_session=True,
            resumable_session=True,
            structured_output=True,
            vision_input=False,
            usage_reporting=True,
            cancel=True,
            max_context_tokens=128_000,
            max_output_tokens=8_192,
            source="test_stub",
            capability_revision="r1",
        )

    async def open_session(self, binding: ModelBinding) -> ModelSessionHandle:
        self.open_count += 1
        return ModelSessionHandle(
            handle_id=f"nh_{self.open_count}",
            binding=binding,
            project_id="",
            gamecraft_session_id="",
            engine_kind="",
        )

    async def run_turn(self, session: ModelSessionHandle, request: ModelRequest):
        script = self.turns[min(self.turn_idx, len(self.turns) - 1)]
        self.turn_idx += 1
        for seq, item in enumerate(script, start=1):
            if self.cancel_mid_stream is not None and item.get("_trigger_cancel"):
                self.cancel_mid_stream.set()
            kind = item["type"]
            if kind == "status":
                yield pe.make_status(turn_id=request.turn_id, session_id=request.session_id, status_code=item["code"], seq=seq)
            elif kind == "text":
                yield pe.make_text_delta(turn_id=request.turn_id, session_id=request.session_id, text=item["text"], seq=seq)
            elif kind == "tool_call":
                yield pe.make_tool_call(
                    turn_id=request.turn_id,
                    session_id=request.session_id,
                    call_id=item["callId"],
                    name=item["name"],
                    arguments=item.get("args") or {},
                    origin="model_native",
                    seq=seq,
                )
            elif kind == "usage":
                yield pe.make_usage(
                    turn_id=request.turn_id,
                    session_id=request.session_id,
                    input_tokens=item.get("in", 10),
                    output_tokens=item.get("out", 5),
                    seq=seq,
                )
            elif kind == "error":
                yield pe.make_error(
                    turn_id=request.turn_id,
                    session_id=request.session_id,
                    message=item["message"],
                    code=item.get("code"),
                    status_code=item.get("statusCode"),
                    seq=seq,
                )
            elif kind == "completed":
                yield pe.make_turn_completed(turn_id=request.turn_id, session_id=request.session_id, seq=seq)

    async def submit_tool_result(self, session: ModelSessionHandle, result: ToolResultEnvelope) -> None:
        self.submitted_results.append(result)

    async def cancel(self, session: ModelSessionHandle, reason: str) -> None:
        self.cancelled_reasons.append(reason)

    async def close(self, session: ModelSessionHandle) -> None:
        session.closed = True


def _make_agent(tmp: Path, *, provider: str = "openai_compat", model: str = "gpt-test", effort: str = "high"):
    data = tmp / "data"
    data.mkdir(parents=True, exist_ok=True)
    root_a = tmp / "proj_a"
    root_a.mkdir(parents=True, exist_ok=True)
    (root_a / "notes.txt").write_text("hello world", encoding="utf-8")
    root_b = tmp / "proj_b"
    root_b.mkdir(parents=True, exist_ok=True)
    (root_b / "other.txt").write_text("other project", encoding="utf-8")

    cfg = ConfigStore(data / "config.json")
    cfg.save(
        {
            **cfg.load(),
            "engine": {
                "provider": provider,
                "model": model,
                "openaiModel": model,
                "effort": effort,
            },
        }
    )
    pid_a = cfg.add_project(str(root_a), "proj_a", "web")["activeProjectId"]
    pid_b = cfg.add_project(str(root_b), "proj_b", "web")["activeProjectId"]
    cfg.save({**cfg.load(), "activeProjectId": pid_a})
    db = StudioDB(data / "studio.db")
    sid_a = db.create_session(pid_a)["id"]
    sid_b = db.create_session(pid_b)["id"]
    bridge = StudioBridge()
    agent = AgentOrchestrator(cfg, db, bridge)
    return agent, cfg, db, pid_a, pid_b, sid_a, sid_b, root_a, root_b


class TestR5R7MainChainRuntime(unittest.IsolatedAsyncioTestCase):
    async def test_same_session_switches_native_and_compat_with_read_write_undo(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            agent, cfg, db, pid_a, _pid_b, sid_a, _sid_b, root_a, _root_b = _make_agent(Path(td))
            emitted: list[dict] = []

            async def sink(ev: dict) -> None:
                emitted.append(ev)

            # 1. Native ProviderAdapter: read notes.txt + create created.txt -> complete -> undo
            native_adapter = _ScriptedNativeAdapter(
                turns=[
                    [
                        {"type": "status", "code": "analyzing"},
                        {"type": "tool_call", "callId": "tc_r1", "name": "project.read", "args": {"path": "notes.txt"}},
                        {"type": "tool_call", "callId": "tc_w1", "name": "project.create", "args": {"path": "created.txt", "content": "native write"}},
                        {"type": "usage", "in": 120, "out": 40},
                        {"type": "completed"},
                    ],
                    [
                        {"type": "text", "text": "已读取并创建 created.txt。"},
                        {"type": "usage", "in": 80, "out": 20},
                        {"type": "completed"},
                    ],
                ]
            )
            r_native = await agent.run_turn(
                session_id=sid_a,
                user_text="Read notes and create created.txt",
                mode="agent",
                allow_studio=False,
                tool_mode="native",
                provider_adapter=native_adapter,
                emit=sink,
            )
            self.assertEqual(r_native["status"], "completed", r_native)
            self.assertTrue((root_a / "created.txt").is_file())
            self.assertEqual((root_a / "created.txt").read_text(encoding="utf-8"), "native write")
            self.assertEqual(len(native_adapter.submitted_results), 2)
            # Ensure undoToken never leaks back to adapter or UI events
            for sub in native_adapter.submitted_results:
                self.assertNotIn("undotoken", json.dumps(sub.to_model_payload()).lower())
            ev_types = {e.get("type") for e in emitted}
            for req_ev in ("request_ack", "model_session_started", "model_turn_started", "model_tool_call", "model_tool_result", "model_text_delta", "tool_start", "tool_end", "done"):
                self.assertIn(req_ev, ev_types, f"missing event {req_ev}")

            # Undo native write cleanly via host journal
            undo_res = await agent.undo_turn(pid_a, sid_a, r_native["operationReceipt"]["turnId"])
            self.assertTrue(undo_res.get("ok"), undo_res)
            self.assertFalse((root_a / "created.txt").exists())

            # 2. Switch SAME GameCraft session to compat JSON provider (QA answer)
            compat_replies = iter([
                json.dumps({"kind": "observe", "tool": "project.read", "args": {"path": "notes.txt"}, "message": "read"}),
                json.dumps({"kind": "finish", "outcome": "answer", "message": "compat answer: hello world"}),
            ])

            async def _fake_cli(*_a, **_kw):
                return {"ok": True, "text": next(compat_replies), "cli_conversation_id": "conv_switch_1", "reported_model": "codex-test"}

            with patch("gas.agent.models.run_local_cli_turn", new=AsyncMock(side_effect=_fake_cli)):
                r_compat = await agent.run_turn(
                    session_id=sid_a,
                    user_text="Read notes again",
                    mode="agent",
                    allow_studio=False,
                    provider_override="cli_codex",
                    model_override="codex-test",
                )
            self.assertEqual(r_compat["status"], "answered", r_compat)
            self.assertIn("hello world", r_compat["assistantMessage"]["content"])

    async def test_cli_three_turn_reuse_and_invalidation_on_switch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            agent, cfg, db, pid_a, pid_b, sid_a, sid_b, _root_a, _root_b = _make_agent(
                Path(td), provider="cli_codex", model="codex-m1", effort="medium"
            )
            seen_conv_ids: list[str | None] = []

            async def _fake_cli(*_a, **kw):
                seen_conv_ids.append(kw.get("cli_conversation_id"))
                return {
                    "ok": True,
                    "text": json.dumps({"kind": "finish", "outcome": "answer", "message": "ok"}),
                    "cli_conversation_id": kw.get("cli_conversation_id") or f"conv_{len(seen_conv_ids)}",
                    "reported_model": kw.get("model") or "codex-m1",
                }

            with patch("gas.agent.models.run_local_cli_turn", new=AsyncMock(side_effect=_fake_cli)):
                t1 = await agent.run_turn(session_id=sid_a, user_text="Turn 1", mode="agent", allow_studio=False)
                t2 = await agent.run_turn(session_id=sid_a, user_text="Turn 2", mode="agent", allow_studio=False)
                t3 = await agent.run_turn(session_id=sid_a, user_text="Turn 3", mode="agent", allow_studio=False)
                # Switching effort invalidates prior CLI conversation
                t4 = await agent.run_turn(
                    session_id=sid_a, user_text="Turn 4 high", mode="agent", allow_studio=False, effort_override="high"
                )
                # Switching model invalidates prior CLI conversation
                t5 = await agent.run_turn(
                    session_id=sid_a, user_text="Turn 5 m2", mode="agent", allow_studio=False, model_override="codex-m2"
                )
                # Different project never receives proj_a's conversation ID
                cfg.save({**cfg.load(), "activeProjectId": pid_b})
                t6 = await agent.run_turn(session_id=sid_b, user_text="Proj B", mode="agent", allow_studio=False)

            self.assertEqual(seen_conv_ids[0], None)
            self.assertEqual(seen_conv_ids[1], "conv_1")
            self.assertEqual(seen_conv_ids[2], "conv_1")
            self.assertEqual(seen_conv_ids[3], None)
            self.assertEqual(seen_conv_ids[4], None)
            self.assertEqual(seen_conv_ids[5], None)
            self.assertIs(t1["workflow"]["metrics"]["turnTelemetry"]["sessionReused"], False)
            self.assertIs(t2["workflow"]["metrics"]["turnTelemetry"]["sessionReused"], True)
            self.assertIs(t3["workflow"]["metrics"]["turnTelemetry"]["sessionReused"], True)
            self.assertIs(t4["workflow"]["metrics"]["turnTelemetry"]["sessionReused"], False)
            self.assertIs(t5["workflow"]["metrics"]["turnTelemetry"]["sessionReused"], False)
            self.assertIs(t6["workflow"]["metrics"]["turnTelemetry"]["sessionReused"], False)

    async def test_mid_turn_cancel_stops_late_write(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            agent, _cfg, _db, _pid_a, _pid_b, sid_a, _sid_b, root_a, _root_b = _make_agent(Path(td))
            cancel_ev = asyncio.Event()
            emitted: list[dict] = []

            adapter = _ScriptedNativeAdapter(
                turns=[
                    [
                        {"type": "text", "text": "partial", "_trigger_cancel": True},
                        {"type": "tool_call", "callId": "tc_late", "name": "project.create", "args": {"path": "late.txt", "content": "must not exist"}},
                        {"type": "completed"},
                    ]
                ],
                cancel_mid_stream=cancel_ev,
            )

            async def sink(ev: dict) -> None:
                emitted.append(ev)

            res = await agent.run_turn(
                session_id=sid_a,
                user_text="Create late.txt",
                mode="agent",
                allow_studio=False,
                tool_mode="native",
                provider_adapter=adapter,
                cancel_event=cancel_ev,
                emit=sink,
            )
            self.assertEqual(res["status"], "cancelled")
            self.assertFalse((root_a / "late.txt").exists())
            self.assertTrue(adapter.cancelled_reasons)
            self.assertIn("model_cancelled", {e.get("type") for e in emitted})
            self.assertEqual(res["workflow"]["metrics"]["turnTelemetry"]["errorCategory"], "CANCELLED")

    async def test_provider_auth_classification_and_no_write_replay_on_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            agent, _cfg, db, pid_a, _pid_b, sid_a, _sid_b, root_a, _root_b = _make_agent(Path(td))
            # Auth failure on native adapter marks session auth_invalidated & errorCategory=PROVIDER_AUTH
            auth_adapter = _ScriptedNativeAdapter(
                turns=[[{"type": "error", "message": "HTTP 401 unauthorized api key invalid", "statusCode": 401}]]
            )
            res_auth = await agent.run_turn(
                session_id=sid_a,
                user_text="Say hi",
                mode="agent",
                allow_studio=False,
                tool_mode="native",
                provider_adapter=auth_adapter,
            )
            self.assertEqual(res_auth["status"], "blocked")
            self.assertEqual(res_auth["workflow"]["metrics"]["turnTelemetry"]["errorCategory"], "PROVIDER_AUTH")
            meta = db.get_model_session_meta(sid_a)
            self.assertEqual(meta["session_status"], "auth_invalidated")

            # Subsequent healthy write succeeds once; 429 on follow-up decision does NOT replay the write
            write_then_429 = _ScriptedNativeAdapter(
                turns=[
                    [
                        {"type": "tool_call", "callId": "tc_once", "name": "project.create", "args": {"path": "once.txt", "content": "one"}},
                        {"type": "completed"},
                    ],
                    [
                        {"type": "error", "message": "429 Too Many Requests", "statusCode": 429},
                    ],
                ]
            )
            res_429 = await agent.run_turn(
                session_id=sid_a,
                user_text="Write once",
                mode="agent",
                allow_studio=False,
                tool_mode="native",
                provider_adapter=write_then_429,
            )
            self.assertEqual(res_429["workflow"]["metrics"]["turnTelemetry"]["errorCategory"], "PROVIDER_RATE_LIMIT")
            self.assertTrue((root_a / "once.txt").is_file())
            self.assertEqual((root_a / "once.txt").read_text(encoding="utf-8"), "one")
            self.assertEqual(len(write_then_429.submitted_results), 1)
            self.assertTrue(write_then_429.submitted_results[0].ok)


if __name__ == "__main__":
    unittest.main()
