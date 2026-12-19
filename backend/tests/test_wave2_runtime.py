"""Wave 2 end-to-end regression tests (P1-04..09, P2-01, P2-03)."""
from __future__ import annotations

import asyncio, json, subprocess, tempfile, unittest
from pathlib import Path
from unittest import mock

from gas.agent import models as m_mod
from gas.agent.orchestrator import AgentOrchestrator
from gas.agent.runtime_policy import (
    ReadOnlyToolCache, RuntimePolicyStore,
    prune_paired_tool_messages, validate_tool_call_pairs,
)
from gas.agent.telemetry import AgentUsageLedger, TurnMetricsAccumulator


class _FakeExecutor:
    def __init__(self, project_root: Path):
        self.project_root = project_root
        self.allow_studio = False
        self.studio_disconnected = False
        self.studio_disconnect_error = ""
        self.pending_decision = None
        self.loop_exhausted = False
        self.calls: list[tuple[str, dict]] = []
        self.files: dict[str, str] = {"a.lua": "v1"}

    async def execute(self, name: str, args: dict) -> dict:
        self.calls.append((name, dict(args)))
        if name == "read_file":
            p = str(args.get("path") or "")
            return {"ok": True, "content": f"{self.project_root.name}:{self.files.get(p, '')}"}
        if name == "write_file":
            self.files[str(args.get("path") or "")] = str(args.get("content") or "")
            return {"ok": True}
        if name == "read_image":
            return {"ok": True, "calls": len(self.calls)}
        return {"ok": True}

    def pop_pending_vision_images(self):
        return []


async def _noop_emit(_ev: dict) -> None:
    return None


class Wave2RuntimeTests(unittest.TestCase):
    def test_p1_09_and_p2_01_ledger_flat_metrics_and_rotation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ledger = AgentUsageLedger(Path(td), max_rows=100)
            for i in range(115):
                acc = TurnMetricsAccumulator(provider="openai_compat", model="gpt-4.1")
                acc.add_usage({"prompt_tokens": 1000, "completion_tokens": 500}, source="openai", model="gpt-4.1")
                row = ledger.record_turn(acc.finalize(duration_sec=1.2), session_id=f"s{i}")
                if i == 0:
                    self.assertEqual((row["inputTokens"], row["outputTokens"], row["totalTokens"]), (1000, 500, 1500))
                    self.assertGreater(row["costUsd"], 0.0)
            ledger._rotate_if_needed()
            self.assertEqual(len(ledger.list_recent(limit=200)), 100)
            s = ledger.summarize(limit=100)
            self.assertEqual(s["turnCount"], 100)
            self.assertEqual(s["totalTokens"], 150_000)
            self.assertGreater(s["totalCostUsd"], 0.0)

    def test_p1_07_ro_cache_scope_and_mid_batch_invalidation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            orch = AgentOrchestrator.__new__(AgentOrchestrator)
            orch.policy_store = RuntimePolicyStore(Path(td))
            orch._ro_cache = ReadOnlyToolCache()
            ex_a, ex_b = _FakeExecutor(Path(td) / "projA"), _FakeExecutor(Path(td) / "projB")
            ev: list[dict] = []

            async def _run():
                ra = await orch._execute_tool_batch([("c1", "read_file", {"path": "a.lua"})], executor=ex_a, emit=_noop_emit, tool_events=ev)
                rb = await orch._execute_tool_batch([("c2", "read_file", {"path": "a.lua"})], executor=ex_b, emit=_noop_emit, tool_events=ev)
                self.assertEqual((ra[0]["content"], rb[0]["content"]), ("projA:v1", "projB:v1"))
                rseq = await orch._execute_tool_batch(
                    [("s1", "read_file", {"path": "a.lua"}), ("s2", "write_file", {"path": "a.lua", "content": "v2"}), ("s3", "read_file", {"path": "a.lua"})],
                    executor=ex_a, emit=_noop_emit, tool_events=ev,
                )
                self.assertEqual((rseq[0]["content"], rseq[2]["content"]), ("projA:v1", "projA:v2"))
                i1 = await orch._execute_tool_batch([("i1", "read_image", {"path": "x.png"})], executor=ex_a, emit=_noop_emit, tool_events=ev)
                i2 = await orch._execute_tool_batch([("i2", "read_image", {"path": "x.png"})], executor=ex_a, emit=_noop_emit, tool_events=ev)
                self.assertNotEqual(i1[0]["calls"], i2[0]["calls"])

            asyncio.run(_run())

    def test_p1_05_parallel_pruning_and_strict_validation(self) -> None:
        items = [
            {"role": "user", "content": [{"type": "input_text", "text": "hi"}]},
            {"type": "reasoning", "summary": [{"type": "summary_text", "text": "think"}]},
            {"type": "function_call", "call_id": "A", "name": "f1", "arguments": "{}"},
            {"type": "function_call", "call_id": "B", "name": "f2", "arguments": "{}"},
            {"type": "function_call_output", "call_id": "A", "output": "1"},
            {"type": "function_call_output", "call_id": "B", "output": "2"},
            {"role": "user", "content": [{"type": "input_text", "text": "next"}]},
        ]
        pruned = prune_paired_tool_messages(items, protocol="responses", max_messages=4, preserve_head=1)
        ok, err = validate_tool_call_pairs(pruned, protocol="responses")
        self.assertTrue(ok, err)
        bad = [
            {"type": "function_call", "call_id": "A", "name": "f1", "arguments": "{}"},
            {"type": "function_call_output", "call_id": "WRONG", "output": "1"},
        ]
        ok2, _ = validate_tool_call_pairs(bad, protocol="responses")
        self.assertFalse(ok2)

    def test_p1_06_gemini_id_and_responses_reasoning_replay(self) -> None:
        raw = {
            "candidates": [{
                "content": {
                    "role": "model",
                    "parts": [
                        {"functionCall": {"id": "fc_1", "name": "read_file", "args": {"path": "a.lua"}}},
                        {"functionCall": {"id": "fc_2", "name": "read_file", "args": {"path": "b.lua"}}},
                    ],
                }
            }]
        }
        _, calls, _ = m_mod.parse_gemini_response(raw)
        self.assertEqual([c.get("id") for c in calls], ["fc_1", "fc_2"])

    def test_p1_04_model_tiering_and_turn_budget_circuit_breaker(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            orch = AgentOrchestrator.__new__(AgentOrchestrator)
            orch.policy_store = RuntimePolicyStore(Path(td))
            orch.policy_store.save({
                "tiered_routing_enabled": True,
                "fast_model_override": "gpt-4.1-mini",
                "max_tokens_per_turn": 8000,
                "max_steps_per_turn": 4,
            })
            orch._ro_cache = ReadOnlyToolCache()
            ex = _FakeExecutor(Path(td))
            acc = TurnMetricsAccumulator(provider="openai_compat", model="gpt-4.1")
            seen_models: list[str] = []
            call_count = 0

            async def _fake_chat(self_adapter, *, messages, tools=None, timeout=240.0, max_429_retries=1):
                nonlocal call_count
                call_count += 1
                seen_models.append(self_adapter.model)
                return {
                    "model": self_adapter.model,
                    "usage": {"prompt_tokens": 9000, "completion_tokens": 500},
                    "choices": [{
                        "message": {
                            "content": "step1",
                            "tool_calls": [{"id": f"tc_{call_count}", "type": "function", "function": {"name": "read_file", "arguments": "{\"path\": \"a.lua\"}"}}],
                        }
                    }],
                }

            with mock.patch.object(m_mod.OpenAICompatAdapter, "chat", new=_fake_chat):
                asyncio.run(orch._run_openai_loop(
                    api_key="sk-test", base_url="http://127.0.0.1:9", model="gpt-4.1",
                    history=[], enriched_prompt="check", attached_images=[], executor=ex,
                    tool_events=[], emit=_noop_emit, read_only=True, metrics_acc=acc, max_steps=12,
                ))
            self.assertEqual(seen_models, ["gpt-4.1-mini"])
            self.assertEqual(call_count, 1)

    def test_p1_08_cooldown_and_max_429_retries(self) -> None:
        m_mod._KEY_COOLDOWNS.clear()
        bucket = "openai_chat:http://127.0.0.1:9/v1:test-m"
        calls = 0

        class _Resp429:
            status_code = 429
            text = "rate limited"
            headers = {"retry-after": "30"}

        class _FakeClient:
            async def __aenter__(self): return self
            async def __aexit__(self, *a): return False
            async def post(self, *a, **kw):
                nonlocal calls
                calls += 1
                return _Resp429()

        adapter = m_mod.OpenAICompatAdapter(api_key="sk-only-one", base_url="http://127.0.0.1:9/v1", model="test-m")
        with mock.patch.object(m_mod, "create_async_http_client", return_value=_FakeClient()):
            with self.assertRaises(RuntimeError):
                asyncio.run(adapter.chat(messages=[{"role": "user", "content": "hi"}], max_429_retries=2))
        self.assertEqual(calls, 1)
        self.assertEqual(m_mod._select_ordered_keys(bucket, ["sk-only-one"], exclude_cooled=True), [])

    def test_p2_03_git_init_unaffected_after_macos_test(self) -> None:
        from tests.test_macos_packaging import TestMacOSPackaging
        t = TestMacOSPackaging("test_config_darwin_app_data_dir")
        t.test_config_darwin_app_data_dir()
        with tempfile.TemporaryDirectory() as td:
            r = subprocess.run(["git", "init"], cwd=td, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)


    def test_round2_p1_04_to_08_runtime_hardening(self) -> None:
        from gas.agent.orchestrator import AgentOrchestrator
        from gas.agent.runtime_policy import AgentRuntimePolicy
        from gas.agent.telemetry import TurnMetricsAccumulator
        from gas.agent import models as m_mod

        from gas.agent.runtime_policy import ReadOnlyToolCache
        orch = AgentOrchestrator.__new__(AgentOrchestrator)
        orch._ro_cache = ReadOnlyToolCache()
        class _PStore:
            def load(self): return AgentRuntimePolicy()
        orch.policy_store = _PStore()
        class _Exec:
            def __init__(self, root: str, val: str):
                self.project_root, self.val, self.calls = root, val, 0
            async def execute(self, name, args):
                self.calls += 1
                return {"ok": True, "content": self.val}
        async def _emit(_ev): pass
        ex1, ex2 = _Exec("/same/proj", "v1"), _Exec("/same/proj", "v2")
        r1a = asyncio.run(orch._execute_tool_batch([("c1", "read_file", {"path": "a.lua"})], executor=ex1, emit=_emit, tool_events=[]))
        r1b = asyncio.run(orch._execute_tool_batch([("c2", "read_file", {"path": "a.lua"})], executor=ex1, emit=_emit, tool_events=[]))
        r2 = asyncio.run(orch._execute_tool_batch([("c3", "read_file", {"path": "a.lua"})], executor=ex2, emit=_emit, tool_events=[]))
        self.assertEqual([r1a[0]["content"], r1b[0]["content"], ex1.calls], ["v1", "v1", 1])
        self.assertEqual([r2[0]["content"], ex2.calls], ["v2", 1])

        pol = AgentRuntimePolicy(max_steps_per_turn=4, max_tokens_per_turn=8000, keep_recent_messages=2, tool_output_fold_chars=200, tool_output_preview_chars=80)
        self.assertFalse(pol.check_turn_budget(1, 8000)[0])
        self.assertTrue(pol.check_turn_budget(1, 7999)[0])
        self.assertEqual(m_mod._mark_key_cooldown("test_r2_300", "sk-r2-300", 429, "300"), 300.0)

        big = "X" * 400
        cases = [
            ("openai", [{"role": "tool", "content": big}, {"role": "assistant", "content": "a"}, {"role": "tool", "content": big}], lambda x: x[0]["content"]),
            ("responses", [{"type": "function_call_output", "output": big}, {"type": "message"}, {"type": "function_call_output", "output": big}], lambda x: x[0]["output"]),
            ("anthropic", [{"role": "user", "content": [{"type": "tool_result", "content": big}]}, {"role": "assistant", "content": []}, {"role": "user", "content": [{"type": "tool_result", "content": big}]}], lambda x: x[0]["content"][0]["content"]),
            ("gemini", [{"role": "user", "parts": [{"functionResponse": {"name": "t", "response": {"result": big}}}]}, {"role": "model", "parts": []}, {"role": "user", "parts": [{"functionResponse": {"name": "t", "response": {"result": big}}}]}], lambda x: str(x[0]["parts"][0]["functionResponse"]["response"])),
        ]
        for proto, items, get_out in cases:
            orch._fold_old_tool_outputs(items, protocol=proto, start_idx=0, keep_recent=2, fold_chars=200, preview_chars=80)
            self.assertLess(len(get_out(items)), 200, proto)

        a = TurnMetricsAccumulator(provider="openai", model="gpt-4.1")
        a.add_usage({"prompt_tokens": 10000, "completion_tokens": 1000}, source="openai", model="gpt-4.1")
        a.add_usage({"prompt_tokens": 10000, "completion_tokens": 1000}, source="openai", model="gpt-4.1-mini")
        b = TurnMetricsAccumulator(provider="openai", model="gpt-4.1-mini")
        b.add_usage({"prompt_tokens": 10000, "completion_tokens": 1000}, source="openai", model="gpt-4.1-mini")
        b.add_usage({"prompt_tokens": 10000, "completion_tokens": 1000}, source="openai", model="gpt-4.1")
        self.assertAlmostEqual(a.finalize()["costUsd"], 0.0336, places=6)
        self.assertAlmostEqual(b.finalize()["costUsd"], 0.0336, places=6)


if __name__ == "__main__":
    unittest.main()
