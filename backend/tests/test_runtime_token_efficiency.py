"""Focused tests for runtime token efficiency: 3-breakpoint caching, tail dedup,
tool-result micro-compaction, provider cache passthrough, and truncation metadata.
"""

from __future__ import annotations

import copy
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from gas.agent.runtime import native_tool_schema as schema
from gas.agent.runtime import result_projector
from gas.agent.runtime.adapters.anthropic_adapter import AnthropicProviderAdapter
from gas.agent.runtime.adapters.gemini_adapter import GeminiProviderAdapter
from gas.agent.runtime.adapters.openai_adapter import OpenAIProviderAdapter
from gas.agent.runtime.adapters.request_state import micro_compact_tool_results
from gas.agent.runtime.provider_adapter import ModelSessionHandle
from gas.agent.runtime.provider_contracts import ModelBinding, ModelRequest
from gas.agent.runtime.providers import Provider
from gas.agent.runtime_policy import validate_tool_call_pairs


def _count_cc(body: dict) -> int:
    total = 0
    for sec in ("system", "tools"):
        items = body.get(sec)
        if isinstance(items, list):
            total += sum(1 for x in items if isinstance(x, dict) and "cache_control" in x)
    for msg in body.get("messages") or []:
        if not isinstance(msg, dict):
            continue
        content = msg.get("content")
        if isinstance(content, list):
            total += sum(1 for b in content if isinstance(b, dict) and "cache_control" in b)
    return total


def _make_big_payload(call_id: str, *, ok: bool = True, mutated: bool = False, size: int = 2400) -> dict:
    return {
        "callId": call_id,
        "ok": ok,
        "verified": ok,
        "mutated": mutated,
        "status": "verified" if ok else "failed",
        "summary": f"Result for {call_id}",
        "errorCode": None if ok else "TOOL_EXECUTION_FAILED",
        "data": {
            "path": f"src/{call_id}.luau",
            "version": "v3",
            "startLine": 1,
            "endLine": 120,
            "totalLines": 400,
            "eof": False,
            "nextCursor": f"cur_{call_id}",
            "totalMatches": 7,
            "draftId": f"draft_{call_id}",
            "versionId": f"ver_{call_id}",
            "content": "local x = 1\n" * max(1, size // 12),
        },
    }


def _make_adapter(proto: str):
    if proto == "anthropic":
        ad = AnthropicProviderAdapter()
    elif proto == "gemini":
        ad = GeminiProviderAdapter()
    elif proto == "responses":
        ad = OpenAIProviderAdapter(protocol="openai_responses")
    else:
        ad = OpenAIProviderAdapter(protocol="openai_chat")
    binding = ModelBinding(ad.provider_id, ad.model_id, ad.protocol, tool_mode="native")
    session = ModelSessionHandle("h", binding, "proj_1", "sess_1", "web")
    return ad, session, ad._state("h")


def _append_tool_turn(state: dict, proto: str, call_specs: list[tuple[str, dict]]) -> None:
    if proto == "openai":
        state["messages"].append(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {"id": cid, "type": "function", "function": {"name": "project.read_range", "arguments": "{}"}}
                    for cid, _ in call_specs
                ],
            }
        )
        for cid, payload in call_specs:
            state["messages"].append(
                {
                    "role": "tool",
                    "tool_call_id": cid,
                    "content": json.dumps(payload, ensure_ascii=False),
                }
            )
    elif proto == "anthropic":
        state["messages"].append(
            {
                "role": "assistant",
                "content": [
                    {"type": "tool_use", "id": cid, "name": "project.read_range", "input": {}}
                    for cid, _ in call_specs
                ],
            }
        )
        state["messages"].append(
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": cid,
                        "content": json.dumps(payload, ensure_ascii=False),
                        "is_error": not payload.get("ok", True),
                    }
                    for cid, payload in call_specs
                ],
            }
        )
    elif proto == "gemini":
        state["contents"].append(
            {
                "role": "model",
                "parts": [
                    {"functionCall": {"id": cid, "name": "project.read_range", "args": {}}}
                    for cid, _ in call_specs
                ],
            }
        )
        state["contents"].append(
            {
                "role": "user",
                "parts": [
                    {"functionResponse": {"id": cid, "name": "project.read_range", "response": payload}}
                    for cid, payload in call_specs
                ],
            }
        )


class TestAnthropicRollingCache(unittest.TestCase):
    def test_single_message_keeps_only_static_breakpoints(self):
        ad, session, _ = _make_adapter("anthropic")
        defs = schema.build_catalog_tool_definitions({"mode": "agent", "engineKind": "web"})
        req = ModelRequest(
            "t1", "proj_1", "sess_1", "hello", "web",
            response_mode="native",
            context_projection={"system": "sys", "tools": defs, "dynamic": {"frame": 1}},
        )
        _, body = ad._build_request_body(session, req)
        self.assertEqual(body["system"][-1]["cache_control"], {"type": "ephemeral"})
        self.assertEqual(body["tools"][-1]["cache_control"], {"type": "ephemeral"})
        self.assertEqual(_count_cc(body), 2)
        self.assertEqual(req.wire_metrics["cacheBreakpoints"], 2)

    def test_rolling_breakpoint_wraps_str_and_list_without_mutating_state(self):
        ad, session, state = _make_adapter("anthropic")
        defs = schema.build_catalog_tool_definitions({"mode": "agent", "engineKind": "web"})
        state["messages"].extend([
            {"role": "user", "content": [{"type": "text", "text": "old", "cache_control": {"type": "ephemeral"}}]},
            {"role": "assistant", "content": [{"type": "text", "text": "reply"}]},
        ])
        snapshot = copy.deepcopy(state)
        proj = {"system": "sys", "tools": defs, "dynamic": {"frame": 2}}
        req = ModelRequest("t2", "proj_1", "sess_1", "follow up", "web", response_mode="native", context_projection=proj)
        _, body = ad._build_request_body(session, req)

        # Live state must never be mutated.
        self.assertEqual(state, snapshot)
        # Exactly 3 breakpoints: system + tools + last stable history message before ephemeral tail.
        self.assertEqual(_count_cc(body), 3)
        self.assertEqual(req.wire_metrics["cacheBreakpoints"], 3)
        # Old breakpoint in message 0 must be stripped.
        self.assertNotIn("cache_control", body["messages"][0]["content"][0])
        # Adjacent user turn and ephemeral host tail merge into one user message.
        # The rolling breakpoint stays on the stable user text, never on the ephemeral tail.
        self.assertEqual(body["messages"][-2]["role"], "assistant")
        merged_user = body["messages"][-1]
        self.assertEqual(merged_user["role"], "user")
        self.assertIsInstance(merged_user["content"], list)
        self.assertEqual(
            merged_user["content"][0],
            {"type": "text", "text": "follow up", "cache_control": {"type": "ephemeral"}},
        )
        self.assertIn("Host state", merged_user["content"][-1]["text"])
        self.assertNotIn("cache_control", merged_user["content"][-1])

    def test_rolling_breakpoint_marks_last_tool_result_block(self):
        ad, session, state = _make_adapter("anthropic")
        defs = schema.build_catalog_tool_definitions({"mode": "agent", "engineKind": "web"})
        _append_tool_turn(state, "anthropic", [("c1", _make_big_payload("c1", size=120))])
        snapshot = copy.deepcopy(state)
        req = ModelRequest(
            "t3", "proj_1", "sess_1", "", "web",
            response_mode="native", continuation=True,
            context_projection={"system": "sys", "tools": defs, "dynamic": {"frame": 3}},
        )
        _, body = ad._build_request_body(session, req)
        self.assertEqual(state, snapshot)
        self.assertEqual(_count_cc(body), 3)
        self.assertEqual(body["messages"][-2]["role"], "assistant")
        merged_user = body["messages"][-1]
        self.assertEqual(merged_user["role"], "user")
        self.assertEqual(merged_user["content"][0]["type"], "tool_result")
        self.assertEqual(merged_user["content"][0]["cache_control"], {"type": "ephemeral"})
        self.assertIn("Host state", merged_user["content"][-1]["text"])
        self.assertNotIn("cache_control", merged_user["content"][-1])

    def test_skips_thinking_block_when_placing_rolling_breakpoint(self):
        ad, session, state = _make_adapter("anthropic")
        defs = schema.build_catalog_tool_definitions({"mode": "agent", "engineKind": "web"})
        state["messages"].extend([
            {"role": "user", "content": "question"},
            {"role": "assistant", "content": [{"type": "thinking", "thinking": "hmm"}, {"type": "text", "text": "   "}]},
        ])
        req = ModelRequest(
            "t4", "proj_1", "sess_1", "", "web",
            response_mode="native", continuation=True,
            context_projection={"system": "sys", "tools": defs, "dynamic": {"frame": 4}},
        )
        _, body = ad._build_request_body(session, req)
        self.assertEqual(_count_cc(body), 3)
        # Should fall back to message 0 ("question") instead of thinking/blank text block.
        self.assertEqual(body["messages"][0]["content"][0]["cache_control"], {"type": "ephemeral"})
        self.assertNotIn("cache_control", json.dumps(body["messages"][1]))


class TestDynamicTailDeduplication(unittest.TestCase):
    def test_dynamic_context_default_vs_continuation(self):
        proj = {
            "mode": "agent",
            "readOnly": False,
            "selections": ["Player"],
            "scene": "Lobby",
            "task": "Fix jump",
            "dynamic": {"frameId": 9},
            "recentHistory": ["turn-1", "turn-2"],
            "memorySummary": "long memory summary " * 50,
        }
        full = schema.dynamic_context(proj)
        self.assertIn("recentHistory", full)
        self.assertIn("memorySummary", full)
        self.assertIn("frameId", full)

        cont = schema.dynamic_context(proj, continuation=True)
        self.assertNotIn("recentHistory", cont)
        self.assertNotIn("memorySummary", cont)
        for key in ("dynamic", "mode", "readOnly", "selections", "scene", "task"):
            self.assertIn(key, cont)
        self.assertLess(len(cont), len(full))

        only_stable = {"recentHistory": ["a"], "memorySummary": "b"}
        self.assertEqual(schema.dynamic_context(only_stable, continuation=True), "")

    def test_responses_chain_continuation_deduplicates_tail(self):
        ad, session, state = _make_adapter("responses")
        state["previous_response_id"] = "resp_abc"
        proj = {
            "system": "sys",
            "dynamic": {"frameId": 1},
            "recentHistory": ["hist-" * 80],
            "memorySummary": "mem-" * 200,
        }
        req_first = ModelRequest("t1", "proj_1", "sess_1", "hi", "web", response_mode="native", continuation=False, context_projection=proj)
        _, body_first = ad._build_request_body(session, req_first)
        req_cont = ModelRequest("t2", "proj_1", "sess_1", "", "web", response_mode="native", continuation=True, context_projection=proj)
        _, body_cont = ad._build_request_body(session, req_cont)

        self.assertFalse(req_first.wire_metrics["tailDeduplicated"])
        self.assertTrue(req_cont.wire_metrics["tailDeduplicated"])
        self.assertLess(req_cont.wire_metrics["tailChars"], req_first.wire_metrics["tailChars"])
        self.assertIn("recentHistory", json.dumps(body_first["input"]))
        self.assertIn("memorySummary", json.dumps(body_first["input"]))
        self.assertNotIn("recentHistory", json.dumps(body_cont["input"]))
        self.assertNotIn("memorySummary", json.dumps(body_cont["input"]))
        self.assertIn("frameId", json.dumps(body_cont["input"]))


class TestMicroCompaction(unittest.TestCase):
    def test_micro_compact_rules_across_protocols(self):
        for proto in ("openai", "anthropic", "gemini"):
            with self.subTest(protocol=proto):
                _, _, state = _make_adapter(proto)
                key = "contents" if proto == "gemini" else "messages"
                # Turn 0: old read-only big (SHOULD compact)
                # Turn 1: parallel old batch with 1 read-only big + 1 failed big + 1 mutated big (only read-only big compacts)
                # Turn 2: old small read-only (below min_chars -> NOT compacted)
                # Turn 3 & 4: last 2 tool turns (PROTECTED -> NOT compacted)
                _append_tool_turn(state, proto, [("old_ro", _make_big_payload("old_ro", size=3000))])
                _append_tool_turn(
                    state,
                    proto,
                    [
                        ("par_ro", _make_big_payload("par_ro", size=3000)),
                        ("par_err", _make_big_payload("par_err", ok=False, size=3000)),
                        ("par_mut", _make_big_payload("par_mut", mutated=True, size=3000)),
                    ],
                )
                _append_tool_turn(state, proto, [("old_small", _make_big_payload("old_small", size=120))])
                _append_tool_turn(state, proto, [("recent_1", _make_big_payload("recent_1", size=3000))])
                _append_tool_turn(state, proto, [("recent_2", _make_big_payload("recent_2", size=3000))])

                items = state[key]
                snapshot = copy.deepcopy(items)
                new_items, count, saved = micro_compact_tool_results(items, proto, keep_recent_turns=2, min_chars=1800)

                self.assertEqual(items, snapshot)
                self.assertEqual(count, 2)
                self.assertGreater(saved, 4000)
                self.assertTrue(validate_tool_call_pairs(new_items, protocol=proto)[0])

                raw_new = json.dumps(new_items, ensure_ascii=False)
                self.assertIn("microCompacted", raw_new)
                self.assertIn("已折叠旧只读内容，如需细节请按行号/偏移重读", raw_new)
                self.assertIn("cur_old_ro", raw_new)
                self.assertIn("draft_old_ro", raw_new)
                self.assertIn("ver_old_ro", raw_new)
                self.assertIn("src/old_ro.luau", raw_new)

                # Extract individual tool result payloads per callId across all three protocols.
                by_call: dict[str, dict] = {}
                for msg in new_items:
                    if proto == "openai" and msg.get("role") == "tool":
                        p = json.loads(msg["content"])
                        by_call[p["callId"]] = p
                    elif proto == "anthropic" and msg.get("role") == "user" and isinstance(msg.get("content"), list):
                        for blk in msg["content"]:
                            if isinstance(blk, dict) and blk.get("type") == "tool_result":
                                p = json.loads(blk["content"])
                                by_call[p["callId"]] = p
                    elif proto == "gemini" and msg.get("role") == "user" and isinstance(msg.get("parts"), list):
                        for part in msg["parts"]:
                            fr = part.get("functionResponse") if isinstance(part, dict) else None
                            if isinstance(fr, dict) and isinstance(fr.get("response"), dict):
                                p = fr["response"]
                                by_call[p["callId"]] = p

                for compacted_id in ("old_ro", "par_ro"):
                    p = by_call[compacted_id]
                    self.assertTrue(p.get("microCompacted"), compacted_id)
                    self.assertEqual(p.get("hint"), "已折叠旧只读内容，如需细节请按行号/偏移重读")
                    self.assertGreater(p.get("omittedChars", 0), 2000)
                    self.assertNotIn("content", p.get("data", {}))
                    self.assertEqual(p["data"]["nextCursor"], f"cur_{compacted_id}")

                # Verify failed, mutated, small, and recent turns kept full content.
                for untouched in ("par_err", "par_mut", "old_small", "recent_1", "recent_2"):
                    p = by_call[untouched]
                    self.assertNotIn("microCompacted", p, untouched)
                    self.assertIn("content", p["data"], untouched)

                # Idempotent: second pass compacts nothing.
                again, count2, saved2 = micro_compact_tool_results(new_items, proto, keep_recent_turns=2, min_chars=1800)
                self.assertEqual((count2, saved2), (0, 0))
                self.assertEqual(again, new_items)

    def test_fit_body_triggers_micro_compact_above_24k_tool_chars(self):
        ad, session, state = _make_adapter("openai")
        for i in range(5):
            _append_tool_turn(state, "openai", [(f"read_{i}", _make_big_payload(f"read_{i}", size=6000))])
        snapshot = copy.deepcopy(state)
        req = ModelRequest(
            "t1", "proj_1", "sess_1", "", "web",
            response_mode="native", continuation=True,
            context_projection={"system": "sys", "dynamic": {"frame": 1}},
        )
        _, body = ad._build_request_body(session, req)
        self.assertEqual(state, snapshot)
        self.assertEqual(req.wire_metrics["microCompactedResults"], 3)
        self.assertGreater(req.wire_metrics["microCompactedSavedChars"], 12000)
        self.assertEqual(req.wire_metrics["droppedItems"], 0)
        # Ensure tool pairs remain intact in wire body (excluding trailing ephemeral user message).
        self.assertTrue(validate_tool_call_pairs(body["messages"][1:-1], protocol="openai")[0])

    def test_fit_body_micro_compacts_before_dropping_on_tight_limit(self):
        ad, session, state = _make_adapter("anthropic")
        for i in range(4):
            _append_tool_turn(state, "anthropic", [(f"c_{i}", _make_big_payload(f"c_{i}", size=4000))])
        req = ModelRequest(
            "t1", "proj_1", "sess_1", "", "web",
            response_mode="native", continuation=True,
            input_limit_tokens=5500,
            context_projection={"system": "sys", "dynamic": {"frame": 1}},
        )
        _, body = ad._build_request_body(session, req)
        self.assertEqual(req.wire_metrics["microCompactedResults"], 2)
        self.assertEqual(req.wire_metrics["droppedItems"], 0)
        self.assertTrue(validate_tool_call_pairs(body["messages"], protocol="anthropic")[0])


class TestProviderCachePassthroughAndTruncation(unittest.IsolatedAsyncioTestCase):
    async def test_provider_api_cache_passthrough_by_protocol(self):
        seen_kwargs: dict[str, dict] = {}

        class FakeAnt:
            def __init__(self, key, url, model):
                pass
            async def messages(self, *, system_prompt, messages, stream=False, enable_prompt_cache=True, effort=""):
                seen_kwargs["anthropic"] = {"enable_prompt_cache": enable_prompt_cache, "effort": effort}
                return {"content": [{"type": "text", "text": "ok"}], "usage": {"input_tokens": 10, "output_tokens": 2}}

        class FakeResp:
            def __init__(self, key, url, model):
                pass
            async def respond(self, *, instructions, input_items, stream=False, prompt_cache_key="", max_429_retries=0, effort=""):
                seen_kwargs.setdefault("responses_keys", []).append(prompt_cache_key)
                return {"output": [], "usage": {"input_tokens": 10, "output_tokens": 2}}

        class FakeCompat:
            def __init__(self, key, url, model):
                pass
            async def chat(self, *, messages, max_429_retries=0, effort=""):
                seen_kwargs["openai"] = {"effort": effort}
                return {"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": 10, "completion_tokens": 2}}

        class FakeGemini:
            def __init__(self, keys, model, url):
                pass
            async def generate(self, *, system_prompt, contents, max_429_retries=0, effort=""):
                seen_kwargs["gemini"] = {"effort": effort}
                return {"candidates": [{"content": {"parts": [{"text": "ok"}]}}], "usageMetadata": {"promptTokenCount": 10}}

        with patch("gas.agent.runtime.providers.m.AnthropicAPIAdapter", FakeAnt), \
             patch("gas.agent.runtime.providers.m.OpenAIResponsesAdapter", FakeResp), \
             patch("gas.agent.runtime.providers.m.OpenAICompatAdapter", FakeCompat), \
             patch("gas.agent.runtime.providers.m.GeminiAPIAdapter", FakeGemini), \
             patch("gas.agent.runtime.providers.m.extract_responses_output", return_value=("ok", [], None)), \
             patch("gas.agent.runtime.providers.m.parse_gemini_response", return_value=("ok", [], None)):

            ant_p = Provider(
                {"customProviders": [{"id": "a1", "protocol": "anthropic", "apiKey": "k", "baseUrl": "https://x", "models": ["claude-sonnet-4"]}]},
                "custom:a1", "claude-sonnet-4", "",
            )
            ant_out = await ant_p.ask("SYS", "PROMPT")
            self.assertTrue(seen_kwargs["anthropic"]["enable_prompt_cache"])
            self.assertEqual(ant_out["requestMeasurement"]["wireUtf8Bytes"], len("SYS".encode()) + len("PROMPT".encode()))
            self.assertTrue(ant_out["requestMeasurement"]["isEstimated"])

            resp_p = Provider(
                {"customProviders": [{"id": "r1", "protocol": "openai_responses", "apiKey": "k", "baseUrl": "https://x", "models": ["gpt-4.1"], "engineKind": "web"}]},
                "custom:r1", "gpt-4.1", "",
            )
            resp_p.begin_turn("proj_A", "sess_1")
            await resp_p.ask("SYS", "PROMPT")
            resp_p.begin_turn("proj_A", "sess_2")
            await resp_p.ask("SYS", "PROMPT")
            resp_p.begin_turn("proj_B", "sess_2")
            await resp_p.ask("SYS", "PROMPT")
            keys = seen_kwargs["responses_keys"]
            self.assertEqual(len(keys[0]), 64)
            self.assertEqual(keys[0], keys[1])  # Same project/model/system across sessions
            self.assertNotEqual(keys[1], keys[2])  # Different project

            oai_p = Provider({"openaiApiKey": "k", "openaiBaseUrl": "https://x", "openaiModel": "gpt-4o"}, "openai_compat", "gpt-4o", "")
            oai_out = await oai_p.ask("SYS", "PROMPT")
            self.assertIn("openai", seen_kwargs)
            self.assertGreater(oai_out["requestMeasurement"]["estimatedInputTokens"], 0)

            gem_p = Provider({"geminiApiKeys": ["k"], "geminiBaseUrl": "https://x", "geminiModel": "gemini-2.5-pro"}, "gemini_api", "gemini-2.5-pro", "")
            gem_out = await gem_p.ask("SYS", "PROMPT")
            self.assertIn("gemini", seen_kwargs)
            self.assertGreater(gem_out["requestMeasurement"]["wireUtf8Bytes"], 0)

    def test_result_projector_summarize_truncation_metadata(self):
        small = {"ok": True, "summary": "small", "path": "a.js", "content": "x" * 100}
        self.assertEqual(result_projector.summarize(small), small)

        big = {
            "ok": True,
            "summary": "big read",
            "path": "src/big.luau",
            "version": "v2",
            "startLine": 1,
            "endLine": 500,
            "totalLines": 1000,
            "nextCursor": "cur_next",
            "content": "A" * 15000,
        }
        out = result_projector.summarize(big)
        self.assertTrue(out["truncated"])
        self.assertEqual(out["ok"], True)
        self.assertEqual(out["summary"], "big read")
        self.assertEqual(out["path"], "src/big.luau")
        self.assertEqual(out["nextCursor"], "cur_next")
        self.assertEqual(len(out["excerpt"]), 6000)
        self.assertGreater(out["originalChars"], 12000)
        self.assertEqual(out["omittedChars"], out["originalChars"] - len(out["excerpt"]))
        self.assertIn("startLine/endLine", out["truncationHint"])
        self.assertIn("cursor", out["truncationHint"])


if __name__ == "__main__":
    unittest.main()
