from __future__ import annotations

import json
from os.path import commonprefix
from types import SimpleNamespace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from gas.agent import diagnostics, models, telemetry
from gas.agent.runtime import context_budget, loop
from gas.agent.runtime.turn_transport import TurnTransport


def payload(step):
    return dict(engineKind="web", mode="agent", user="inspect", tools={"z": "{}", "a": "{}"},
                history=["prior" * 400], task={"progress": step}, budget={"step": step},
                resumeContext={"note": "x" * 12000}, capabilitySelection={"id": "test"},
                results=[step], ledger=[step], observationSummary={"step": step}, webPreview="ok")


class PrefixTests(unittest.IsolatedAsyncioTestCase):
    def test_one_serialization_and_stable_resume(self):
        first = loop.serialize_model_payload(payload(1))
        obj = payload(2)
        obj["tools"] = dict(reversed(list(obj["tools"].items())))
        second = loop.serialize_model_payload(obj)
        self.assertEqual(json.loads(second), obj)
        self.assertEqual(context_budget.serialize_payload_stable(obj), second)
        prefix = len(commonprefix([first, second]))
        self.assertEqual(context_budget.measure_payload_segments("sys", obj, prev_serialized=first)["stablePrefixChars"], prefix)
        # The append-only results window precedes the trimmable history.
        self.assertIn(obj["resumeContext"]["note"], first[:prefix])
        self.assertEqual(prefix, first.index('"results":[') + len('"results":['))
        self.assertEqual((first[prefix], second[prefix]), ("1", "2"))

        # A task-only update also retains the previous results and history.
        progress = loop.serialize_model_payload(dict(obj, task={"progress": 3}))
        progress_prefix = len(commonprefix([second, progress]))
        self.assertGreater(progress_prefix, 14000)
        self.assertEqual(progress_prefix, second.index('"task":{"progress":') + len('"task":{"progress":'))

    async def test_delta_shares_only_equal_context_and_resets_on_target_change(self):
        t = TurnTransport("p", "s")
        await t.prepare("system", json.dumps(payload(1)), "agy")
        t.process = SimpleNamespace(returncode=None)
        lead, sent, _ = await t.prepare("system", json.dumps(payload(2)), "agy")
        self.assertIn("resumeContext", lead)
        self.assertLess(len(sent), 500)
        self.assertEqual(json.loads(sent)["results"], [2])
        changed = dict(payload(3), resumeContext={"note": "updated" * 1500})
        _, sent, _ = await t.prepare("system", json.dumps(changed), "agy")
        self.assertEqual(json.loads(sent)["resumeContext"], changed["resumeContext"])
        with patch.object(t, "close", new_callable=AsyncMock) as close:
            await t.prepare("system", json.dumps(dict(changed, selections=["different"])), "agy")
            close.assert_awaited_once()
            self.assertEqual(t.stats["plannerResets"], {"selections": 1})


class UsageTests(unittest.TestCase):
    def test_live_agy_fixture(self):
        t = TurnTransport("p", "s")
        a = dict(input_tokens=2848, output_tokens=447, thinking_tokens=432, cache_read_tokens=0, total_tokens=3295)
        b = dict(input_tokens=3645, output_tokens=85, thinking_tokens=75, cache_read_tokens=579, total_tokens=3730)
        acc = telemetry.TurnMetricsAccumulator(provider="cli_agy", model="gemini-4-neon-high")
        acc.add_usage(t.request_usage(a, [a]), source="cli_agy")
        acc.add_usage(t.request_usage({k:a[k]+b[k] for k in a}, [b]), source="cli_agy")
        m = acc.finalize()
        self.assertEqual((m["inputTokens"], m["outputTokens"], m["thinkingTokens"]), (7072, 532, 507))
        self.assertEqual((m["totalTokens"], m["reportedTotalTokens"], m["processedTokens"]), (7025, 7025, 7604))
        self.assertEqual(m["totalTokensBasis"], "provider_reported_excludes_cache_read")
        self.assertEqual(m["cacheHitPct"], 8.2)
        self.assertIsNotNone(m["costUsd"])
        report = diagnostics.render_turn_report_md({"metrics": m})
        self.assertIn("7,025", report)
        self.assertIn("7,604", report)

    def test_unknown_cache_does_not_lower_hit_rate(self):
        acc = telemetry.TurnMetricsAccumulator(provider="openai")
        acc.add_usage(dict(input_tokens=100, output_tokens=10, cached_input_tokens=80))
        self.assertEqual(acc.finalize()["cacheHitPct"], 80.0)
        acc.add_usage(dict(input_tokens=900, output_tokens=1))
        self.assertIsNone(acc.finalize()["cacheHitPct"])
        self.assertEqual(acc.finalize()["cacheReadTokensKnown"], 80)
        acc.add_usage(None)
        self.assertIsNone(acc.finalize()["processedTokens"])

    def test_missing_boundary_is_not_a_second_charge(self):
        t = TurnTransport("p", "s")
        t.cid = "prior-request-without-usage"
        self.assertEqual(t.request_usage(dict(input_tokens=1000, output_tokens=12), []), {})
        step = dict(input_tokens=100, output_tokens=1)
        result = t.request_usage(dict(input_tokens=1100, output_tokens=13, cache_read_tokens=0), [step])
        self.assertEqual(result, step)

    def test_mismatch_and_missing_output_are_not_priced(self):
        for raw in [dict(input_tokens=120, output_tokens=10, total_tokens=400), dict(input_tokens=120)]:
            acc = telemetry.TurnMetricsAccumulator(provider="cli_agy", model="gemini-4-neon-high")
            acc.add_usage(raw, source="cli_agy")
            self.assertIsNone(acc.finalize()["costUsd"])

    def test_ledger_separates_tool_memoization_from_weighted_model_cache(self):
        with TemporaryDirectory() as tmp:
            ledger = telemetry.AgentUsageLedger(Path(tmp))
            for prompt, cached in [(100, 80), (900, 0)]:
                acc = telemetry.TurnMetricsAccumulator(provider="openai")
                acc.add_usage(dict(prompt_tokens=prompt, completion_tokens=10, cached_tokens=cached))
                m = acc.finalize()
                m["turnTelemetry"] = {"cacheStats": {"hits": 1, "misses": 3}}
                ledger.record_turn(m, tool_calls=7)
            s = ledger.summarize()
            self.assertEqual(s["modelCacheHitPct"], 8.0)
            self.assertEqual(s["toolCacheHitRate"], .25)
            self.assertEqual((s["cacheHits"], s["cacheMisses"]), (2, 6))
            ledger.record_turn({})
            self.assertIsNone(ledger.summarize()["modelCacheHitPct"])

    def test_unknown_rate_is_not_a_free_call(self):
        acc = telemetry.TurnMetricsAccumulator(provider="cli_agy", model="unpriced-test-model")
        acc.add_usage(dict(input_tokens=50, output_tokens=10, cache_read_tokens=20), source="cli_agy")
        m = acc.finalize()
        self.assertEqual(m["costStatus"], "rate_unknown")
        self.assertIsNone(m["costUsd"])
        self.assertIn("未配置费率", diagnostics.render_turn_report_md({"metrics": m}))

    def test_invalid_cache_count_never_means_full_hit(self):
        acc = telemetry.TurnMetricsAccumulator(provider="openai", model="gpt-4.1")
        acc.add_usage(dict(input_tokens=100, cached_input_tokens=150, output_tokens=5))
        m = acc.finalize()
        self.assertIsNone(m["costUsd"])
        self.assertIsNone(m["cacheHitPct"])

    def test_gemini_and_responses(self):
        raw = dict(promptTokenCount=40, candidatesTokenCount=10, thoughtsTokenCount=5)
        self.assertEqual(models.normalize_provider_usage(raw, "gemini")["completion_tokens"], 15)
        raw = dict(input_tokens=100, output_tokens=20, input_tokens_details={"cached_tokens": 0},
                   cached_tokens=15, reasoning_output_tokens=9)
        norm = telemetry.normalize_usage(raw, source="responses")
        self.assertEqual((norm["cacheReadTokens"], norm["thinkingTokens"]), (0, 9))
