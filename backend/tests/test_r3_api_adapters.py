"""Batch R3-A tests: ProviderHttpPool and native API adapters (OpenAI, Anthropic, Gemini)."""

from __future__ import annotations

import asyncio
import json
import sys
import unittest
from pathlib import Path
from typing import Any

import httpx

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from gas.agent.runtime.adapters.anthropic_adapter import AnthropicProviderAdapter
from gas.agent.runtime.adapters.gemini_adapter import GeminiProviderAdapter
from gas.agent.runtime.adapters.http_pool import ProviderHttpPool
from gas.agent.runtime.adapters.openai_adapter import OpenAIProviderAdapter
from gas.agent.runtime.provider_adapter import ProviderAdapter
from gas.agent.runtime.provider_capabilities import ProviderDiscoveryRequest
from gas.agent.runtime.provider_contracts import (
    ModelBinding,
    ModelRequest,
    ToolResultEnvelope,
)


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


class _SseStream(httpx.AsyncByteStream):
    def __init__(self, lines: list[str], delay: float = 0.0) -> None:
        self._lines = lines
        self._delay = delay

    async def __aiter__(self):
        for line in self._lines:
            if self._delay > 0:
                await asyncio.sleep(self._delay)
            yield (line + "\n").encode("utf-8")


async def _collect(adapter: Any, session: Any, req: ModelRequest) -> list[Any]:
    out: list[Any] = []
    async for ev in adapter.run_turn(session, req):
        out.append(ev)
    return out


class TestProviderHttpPool(unittest.TestCase):
    def test_reuses_client_across_turns_and_separates_keys(self):
        async def _go():
            pool = ProviderHttpPool(idle_ttl_seconds=60.0)
            try:
                c1, r1, _ = await pool.acquire_client("openai", "https://api.openai.com/v1", account_scope="acct-a")
                c2, r2, _ = await pool.acquire_client("openai", "https://api.openai.com/v1/", account_scope="acct-a")
                c3, r3, _ = await pool.acquire_client("openai", "https://api.openai.com/v1", account_scope="acct-a")
                c_other, r_other, _ = await pool.acquire_client("openai", "https://api.openai.com/v1", account_scope="acct-b")

                self.assertFalse(r1)
                self.assertTrue(r2)
                self.assertTrue(r3)
                self.assertIs(c1, c2)
                self.assertIs(c2, c3)
                self.assertFalse(r_other)
                self.assertIsNot(c1, c_other)
                self.assertEqual(pool.stats()["activeClients"], 2)

                evicted = await pool.evict_idle(max_idle_seconds=0.0)
                self.assertEqual(evicted, 2)
                self.assertEqual(pool.stats()["activeClients"], 0)
            finally:
                await pool.aclose_all()

        _run(_go())


class TestOpenAIProviderAdapter(unittest.TestCase):
    def test_protocol_conformance_and_responses_sse_roundtrip(self):
        captured: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            captured.append(body)
            if len(captured) == 1:
                lines = [
                    "event: response.created",
                    'data: {"type":"response.created","response":{"id":"resp_001"}}',
                    "",
                    "event: response.output_text.delta",
                    'data: {"type":"response.output_text.delta","delta":"Checking "}',
                    "",
                    "event: response.output_item.added",
                    'data: {"type":"response.output_item.added","item":{"type":"function_call","id":"fc_1","call_id":"call_1","name":"project.read","arguments":""}}',
                    "",
                    "event: response.function_call_arguments.delta",
                    'data: {"type":"response.function_call_arguments.delta","item_id":"fc_1","delta":"{\\"path\\":\\"main.luau\\"}"}',
                    "",
                    "event: response.output_item.done",
                    'data: {"type":"response.output_item.done","item":{"type":"function_call","id":"fc_1","call_id":"call_1","name":"project.read","arguments":"{\\"path\\":\\"main.luau\\"}"}}',
                    "",
                    "event: response.completed",
                    'data: {"type":"response.completed","response":{"id":"resp_001","usage":{"input_tokens":120,"output_tokens":34,"output_tokens_details":{"reasoning_tokens":7},"input_tokens_details":{"cached_tokens":40}}}}',
                ]
                return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_SseStream(lines))
            # Second continuation turn verifies previous_response_id + stripped undoToken
            lines = [
                'data: {"type":"response.output_text.delta","delta":"Done."}',
                'data: {"type":"response.completed","response":{"id":"resp_002","usage":{"input_tokens":140,"output_tokens":10}}}',
            ]
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_SseStream(lines))

        async def _go():
            pool = ProviderHttpPool()
            try:
                adapter = OpenAIProviderAdapter(
                    api_key="sk-test-secret-key-0123456789abcdef",
                    pool=pool,
                    transport=httpx.MockTransport(handler),
                    max_retries=0,
                )
                self.assertIsInstance(adapter, ProviderAdapter)
                caps = await adapter.discover(ProviderDiscoveryRequest(provider_id="openai", model_id="gpt-4.1"))
                self.assertTrue(caps.native_tool_calls)
                self.assertTrue(caps.streaming)

                binding = ModelBinding(provider_id="openai", model_id="gpt-4.1", protocol="openai_responses", session_id="s1", tool_mode="native")
                session = await adapter.open_session(binding)
                req1 = ModelRequest(turn_id="t1", project_id="p1", session_id="s1", user_text="read main", engine_kind="roblox", response_mode="native")
                events1 = await _collect(adapter, session, req1)

                types1 = [e.type for e in events1]
                self.assertIn("model_text_delta", types1)
                self.assertIn("model_tool_call", types1)
                self.assertIn("model_usage", types1)
                self.assertEqual(next(e.payload for e in events1 if e.type == "model_usage")["thinkingTokens"], 7)
                self.assertIn("model_turn_completed", types1)
                tc = next(e for e in events1 if e.type == "model_tool_call")
                self.assertEqual(tc.payload["callId"], "call_1")
                self.assertEqual(tc.payload["name"], "project.read")
                self.assertEqual(tc.payload["arguments"], {"path": "main.luau"})
                self.assertEqual(session.native_session_id, "resp_001")

                # Submit tool result containing sensitive undoToken -> MUST be stripped before hitting API!
                await adapter.submit_tool_result(
                    session,
                    ToolResultEnvelope(
                        call_id="call_1",
                        ok=True,
                        verified=True,
                        mutated=False,
                        status="verified",
                        summary="read ok",
                        data={"content": "print(1)", "undoToken": "undo_secret_xyz"},
                    ),
                )
                req2 = ModelRequest(turn_id="t2", project_id="p1", session_id="s1", user_text="", engine_kind="roblox", response_mode="native", continuation=True)
                events2 = await _collect(adapter, session, req2)
                self.assertEqual(session.native_session_id, "resp_002")
                self.assertEqual(captured[1]["previous_response_id"], "resp_001")
                raw_sent = json.dumps(captured[1])
                self.assertNotIn("undoToken", raw_sent)
                self.assertNotIn("undo_secret_xyz", raw_sent)
                self.assertTrue(any(e.type == "model_text_delta" and e.payload["text"] == "Done." for e in events2))
                # Pool reused a single client across both turns
                self.assertEqual(pool.stats()["activeClients"], 1)
            finally:
                await pool.aclose_all()

        _run(_go())

    def test_chat_completions_sse_and_error_classification(self):
        def ok_handler(request: httpx.Request) -> httpx.Response:
            lines = [
                'data: {"choices":[{"delta":{"content":"Hi "}}]}',
                'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"tc_9","function":{"name":"model.list","arguments":"{}"}}]}}]}',
                'data: {"choices":[{"delta":{},"finish_reason":"tool_calls"}],"usage":{"prompt_tokens":50,"completion_tokens":12}}',
                "data: [DONE]",
            ]
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_SseStream(lines))

        async def _go():
            pool = ProviderHttpPool()
            try:
                adapter = OpenAIProviderAdapter(
                    protocol="openai_chat",
                    pool=pool,
                    transport=httpx.MockTransport(ok_handler),
                    max_retries=0,
                )
                binding = ModelBinding(provider_id="openai", model_id="gpt-4o", protocol="openai_chat", session_id="s2", tool_mode="native")
                session = await adapter.open_session(binding)
                events = await _collect(adapter, session, ModelRequest(turn_id="t1", project_id="p1", session_id="s2", user_text="hi", engine_kind="web", response_mode="native"))
                tc = next(e for e in events if e.type == "model_tool_call")
                self.assertEqual(tc.payload["callId"], "tc_9")
                self.assertEqual(tc.payload["name"], "model.list")

                # Verify 3 turns reuse 1 client
                for i in range(2):
                    await _collect(adapter, session, ModelRequest(turn_id=f"t{i+2}", project_id="p1", session_id="s2", user_text="again", engine_kind="web", response_mode="native"))
                self.assertEqual(pool.stats()["activeClients"], 1)

                # Error mapping: 401, 429, 500, Timeout
                for code, expected in (
                    (401, "PROVIDER_AUTH"),
                    (429, "PROVIDER_RATE_LIMIT"),
                    (500, "PROVIDER_UNAVAILABLE"),
                ):
                    err_adapter = OpenAIProviderAdapter(
                        pool=pool,
                        transport=httpx.MockTransport(lambda req, sc=code: httpx.Response(sc, text="err")),
                        max_retries=0,
                    )
                    s_err = await err_adapter.open_session(ModelBinding(provider_id="openai", model_id="gpt-4.1", protocol="openai_responses", session_id=f"e{code}"))
                    evs = await _collect(err_adapter, s_err, ModelRequest(turn_id="te", project_id="p1", session_id=f"e{code}", user_text="x", engine_kind="web"))
                    err_ev = next(e for e in evs if e.type == "model_error")
                    self.assertEqual(err_ev.payload["errorCategory"], expected)

                def raise_timeout(req: httpx.Request) -> httpx.Response:
                    raise httpx.ReadTimeout("timed out")

                to_adapter = OpenAIProviderAdapter(pool=pool, transport=httpx.MockTransport(raise_timeout), max_retries=0)
                s_to = await to_adapter.open_session(ModelBinding(provider_id="openai", model_id="gpt-4.1", protocol="openai_responses", session_id="eto"))
                evs_to = await _collect(to_adapter, s_to, ModelRequest(turn_id="tt", project_id="p1", session_id="eto", user_text="x", engine_kind="web"))
                self.assertEqual(next(e for e in evs_to if e.type == "model_error").payload["errorCategory"], "PROVIDER_TIMEOUT")
            finally:
                await pool.aclose_all()

        _run(_go())

    def test_mid_stream_cancel_stops_immediately(self):
        slow_lines = [f'data: {{"type":"response.output_text.delta","delta":"tok{i}"}}' for i in range(50)]

        def slow_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_SseStream(slow_lines, delay=0.05))

        async def _go():
            pool = ProviderHttpPool()
            try:
                adapter = OpenAIProviderAdapter(pool=pool, transport=httpx.MockTransport(slow_handler), max_retries=0)
                session = await adapter.open_session(ModelBinding(provider_id="openai", model_id="gpt-4.1", protocol="openai_responses", session_id="sc"))
                collected: list[Any] = []

                async def consume():
                    async for ev in adapter.run_turn(session, ModelRequest(turn_id="tc", project_id="p1", session_id="sc", user_text="go", engine_kind="web")):
                        collected.append(ev)
                        if ev.type == "model_text_delta":
                            await adapter.cancel(session, "user_stop")

                await consume()
                self.assertTrue(any(e.type == "model_cancelled" for e in collected))
                self.assertLess(sum(1 for e in collected if e.type == "model_text_delta"), 5)
            finally:
                await pool.aclose_all()

        _run(_go())


class TestAnthropicAndGeminiAdapters(unittest.TestCase):
    def test_anthropic_sse_tool_use_and_continuation(self):
        captured: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(json.loads(request.content.decode("utf-8")))
            if len(captured) == 1:
                lines = [
                    'data: {"type":"message_start","message":{"usage":{"input_tokens":80,"cache_read_input_tokens":20,"cache_creation_input_tokens":10}}}',
                    'data: {"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}',
                    'data: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"Working"}}',
                    'data: {"type":"content_block_stop","index":0}',
                    'data: {"type":"content_block_start","index":1,"content_block":{"type":"tool_use","id":"toolu_42","name":"mesh.capabilities","input":{}}}',
                    'data: {"type":"content_block_delta","index":1,"delta":{"type":"input_json_delta","partial_json":"{}"}}',
                    'data: {"type":"content_block_stop","index":1}',
                    'data: {"type":"message_delta","delta":{"stop_reason":"tool_use"},"usage":{"output_tokens":22}}',
                ]
            else:
                lines = [
                    'data: {"type":"content_block_start","index":0,"content_block":{"type":"text","text":"All set"}}',
                    'data: {"type":"content_block_stop","index":0}',
                    'data: {"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":5}}',
                ]
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_SseStream(lines))

        async def _go():
            pool = ProviderHttpPool()
            try:
                adapter = AnthropicProviderAdapter(api_key="sk-ant-test", pool=pool, transport=httpx.MockTransport(handler), max_retries=0)
                self.assertIsInstance(adapter, ProviderAdapter)
                session = await adapter.open_session(ModelBinding(provider_id="anthropic", model_id="claude-sonnet-4", protocol="anthropic_messages", session_id="sa", tool_mode="native"))
                evs1 = await _collect(adapter, session, ModelRequest(turn_id="a1", project_id="p1", session_id="sa", user_text="check mesh", engine_kind="web", response_mode="native"))
                tc = next(e for e in evs1 if e.type == "model_tool_call")
                self.assertEqual(tc.payload["callId"], "toolu_42")
                self.assertEqual(tc.payload["name"], "mesh.capabilities")
                usage = next(e for e in evs1 if e.type == "model_usage")
                self.assertEqual(usage.payload["inputTokens"], 110)
                self.assertEqual(usage.payload["cacheWriteTokens"], 10)
                self.assertEqual(usage.payload["cacheReadTokens"], 20)

                await adapter.submit_tool_result(
                    session,
                    ToolResultEnvelope(call_id="toolu_42", ok=True, verified=True, mutated=False, status="verified", summary="ok", data={"undoToken": "secret_ant"}),
                )
                evs2 = await _collect(adapter, session, ModelRequest(turn_id="a2", project_id="p1", session_id="sa", user_text="", engine_kind="web", response_mode="native", continuation=True))
                self.assertTrue(any(e.type == "model_text_delta" and e.payload["text"] == "All set" for e in evs2))
                raw_req2 = json.dumps(captured[1])
                self.assertIn('"tool_use_id": "toolu_42"', raw_req2)
                self.assertNotIn("undoToken", raw_req2)
                self.assertEqual(pool.stats()["activeClients"], 1)
            finally:
                await pool.aclose_all()

        _run(_go())

    def test_gemini_sse_function_call_continuation_and_no_native_tools_flag(self):
        captured: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(json.loads(request.content.decode("utf-8")))
            if len(captured) == 1:
                lines = [
                    'data: {"candidates":[{"content":{"parts":[{"text":"Inspecting..."},{"functionCall":{"id":"gc_7","name":"project.list","args":{"dir":"."}}}]}}],"usageMetadata":{"promptTokenCount":40,"candidatesTokenCount":15,"thoughtsTokenCount":6,"totalTokenCount":61}}',
                ]
            else:
                lines = [
                    'data: {"candidates":[{"content":{"parts":[{"text":"Found 3 files"}]},"finishReason":"STOP"}],"usageMetadata":{"promptTokenCount":60,"candidatesTokenCount":8}}',
                ]
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_SseStream(lines))

        async def _go():
            pool = ProviderHttpPool()
            try:
                adapter = GeminiProviderAdapter(api_key="gem-test", pool=pool, transport=httpx.MockTransport(handler), max_retries=0)
                self.assertIsInstance(adapter, ProviderAdapter)

                # Explicit channel declaration without native tools -> discover() honestly reports False
                no_native = GeminiProviderAdapter(
                    pool=pool,
                    channel_cfg={"capabilities": {"nativeToolCalls": False}},
                )
                caps_no = await no_native.discover(ProviderDiscoveryRequest(provider_id="gemini", model_id="gemini-custom"))
                self.assertFalse(caps_no.native_tool_calls)

                session = await adapter.open_session(ModelBinding(provider_id="gemini", model_id="gemini-2.5-pro", protocol="gemini_native", session_id="sg", tool_mode="native"))
                evs1 = await _collect(adapter, session, ModelRequest(turn_id="g1", project_id="p1", session_id="sg", user_text="list files", engine_kind="web", response_mode="native"))
                tc = next(e for e in evs1 if e.type == "model_tool_call")
                usage = next(e.payload for e in evs1 if e.type == "model_usage")
                self.assertEqual((usage["outputTokens"], usage["thinkingTokens"], usage["totalTokens"]), (21, 6, 61))
                self.assertEqual(tc.payload["callId"], "gc_7")
                self.assertEqual(tc.payload["name"], "project.list")
                self.assertEqual(tc.payload["arguments"], {"dir": "."})

                await adapter.submit_tool_result(
                    session,
                    ToolResultEnvelope(call_id="gc_7", ok=True, verified=True, mutated=False, status="verified", summary="listed", data={"files": ["a", "b", "c"], "undoToken": "secret_gem"}),
                )
                evs2 = await _collect(adapter, session, ModelRequest(turn_id="g2", project_id="p1", session_id="sg", user_text="", engine_kind="web", response_mode="native", continuation=True))
                self.assertTrue(any(e.type == "model_text_delta" and e.payload["text"] == "Found 3 files" for e in evs2))
                raw_req2 = json.dumps(captured[1])
                self.assertIn("functionResponse", raw_req2)
                self.assertNotIn("undoToken", raw_req2)
                self.assertEqual(pool.stats()["activeClients"], 1)
            finally:
                await pool.aclose_all()

        _run(_go())


if __name__ == "__main__":
    unittest.main()
