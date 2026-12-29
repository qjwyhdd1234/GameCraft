"""Unit tests for telemetry ledger accuracy, pricing, stageMs backfill, adapter usage, and diagnostics."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
import unittest

from gas.agent import diagnostics, telemetry
from gas.agent.runtime.adapters.cli_agy_adapter import CliAgyProviderAdapter
from gas.agent.runtime.adapters.cli_codex_adapter import CliCodexProviderAdapter
from gas.agent.runtime.adapters.json_compat_adapter import JsonCompatProviderAdapter
from gas.agent.runtime.provider_contracts import ModelBinding, ModelRequest
from gas.agent.runtime.telemetry import TurnTelemetry


class _FakeCliRunner:
    def __init__(self, responses: list[dict]) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []

    async def __call__(self, *args, **kwargs) -> dict:
        self.calls.append({"args": args, "kwargs": kwargs})
        return dict(self._responses.pop(0))


class _FakeJsonProvider:
    def __init__(self, responses: list[dict]) -> None:
        self._responses = list(responses)

    async def ask(self, system: str, prompt: str) -> dict:
        return dict(self._responses.pop(0))


def _make_req(turn_id: str, user_text: str = "hello") -> ModelRequest:
    return ModelRequest(
        turn_id=turn_id,
        session_id="sess_test",
        project_id="proj_test",
        engine_kind="web",
        user_text=user_text,
        context_projection={},
    )


async def _collect(adapter, session, request) -> list:
    events = []
    async for ev in adapter.run_turn(session, request):
        events.append(ev)
    return events


class PricingTests(unittest.TestCase):
    def test_builtin_rates_include_current_flagship_models(self) -> None:
        expected = {
            "gemini-4-helium": (1.25, 0.0625, 6.0),
            "gemini-helium": (1.25, 0.0625, 6.0),
            "gemini-helium-high": (1.25, 0.0625, 6.0),
            "gemini-3.5-flash-lite": (0.10, 0.01, 0.40),
            "gemini-3.5-flash": (0.30, 0.03, 2.50),
        }
        for model, (inp, cache, out) in expected.items():
            with self.subTest(model=model):
                rate = telemetry.resolve_model_rate(model)
                self.assertIsNotNone(rate)
                self.assertEqual((rate["input"], rate["cache"], rate["output"]), (inp, cache, out))

        # Verify cost calculation for gemini-helium matches rate
        est = telemetry.estimate_cost_usd(
            "gemini-helium-high",
            {
                "uncachedInputTokens": 1_000_000,
                "cacheReadTokens": 1_000_000,
                "cacheWriteTokens": 0,
                "outputTokens": 1_000_000,
            },
        )
        self.assertTrue(est["pricingMatched"])
        self.assertAlmostEqual(est["costUsd"], 1.25 + 0.0625 + 6.0, places=6)
        self.assertAlmostEqual(est["cacheSavedUsd"], 1.25 - 0.0625, places=6)

    def test_existing_rates_unchanged(self) -> None:
        self.assertEqual(telemetry.resolve_model_rate("gemini-4-neon")["input"], 3.0)
        self.assertEqual(telemetry.resolve_model_rate("gemini-2.5-flash")["output"], 2.50)
        self.assertEqual(telemetry.resolve_model_rate("gemini-2.5-flash-lite")["input"], 0.10)


class LedgerAccuracyTests(unittest.TestCase):
    def test_missing_turn_does_not_zero_out_known_summary(self) -> None:
        with TemporaryDirectory() as tmp:
            ledger = telemetry.AgentUsageLedger(Path(tmp))
            # Turn 1: full priced usage with cache hit
            acc1 = telemetry.TurnMetricsAccumulator(provider="cli_agy", model="gemini-4-helium")
            acc1.add_usage(
                {
                    "input_tokens": 2000,
                    "cache_read_tokens": 8000,
                    "output_tokens": 500,
                    "thinking_tokens": 100,
                    "total_tokens": 2500,
                },
                source="cli_agy",
            )
            m1 = acc1.finalize(duration_sec=2.0)
            m1["firstUserVisibleSec"] = 1.2
            m1["compaction"] = {"totalTokens": 300, "requests": 1, "microCompactedSavedChars": 4500}
            m1["wireBudget"] = {"estimatedTokens": 4200}
            m1["promptProfile"] = {"promptCharsAvg": 3500}
            ledger.record_turn(
                m1,
                session_id="s1",
                project_id="proj-a",
                run_id="run-1",
                status="completed",
                protocol="cli_session",
                tool_mode="native",
                tool_calls=3,
            )

            # Turn 2: timed out, no usage, errorCategory fallback, retries fallback
            m2 = {
                "provider": "cli_agy",
                "model": "gemini-4-helium",
                "durationSec": 30.0,
                "modelRequests": 3,
                "modelResponses": 1,
                "turnTelemetry": {
                    "projectId": "proj-a",
                    "errorCategory": "PROVIDER_TIMEOUT",
                    "extraModelRoundTrips": 1,
                    "firstUserVisibleMs": 4800.0,
                    "tokenSavings": {"microCompactedSavedChars": 1200},
                },
            }
            row2 = ledger.record_turn(m2, session_id="s1", tool_calls=0)
            self.assertEqual(row2["projectId"], "proj-a")
            self.assertEqual(row2["errorCode"], "PROVIDER_TIMEOUT")
            self.assertEqual(row2["retries"], 2)  # max(extraModelRoundTrips=1, 3-1=2)
            self.assertEqual(row2["firstUserVisibleSec"], 4.8)
            self.assertEqual(row2["microCompactedSavedChars"], 1200)

            s = ledger.summarize()
            # Strict legacy fields still return None when a row is missing
            self.assertIsNone(s["totalTokens"])
            self.assertIsNone(s["avgTokensPerTurn"])
            self.assertIsNone(s["totalCostUsd"])
            self.assertIsNone(s["modelCacheHitPct"])

            # Honest observed-subset fields remain populated
            self.assertEqual(s["turnCount"], 2)
            self.assertEqual(s["turnsWithUsage"], 1)
            self.assertEqual(s["turnsWithCost"], 1)
            self.assertEqual(s["usageCoveragePct"], 50.0)
            self.assertEqual(s["costCoveragePct"], 50.0)
            self.assertEqual(s["knownTotalTokens"], 2500)
            self.assertEqual(s["knownAvgTokensPerTurn"], 2500)
            self.assertEqual(s["knownInputTokens"], 10000)
            self.assertEqual(s["knownOutputTokens"], 500)
            self.assertEqual(s["knownCacheReadTokens"], 8000)
            self.assertEqual(s["knownCacheWriteTokens"], 0)
            self.assertEqual(s["knownThinkingTokens"], 100)
            self.assertEqual(s["knownModelCacheHitPct"], 80.0)
            self.assertGreater(s["knownTotalCostUsd"], 0.0)
            self.assertGreater(s["knownCacheSavedUsd"], 0.0)
            self.assertEqual(s["compactionTotalTokens"], 300)
            self.assertEqual(s["avgFirstUserVisibleSec"], 3.0)
            self.assertEqual(s["totalRetries"], 2)
            self.assertEqual(s["errorCount"], 1)

            # byProvider & byModel enriched fields
            bp = s["byProvider"]["cli_agy"]
            self.assertEqual(bp["turns"], 2)
            self.assertEqual(bp["knownTokens"], 2500)
            self.assertEqual(bp["errorCount"], 1)
            self.assertGreater(bp["knownCostUsd"], 0.0)

            bm = s["byModel"]["gemini-4-helium"]
            self.assertIsNone(bm["tokens"])
            self.assertIsNone(bm["costUsd"])
            self.assertEqual(bm["knownTokens"], 2500)
            self.assertGreater(bm["knownCostUsd"], 0.0)
            self.assertEqual(bm["knownCacheHitPct"], 80.0)
            self.assertEqual(bm["avgDurationSec"], 16.0)

    def test_explicit_error_code_and_retries_take_precedence(self) -> None:
        with TemporaryDirectory() as tmp:
            ledger = telemetry.AgentUsageLedger(Path(tmp))
            row = ledger.record_turn(
                {
                    "provider": "openai",
                    "model": "gpt-4.1",
                    "modelRequests": 5,
                    "modelResponses": 2,
                    "turnTelemetry": {"errorCategory": "PROVIDER_TIMEOUT", "extraModelRoundTrips": 4},
                },
                error_code="EXPLICIT_ERR",
                retries=7,
            )
            self.assertEqual(row["errorCode"], "EXPLICIT_ERR")
            self.assertEqual(row["retries"], 7)

    def test_filter_by_project_and_session(self) -> None:
        with TemporaryDirectory() as tmp:
            ledger = telemetry.AgentUsageLedger(Path(tmp))
            ledger.record_turn(
                {"provider": "p1", "model": "m1", "inputTokens": 100, "outputTokens": 20, "totalTokens": 120, "costUsd": 0.01},
                project_id="proj-a",
                session_id="sess-1",
            )
            ledger.record_turn(
                {"provider": "p1", "model": "m1", "inputTokens": 200, "outputTokens": 30, "totalTokens": 230, "costUsd": 0.02},
                project_id="proj-a",
                session_id="sess-2",
            )
            ledger.record_turn(
                {"provider": "p2", "model": "m2", "inputTokens": 500, "outputTokens": 50, "totalTokens": 550, "costUsd": 0.05},
                project_id="proj-b",
                session_id="sess-3",
            )

            self.assertEqual(len(ledger.list_recent(limit=10)), 3)
            self.assertEqual(len(ledger.list_recent(limit=10, project_id="proj-a")), 2)
            self.assertEqual(len(ledger.list_recent(limit=10, session_id="sess-2")), 1)
            sa = ledger.summarize(project_id="proj-a")
            self.assertEqual(sa["turnCount"], 2)
            self.assertEqual(sa["totalTokens"], 350)
            s2 = ledger.summarize(project_id="proj-a", session_id="sess-2")
            self.assertEqual(s2["turnCount"], 1)
            self.assertEqual(s2["totalTokens"], 230)

    def test_concurrent_writes_and_rotation_preserve_valid_jsonl(self) -> None:
        with TemporaryDirectory() as tmp:
            ledger = telemetry.AgentUsageLedger(Path(tmp), max_rows=100)
            errors: list[Exception] = []

            def worker(tid: int) -> None:
                try:
                    for i in range(40):
                        ledger.record_turn(
                            {
                                "provider": "cli_agy",
                                "model": "gemini-4-helium",
                                "inputTokens": tid * 100 + i,
                                "outputTokens": 10,
                                "totalTokens": tid * 100 + i + 10,
                                "costUsd": 0.001,
                                "durationSec": 0.5,
                            },
                            project_id=f"p-{tid}",
                            session_id=f"s-{tid}-{i}",
                        )
                except Exception as exc:  # pragma: no cover
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(t,)) for t in range(6)]
            for th in threads:
                th.start()
            for th in threads:
                th.join()

            self.assertEqual(errors, [])
            lines = [ln for ln in ledger.path.read_text(encoding="utf-8").splitlines() if ln.strip()]
            self.assertGreater(len(lines), 0)
            self.assertLessEqual(len(lines), 100)
            for ln in lines:
                obj = json.loads(ln)
                self.assertIn("sessionId", obj)
                self.assertIn("projectId", obj)

    def test_empty_ledger_summarize_contains_new_keys(self) -> None:
        with TemporaryDirectory() as tmp:
            s = telemetry.AgentUsageLedger(Path(tmp)).summarize()
            self.assertEqual(s["turnCount"], 0)
            self.assertEqual(s["knownTotalTokens"], 0)
            self.assertIsNone(s["knownAvgTokensPerTurn"])
            self.assertEqual(s["knownTotalCostUsd"], 0.0)
            self.assertEqual(s["knownCacheSavedUsd"], 0.0)
            self.assertIsNone(s["knownModelCacheHitPct"])
            self.assertEqual(s["usageCoveragePct"], 0.0)
            self.assertEqual(s["costCoveragePct"], 0.0)
            self.assertEqual(s["compactionTotalTokens"], 0)
            self.assertIsNone(s["avgFirstUserVisibleSec"])
            self.assertEqual(s["byProvider"], {})


class RuntimeTelemetryTests(unittest.TestCase):
    def test_cache_write_tokens_token_savings_and_stage_backfill(self) -> None:
        t0 = 100.0
        tt = TurnTelemetry(turn_id="t1", project_id="p1", run_id="r1", started_at=t0)
        tt.mark_event("firstTransportChunk", at=t0 + 0.12)
        tt.mark_first_useful(at=t0 + 0.35)
        tt.record_provider(
            provider="anthropic",
            model="claude-sonnet-4-6",
            started_at=t0 + 0.05,
            ended_at=t0 + 0.55,
            prompt_tokens=1000,
            completion_tokens=200,
            cached_tokens=400,
            cache_write_tokens=150,
            invisible_tokens=50,
            spawn_ms=80.0,
            first_transport_ms=110.0,
            ttft_ms=220.0,
            ok=True,
        )
        tt.record_tool(
            tool="project.read",
            effect="read",
            started_at=t0 + 0.6,
            ended_at=t0 + 0.85,
            ok=True,
        )
        tt.record_token_savings(
            micro_compacted_results=2,
            micro_compacted_saved_chars=3400,
            truncated_tool_results=1,
            truncated_omitted_chars=900,
        )
        # Explicit stage value must win over backfill
        tt.record_stage_ms("processSpawnMs", 55.0)
        tt.mark_completed(at=t0 + 1.0)

        s = tt.summary()
        self.assertEqual(s["usage"]["cacheWriteTokens"], 150)
        self.assertEqual(s["usageFieldStatus"]["cacheWriteTokens"], "known")
        self.assertEqual(
            s["tokenSavings"],
            {
                "microCompactedResults": 2,
                "microCompactedSavedChars": 3400,
                "truncatedToolResults": 1,
                "truncatedOmittedChars": 900,
            },
        )
        # Backfilled stageMs and top-level R1 keys
        self.assertEqual(s["stageMs"]["ttftMs"], 220.0)
        self.assertEqual(s["ttftMs"], 220.0)
        self.assertEqual(s["firstTransportEventMs"], 120.0)
        self.assertEqual(s["firstUsefulEventMs"], 350.0)
        self.assertEqual(s["firstToolCallMs"], 600.0)
        self.assertEqual(s["toolRoundTripMs"], 250.0)
        self.assertEqual(s["modelTotalMs"], 500.0)
        self.assertEqual(s["hostOverheadMs"], 250.0)
        self.assertEqual(s["totalTurnMs"], 1000.0)
        self.assertEqual(s["processSpawnMs"], 55.0)

    def test_stage_backfill_leaves_tool_and_model_none_when_empty(self) -> None:
        t0 = 200.0
        tt = TurnTelemetry(turn_id="t2", started_at=t0)
        tt.mark_completed(at=t0 + 0.5)
        s = tt.summary()
        self.assertIsNone(s["toolRoundTripMs"])
        self.assertIsNone(s["modelTotalMs"])
        self.assertIsNone(s["firstToolCallMs"])
        self.assertEqual(s["totalTurnMs"], 500.0)


class AdapterUsageForwardingTests(unittest.IsolatedAsyncioTestCase):
    async def test_cli_agy_forwards_full_raw_usage_without_dropping_fields(self) -> None:
        runner = _FakeCliRunner(
            [
                {
                    "ok": True,
                    "text": "done",
                    "cli_conversation_id": "conv_1",
                    "usage": {
                        "input_tokens": 100,
                        "cache_read_tokens": 400,
                        "cache_write_tokens": 50,
                        "output_tokens": 30,
                        "thinking_tokens": 12,
                        "total_tokens": 180,
                    },
                }
            ]
        )
        adapter = CliAgyProviderAdapter(model_id="gemini-4-helium", runner=runner)
        session = await adapter.open_session(ModelBinding("cli_agy", "gemini-4-helium", "cli_session"))
        events = await _collect(adapter, session, _make_req("u1"))
        usage_ev = next(e for e in events if e.type == "model_usage")
        # cli_agy input_tokens is uncached -> inclusive inputTokens = 100 + 400 + 50 = 550
        self.assertEqual(usage_ev.payload["inputTokens"], 550)
        self.assertEqual(usage_ev.payload["outputTokens"], 30)
        self.assertEqual(usage_ev.payload["cacheReadTokens"], 400)
        self.assertEqual(usage_ev.payload["cacheWriteTokens"], 50)
        self.assertEqual(usage_ev.payload["thinkingTokens"], 12)
        self.assertEqual(usage_ev.payload["totalTokens"], 180)
        self.assertEqual(adapter.last_telemetry["usage"], usage_ev.payload)

    async def test_cli_agy_does_not_double_add_usage_normalized(self) -> None:
        runner = _FakeCliRunner(
            [
                {
                    "ok": True,
                    "text": "done",
                    "cli_conversation_id": "conv_2",
                    "usage_normalized": {
                        "prompt_tokens": 550,
                        "completion_tokens": 30,
                        "cached_tokens": 400,
                        "cache_write_tokens": 50,
                        "invisible_tokens": 12,
                    },
                    "usage": {
                        "input_tokens": 100,
                        "cache_read_tokens": 400,
                        "cache_write_tokens": 50,
                        "output_tokens": 30,
                        "total_tokens": 180,
                    },
                }
            ]
        )
        adapter = CliAgyProviderAdapter(model_id="gemini-4-helium", runner=runner)
        session = await adapter.open_session(ModelBinding("cli_agy", "gemini-4-helium", "cli_session"))
        events = await _collect(adapter, session, _make_req("u2"))
        usage_ev = next(e for e in events if e.type == "model_usage")
        self.assertEqual(usage_ev.payload["inputTokens"], 550)
        self.assertEqual(usage_ev.payload["cacheReadTokens"], 400)
        self.assertEqual(usage_ev.payload["cacheWriteTokens"], 50)
        self.assertEqual(usage_ev.payload["thinkingTokens"], 12)
        self.assertEqual(usage_ev.payload["totalTokens"], 180)

    async def test_cli_codex_inclusive_input_not_double_counted(self) -> None:
        runner = _FakeCliRunner(
            [
                {
                    "ok": True,
                    "text": "ok",
                    "cli_conversation_id": "cdx_1",
                    "usage": {
                        "input_tokens": 1000,
                        "cached_input_tokens": 700,
                        "output_tokens": 50,
                        "reasoning_output_tokens": 20,
                        "total_tokens": 1050,
                    },
                }
            ]
        )
        adapter = CliCodexProviderAdapter(model_id="gpt-5-codex", runner=runner)
        session = await adapter.open_session(ModelBinding("cli_codex", "gpt-5-codex", "cli_session"))
        events = await _collect(adapter, session, _make_req("u3"))
        usage_ev = next(e for e in events if e.type == "model_usage")
        self.assertEqual(usage_ev.payload["inputTokens"], 1000)
        self.assertEqual(usage_ev.payload["cacheReadTokens"], 700)
        self.assertEqual(usage_ev.payload["thinkingTokens"], 20)
        self.assertEqual(usage_ev.payload["totalTokens"], 1050)

    async def test_json_compat_forwards_full_usage_without_double_adding(self) -> None:
        provider = _FakeJsonProvider(
            [
                {
                    "text": '{"kind":"finish","message":"ok"}',
                    "usage_source": "anthropic",
                    "usage": {
                        "input_tokens": 200,
                        "cache_read_input_tokens": 800,
                        "cache_creation_input_tokens": 100,
                        "output_tokens": 40,
                        "thinking_tokens": 15,
                        "total_tokens": 1140,
                    },
                }
            ]
        )
        adapter = JsonCompatProviderAdapter(
            provider_id="anthropic_compat",
            model_id="claude-sonnet-4-6",
            fallback_provider=provider,
        )
        session = await adapter.open_session(ModelBinding("anthropic_compat", "claude-sonnet-4-6", "json_compat"))
        events = await _collect(adapter, session, _make_req("j1"))
        usage_ev = next(e for e in events if e.type == "model_usage")
        self.assertEqual(usage_ev.payload["inputTokens"], 1100)
        self.assertEqual(usage_ev.payload["outputTokens"], 40)
        self.assertEqual(usage_ev.payload["cacheReadTokens"], 800)
        self.assertEqual(usage_ev.payload["cacheWriteTokens"], 100)
        self.assertEqual(usage_ev.payload["thinkingTokens"], 15)
        self.assertEqual(usage_ev.payload["totalTokens"], 1140)


class DiagnosticsRulesTests(unittest.TestCase):
    def test_new_diagnostic_rules_and_markdown_rendering(self) -> None:
        rec = {
            "turnId": "diag_1",
            "status": "ok",
            "replyPreview": "done",
            "metrics": {
                "durationSec": 12.5,
                "modelRequests": 5,
                "modelResponses": 5,
                "usageReports": 5,
                "inputTokens": 40000,
                "outputTokens": 1200,
                "totalTokens": 41200,
                "cacheReadStatus": "known",
                "cacheHitPct": 12.5,
                "cacheSavedUsd": 0.0456,
                "firstUserVisibleSec": 1.8,
                "compaction": {"requests": 2, "totalTokens": 950, "microCompactedSavedChars": 6000},
                "duplicateCalls": 3,
                "maxNoNewInfoStreak": 2,
            },
        }
        findings = diagnostics.analyze_turn_diagnostics(rec)
        codes = {f["code"] for f in findings}
        self.assertIn("low_cache_hit_rate", codes)
        self.assertIn("excessive_repeat_reads", codes)
        self.assertNotIn("usage_telemetry_missing", codes)

        md = diagnostics.render_turn_report_md({**rec, "findings": findings})
        self.assertIn("0.0456", md)
        self.assertIn("1.8s", md)
        self.assertIn("950", md)
        self.assertIn("6,000", md)

        # Missing usage telemetry rule
        rec_missing = {
            "status": "ok",
            "replyPreview": "done",
            "metrics": {"modelResponses": 2, "usageReports": 0},
        }
        codes_missing = {f["code"] for f in diagnostics.analyze_turn_diagnostics(rec_missing)}
        self.assertIn("usage_telemetry_missing", codes_missing)


if __name__ == "__main__":
    unittest.main()
