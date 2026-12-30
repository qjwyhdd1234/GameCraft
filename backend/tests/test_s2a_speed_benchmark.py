import unittest

from gas.evals.s2a_speed_benchmark import build_report


class TestSpeedReport(unittest.TestCase):
    def test_speed_report_keeps_attribution_and_cache_rate(self):
        report = build_report("cli_agy", [
            {"type": "process_started", "atSec": 0.2},
            {"type": "first_text", "atSec": 0.8},
            {"type": "tools.describe", "name": "tools.describe", "durationSec": 0.1},
            {"type": "tools.load", "name": "tools.load", "durationSec": 0.2},
            {"type": "discovery", "durationSec": 0.3},
            {"type": "model", "durationSec": 0.7, "usage": {"inputTokens": 1000, "cacheReadTokens": 250}},
            {"type": "tool", "durationSec": 0.4},
        ])
        self.assertEqual(report["schema"], "s2a.speed.v1")
        self.assertEqual(report["ttft_sec"], 0.6)
        self.assertEqual(report["tools_describe_round_trips"], 1)
        self.assertEqual(report["cache_hit_rate"], 0.25)

    def test_speed_report_does_not_invent_missing_measurements(self):
        report = build_report("native", [{"type": "status", "atSec": 1.0}])
        self.assertIsNone(report["ttft_sec"])
        self.assertIsNone(report["model_sec"])
        self.assertIsNone(report["cache_hit_rate"])
