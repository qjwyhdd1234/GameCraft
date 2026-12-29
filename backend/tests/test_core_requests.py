"""Wire-level regressions. All transports are local MockTransport instances."""
import copy
import json
import unittest
import httpx

from gas.agent.runtime.adapters.openai_adapter import OpenAIProviderAdapter
from gas.agent.runtime.adapters.anthropic_adapter import AnthropicProviderAdapter
from gas.agent.runtime.adapters.gemini_adapter import GeminiProviderAdapter
from gas.agent.runtime.adapters.http_pool import ProviderHttpPool
from gas.agent.runtime.provider_adapter import ModelSessionHandle
from gas.agent.runtime.provider_contracts import ModelBinding, ModelRequest


def channels(**kwargs):
    for adapter in (OpenAIProviderAdapter(protocol="openai_chat", **kwargs),
                    OpenAIProviderAdapter(**kwargs), AnthropicProviderAdapter(**kwargs),
                    GeminiProviderAdapter(**kwargs)):
        binding = ModelBinding(adapter.provider_id, adapter.model_id, adapter.protocol, tool_mode="native")
        session = ModelSessionHandle("handle", binding, "p", "s", "web")
        yield adapter, session, adapter._state("handle")


def request(text="question", **kw):
    return ModelRequest("t", "p", "s", text, "web", response_mode="native", **kw)


def seed(state):
    if "contents" in state:
        state["contents"].append({"role":"model","parts":[{"functionCall":{"id":"f","name":"read"}}]})
        state["pending_fn_responses"].append({"functionResponse":{"id":"f","name":"read","response":{"ok":True}}})
    else:
        if "previous_response_id" in state:
            state["previous_response_id"] = "resp_old"
            state["messages"].append({"role":"assistant","tool_calls":[{"id":"f","function":{"name":"read"}}]})
            state["pending_tool_results"].append({"callId":"f","ok":True})
        else:
            state["messages"].append({"role":"assistant","content":[{"type":"tool_use","id":"f","name":"read"}]})
            state["pending_tool_results"].append({"type":"tool_result","tool_use_id":"f","content":"ok"})


async def collect(adapter, session, req):
    return [event async for event in adapter.run_turn(session, req)]


class WireTests(unittest.IsolatedAsyncioTestCase):
    def test_previews_dont_mutate_history_or_consume_pending_results(self):
        for adapter, session, state in channels():
            with self.subTest(proto=adapter.protocol):
                seed(state)
                before = copy.deepcopy(state)
                a = adapter._build_request_body(session, request("NEXT_USER"))
                b = adapter._build_request_body(session, request("NEXT_USER"))
                self.assertEqual(before, state)
                self.assertEqual(a, b)
                self.assertEqual(json.dumps(a).count("NEXT_USER"), 1)

    async def test_http_failure_rolls_back_pending_and_input_for_all_four(self):
        def handler(req):
            return httpx.Response(503, text="not accepted")
        pool = ProviderHttpPool()
        try:
            for adapter, session, state in channels(transport=httpx.MockTransport(handler), pool=pool, max_retries=0):
                with self.subTest(proto=adapter.protocol):
                    seed(state)
                    before = copy.deepcopy(state)
                    events = await collect(adapter, session, request("", continuation=True))
                    self.assertIn("model_error", [e.type for e in events])
                    self.assertEqual(before, state)
        finally:
            await pool.aclose_all()

    async def test_empty_success_stream_does_not_consume_request(self):
        def handler(req):
            return httpx.Response(200, text="")
        pool = ProviderHttpPool()
        try:
            for adapter, session, state in channels(transport=httpx.MockTransport(handler), pool=pool):
                with self.subTest(proto=adapter.protocol):
                    seed(state)
                    before = copy.deepcopy(state)
                    events = await collect(adapter, session, request("", continuation=True))
                    self.assertIn("model_error", [e.type for e in events])
                    self.assertEqual(before, state)
        finally:
            await pool.aclose_all()

    def test_scope_generation_conflict_and_concurrent_pending_delivery(self):
        from gas.agent.runtime.adapters.request_state import PreparedHistory, RequestRejected
        for adapter, session, state in channels():
            seed(state)
            first, stale = PreparedHistory(state), PreparedHistory(state)
            adapter._build_request_body(session, request("", continuation=True), prepared=first)
            state[first.pending_key].append({"late": True})
            first.commit()
            self.assertEqual(state[first.pending_key], [{"late": True}])
            with self.assertRaises(RequestRejected):
                stale.commit()

    async def test_responses_provisional_id_is_not_a_resume_point(self):
        def handler(req):
            return httpx.Response(200, text='data: {"type":"response.created","response":{"id":"resp_partial"}}\\n'
                                          'data: {"type":"error","error":{"message":"interrupted"}}\\n')
        pool = ProviderHttpPool()
        try:
            adapter, session, state = list(channels(transport=httpx.MockTransport(handler), pool=pool))[1]
            seed(state)
            original = copy.deepcopy(state)
            await collect(adapter, session, request("", continuation=True))
            self.assertIsNone(session.native_session_id)
            self.assertEqual(state, original)
        finally:
            await pool.aclose_all()

    async def test_wire_overflow_never_posts_or_consumes_pending(self):
        sent = []
        def handler(req):
            sent.append(req)
            return httpx.Response(500)
        pool = ProviderHttpPool()
        try:
            for adapter, session, state in channels(transport=httpx.MockTransport(handler), pool=pool, max_retries=0):
                seed(state)
                before = copy.deepcopy(state)
                events = await collect(adapter, session, request("x"*20000, input_limit_tokens=500))
                self.assertIn("model_error", [e.type for e in events])
                self.assertEqual(before, state)
            self.assertFalse(sent)
        finally:
            await pool.aclose_all()

    def test_native_window_keeps_latest_parallel_group_and_authority(self):
        for adapter, session, state in channels():
            if adapter.protocol == "openai_responses":
                continue
            items = state.get("messages", state.get("contents"))
            for i in range(40):
                for role in ("user","assistant"):
                    txt = ("FIRST" if i == 0 else "old") + "x"*400
                    if "contents" in state:
                        items.append({"role":"model" if role == "assistant" else role,"parts":[{"text":txt}]})
                    else:
                        items.append({"role":role,"content":txt})
            seed(state)
            snapshot = copy.deepcopy(state)
            req = request("", continuation=True, input_limit_tokens=1800,
                          context_projection={"system":"CURRENT_AUTH","memorySummary":"COMPACT_SUMMARY"})
            _, body = adapter._build_request_body(session, req)
            raw = json.dumps(body)
            self.assertIn("CURRENT_AUTH", raw)
            self.assertIn("COMPACT_SUMMARY", raw)
            self.assertIn("FIRST", raw)
            self.assertLess(len(raw), 9000)
            self.assertEqual(state, snapshot)
            self.assertIn('"f"', raw)
