"""R2.10 regression suite for accurate CLI timing, parallel union durations, exit codes & context metrics.

Covers turn_68c7ee5560 NEXT.md item 4:
1. Overlapping tool intervals (16:14:05-16:15:32 & 16:14:08-16:15:32) -> union wall time 87s (NOT 171s!).
2. Non-zero exit code / Blender AttributeError detection & recoveredFailures vs finalFailedTools split.
3. outerCliCalls=1 vs innerLlmCalls=22 (via inspect_agy_transcript_metrics & report rendering).
4. peakSingleInputTokens=108,335 vs cumulativeInputTokens=1,670,058 -> NO false cli_session_bloat blame;
   emits accurate high_cumulative_input instead. True high peak (>=150,000) still flags cli_session_bloat.
5. Skipped independent visual critic renders explicitly as "独立视觉评审已跳过" (never implied passed).
6. firstPreviewSec surfaced in rendered diagnostic report.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from gas.agent.diagnostics import (
    _compute_tool_wall_union_sec,
    analyze_turn_diagnostics,
    render_turn_report_md,
)
from gas.agent.models import (
    _detect_command_failure_in_output,
    classify_tool_failure_recovery,
    compute_tool_wall_union_sec,
    inspect_agy_transcript_metrics,
)


class TestR210CliDiagnosticsAccuracy(unittest.TestCase):
    def test_overlapping_tool_intervals_compute_true_union_wall_time(self) -> None:
        # Mirrors turn_68c7ee5560: update_steps 16:14:05-16:15:32 (87s) & write_file 16:14:08-16:15:32 (84s)
        events = [
            {"tool": "update_steps", "ok": True, "start_sec": 5.0, "end_sec": 92.0, "duration_sec": 87.0},
            {"tool": "write_file", "ok": True, "start_sec": 8.0, "end_sec": 92.0, "duration_sec": 84.0},
        ]
        self.assertEqual(compute_tool_wall_union_sec(events), 87.0)
        union_s, used = _compute_tool_wall_union_sec(events)
        self.assertTrue(used)
        self.assertEqual(union_s, 87.0)

        rec = {
            "turnId": "turn_union",
            "status": "ok",
            "replyPreview": "done",
            "metrics": {"durationSec": 120.0, "toolWallUnionSec": union_s},
            "toolEvents": events,
        }
        findings = analyze_turn_diagnostics(rec)
        slow_f = next(f for f in findings if f["code"] == "slow_tools")
        self.assertIn("1m 27s", slow_f["detail"])
        self.assertNotIn("2m 51s", slow_f["detail"])

    def test_nonzero_exit_code_and_recovered_failure_split(self) -> None:
        self.assertEqual(
            _detect_command_failure_in_output("Command exited with code 1\nAttributeError: 'Matrix' object has no attribute 'Euler'"),
            "exit_code_1",
        )
        self.assertEqual(_detect_command_failure_in_output("Exit code: 2"), "exit_code_2")
        self.assertIn("AttributeError:", _detect_command_failure_in_output("AttributeError: Matrix.Euler"))
        self.assertEqual(_detect_command_failure_in_output("Command exited with code 0\nOK"), "")

        events = [
            {"tool": "run_command", "ok": False, "error": "exit_code_1", "duration_sec": 4.2},
            {"tool": "run_command", "ok": True, "duration_sec": 8.5},
            {"tool": "screen_capture", "ok": False, "error": "timeout", "duration_sec": 6.0},
        ]
        recovered, final_failed = classify_tool_failure_recovery(events)
        self.assertEqual(len(recovered), 1)
        self.assertEqual(recovered[0]["tool"], "run_command")
        self.assertEqual(len(final_failed), 1)
        self.assertEqual(final_failed[0]["tool"], "screen_capture")

        findings = analyze_turn_diagnostics({
            "turnId": "turn_rec",
            "status": "ok",
            "replyPreview": "done",
            "metrics": {"durationSec": 30.0},
            "toolEvents": events,
        })
        codes = {f["code"] for f in findings}
        self.assertIn("recovered_tool_failures", codes)
        self.assertIn("tool_failures", codes)
        md = render_turn_report_md({
            "turnId": "turn_rec",
            "status": "ok",
            "metrics": {"durationSec": 30.0, "outerCliCalls": 1, "innerLlmCalls": 22},
            "toolEvents": events,
            "findings": findings,
        })
        self.assertIn("已恢复 `1`", md)
        self.assertIn("最终失败 `1`", md)
        self.assertIn("CLI 启动 1 / 内部模型 22", md)
        self.assertIn("请求 未报告 / 有效响应 未报告 / 用量报告 未报告", md)
        self.assertIn("工具 `3` 次", md)

    def test_cumulative_input_does_not_falsely_blame_session_bloat(self) -> None:
        # Exact turn_68c7ee5560 numbers: cumulative 1,670,058 vs peak/current 108,335
        rec = {
            "turnId": "turn_68c7ee5560",
            "status": "ok",
            "replyPreview": "done",
            "metrics": {
                "durationSec": 620.0,
                "firstPreviewSec": 45.2,
                "inputTokens": 1_670_058,
                "cumulativeInputTokens": 1_670_058,
                "peakSingleInputTokens": 108_335,
                "currentContextTokens": 108_335,
                "totalTokens": 1_719_887,
                "outputTokens": 49_829,
                "outerCliCalls": 1,
                "innerLlmCalls": 22,
                "cacheHitPct": 92.3,
            },
            "toolEvents": [],
            "gate": {"required": "visual", "passed": True, "detail": "ok"},
            "critic": {"skipped": True, "reason": "no_reference"},
        }
        findings = analyze_turn_diagnostics(rec)
        codes = {f["code"] for f in findings}
        self.assertNotIn("cli_session_bloat", codes)
        self.assertIn("high_cumulative_input", codes)
        high_cum = next(f for f in findings if f["code"] == "high_cumulative_input")
        self.assertIn("非历史会话过长", high_cum["detail"])

        rec["findings"] = findings
        md = render_turn_report_md(rec)
        self.assertIn("独立视觉评审已跳过", md)
        self.assertIn("峰值单次 `108,335`", md)
        self.assertIn("45s", md)

        # True single-call bloat >= 150,000 MUST still flag cli_session_bloat
        bloated = dict(rec, metrics={**rec["metrics"], "peakSingleInputTokens": 180_000})
        self.assertIn("cli_session_bloat", {f["code"] for f in analyze_turn_diagnostics(bloated)})

    def test_inspect_agy_transcript_metrics(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cid = "cid-test-1234"
            log_dir = Path(tmp) / cid / ".system_generated" / "logs"
            log_dir.mkdir(parents=True)
            rows = [
                {"type": "USER_INPUT"},
                *[{"type": "PLANNER_RESPONSE", "usage": {"input_tokens": 5000 + i * 1000, "cache_read_input_tokens": 80000}} for i in range(22)],
            ]
            (log_dir / "transcript.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
            m = inspect_agy_transcript_metrics(cid, brain_root=Path(tmp))
            self.assertEqual(m["inner_llm_calls"], 22)
            self.assertEqual(m["peak_single_input_tokens"], 26000 + 80000)
            self.assertEqual(m["current_context_tokens"], 26000 + 80000)


if __name__ == "__main__":
    unittest.main()
