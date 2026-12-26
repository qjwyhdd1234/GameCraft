"""Regression tests for real CLI event origins and comparable input totals."""
import unittest
from types import SimpleNamespace

from gas.agent.runtime.loop import _record_provider_telemetry, _extract_provider_usage_fields
from gas.agent.runtime.telemetry import TurnTelemetry
from gas.agent.telemetry import TurnMetricsAccumulator


def timeline(result, ok=True):
    tel = TurnTelemetry(turn_id="clock", project_id="qa", started_at=100.0)
    tel.mark_event("sendStart", at=100.05)
    _record_provider_telemetry(
        tel, client=SimpleNamespace(binding=SimpleNamespace(provider="cli_codex", model="test")),
        result_or_info=result, t_tel_start=100.05, t_tel_end=103.05, attempt_id="outer",
        decision_step=1, default_ok=ok,
    )
    tel.mark_completed(at=103.05)
    return tel


class NativeTelemetryOriginsTests(unittest.TestCase):
    def test_retry_uses_observed_origins_and_keeps_unknown_usage(self):
        first = dict(ok=False, duration_sec=0.3, first_transport_sec=0.05,
                     ttft_sec=0.10, intercepted=True, attemptId="discarded")
        last = dict(ok=True, duration_sec=0.6, first_transport_sec=0.1, ttft_sec=0.5,
                    usage={"input_tokens": 12, "output_tokens": 0}, attemptId="accepted")
        result = dict(cli_attempts=[first, last], _cli_timing=[(100.10, 101.50), (102.00, 102.40)])
        t = timeline(result)
        s = t.summary()
        self.assertAlmostEqual(t.provider_spans[0].ended_at, 102.00)
        self.assertAlmostEqual(t.provider_spans[1].started_at, 102.00)
        self.assertEqual(s["eventsMs"]["firstTransportChunk"], 1550.0)
        self.assertEqual(s["eventsMs"]["firstModelText"], 2900.0)
        self.assertEqual(s["providerLatencyMs"], 3000.0)
        self.assertEqual(s["channelTiming"]["firstModelTextMs"], 500.0)
        self.assertEqual(s["usageUnknownCalls"], 1)
        self.assertFalse(s["usageKnown"])
        self.assertEqual(s["usage"]["completionTokens"], 0)
        self.assertEqual(s["usageFieldStatus"]["promptTokens"], "partial")

    def test_single_attempt_timer_includes_planner_preparation(self):
        t = timeline(dict(_cli_timing=[(100.05, 101.00)], first_transport_sec=0.2, ttft_sec=0.7))
        self.assertEqual(t.summary()["eventsMs"]["firstTransportChunk"], 1200.0)
        self.assertEqual(t.summary()["eventsMs"]["firstModelText"], 1700.0)

    def test_failed_text_does_not_count_as_accepted_text(self):
        t = timeline(dict(ttft_sec=0.4, first_transport_sec=0.01), ok=False)
        self.assertNotIn("firstModelText", t.summary()["eventsMs"])
        self.assertIsNone(t.summary()["channelTiming"]["firstModelTextMs"])

    def test_agy_total_includes_separate_cache_reads_and_writes(self):
        raw = dict(input_tokens=2158, cache_read_tokens=26504, cache_write_tokens=45,
                   output_tokens=500, thinking_tokens=120)
        m = TurnMetricsAccumulator(provider="cli_agy", model="test", effort="high")
        m.add_usage(raw, source="cli_agy")
        f = _extract_provider_usage_fields(raw, "cli_agy")
        self.assertEqual(f["prompt_tokens"], m.finalize()["inputTokens"])
        self.assertEqual(f["cached_tokens"], 26504)
        self.assertEqual(f["completion_tokens"], 500)
        self.assertIsNone(_extract_provider_usage_fields({"cache_read_tokens": 5}, "cli_agy")["prompt_tokens"])
        self.assertEqual(_extract_provider_usage_fields(
            {"input_tokens": 10, "cached_input_tokens": 6}, "cli_codex")["prompt_tokens"], 10)

    def test_discarded_text_does_not_set_metric_ttft(self):
        m = TurnMetricsAccumulator(provider="cli_codex", model="test", effort="high")
        rejected = dict(ok=False, ttft_sec=0.2, intercepted=True, cli_process_started=True)
        m.add_cli_result(dict(ok=False, ttft_sec=0.2, cli_attempts=[rejected, rejected]))
        self.assertIsNone(m.finalize()["ttftSec"])
        m.add_cli_result(dict(ok=True, ttft_sec=0.7))
        self.assertEqual(m.finalize()["ttftSec"], 0.7)
