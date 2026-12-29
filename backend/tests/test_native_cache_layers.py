import json
import unittest
from gas.agent.runtime import native_tool_schema as schema
from gas.agent.telemetry import TurnMetricsAccumulator
from test_core_requests import channels, request, seed


class PrefixTests(unittest.TestCase):
    def test_three_calls_frozen_prefix(self):
        defs = schema.build_catalog_tool_definitions(dict(mode="agent", engineKind="web"))
        for adapter, session, state in channels():
            seed(state)
            prefixes = []
            for i in range(3):
                marker = f"live-{i}"
                proj = dict(system="static", tools=defs, recentHistory=[marker],
                            memorySummary=marker, dynamic={"selection":marker, "undoToken":"hidden"})
                _, b = adapter._build_request_body(session, request("verbatim", context_projection=proj))
                wire = b.get("contents", b.get("messages", b.get("input")))
                static = b.get("instructions") or b.get("systemInstruction") or b.get("system") or wire[0]
                prefixes.append(json.dumps([static,b["tools"],b.get("prompt_cache_key")]))
                self.assertNotIn(marker, prefixes[-1])
                self.assertIn(marker, json.dumps(wire[-1]))
                self.assertIn("selection", json.dumps(wire[-1]))
                self.assertNotIn("hidden", json.dumps(b))
                if "system" in b:
                    for block in (b["system"][-1], b["tools"][-1]):
                        self.assertEqual(block["cache_control"], {"type":"ephemeral"})
                if "systemInstruction" not in b and "system" not in b:
                    self.assertTrue(b["prompt_cache_key"])
                    other = request("verbatim", context_projection=proj)
                    other.project_id = "other"
                    self.assertNotEqual(adapter._build_request_body(session, other)[1]["prompt_cache_key"],
                                        b["prompt_cache_key"])
            self.assertEqual(len(set(prefixes)),1)

    def test_provider_accounting(self):
        for source,raw in [
            ("openai",dict(input_tokens=100,input_tokens_details={"cached_tokens":60},output_tokens=7)),
            ("openai",dict(prompt_tokens=100,prompt_tokens_details={"cached_tokens":60},completion_tokens=7)),
            ("anthropic",dict(input_tokens=30,cache_creation_input_tokens=10,cache_read_input_tokens=60,output_tokens=7)),
            ("gemini",dict(promptTokenCount=100,cachedContentTokenCount=60,candidatesTokenCount=7))]:
            acc = TurnMetricsAccumulator(provider=source)
            acc.add_usage(raw,source=source)
            metrics=acc.finalize()
            self.assertEqual(metrics["cacheReadTokens"],60)
            self.assertEqual(metrics["uncachedInputTokens"],30 if source=="anthropic" else 40)
            self.assertEqual(metrics["cacheHitRate"],0.6)
