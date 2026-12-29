from gas.evals.s2a_speed_benchmark import build_report


def test_speed_report_keeps_attribution_and_cache_rate():
    report = build_report("cli_agy", [
        {"type": "process_started", "atSec": 0.2},
        {"type": "first_text", "atSec": 0.8},
        {"type": "tools.describe", "name": "tools.describe", "durationSec": 0.1},
        {"type": "tools.load", "name": "tools.load", "durationSec": 0.2},
        {"type": "discovery", "durationSec": 0.3},
        {"type": "model", "durationSec": 0.7, "usage": {"inputTokens": 1000, "cacheReadTokens": 250}},
        {"type": "tool", "durationSec": 0.4},
    ])
    assert report["schema"] == "s2a.speed.v1"
    assert report["ttft_sec"] == 0.6
    assert report["tools_describe_round_trips"] == 1
    assert report["cache_hit_rate"] == 0.25


def test_speed_report_does_not_invent_missing_measurements():
    report = build_report("native", [{"type": "status", "atSec": 1.0}])
    assert report["ttft_sec"] is None
    assert report["model_sec"] is None
    assert report["cache_hit_rate"] is None
