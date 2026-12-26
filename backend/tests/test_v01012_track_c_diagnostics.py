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


if __name__ == "__main__":
    unittest.main()
