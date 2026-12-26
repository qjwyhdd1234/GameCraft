"""Track C regression tests: write-tool receipt density and per-attempt CLI diagnostics."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from gas.agent import models as agent_models
from gas.agent.runtime import loop as agent_loop
from gas.agent.runtime import project as project_tool
from gas.agent.telemetry import TurnMetricsAccumulator


class WriteReceiptDensityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.root = base / "proj"
        self.data = base / "data"
        self.root.mkdir(parents=True, exist_ok=True)
        self.data.mkdir(parents=True, exist_ok=True)
        self._call_seq = 0

    def _ctx(self):
        self._call_seq += 1
        return {
            "root": self.root,
            "dataDir": self.data,
            "engineKind": "web",
            "mode": "agent",
            "projectId": "proj_track_c",
            "sessionId": "sess_track_c",
            "runId": "run_track_c",
            "callId": f"call_{self._call_seq}",
            "context_ok": lambda: True,
        }

    async def test_create_patch_replace_emit_metadata_only_change_summary(self):
        secret_body = "const markerLine1 = 'alpha_payload';\nconst markerLine2 = 'beta_payload';\n"
        r_create = await project_tool.invoke(
            None,
            "project.create",
            {"path": "main.js", "content": secret_body},
            self._ctx(),
        )
        self.assertTrue(r_create["ok"])
        self.assertIsNone(r_create["baseVersion"])
        self.assertEqual(r_create["writtenBytes"], len(secret_body.encode("utf-8")))
        self.assertLessEqual(len(r_create["changedLines"]), 160)
        self.assertNotIn("alpha_payload", r_create["changedLines"])
        self.assertNotIn("undoToken", json.dumps(r_create["changeSummary"]))
        cs = r_create["changeSummary"]
        self.assertEqual(cs["op"], "project.create")
        self.assertEqual(cs["path"], "main.js")
        self.assertEqual(cs["oldLineCount"], 0)
        self.assertEqual(cs["newLineCount"], 2)
        self.assertEqual(cs["firstChangedLine"], 1)
        self.assertEqual(cs["lastChangedLine"], 2)
        self.assertEqual(cs["changedLineCount"], 2)

        # Patch line 2 only
        r_patch = await project_tool.invoke(
            None,
            "project.patch",
            {
                "path": "main.js",
                "baseVersion": r_create["version"],
                "oldText": "const markerLine2 = 'beta_payload';",
                "newText": "const markerLine2 = 'gamma_payload';",
            },
            self._ctx(),
        )
        self.assertTrue(r_patch["ok"])
        self.assertEqual(r_patch["baseVersion"], r_create["version"])
        self.assertNotIn("gamma_payload", r_patch["changedLines"])
        cs_p = r_patch["changeSummary"]
        self.assertEqual(cs_p["op"], "project.patch")
        self.assertEqual(cs_p["firstChangedLine"], 2)
        self.assertEqual(cs_p["lastChangedLine"], 2)
        self.assertEqual(cs_p["changedLineCount"], 1)

        # Replace full file
        new_body = "line1\nline2\nline3\n"
        r_rep = await project_tool.invoke(
            None,
            "project.replace_file",
            {
                "path": "main.js",
                "baseVersion": r_patch["version"],
                "content": new_body,
            },
            self._ctx(),
        )
        self.assertTrue(r_rep["ok"])
        self.assertEqual(r_rep["baseVersion"], r_patch["version"])
        self.assertEqual(r_rep["writtenBytes"], len(new_body.encode("utf-8")))
        self.assertNotIn("line1", r_rep["changedLines"])
        cs_r = r_rep["changeSummary"]
        self.assertEqual(cs_r["op"], "project.replace_file")
        self.assertEqual(cs_r["oldLineCount"], 2)
        self.assertEqual(cs_r["newLineCount"], 3)
        self.assertEqual(cs_r["changedLineCount"], 3)

        # Verify loop compaction preserves metadata keys and excludes undoToken
        compact = agent_loop._compact_result_entry(
            {
                "tool": "project.patch",
                **r_patch,
                "target": "main.js",
            }
        )
        for key in ("baseVersion", "writtenBytes", "changedLines", "changeSummary"):
            self.assertIn(key, compact)
            self.assertIn(key, agent_loop._PRESERVED_SUMMARY_KEYS)
        self.assertNotIn("undoToken", compact)


    async def test_insert_delete_eol_and_disjoint_updates(self):
        orig = "".join(f"id_{i} = 0;\n" for i in range(100))
        r = await project_tool.invoke(None, "project.create", {"path":"a.js", "content":orig}, self._ctx())
        for text, expected in (
            ("// header\n" + orig, (1, 1, 1)),
            (orig, (1, 1, 1)),
            (orig[:-1], (100, 100, 1)),
            (orig, (100, 100, 1)),
            (orig.replace("id_0 ", "alpha ").replace("id_99 ", "beta "), (1, 100, 2)),
            (orig, (1, 100, 2)),
            (orig.replace("\n", "\r\n"), (1, 100, 100)),
        ):
            with self.subTest(expected=expected, length=len(text)):
                r = await project_tool.invoke(None, "project.replace_file",
                    dict(path="a.js", content=text, baseVersion=r["version"]), self._ctx())
                meta = r["changeSummary"]
                self.assertEqual((meta["firstChangedLine"], meta["lastChangedLine"], meta["changedLineCount"]), expected)
                self.assertNotIn("id_", r["changedLines"])
                self.assertEqual((self.root / "a.js").read_bytes(), text.encode())

    def test_large_ambiguous_diff_reports_only_a_bounded_span(self):
        middle = "line\n" * 4000
        old, new = "a\n" + middle + "b\n", "c\n" + middle + "d\n"
        text, meta = project_tool._build_write_change_metadata(
            "project.replace_file", "game.js", old, new, "base", "v2", len(new.encode()))
        self.assertIsNone(meta["changedLineCount"])
        self.assertIn("count unknown", text)
        self.assertEqual((meta["firstChangedLine"], meta["lastChangedLine"]), (1, 4002))

    async def test_replay_reports_same_verified_delta_without_another_write(self):
        first = await project_tool.invoke(None, "project.create",
            dict(path="a.js", content="a\nb\n"), self._ctx())
        args = dict(path="a.js", oldText="a", newText="intro\na", baseVersion=first["version"])
        ctx = self._ctx()
        r = await project_tool.invoke(None, "project.patch", args, ctx)
        replay = await project_tool.invoke(None, "project.patch", args, ctx)
        self.assertTrue(replay["ok"] and replay["replayed"])
        self.assertFalse(replay["mutated"])
        for key in ("changedLines", "changeSummary", "baseVersion", "version", "writtenBytes"):
            self.assertEqual(replay[key], r[key])
        self.assertEqual(replay["changeSummary"]["changedLineCount"], 1)
        self.assertEqual((self.root / "a.js").read_bytes(), b"intro\na\nb\n")


class PerAttemptCliDiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    async def test_codex_retry_preserves_both_attempts_and_telemetry_without_double_counting(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "empty_proj"
            root.mkdir()
            calls = []

            async def fake_execute_cli(
                provider, prompt, project_root, engine_cfg, model, effort, mode,
                attached_images, cli_cid, micro_fast, emit, timeout, editor_only, attempt
            ):
                idx = len(calls) + 1
                calls.append(idx)
                if idx == 1:
                    return {
                        "ok": False,
                        "planner_tool_attempted": True,
                        "planner_tool_event": "command_execution",
                        "outer_cli_calls": 1,
                        "duration_sec": 1.25,
                        "process_spawn_sec": 0.1,
                        "first_transport_sec": 0.3,
                        "ttft_sec": 0.4,
                        "usage": {"input_tokens": 100, "output_tokens": 20},
                        "resolved_model": "gpt-5.4",
                        "reported_model": None,
                        "cli_process_started": True,
                        "inner_llm_calls": 1,
                        "error": "intercepted",
                    }
                return {
                    "ok": True,
                    "text": '{"kind":"finish","message":"ok","outcome":"completed"}',
                    "planner_tool_attempted": False,
                    "tool_events": [],
                    "outer_cli_calls": 1,
                    "duration_sec": 2.35,
                    "process_spawn_sec": 0.12,
                    "first_transport_sec": 0.35,
                    "ttft_sec": 0.5,
                    "usage": {"input_tokens": 150, "output_tokens": 30},
                    "resolved_model": "gpt-5.4",
                    "reported_model": "gpt-5.4-2026",
                    "cli_process_started": True,
                    "inner_llm_calls": 1,
                }

            with mock.patch.object(agent_models, "_execute_cli", side_effect=fake_execute_cli):
                res = await agent_models.run_local_cli_turn(
                    "cli_codex",
                    "test prompt",
                    root,
                    engine_cfg={},
                    model="gpt-5.4",
                    effort="high",
                    mode="agent",
                    editor_only=True,
                )

            self.assertTrue(res["ok"])
            self.assertEqual(res["outer_cli_calls"], 2)
            self.assertEqual(res["planner_tool_retry_count"], 1)
            self.assertEqual(res["planner_tool_retry_from_event"], "command_execution")
            self.assertEqual(res["total_attempts_duration_sec"], 3.6)
            self.assertTrue(res["usage_visible"])
            self.assertTrue(res["reported_model_present"])
            self.assertEqual(len(res["cli_attempts"]), 2)
            self.assertTrue(res["cli_attempts"][0]["intercepted"])
            self.assertEqual(res["cli_attempts"][0]["duration_sec"], 1.25)
            self.assertFalse(res["cli_attempts"][0]["reported_model_present"])
            self.assertFalse(res["cli_attempts"][1]["intercepted"])
            self.assertTrue(res["cli_attempts"][1]["reported_model_present"])

            acc = TurnMetricsAccumulator(provider="cli_codex", model="gpt-5.4", effort="high")
            acc.add_cli_result(res)
            snap = acc.finalize()
            self.assertEqual(snap["outerCliCalls"], 2)
            self.assertEqual(snap["inputTokens"], 250)
            self.assertEqual(snap["outputTokens"], 50)
            self.assertEqual(snap["reportedModel"], "gpt-5.4-2026")

    async def test_single_attempt_populates_cli_attempts_and_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()

            async def fake_execute_cli(*args, **kwargs):
                return {
                    "ok": True,
                    "text": "ok",
                    "outer_cli_calls": 1,
                    "duration_sec": 0.8,
                    "usage": None,
                    "resolved_model": "gemini-helium-high",
                    "reported_model": None,
                    "cli_process_started": True,
                }

            with mock.patch.object(agent_models, "_execute_cli", side_effect=fake_execute_cli):
                res = await agent_models.run_local_cli_turn(
                    "cli_agy",
                    "hello",
                    root,
                    engine_cfg={},
                    model="gemini-helium-high",
                    effort="high",
                    mode="agent",
                    editor_only=True,
                )

            self.assertEqual(len(res["cli_attempts"]), 1)
            self.assertFalse(res["usage_visible"])
            self.assertFalse(res["reported_model_present"])
            self.assertEqual(res["total_attempts_duration_sec"], 0.8)

    async def test_turn_telemetry_aligns_with_multi_attempt_cli_retry_and_missing_usage(self):
        from dataclasses import dataclass
        from types import SimpleNamespace
        from gas.agent.runtime.telemetry import TurnTelemetry

        @dataclass
        class _Binding:
            provider: str
            model: str
            effort: str

        class _Journal:
            def event(self, *_a, **_kw):
                pass

        # Case 1: Attempt 1 intercepted (usage=None) -> Attempt 2 succeeds (usage reported)
        retry_res = {
            "ok": True,
            "text": '{"kind":"finish","message":"ok","outcome":"completed"}',
            "usage_source": "cli_codex",
            "usage": {"input_tokens": 150, "output_tokens": 30},
            "resolved_model": "gpt-6.3-astra",
            "reported_model": "gpt-6.3-astra",
            "process_spawn_sec": 0.12,
            "first_transport_sec": 0.35,
            "ttft_sec": 0.5,
            "stream_tail_sec": 0.2,
            "cli_attempts": [
                {
                    "attemptIndex": 1,
                    "attemptId": "att_1",
                    "ok": False,
                    "duration_sec": 0.4,
                    "process_spawn_sec": 0.1,
                    "first_transport_sec": 0.05,
                    "ttft_sec": None,
                    "stream_tail_sec": None,
                    "intercepted": True,
                    "usage": None,
                    "resolved_model": "gpt-6.3-astra",
                    "reported_model": None,
                    "cli_process_started": True,
                },
                {
                    "attemptIndex": 2,
                    "attemptId": "att_2",
                    "ok": True,
                    "duration_sec": 0.7,
                    "process_spawn_sec": 0.12,
                    "first_transport_sec": 0.35,
                    "ttft_sec": 0.5,
                    "stream_tail_sec": 0.2,
                    "intercepted": False,
                    "usage": {"input_tokens": 150, "output_tokens": 30},
                    "resolved_model": "gpt-6.3-astra",
                    "reported_model": "gpt-6.3-astra",
                    "cli_process_started": True,
                },
            ],
        }
        tel = TurnTelemetry(turn_id="t_retry_1", project_id="p_1", started_at=0.0)
        acc = TurnMetricsAccumulator(provider="cli_codex", model="gpt-6.3-astra", effort="high")
        client = SimpleNamespace(
            binding=_Binding("cli_codex", "gpt-6.3-astra", "high"),
            ask=mock.AsyncMock(return_value=retry_res),
        )
        ctx = {"runId": "run_r1", "images": (), "_turnTelemetry": tel, "_currentDecisionStep": 1}
        await agent_loop.decide(client, "{}", acc, ctx, SimpleNamespace(journal=_Journal()))
        snap = acc.finalize()
        ts = tel.summary()
        self.assertEqual(snap["modelRequests"], 2)
        self.assertEqual(ts["providerCalls"], 2)
        self.assertFalse(ts["usageKnown"])
        self.assertEqual(ts["usageUnknownCalls"], 1)
        self.assertEqual(ts["usageFieldStatus"]["promptTokens"], "partial")
        self.assertEqual(ts["usage"]["promptTokens"], 150)
        self.assertEqual(ts["usage"]["completionTokens"], 30)
        self.assertIn("unknown", ts["usageDetails"]["sources"])
        self.assertAlmostEqual(ts["channelTiming"]["cliSpawnTotalMs"], 220.0, places=1)
        self.assertAlmostEqual(ts["channelTiming"]["firstTransportMs"], 50.0, places=1)
        self.assertAlmostEqual(ts["channelTiming"]["firstModelTextMs"], 500.0, places=1)
        self.assertAlmostEqual(ts["channelTiming"]["streamTailTotalMs"], 200.0, places=1)

        # Case 2: Exception path where exc.attempt carries 2 failed/intercepted cli_attempts
        err = RuntimeError("retry failed")
        err.attempt = {
            "ok": False,
            "usage_source": "cli_codex",
            "cli_attempts": [
                {
                    "attemptIndex": 1,
                    "attemptId": "att_f1",
                    "ok": False,
                    "duration_sec": 0.3,
                    "process_spawn_sec": 0.08,
                    "first_transport_sec": 0.04,
                    "ttft_sec": None,
                    "usage": None,
                    "resolved_model": "gpt-6.3-astra",
                    "cli_process_started": True,
                },
                {
                    "attemptIndex": 2,
                    "attemptId": "att_f2",
                    "ok": False,
                    "duration_sec": 0.5,
                    "process_spawn_sec": 0.09,
                    "first_transport_sec": 0.1,
                    "ttft_sec": None,
                    "usage": None,
                    "resolved_model": "gpt-6.3-astra",
                    "cli_process_started": True,
                },
            ],
        }
        tel_fail = TurnTelemetry(turn_id="t_retry_fail", project_id="p_1", started_at=0.0)
        acc_fail = TurnMetricsAccumulator(provider="cli_codex", model="gpt-6.3-astra", effort="high")
        client_fail = SimpleNamespace(
            binding=_Binding("cli_codex", "gpt-6.3-astra", "high"),
            ask=mock.AsyncMock(side_effect=err),
        )
        ctx_fail = {"runId": "run_r2", "images": (), "_turnTelemetry": tel_fail, "_currentDecisionStep": 1}
        with self.assertRaises(RuntimeError):
            await agent_loop.decide(client_fail, "{}", acc_fail, ctx_fail, SimpleNamespace(journal=_Journal()))
        snap_fail = acc_fail.finalize()
        ts_fail = tel_fail.summary()
        self.assertEqual(snap_fail["modelRequests"], 2)
        self.assertEqual(ts_fail["providerCalls"], 2)
        self.assertFalse(ts_fail["usageKnown"])
        self.assertEqual(ts_fail["usageUnknownCalls"], 2)
        self.assertIsNone(ts_fail["usage"]["promptTokens"])
        self.assertEqual(ts_fail["usageDetails"]["source"], "unknown")
        self.assertAlmostEqual(ts_fail["channelTiming"]["cliSpawnTotalMs"], 170.0, places=1)
        self.assertNotIn("firstModelText", ts_fail["eventsMs"])


if __name__ == "__main__":
    unittest.main()
