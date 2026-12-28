"""Offline tests for Batch R3-B CLI adapters, JSON compat adapter, and adapter factory."""

from __future__ import annotations

import asyncio
import unittest
from typing import Any

from gas.agent.runtime.adapters import create_provider_adapter
from gas.agent.runtime.adapters.anthropic_adapter import AnthropicProviderAdapter
from gas.agent.runtime.adapters.cli_agy_adapter import CliAgyProviderAdapter
from gas.agent.runtime.adapters.cli_codex_adapter import CliCodexProviderAdapter
from gas.agent.runtime.adapters.gemini_adapter import GeminiProviderAdapter
from gas.agent.runtime.adapters.json_compat_adapter import JsonCompatProviderAdapter
from gas.agent.runtime.adapters.openai_adapter import OpenAIProviderAdapter
from gas.agent.runtime.provider_adapter import ProviderAdapter
from gas.agent.runtime.provider_capabilities import ProviderDiscoveryRequest
from gas.agent.runtime.provider_contracts import (
    ModelBinding,
    ModelRequest,
    ToolResultEnvelope,
)
from gas.agent.runtime.provider_events import ModelEvent


def _make_request(
    turn_id: str,
    user_text: str = "hello",
    *,
    session_id: str = "gc_sess_1",
    project_id: str = "proj_1",
    response_mode: str = "compat_json",
) -> ModelRequest:
    return ModelRequest(
        turn_id=turn_id,
        project_id=project_id,
        session_id=session_id,
        user_text=user_text,
        engine_kind="web",
        response_mode=response_mode,
    )


async def _collect_events(adapter: Any, session: Any, request: ModelRequest) -> list[ModelEvent]:
    events: list[ModelEvent] = []
    async for ev in adapter.run_turn(session, request):
        events.append(ev)
    return events


class _FakeCliRunner:
    def __init__(self, responses: list[dict[str, Any] | Exception], *, emit_script: list[dict[str, Any]] | None = None, delay: float = 0.0) -> None:
        self.responses = list(responses)
        self.emit_script = list(emit_script or [])
        self.delay = delay
        self.calls: list[dict[str, Any]] = []

    async def __call__(
        self,
        provider: str,
        prompt: str,
        project_root: Any,
        *,
        engine_cfg: dict[str, Any],
        model: str = "",
        effort: str = "",
        mode: str = "agent",
        cli_conversation_id: str = "",
        micro_fast: bool = False,
        emit: Any = None,
        timeout: int = 360,
    ) -> dict[str, Any]:
        self.calls.append(
            {
                "provider": provider,
                "prompt": prompt,
                "project_root": str(project_root),
                "model": model,
                "effort": effort,
                "mode": mode,
                "cli_conversation_id": cli_conversation_id,
                "micro_fast": micro_fast,
                "timeout": timeout,
            }
        )
        if self.delay:
            await asyncio.sleep(self.delay)
        if emit is not None:
            for ev in self.emit_script:
                await emit(ev)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class _FakeCompatProvider:
    def __init__(self, responses: list[dict[str, Any] | Exception], *, delay: float = 0.0) -> None:
        self.responses = list(responses)
        self.delay = delay
        self.calls: list[tuple[str, str]] = []

    async def ask(self, system: str, prompt: str, images: Any = ()) -> dict[str, Any]:
        self.calls.append((system, prompt))
        if self.delay:
            await asyncio.sleep(self.delay)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class TestCliAgyAdapter(unittest.IsolatedAsyncioTestCase):
    async def test_three_turns_cold_then_reuse_and_emit_bridging(self) -> None:
        runner = _FakeCliRunner(
            responses=[
                {
                    "ok": True,
                    "text": "turn1",
                    "cli_conversation_id": "agy_conv_1",
                    "process_spawn_sec": 0.12,
                    "ttft_sec": 0.25,
                    "usage_normalized": {"inputTokens": 100, "outputTokens": 20},
                },
                {
                    "ok": True,
                    "text": "turn2",
                    "cli_conversation_id": "agy_conv_1",
                    "process_spawn_sec": 0.01,
                    "ttft_sec": 0.08,
                    "usage": {"input_tokens": 120, "output_tokens": 30},
                },
                {
                    "ok": True,
                    "text": "turn3",
                    "cli_conversation_id": "agy_conv_1",
                    "process_spawn_sec": 0.01,
                    "ttft_sec": 0.07,
                    "usage_normalized": {"inputTokens": 140, "outputTokens": 40},
                },
            ],
            emit_script=[
                {"type": "status", "text": "正在读取场景"},
                {"type": "tool_start", "tool": "read_file"},
                {"type": "tool_end", "tool": "read_file", "ok": True},
                {"type": "token", "delta": "hi "},
                {"type": "token", "delta": "there"},
            ],
        )
        adapter = CliAgyProviderAdapter(model_id="gemini-2.5-pro", runner=runner)
        self.assertIsInstance(adapter, ProviderAdapter)

        binding = ModelBinding(
            provider_id="cli_agy",
            model_id="gemini-2.5-pro",
            protocol="cli_session",
            session_id="gc_sess_1",
        )
        caps = await adapter.discover(
            ProviderDiscoveryRequest(provider_id="cli_agy", model_id="gemini-2.5-pro", protocol="cli_session")
        )
        self.assertTrue(caps.persistent_session)
        self.assertTrue(caps.resumable_session)

        session = await adapter.open_session(binding)
        self.assertIsNone(session.native_session_id)

        # Turn 1: cold create
        ev1 = await _collect_events(adapter, session, _make_request("t1", "first"))
        self.assertEqual(runner.calls[0]["cli_conversation_id"], "")
        self.assertEqual(session.native_session_id, "agy_conv_1")
        started1 = next(e for e in ev1 if e.type == "model_session_started")
        self.assertFalse(started1.payload["reused"])
        self.assertFalse(adapter.last_telemetry["sessionReused"])
        self.assertEqual(adapter.last_telemetry["processSpawnMs"], 120.0)
        self.assertEqual([e.payload["text"] for e in ev1 if e.type == "model_text_delta"], ["hi ", "there"])
        statuses = [e.payload["statusCode"] for e in ev1 if e.type == "model_status"]
        self.assertIn("connecting", statuses)
        self.assertIn("reading_scene", statuses)
        self.assertIn("executing_tool", statuses)
        self.assertIn("verifying_result", statuses)
        self.assertTrue(any(e.type == "model_usage" and e.payload["inputTokens"] == 100 for e in ev1))
        self.assertEqual(ev1[-1].type, "model_turn_completed")

        # Turn 2: resumed with cli_conversation_id
        ev2 = await _collect_events(adapter, session, _make_request("t2", "second"))
        self.assertEqual(runner.calls[1]["cli_conversation_id"], "agy_conv_1")
        started2 = next(e for e in ev2 if e.type == "model_session_started")
        self.assertTrue(started2.payload["reused"])
        self.assertTrue(adapter.last_telemetry["sessionReused"])
        self.assertIn("resuming_session", [e.payload["statusCode"] for e in ev2 if e.type == "model_status"])
        self.assertTrue(any(e.type == "model_usage" and e.payload["outputTokens"] == 30 for e in ev2))
        self.assertEqual(ev2[-1].type, "model_turn_completed")

        # Turn 3: still reused
        ev3 = await _collect_events(adapter, session, _make_request("t3", "third"))
        self.assertEqual(runner.calls[2]["cli_conversation_id"], "agy_conv_1")
        started3 = next(e for e in ev3 if e.type == "model_session_started")
        self.assertTrue(started3.payload["reused"])
        self.assertTrue(adapter.last_telemetry["sessionReused"])
        self.assertEqual(ev3[-1].type, "model_turn_completed")

    async def test_abnormal_exit_clears_session_without_replaying_writes(self) -> None:
        runner = _FakeCliRunner(
            responses=[
                {"ok": True, "text": "created", "cli_conversation_id": "agy_old"},
                {"ok": False, "error": "process exited 1", "stderr": "boom"},
                {"ok": True, "text": "fresh", "cli_conversation_id": "agy_new"},
            ]
        )
        adapter = CliAgyProviderAdapter(model_id="gemini-2.5-pro", runner=runner)
        binding = ModelBinding(provider_id="cli_agy", model_id="gemini-2.5-pro", protocol="cli_session", session_id="s1")
        session = await adapter.open_session(binding)

        await _collect_events(adapter, session, _make_request("t1"))
        self.assertEqual(session.native_session_id, "agy_old")

        # Submit tool result containing sensitive undoToken; verify stripped & not replayed on crash.
        await adapter.submit_tool_result(
            session,
            ToolResultEnvelope(
                call_id="c1",
                ok=True,
                verified=True,
                mutated=True,
                status="applied",
                summary="patched file",
                data={"undoToken": "undo:secret-123", "path": "src/main.js"},
                operation_id="op_1",
                undoable=True,
            ),
        )
        ev_fail = await _collect_events(adapter, session, _make_request("t2"))
        self.assertEqual(len(runner.calls), 2)  # No automatic replay!
        self.assertNotIn("undo:secret-123", runner.calls[1]["prompt"])
        self.assertIn("src/main.js", runner.calls[1]["prompt"])
        self.assertIsNone(session.native_session_id)
        self.assertTrue(adapter.last_telemetry["sessionCleared"])
        self.assertFalse(adapter.last_telemetry["writesReplayed"])
        self.assertEqual(ev_fail[-1].type, "model_error")

        # Turn 3 must cold-start with empty cli_conversation_id.
        await _collect_events(adapter, session, _make_request("t3"))
        self.assertEqual(runner.calls[2]["cli_conversation_id"], "")
        self.assertEqual(session.native_session_id, "agy_new")

    async def test_error_classification(self) -> None:
        cases = [
            ({"ok": False, "error": "401 Unauthorized login required"}, "PROVIDER_AUTH"),
            ({"ok": False, "error": "Antigravity (agy) 登录失效或无权限，请检查账号。"}, "PROVIDER_AUTH"),
            ({"ok": False, "error": "insufficient_quota"}, "PROVIDER_QUOTA"),
            ({"ok": False, "error": "Antigravity (agy) 额度用尽或请求受限，请检查用量。"}, "PROVIDER_QUOTA"),
            ({"ok": False, "error": "429 too many requests rate limit"}, "PROVIDER_RATE_LIMIT"),
            ({"ok": False, "timed_out": True, "error": "CLI 执行超时"}, "PROVIDER_TIMEOUT"),
            ({"ok": False, "error": "conversation not found"}, "SESSION_INVALID"),
            ({"ok": False, "error": "会话已失效"}, "SESSION_INVALID"),
            (RuntimeError("network timeout"), "PROVIDER_TIMEOUT"),
        ]
        for resp, expected_cat in cases:
            with self.subTest(expected=expected_cat, resp=resp):
                runner = _FakeCliRunner(responses=[resp])
                adapter = CliAgyProviderAdapter(model_id="gemini-2.5-pro", runner=runner)
                binding = ModelBinding(provider_id="cli_agy", model_id="gemini-2.5-pro", protocol="cli_session", session_id="s1")
                session = await adapter.open_session(binding)
                session.native_session_id = "stale_cid"
                events = await _collect_events(adapter, session, _make_request("t_err"))
                err_ev = events[-1]
                self.assertEqual(err_ev.type, "model_error")
                self.assertEqual(err_ev.payload["errorCategory"], expected_cat)
                self.assertIsNone(session.native_session_id)

    async def test_cancel_mid_turn(self) -> None:
        runner = _FakeCliRunner(responses=[{"ok": True, "text": "never"}], delay=5.0)
        adapter = CliAgyProviderAdapter(model_id="gemini-2.5-pro", runner=runner)
        binding = ModelBinding(provider_id="cli_agy", model_id="gemini-2.5-pro", protocol="cli_session", session_id="s1")
        session = await adapter.open_session(binding)

        async def _cancel_soon() -> None:
            await asyncio.sleep(0.05)
            await adapter.cancel(session, "user_stop")

        cancel_task = asyncio.create_task(_cancel_soon())
        events = await _collect_events(adapter, session, _make_request("t_cancel"))
        await cancel_task
        self.assertEqual(events[-1].type, "model_cancelled")
        self.assertEqual(events[-1].payload["reason"], "user_stop")
        self.assertEqual(adapter.last_telemetry["errorCategory"], "CANCELLED")


class TestCliCodexAdapter(unittest.IsolatedAsyncioTestCase):
    async def test_three_turns_reuse_micro_fast_and_telemetry(self) -> None:
        runner = _FakeCliRunner(
            responses=[
                {
                    "ok": True,
                    "text": "r1",
                    "cli_conversation_id": "cdx_thread_99",
                    "process_spawn_sec": 0.25,
                    "ttft_sec": 0.4,
                    "usage_normalized": {"inputTokens": 200, "outputTokens": 50},
                },
                {
                    "ok": True,
                    "text": "r2",
                    "cli_conversation_id": "cdx_thread_99",
                    "process_spawn_sec": 0.02,
                    "ttft_sec": 0.1,
                    "usage_normalized": {"inputTokens": 210, "outputTokens": 25},
                },
                {
                    "ok": True,
                    "text": "r3",
                    "cli_conversation_id": "cdx_thread_99",
                    "process_spawn_sec": 0.02,
                    "ttft_sec": 0.09,
                    "usage_normalized": {"inputTokens": 220, "outputTokens": 15},
                },
            ]
        )
        adapter = CliCodexProviderAdapter(model_id="gpt-5-codex", runner=runner, micro_fast=True)
        self.assertIsInstance(adapter, ProviderAdapter)

        binding = ModelBinding(provider_id="cli_codex", model_id="gpt-5-codex", protocol="cli_session", session_id="s_cdx")
        session = await adapter.open_session(binding)

        ev1 = await _collect_events(adapter, session, _make_request("c1"))
        self.assertEqual(runner.calls[0]["cli_conversation_id"], "")
        self.assertTrue(runner.calls[0]["micro_fast"])
        self.assertEqual(session.native_session_id, "cdx_thread_99")
        self.assertFalse(adapter.last_telemetry["sessionReused"])
        self.assertEqual(adapter.last_telemetry["processSpawnMs"], 250.0)
        self.assertEqual(adapter.last_telemetry["usage"]["inputTokens"], 200)
        self.assertEqual(ev1[-1].type, "model_turn_completed")

        ev2 = await _collect_events(adapter, session, _make_request("c2"))
        self.assertEqual(runner.calls[1]["cli_conversation_id"], "cdx_thread_99")
        self.assertTrue(runner.calls[1]["micro_fast"])
        self.assertTrue(adapter.last_telemetry["sessionReused"])
        self.assertEqual(next(e for e in ev2 if e.type == "model_session_started").payload["reused"], True)

        ev3 = await _collect_events(adapter, session, _make_request("c3"))
        self.assertEqual(runner.calls[2]["cli_conversation_id"], "cdx_thread_99")
        self.assertTrue(adapter.last_telemetry["sessionReused"])
        self.assertEqual(ev3[-1].type, "model_turn_completed")

    async def test_codex_abnormal_exit_clears_session_and_classifies_error(self) -> None:
        runner = _FakeCliRunner(
            responses=[
                {"ok": True, "text": "ok", "cli_conversation_id": "cdx_1"},
                {"ok": False, "error": "Codex 登录失效或无权限，请运行 codex login 并检查账号。"},
            ]
        )
        adapter = CliCodexProviderAdapter(model_id="gpt-5-codex", runner=runner)
        binding = ModelBinding(provider_id="cli_codex", model_id="gpt-5-codex", protocol="cli_session", session_id="s_cdx")
        session = await adapter.open_session(binding)

        await _collect_events(adapter, session, _make_request("c1"))
        ev_err = await _collect_events(adapter, session, _make_request("c2"))
        self.assertEqual(len(runner.calls), 2)
        self.assertIsNone(session.native_session_id)
        self.assertEqual(ev_err[-1].type, "model_error")
        self.assertEqual(ev_err[-1].payload["errorCategory"], "PROVIDER_AUTH")
        self.assertFalse(adapter.last_telemetry["writesReplayed"])


class TestJsonCompatAdapter(unittest.IsolatedAsyncioTestCase):
    async def test_observe_call_finish_conversion(self) -> None:
        fake_provider = _FakeCompatProvider(
            responses=[
                {"text": '{"kind":"observe","tool":"project.read","args":{"path":"index.html"}}'},
                {
                    "text": '{"kind":"observe","calls":[{"tool":"project.read","args":{"path":"a.js"}},{"tool":"project.read","args":{"path":"b.js"}}]}'
                },
                {"text": '{"kind":"call","tool":"project.patch","args":{"path":"a.js","edits":[]}}'},
                {
                    "text": '{"kind":"finish","message":"all done"}',
                    "usage_normalized": {"inputTokens": 50, "outputTokens": 12},
                },
            ]
        )
        adapter = JsonCompatProviderAdapter(
            provider_id="custom:test",
            model_id="m1",
            fallback_provider=fake_provider,
        )
        self.assertIsInstance(adapter, ProviderAdapter)

        binding = ModelBinding(provider_id="custom:test", model_id="m1", protocol="json_compat", session_id="s_j")
        session = await adapter.open_session(binding)

        # Single observe
        ev1 = await _collect_events(adapter, session, _make_request("j1"))
        tc1 = [e for e in ev1 if e.type == "model_tool_call"]
        self.assertEqual(len(tc1), 1)
        self.assertEqual(tc1[0].payload["name"], "project.read")
        self.assertEqual(tc1[0].payload["origin"], "model_json")
        self.assertEqual(ev1[-1].payload["stopReason"], "tool_use")

        # Batch observe
        ev2 = await _collect_events(adapter, session, _make_request("j2"))
        tc2 = [e for e in ev2 if e.type == "model_tool_call"]
        self.assertEqual(len(tc2), 2)
        self.assertEqual([c.payload["arguments"]["path"] for c in tc2], ["a.js", "b.js"])
        self.assertTrue(all(c.payload["origin"] == "model_json" for c in tc2))

        # Call
        ev3 = await _collect_events(adapter, session, _make_request("j3"))
        tc3 = [e for e in ev3 if e.type == "model_tool_call"]
        self.assertEqual(len(tc3), 1)
        self.assertEqual(tc3[0].payload["name"], "project.patch")
        self.assertEqual(tc3[0].payload["origin"], "model_json")

        # Submit tool result with secret and verify stripped in next prompt
        await adapter.submit_tool_result(
            session,
            ToolResultEnvelope(
                call_id=tc3[0].payload["callId"],
                ok=True,
                verified=True,
                mutated=True,
                status="applied",
                summary="done",
                data={"apiKey": "sk-supersecret1234567890", "ok": True},
            ),
        )

        # Finish
        ev4 = await _collect_events(adapter, session, _make_request("j4"))
        self.assertNotIn("sk-supersecret1234567890", fake_provider.calls[3][1])
        deltas = [e.payload["text"] for e in ev4 if e.type == "model_text_delta"]
        self.assertEqual(deltas, ["all done"])
        self.assertTrue(any(e.type == "model_usage" and e.payload["inputTokens"] == 50 for e in ev4))
        self.assertEqual(ev4[-1].type, "model_turn_completed")
        self.assertEqual(ev4[-1].payload["stopReason"], "end_turn")

    async def test_decision_error_semantics_preserved(self) -> None:
        cases = [
            ("{not valid json", "DECISION_JSON"),
            ('{"kind":"finish","message":"hi","extraField":1}', "DECISION_FIELDS"),
            ('{"kind":"finish","kind":"call","message":"hi"}', "DECISION_DUPLICATE"),
        ]
        for bad_text, expected_code in cases:
            with self.subTest(expected_code=expected_code):
                fake_provider = _FakeCompatProvider(responses=[{"text": bad_text}])
                adapter = JsonCompatProviderAdapter(
                    provider_id="custom:test",
                    model_id="m1",
                    fallback_provider=fake_provider,
                )
                binding = ModelBinding(provider_id="custom:test", model_id="m1", protocol="json_compat", session_id="s_err")
                session = await adapter.open_session(binding)
                events = await _collect_events(adapter, session, _make_request("je"))
                err_ev = events[-1]
                self.assertEqual(err_ev.type, "model_error")
                self.assertEqual(err_ev.payload["errorCategory"], "MODEL_OUTPUT_INVALID")
                self.assertEqual(err_ev.payload["errorCode"], expected_code)


class TestAdapterFactory(unittest.TestCase):
    def test_protocol_routing(self) -> None:
        cases = [
            (ModelBinding("openai", "gpt-4.1", "openai_responses", tool_mode="native"), OpenAIProviderAdapter),
            (ModelBinding("openai_compat", "qwen", "openai_chat", tool_mode="native"), OpenAIProviderAdapter),
            (ModelBinding("anthropic", "claude-sonnet-4-20250514", "anthropic_messages", tool_mode="native"), AnthropicProviderAdapter),
            (ModelBinding("gemini", "gemini-2.5-pro", "gemini_native", tool_mode="native"), GeminiProviderAdapter),
            (ModelBinding("cli_agy", "gemini-2.5-pro", "cli_session"), CliAgyProviderAdapter),
            (ModelBinding("agy", "gemini-2.5-pro", "cli_session"), CliAgyProviderAdapter),
            (ModelBinding("antigravity", "gemini-2.5-pro", "cli_session"), CliAgyProviderAdapter),
            (ModelBinding("cli_codex", "gpt-5-codex", "cli_session"), CliCodexProviderAdapter),
            (ModelBinding("codex", "gpt-5-codex", "cli_session"), CliCodexProviderAdapter),
            (ModelBinding("cli_other", "m1", "cli_session"), JsonCompatProviderAdapter),
            (ModelBinding("custom:foo", "m1", "json_compat"), JsonCompatProviderAdapter),
        ]
        for binding, expected_cls in cases:
            with self.subTest(provider=binding.provider_id, protocol=binding.protocol):
                adapter = create_provider_adapter(binding, engine_cfg={}, channel_cfg={})
                self.assertIsInstance(adapter, expected_cls)
                self.assertIsInstance(adapter, ProviderAdapter)

    def test_fallback_provider_forces_compat_when_tool_mode_compat(self) -> None:
        fb = _FakeCompatProvider(responses=[])
        binding = ModelBinding("openai", "gpt-4.1", "openai_responses", tool_mode="compat_json")
        adapter = create_provider_adapter(binding, fallback_provider=fb)
        self.assertIsInstance(adapter, JsonCompatProviderAdapter)


if __name__ == "__main__":
    unittest.main()
