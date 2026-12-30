"""Wave 2 C1. Exercise native wire formats and the host boundary offline."""

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from gas.agent import models
from gas.agent.models import TOOL_ARG_PARSE_ERROR_KEY
from gas.agent.runtime import native_loop
from gas.agent.runtime.adapters.anthropic_adapter import AnthropicProviderAdapter
from gas.agent.runtime.adapters.gemini_adapter import GeminiProviderAdapter
from gas.agent.runtime.adapters.http_pool import ProviderHttpPool
from gas.agent.runtime.adapters.openai_adapter import OpenAIProviderAdapter
from gas.agent.runtime.adapters.request_state import PreparedHistory, fit_body
from gas.agent.runtime.provider_capabilities import ProviderDiscoveryRequest, discover_provider_capabilities
from gas.agent.runtime.provider_contracts import ModelBinding, ModelRequest, ToolResultEnvelope


def _request(text="原文", **kwargs):
    return ModelRequest("turn", "project", "session", text, "web", response_mode="native", **kwargs)


def _sse(*chunks):
    return httpx.Response(200, text="".join("data: " + json.dumps(c) + "\n\n" for c in chunks))


def _answer(proto):
    if proto == "openai_responses":
        return _sse({"type": "response.output_text.delta", "delta": "OK"},
                    {"type": "response.completed", "response": {"id": "resp1"}})
    if proto == "openai_chat":
        return _sse({"choices": [{"delta": {"content": "OK"}, "finish_reason": "stop"}]})
    if proto == "anthropic_messages":
        return _sse({"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": "OK"}},
                    {"type": "content_block_stop", "index": 0}, {"type": "message_stop"})
    return _sse({"candidates": [{"content": {"parts": [{"text": "OK"}]}, "finishReason": "STOP"}]})


def _block(index, block, *deltas):
    yield {"type": "content_block_start", "index": index, "content_block": block}
    for delta in deltas:
        yield {"type": "content_block_delta", "index": index, "delta": delta}
    yield {"type": "content_block_stop", "index": index}


async def _collect(adapter, session, request):
    return [event async for event in adapter.run_turn(session, request)]


_PROTOCOLS = {
    "openai_responses": OpenAIProviderAdapter,
    "openai_chat": OpenAIProviderAdapter,
    "anthropic_messages": AnthropicProviderAdapter,
    "gemini_native": GeminiProviderAdapter,
}
_PHOTO = {"bytes_data": b"pixels", "mimeType": "image/png", "path": "PRIVATE_PATH", "bytes": 99999}


class NativeProtocols(unittest.IsolatedAsyncioTestCase):
    async def _channel(self, proto, handler=None, **kwargs):
        pool = ProviderHttpPool()
        self.addAsyncCleanup(pool.aclose_all)
        sent = []

        def post(request):
            sent.append(request.content)
            return handler(len(sent)) if handler else _answer(proto)

        if proto.startswith("openai"):
            kwargs["protocol"] = proto
        adapter = _PROTOCOLS[proto](pool=pool, transport=httpx.MockTransport(post), backoff_base=0, **kwargs)
        binding = ModelBinding(adapter.provider_id, adapter.model_id, proto, tool_mode="native")
        return adapter, await adapter.open_session(binding), sent

    def test_capabilities_take_defaults_then_engine_channel_and_live_overrides(self):
        req = ProviderDiscoveryRequest(
            "custom:one", "m", "gemini_native",
            engine_cfg={"visionInput": False, "capabilities": {"maxContextTokens": 8000}},
            channel_cfg={"capabilities": {"maxContextTokens": 9000, "streaming": False}},
        )
        caps = discover_provider_capabilities(req)
        self.assertEqual((caps.vision_input, caps.max_context_tokens, caps.streaming), (False, 9000, False))
        self.assertEqual(caps.source, "channel_cfg")
        live = discover_provider_capabilities(ProviderDiscoveryRequest(
            "custom:one", "m", "gemini_native", engine_cfg=req.engine_cfg, channel_cfg=req.channel_cfg,
            api_capabilities={"maxContextTokens": 10000, "streaming": True},
        ))
        self.assertEqual((live.vision_input, live.max_context_tokens, live.streaming), (False, 10000, True))

    async def test_images_and_text_reach_http_and_metrics_use_actual_bytes(self):
        uri = "data:image/png;base64,cGl4ZWxz"
        for proto, (key, field, image) in {
            "openai_responses": ("input", "content", {"type": "input_image", "image_url": uri}),
            "openai_chat": ("messages", "content", {"type": "image_url", "image_url": {"url": uri}}),
            "anthropic_messages": ("messages", "content", {"type": "image", "source": {
                "type": "base64", "media_type": "image/png", "data": "cGl4ZWxz"}}),
            "gemini_native": ("contents", "parts", {"inlineData": {"mimeType": "image/png", "data": "cGl4ZWxz"}}),
        }.items():
            with self.subTest(proto=proto):
                adapter, session, sent = await self._channel(proto)
                req = _request(attachments=[_PHOTO], context_projection={"dynamic": {"studio": "frame1"}})
                events = await _collect(adapter, session, req)
                self.assertEqual(events[-1].type, "model_turn_completed")
                wire, = sent
                messages = json.loads(wire)[key]
                parts = messages[0][field]
                self.assertIn(image, parts)
                self.assertEqual(parts[0].get("text"), "原文")
                if proto != "gemini_native":
                    self.assertEqual(parts[0]["type"], "input_text" if key == "input" else "text")
                self.assertNotIn(b"PRIVATE_PATH", wire)
                self.assertEqual(wire.count(b"cGl4ZWxz"), 1)
                self.assertEqual(req.wire_metrics["requestBytes"], len(wire))
                self.assertEqual(req.wire_metrics["imageBytes"], 6)
                if proto in ("anthropic_messages", "gemini_native"):
                    self.assertEqual([m["role"] for m in messages], ["user"])
                    self.assertIn("frame1", parts[-1]["text"])

    async def test_vision_disabled_and_preflight_rejection_never_claim_submission(self):
        for proto in _PROTOCOLS:
            with self.subTest(proto=proto):
                adapter, session, sent = await self._channel(proto, channel_cfg={"capabilities": {"visionInput": False}})
                req = _request(attachments=[_PHOTO])
                await _collect(adapter, session, req)
                self.assertNotIn(b"cGl4ZWxz", sent[0])
                self.assertEqual(req.wire_metrics["visualStatus"], "image_unavailable")
                self.assertFalse(req.wire_metrics.get("imageSubmitted"))
                adapter, session, sent = await self._channel(proto)
                req = _request(attachments=[_PHOTO], input_limit_tokens=1)
                self.assertEqual((await _collect(adapter, session, req))[-1].type, "model_error")
                self.assertEqual(sent, [])
                self.assertFalse(req.wire_metrics.get("imageSubmitted"))

    async def test_text_only_model_omits_image_even_on_multimodal_transport(self):
        adapter, session, sent = await self._channel("openai_chat", model_id="text-only")
        req = _request(attachments=[_PHOTO])
        events = await _collect(adapter, session, req)
        self.assertEqual(events[-1].type, "model_turn_completed")
        self.assertNotIn(b"cGl4ZWxz", sent[0])
        self.assertEqual(req.wire_metrics["visualStatus"], "image_unavailable")
        self.assertEqual(req.wire_metrics["imageBytes"], 0)

    def test_fit_combines_user_content_without_mutating_shared_prefix(self):
        for protocol, key, field, value in (
            ("anthropic", "messages", "content", "original"),
            ("gemini", "contents", "parts", [{"text": "original"}]),
        ):
            with self.subTest(protocol=protocol):
                original = {"role": "user", field: value}
                state = {key: [original]}
                req = _request("", context_projection={"dynamic": {"studio": "tail"}})
                body = fit_body({key: [original]}, state, req, protocol)
                user, = body[key]
                self.assertEqual(user[field][0]["text"], "original")
                self.assertIn("tail", user[field][1]["text"])
                self.assertNotIn("tail", str(state))

    async def test_preparing_another_frame_does_not_duplicate_prior_dynamic_fields(self):
        for proto in ("anthropic_messages", "gemini_native"):
            with self.subTest(proto=proto):
                adapter, session, _ = await self._channel(proto)
                state = adapter._state(session.handle_id)
                for step in range(2):
                    req = _request("input" if not step else "", continuation=bool(step),
                                   context_projection={"dynamic": {"studio": step, "progressSummary": "goal"}})
                    prepared = PreparedHistory(state)
                    _, body = adapter._build_request_body(session, req, prepared=prepared)
                    messages = body.get("contents", body.get("messages"))
                    self.assertEqual(len(messages), 1)
                    self.assertEqual("progressSummary" in str(messages[-1]), not step)
                    prepared.commit()

    async def test_effort_is_protocol_and_model_specific(self):
        for proto, model, key, want in (
            ("openai_responses", "gpt-4.1", "reasoning", None),
            ("openai_responses", "gpt-4o-mini", "reasoning", None),
            ("openai_responses", "o3", "reasoning", {"effort": "low"}),
            ("openai_chat", "gpt-4o", "reasoning_effort", None),
            ("openai_chat", "o3", "reasoning_effort", "low"),
            ("gemini_native", "gemini-2.0-flash", "thinkingConfig", None),
            ("gemini_native", "gemini-3-pro-preview", "thinkingConfig", {"thinkingLevel": "LOW"}),
            ("gemini_native", "gemini-2.5-flash", "thinkingConfig", {"thinkingBudget": 1024}),
            ("anthropic_messages", "claude-haiku-3-5", "thinking", None),
            ("anthropic_messages", "claude-sonnet-4-20250514", "thinking", {"type": "enabled", "budget_tokens": 1024}),
            ("anthropic_messages", "claude-opus-4-6", "output_config", {"effort": "low"}),
        ):
            with self.subTest(proto=proto, model=model):
                adapter, session, sent = await self._channel(proto, model_id=model)
                req = _request(effort="low", max_output_tokens=4096)
                await _collect(adapter, session, req)
                body = json.loads(sent[0])
                self.assertEqual(body.get("generationConfig", body).get(key), want)
                self.assertEqual(req.wire_metrics.get("effectiveEffort"), "low" if want else None)
                if model == "claude-opus-4-6":
                    self.assertEqual(body["thinking"], {"type": "adaptive"})

    async def test_manual_thinking_leaves_room_for_an_answer_and_skips_tiny_caps(self):
        for limit in (1024, 4096):
            adapter, session, sent = await self._channel("anthropic_messages", model_id="claude-sonnet-4-5")
            req = _request(effort="high", max_output_tokens=limit)
            await _collect(adapter, session, req)
            body = json.loads(sent[0])
            if limit == 1024:
                self.assertNotIn("thinking", body)
                self.assertIsNone(req.wire_metrics.get("effectiveEffort"))
            else:
                self.assertGreaterEqual(limit - body["thinking"]["budget_tokens"], 1024)

    async def test_thinking_alone_is_not_a_public_answer_or_accepted_history(self):
        def handler(_):
            return _sse(*_block(0, {"type": "thinking", "thinking": "hidden", "signature": "sig"}),
                        *_block(1, {"type": "redacted_thinking", "data": "opaque"}), {"type": "message_stop"})

        adapter, session, _ = await self._channel("anthropic_messages", handler)
        events = await _collect(adapter, session, _request())
        self.assertEqual(events[-1].type, "model_error")
        self.assertNotIn("hidden", str(events))
        self.assertEqual(adapter._state(session.handle_id)["messages"], [])

    async def test_non_object_fields_are_not_empty_tools(self):
        for proto in _PROTOCOLS:
            with self.subTest(proto=proto):
                def handler(_):
                    if proto == "openai_responses":
                        return _sse({"type": "response.output_item.done", "item": {
                            "type": "function_call", "name": "read", "id": "x", "arguments": None}},
                            {"type": "response.completed", "response": {"id": "r"}})
                    if proto == "openai_chat":
                        call = {"index": 0, "id": "x", "function": {"name": "read", "arguments": []}}
                        return _sse({"choices": [{"delta": {"tool_calls": [call]}, "finish_reason": "tool_calls"}]})
                    if proto == "gemini_native":
                        part = {"functionCall": {"name": "read", "args": [], "id": "x"}}
                        return _sse({"candidates": [{"content": {"parts": [part]}}]})
                    return _sse(*_block(0, {"type": "tool_use", "id": "x", "name": "read", "input": []}))

                adapter, session, _ = await self._channel(proto, handler)
                events = await _collect(adapter, session, _request())
                call, = [e.payload for e in events if e.type == "model_tool_call"]
                self.assertIn(TOOL_ARG_PARSE_ERROR_KEY, call["arguments"])

    async def test_signed_thinking_replayed_privately_with_adjacent_result_and_tail(self):
        def handler(n):
            if n > 1:
                return _answer("anthropic_messages")
            return _sse(
                *_block(0, {"type": "thinking", "thinking": "priv"},
                        {"type": "thinking_delta", "thinking": "ate"},
                        {"type": "signature_delta", "signature": "sig"},
                        {"type": "signature_delta", "signature": "nature"}),
                *_block(1, {"type": "redacted_thinking", "data": "opaque"}),
                *_block(2, {"type": "tool_use", "id": "x", "name": "read", "input": {}},
                        {"type": "input_json_delta", "partial_json": '{"id":1}'}),
                {"type": "message_stop"})

        adapter, session, sent = await self._channel("anthropic_messages", handler)
        events = await _collect(adapter, session, _request(context_projection={"dynamic": {"studio": "start"}}))
        for hidden in ("private", "opaque", "signature"):
            self.assertNotIn(hidden, str(events))
        call, = [e.payload for e in events if e.type == "model_tool_call"]
        self.assertEqual(call["arguments"], {"id": 1})
        await adapter.submit_tool_result(session, ToolResultEnvelope("x", True, True, False, "ok", "read"))
        await _collect(adapter, session, _request("steer", continuation=True, attachments=[_PHOTO],
                                                 context_projection={"dynamic": {"studio": "next"}}))
        messages = json.loads(sent[1])["messages"]
        self.assertEqual([m["role"] for m in messages], ["user", "assistant", "user"])
        self.assertEqual(messages[1]["content"][:2], [
            {"type": "thinking", "thinking": "private", "signature": "signature"},
            {"type": "redacted_thinking", "data": "opaque"},
        ])
        parts = messages[2]["content"]
        self.assertEqual([p["type"] for p in parts], ["tool_result", "text", "image", "text"])
        self.assertEqual(parts[0]["tool_use_id"], "x")
        self.assertIn("next", parts[-1]["text"])
        self.assertNotIn("cache_control", parts[-1])
        await _collect(adapter, session, _request("again"))
        self.assertEqual(sent[2].count(b"steer"), 1)
        self.assertEqual(sent[2].count(b"tool_result"), 1)
        self.assertNotIn(b"cGl4ZWxz", sent[2])

    async def test_gemini_tool_result_and_image_only_followup_are_one_turn(self):
        def handler(n):
            if n > 1:
                return _answer("gemini_native")
            return _sse({"candidates": [{"content": {"parts": [
                {"functionCall": {"id": "x", "name": "read", "args": {}}, "thoughtSignature": "sig"}
            ]}}]})

        adapter, session, sent = await self._channel("gemini_native", handler)
        await _collect(adapter, session, _request())
        await adapter.submit_tool_result(session, ToolResultEnvelope("x", True, True, False, "ok", "read"))
        await _collect(adapter, session, _request("", continuation=True, attachments=[_PHOTO],
                                                 context_projection={"dynamic": {"studio": "changed"}}))
        messages = json.loads(sent[1])["contents"]
        self.assertEqual([m["role"] for m in messages], ["user", "model", "user"])
        self.assertEqual(messages[-2]["parts"][0]["thoughtSignature"], "sig")
        result, image, tail = messages[-1]["parts"]
        self.assertEqual(result["functionResponse"]["id"], "x")
        self.assertEqual(image["inlineData"]["data"], "cGl4ZWxz")
        self.assertIn("changed", tail["text"])

    async def test_tool_arguments_must_be_json_objects(self):
        for bad in ('{"path":', "[]", "false", "null"):
            for proto in _PROTOCOLS:
                with self.subTest(proto=proto, bad=bad):
                    def handler(_):
                        fn = {"name": "read", "arguments": bad}
                        if proto == "openai_responses":
                            return _sse({"type": "response.output_item.done", "item": {
                                "type": "function_call", "id": "x", "call_id": "x", **fn}},
                                {"type": "response.completed", "response": {"id": "r"}})
                        if proto == "openai_chat":
                            call = {"index": 0, "id": "x", "type": "function", "function": fn}
                            return _sse({"choices": [{"delta": {"tool_calls": [call]}, "finish_reason": "tool_calls"}]})
                        if proto == "gemini_native":
                            part = {"functionCall": {"name": "read", "args": bad, "id": "x"}}
                            return _sse({"candidates": [{"content": {"parts": [part]}}]})
                        return _sse(*_block(0, {"type": "tool_use", "id": "x", "name": "read", "input": {}},
                                            {"type": "input_json_delta", "partial_json": bad}))

                    adapter, session, _ = await self._channel(proto, handler)
                    events = await _collect(adapter, session, _request())
                    call, = [e.payload for e in events if e.type == "model_tool_call"]
                    self.assertIn(TOOL_ARG_PARSE_ERROR_KEY, call["arguments"])

    async def test_only_pre_dispatch_timeouts_are_retried(self):
        for proto in _PROTOCOLS:
            for timeout, attempts in ((httpx.ReadTimeout, 1), (httpx.WriteTimeout, 1),
                                      (httpx.ConnectTimeout, 2), (httpx.PoolTimeout, 2)):
                with self.subTest(proto=proto, timeout=timeout):
                    def handler(_):
                        raise timeout("timeout")

                    adapter, session, sent = await self._channel(proto, handler, max_retries=1)
                    req = _request(attachments=[_PHOTO])
                    events = await _collect(adapter, session, req)
                    self.assertEqual(len(sent), attempts)
                    self.assertEqual(events[-1].payload["errorCategory"], "PROVIDER_TIMEOUT")
                    if attempts == 2:
                        self.assertFalse(req.wire_metrics.get("imageSubmitted"))

    def _project(self):
        from backend.tests.test_r5_r7_main_chain_runtime import _make_agent

        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        agent, cfg, _, _, _, sid, _, root, _ = _make_agent(tmp)
        config = cfg.load()
        config["engine"].update(nativeToolsEnabled=True, openaiApiKey="local-fixture")
        cfg.save(config)
        return agent, sid, root, tmp / "data"

    async def _turn_with_capture(self, adapter):
        agent, sid, _, data = self._project()
        path = data / "evidence" / "capture.png"
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"pixels")
        collect = native_loop._collect_native_attachments

        def capture(ctx):
            ctx["_pendingVisualAttachments"] = [{"path": path, "evidenceId": "ev1"}]
            return collect(ctx)

        with patch.object(native_loop, "_collect_native_attachments", capture):
            result = await agent.run_turn(session_id=sid, user_text="inspect", tool_mode="native",
                                          allow_studio=False, provider_adapter=adapter)
        return result, agent.journal.events(result["runId"])

    async def test_receipt_and_telemetry_match_posted_image_without_leaking_payload(self):
        for enabled in (True, False):
            with self.subTest(vision=enabled):
                adapter, _, sent = await self._channel("openai_chat", api_capabilities={"visionInput": enabled})
                result, journal = await self._turn_with_capture(adapter)
                wire, = sent
                self.assertEqual(b"cGl4ZWxz" in wire, enabled)
                workflow = result["workflow"]
                state = workflow["visualState"]
                self.assertEqual((state["imageSubmitted"], state["imageResponseReceived"]), (enabled, enabled))
                self.assertFalse(state["visualReviewed"])
                if not enabled:
                    self.assertEqual(state["reviewStatus"], "image_unavailable")
                usage = workflow["metrics"]["turnTelemetry"]["usageDetails"]
                self.assertEqual(usage["imageBytes"], 6 if enabled else 0)
                budget = workflow["metrics"]["wireBudget"]
                self.assertEqual(budget["imageResponseReceived"], enabled)
                self.assertEqual(budget["imageBytes"], usage["imageBytes"])
                self.assertEqual("model.visual_submitted" in [event["kind"] for event in journal], enabled)
                self.assertNotIn("cGl4ZWxz", str(journal) + str(result))

    async def test_malformed_call_aborts_batch_before_any_write(self):
        agent, sid, root, _ = self._project()

        def handler(n):
            if n > 1:
                return _answer("openai_chat")
            calls = [{"id": str(i), "index": i, "type": "function",
                      "function": {"name": "project__create", "arguments": arg}}
                     for i, arg in enumerate(('{"path":"bad.txt","content":"bad"}', '{"path":'))]
            return _sse({"choices": [{"delta": {"tool_calls": calls}, "finish_reason": "tool_calls"}]})

        adapter, _, sent = await self._channel("openai_chat", handler)
        result = await agent.run_turn(session_id=sid, user_text="run", mode="agent", tool_mode="native",
                                      allow_studio=False, provider_adapter=adapter)
        self.assertEqual(result["status"], "blocked")
        self.assertFalse((root / "bad.txt").exists())
        self.assertEqual(len(sent), 1)
        self.assertNotIn("_raw_arguments_preview", str(result))

    async def test_connection_failure_is_not_a_vision_capability_failure(self):
        def timeout(_):
            raise httpx.ConnectTimeout("timeout")

        adapter, _, _ = await self._channel("openai_chat", timeout, max_retries=0)
        result, _ = await self._turn_with_capture(adapter)
        workflow = result["workflow"]
        self.assertFalse(workflow["visualState"]["imageSubmitted"])
        self.assertFalse(workflow["visualState"]["imageResponseReceived"])
        self.assertFalse(workflow.get("visualInputUnsupported"))
        self.assertEqual(workflow["metrics"]["turnTelemetry"]["usageDetails"]["imageBytes"], 0)


class CodexTextDeltaTests(unittest.IsolatedAsyncioTestCase):
    def test_text_envelope_only(self):
        for kind in ("item.delta", "response.output_text.delta"):
            valid = {"type": kind, "delta": "hello", "item_id": "i", "output_index": 0}
            self.assertEqual(models._codex_guard_reason(valid), "")
            self.assertEqual(models._codex_guard_reason(dict(valid, item={"id": "i", "type": "agent_message"})), "")
            for extra in [
                {"item": {"type": "command_execution"}}, {"item": {"type": "mcp_tool_call"}},
                {"command": "cmd"}, {"tool_name": "tool"}, {"item_type": "function_call"},
                {"item": {"type": "agent_message", "command": "cmd"}}, {"delta": {"type": "function_call"}},
                {"delta": None}, {"delta": 17}, {"item": []}, {"item": {"type": "reasoning"}},
                {"event": "command_execution"}, {"content_index": {"tool": "cmd"}},
            ]:
                with self.subTest(kind=kind, extra=extra):
                    self.assertTrue(models._planner_tool_attempt("cli_codex", {**valid, **extra}))

    async def run_wire(self, wire):
        create = asyncio.create_subprocess_exec

        async def spawn(*args, **kw):
            script = "import sys; sys.stdin.buffer.read(); print(" + repr("\n".join(json.dumps(row) for row in wire)) + ")"
            return await create(sys.executable, "-u", "-c", script, **kw)

        self.emitted = []

        async def emit(ev):
            if ev["type"] == "token":
                self.emitted.append(ev["delta"])

        self.attempt = {"reported_model": ""}
        with tempfile.TemporaryDirectory() as folder, patch.object(models, "find_codex_bin", return_value=sys.executable), \
                patch.object(models, "check_codex_login"), patch.object(asyncio, "create_subprocess_exec", spawn):
            return await models._stream_cli_process(
                "cli_codex", "test", Path(folder), {}, "", "",
                "plan", None, "", False, emit, 15, True, self.attempt, idle_only=True, planner_agent="",
            )

    async def test_codex_delta_and_completed_item_do_not_duplicate_public_text(self):
        pieces = [
            {"type": "item.delta", "item": {"id": "a", "type": "agent_message"}, "delta": "he"},
            {"type": "response.output_text.delta", "item_id": "a", "delta": "llo"},
        ]
        for complete in ([], [{"type": "item.completed", "item": {"id": "a", "type": "agent_message", "text": "hello"}}]):
            out = await self.run_wire(pieces + complete + [{"type": "turn.completed"}])
            self.assertTrue(out["ok"], out)
            self.assertEqual(out["text"], "hello")
            self.assertEqual(self.emitted, ["he", "llo"])
            self.assertIsNotNone(out["ttft_sec"])
        incomplete = await self.run_wire(pieces)
        self.assertFalse(incomplete["ok"])

    async def test_codex_embedded_tool_delta_still_halts_before_emit(self):
        with self.assertRaises(RuntimeError):
            await self.run_wire([{"type": "item.delta", "item": {"type": "command_execution"}, "delta": "hidden"}])
        self.assertEqual(self.emitted, [])
        self.assertTrue(self.attempt.get("planner_tool_attempted"))


if __name__ == "__main__":
    unittest.main()
