"""Protocol invariant & runtime policy regression tests (Batch 2)."""
from __future__ import annotations
import tempfile, unittest
from pathlib import Path

from gas.agent.runtime_policy import (
    AgentRuntimePolicy, ReadOnlyToolCache, RuntimePolicyStore,
    prune_paired_tool_messages, validate_tool_call_pairs,
)
from gas.agent.telemetry import AgentUsageLedger


class TestRuntimePolicyAndInvariants(unittest.TestCase):
    def test_policy_hard_clamps_and_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = RuntimePolicyStore(Path(tmp))
            pol = store.save({
                "max_429_retries": 999,
                "base_backoff_sec": 0.0,
                "max_backoff_sec": 999.0,
                "max_steps_per_turn": 500,
                "max_tokens_per_turn": 99_999_999,
                "keep_recent_messages": 0,
                "fast_model_override": "gemini-2.5-flash",
            })
            self.assertEqual(pol.max_429_retries, 6)
            self.assertEqual(pol.base_backoff_sec, 0.5)
            self.assertEqual(pol.max_backoff_sec, 60.0)
            self.assertEqual(pol.max_steps_per_turn, 500)
            self.assertEqual(pol.max_tokens_per_turn, 99_999_999)
            self.assertEqual(pol.keep_recent_messages, 2)
            loaded = store.load()
            self.assertEqual(loaded.fast_model_override, "gemini-2.5-flash")

    def test_tiered_routing_backoff_and_circuit_breaker(self) -> None:
        pol = AgentRuntimePolicy(
            tiered_routing_enabled=True,
            fast_model_override="gemini-2.5-flash",
            strong_model_override="gemini-2.5-pro",
            base_backoff_sec=1.5, max_backoff_sec=10.0,
            max_steps_per_turn=10, max_tokens_per_turn=50_000,
        ).clamp()
        self.assertEqual(pol.resolve_model("default", read_only=True), "gemini-2.5-flash")
        self.assertEqual(pol.resolve_model("default", micro_fast=True), "gemini-2.5-flash")
        self.assertEqual(pol.resolve_model("default", read_only=False), "gemini-2.5-pro")
        self.assertEqual(pol.compute_backoff_delay(0, is_rate_limit=True), 1.5)
        self.assertEqual(pol.compute_backoff_delay(1, is_rate_limit=True), 3.0)
        self.assertEqual(pol.compute_backoff_delay(10, is_rate_limit=True), 10.0)
        self.assertTrue(pol.check_turn_budget(5, 10_000)[0])
        self.assertFalse(pol.check_turn_budget(11, 10_000)[0])
        self.assertFalse(pol.check_turn_budget(5, 60_000)[0])

    def test_atomic_paired_tool_pruning_all_protocols(self) -> None:
        oai = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "u1"},
            {"role": "assistant", "tool_calls": [{"id": "c1"}, {"id": "c2"}]},
            {"role": "tool", "tool_call_id": "c1", "content": "r1"},
            {"role": "tool", "tool_call_id": "c2", "content": "r2"},
            {"role": "assistant", "content": "a1"},
            {"role": "user", "content": "u2"},
        ]
        pruned = prune_paired_tool_messages(oai, protocol="openai", max_messages=4, preserve_head=1)
        self.assertTrue(validate_tool_call_pairs(pruned, protocol="openai")[0])
        self.assertEqual(pruned[0]["role"], "system")
        self.assertFalse(validate_tool_call_pairs([{"role": "tool", "content": "orphan"}], protocol="openai")[0])

        ant = [
            {"role": "user", "content": "u1"},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "t1"}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]},
            {"role": "assistant", "content": "done"},
            {"role": "user", "content": "u2"},
        ]
        p_ant = prune_paired_tool_messages(ant, protocol="anthropic", max_messages=3)
        self.assertTrue(validate_tool_call_pairs(p_ant, protocol="anthropic")[0])
        self.assertFalse(validate_tool_call_pairs([ant[1], ant[3]], protocol="anthropic")[0])

        gem = [
            {"role": "user", "parts": [{"text": "u1"}]},
            {"role": "model", "parts": [{"functionCall": {"name": "read"}}]},
            {"role": "user", "parts": [{"functionResponse": {"name": "read", "response": {}}}]},
            {"role": "model", "parts": [{"text": "done"}]},
        ]
        p_gem = prune_paired_tool_messages(gem, protocol="gemini", max_messages=3)
        self.assertTrue(validate_tool_call_pairs(p_gem, protocol="gemini")[0])
        self.assertFalse(validate_tool_call_pairs([gem[2]], protocol="gemini")[0])

        resp = [
            {"type": "function_call", "call_id": "1"},
            {"type": "function_call_output", "call_id": "1", "output": "ok"},
            {"role": "assistant", "content": "final"},
        ]
        p_resp = prune_paired_tool_messages(resp, protocol="responses", max_messages=2)
        self.assertTrue(validate_tool_call_pairs(p_resp, protocol="responses")[0])

    def test_read_only_cache_and_usage_ledger(self) -> None:
        cache = ReadOnlyToolCache()
        self.assertIsNone(cache.get("read_file", {"path": "a.py"}, ttl_sec=30.0))
        cache.put("read_file", {"path": "a.py"}, {"ok": True, "text": "hello"})
        hit = cache.get("read_file", {"path": "a.py"}, ttl_sec=30.0)
        self.assertEqual(hit["text"], "hello")
        cache.invalidate_all()
        self.assertIsNone(cache.get("read_file", {"path": "a.py"}, ttl_sec=30.0))
        self.assertEqual(cache.pop_turn_stats(), {"hits": 1, "misses": 2})

        with tempfile.TemporaryDirectory() as tmp:
            ledger = AgentUsageLedger(Path(tmp))
            ledger.record_turn(
                {"provider": "gemini", "model": "gemini-2.5-flash", "durationSec": 1.2,
                 "usage": {"inputTokens": 1000, "outputTokens": 200, "totalTokens": 1200},
                 "cost": {"totalUsd": 0.0012}},
                session_id="s1", tool_calls=3, cache_hits=2, cache_misses=1,
            )
            ledger.record_turn(
                {"provider": "gemini", "model": "gemini-2.5-pro", "durationSec": 2.8,
                 "usage": {"inputTokens": 2000, "outputTokens": 800, "totalTokens": 2800},
                 "cost": {"totalUsd": 0.0088}},
                session_id="s1", tool_calls=4, cache_hits=1, cache_misses=1, retries=1,
            )
            summary = ledger.summarize(limit=50)
            self.assertEqual(summary["turnCount"], 2)
            self.assertEqual(summary["totalTokens"], 4000)
            self.assertAlmostEqual(summary["avgDurationSec"], 2.0, places=3)
            self.assertAlmostEqual(summary["cacheHitRate"], 0.6, places=3)
            self.assertEqual(summary["totalRetries"], 1)
            self.assertIn("gemini-2.5-flash", summary["byModel"])


if __name__ == "__main__":
    unittest.main()
