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
        from gas.config import ConfigStore
        from gas.db import StudioDB

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            proj_a = td_p / "projA"
            proj_b = td_p / "projB"
            proj_a.mkdir()
            proj_b.mkdir()
            (proj_a / "a.lua").write_text("v1", encoding="utf-8")
            (proj_b / "a.lua").write_text("other", encoding="utf-8")

            orch = AgentOrchestrator.__new__(AgentOrchestrator)
            self.assertFalse(hasattr(orch, "_execute_tool_batch"))
            orch._ro_cache = ReadOnlyToolCache()

            # ReadOnlyToolCache isolates scopes and invalidates cleanly on mutation.
            orch._ro_cache.put("read_file", {"path": "a.lua"}, {"ok": True, "content": "projA:v1"}, scope=str(proj_a))
            orch._ro_cache.put("read_file", {"path": "a.lua"}, {"ok": True, "content": "projB:v1"}, scope=str(proj_b))
            self.assertEqual(orch._ro_cache.get("read_file", {"path": "a.lua"}, ttl_sec=30.0, scope=str(proj_a))["content"], "projA:v1")
            self.assertEqual(orch._ro_cache.get("read_file", {"path": "a.lua"}, ttl_sec=30.0, scope=str(proj_b))["content"], "projB:v1")
            orch._ro_cache.invalidate_all()
            self.assertIsNone(orch._ro_cache.get("read_file", {"path": "a.lua"}, ttl_sec=30.0, scope=str(proj_a)))

            # Real runtime loop guarantees fresh read-after-write coherence & cross-project isolation.
            data_dir = td_p / "data"
            data_dir.mkdir()
            cfg = ConfigStore(data_dir / "config.json")
            cfg.save(
                {
                    "activeProjectId": "pA",
                    "projects": [
                        {"id": "pA", "name": "PA", "root": str(proj_a), "kind": "roblox"},
                        {"id": "pB", "name": "PB", "root": str(proj_b), "kind": "roblox"},
                    ],
                    "engine": {"provider": "openai_compat", "openaiApiKey": "k", "openaiBaseUrl": "http://127.0.0.1:9/v1", "model": "gpt-4.1", "openaiModel": "gpt-4.1"},
                    "ui": {"theme": "dark", "splitRatio": 0.34},
                }
            )
            db = StudioDB(data_dir / "studio.db")
            sess_a = db.create_session("pA", "raw-coherence")
            agent = AgentOrchestrator(cfg, db, None)  # type: ignore[arg-type]
            seen_reads: list[str] = []
            step = {"n": 0}
            read_ver = {"v": ""}

            async def _fake_chat(self_adapter, *, messages, tools=None, timeout=240.0, max_429_retries=0):
                step["n"] += 1
                payload = json.loads(messages[-1]["content"])
                if payload.get("results"):
                    last = payload["results"][-1]
                    if last.get("tool") == "project.read":
                        seen_reads.append(str(last.get("content", "")))
                        read_ver["v"] = str(last.get("version", ""))
                if step["n"] == 1:
                    d = {"kind": "observe", "tool": "project.read", "args": {"path": "a.lua"}}
                elif step["n"] == 2:
                    d = {"kind": "call", "tool": "project.patch", "args": {"path": "a.lua", "baseVersion": read_ver["v"], "oldText": "v1", "newText": "v2"}}
                elif step["n"] == 3:
                    d = {"kind": "observe", "tool": "project.read", "args": {"path": "a.lua"}}
                else:
                    d = {"kind": "finish", "message": "updated"}
                return {"model": self_adapter.model, "choices": [{"message": {"content": json.dumps(d)}}]}

            with mock.patch.object(m_mod.OpenAICompatAdapter, "chat", new=_fake_chat):
                res = asyncio.run(
                    agent.run_turn(
                        session_id=sess_a["id"],
                        user_text="读取并修改脚本文件 a.lua，把 v1 改成 v2",
                        request_id="req_raw_coherence",
                        allow_studio=False,
                    )
                )
            self.assertTrue(res["ok"], res)
            self.assertEqual(seen_reads, ["v1", "v2"])
            self.assertEqual((proj_b / "a.lua").read_text(encoding="utf-8"), "other")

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
        from gas.config import ConfigStore
        from gas.db import StudioDB

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            self.assertFalse(hasattr(AgentOrchestrator, "_run_openai_loop"))

            cfg = ConfigStore(td_p / "config.json")
            cfg.save(
                {
                    "activeProjectId": "p1",
                    "projects": [{"id": "p1", "name": "P1", "root": str(td_p), "kind": "roblox"}],
                    "engine": {"provider": "openai_compat", "openaiApiKey": "sk-test", "openaiBaseUrl": "http://127.0.0.1:9/v1", "model": "gpt-4.1", "openaiModel": "gpt-4.1"},
                    "ui": {"theme": "dark", "splitRatio": 0.34},
                }
            )
            db = StudioDB(td_p / "studio.db")
            sess = db.create_session("p1", "budget-test")
            orch = AgentOrchestrator(cfg, db, None)  # type: ignore[arg-type]
            orch.policy_store.save({
                "tiered_routing_enabled": True,
                "fast_model_override": "gpt-4.1-mini",
                "max_tokens_per_turn": 8000,
                "max_steps_per_turn": 4,
            })
            # Policy helper retains resolve_model contract, while runtime loop stays strictly pinned.
            self.assertEqual(orch.policy_store.load().resolve_model("gpt-4.1", read_only=True), "gpt-4.1-mini")

            seen_models: list[str] = []
            call_count = 0

            async def _fake_chat(self_adapter, *, messages, tools=None, timeout=240.0, max_429_retries=0):
                nonlocal call_count
                call_count += 1
                seen_models.append(self_adapter.model)
                return {
                    "model": self_adapter.model,
                    "usage": {"prompt_tokens": 7500, "completion_tokens": 500},  # exact 8000 == max_tokens_per_turn
                    "choices": [{
                        "message": {
                            "content": json.dumps({"kind": "observe", "tool": "skills.search", "args": {"query": "tree"}}),
                        }
                    }],
                }

            with mock.patch.object(m_mod.OpenAICompatAdapter, "chat", new=_fake_chat):
                res = asyncio.run(
                    orch.run_turn(
                        session_id=sess["id"],
                        user_text="只读检查树",
                        mode="ask",
                        request_id="req_budget_exact",
                        allow_studio=False,
                    )
                )
            # Runtime MUST stay pinned to user-selected model (never silently downgrade) and halt at exact budget.
            self.assertEqual(seen_models, ["gpt-4.1"])
            self.assertEqual(call_count, 1)
            # P1-04: budget stop is a system message, never masquerading as assistant reply.
            self.assertEqual(res["reply"], "")
            self.assertIsNone(res["assistantMessage"])
            self.assertEqual(res["systemMessage"]["role"], "system")
            self.assertIn("预算", res["error"])
            self.assertIn("预算", res["systemMessage"]["content"])

            # Verify cancellation and timeout are reported honestly with zero mutations.
            sess_c = db.create_session("p1", "cancel-test")
            with mock.patch.object(m_mod.OpenAICompatAdapter, "chat", new=mock.AsyncMock(side_effect=asyncio.CancelledError())):
                rc = asyncio.run(orch.run_turn(session_id=sess_c["id"], user_text="只读检查", mode="ask", request_id="req_cancel", allow_studio=False))
            self.assertEqual(rc["status"], "cancelled")
            self.assertFalse(rc["mutated"])

            sess_t = db.create_session("p1", "timeout-test")
            with mock.patch.object(m_mod.OpenAICompatAdapter, "chat", new=mock.AsyncMock(side_effect=TimeoutError())):
                rt = asyncio.run(orch.run_turn(session_id=sess_t["id"], user_text="只读检查", mode="ask", request_id="req_timeout", allow_studio=False))
            self.assertEqual(rt["status"], "blocked")
            self.assertIn("超时", rt["error"])
            self.assertFalse(rt["mutated"])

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
        import os
        from tests.test_macos_packaging import TestMacOSPackaging

        before_git_keys = {k: v for k, v in os.environ.items() if k.startswith("GIT_CONFIG_")}
        t = TestMacOSPackaging("test_config_darwin_app_data_dir")
        t.test_config_darwin_app_data_dir()
        after_git_keys = {k: v for k, v in os.environ.items() if k.startswith("GIT_CONFIG_")}
        self.assertEqual(
            after_git_keys,
            before_git_keys,
            "test_config_darwin_app_data_dir must not leak GIT_CONFIG_* env vars",
        )
        clean_env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_CONFIG_")}
        with tempfile.TemporaryDirectory() as td:
            r = subprocess.run(["git", "init"], cwd=td, env=clean_env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)


    def test_round2_p1_04_to_08_runtime_hardening(self) -> None:
        from gas.agent.orchestrator import AgentOrchestrator
        from gas.agent.runtime_policy import AgentRuntimePolicy, ReadOnlyToolCache
        from gas.agent.telemetry import TurnMetricsAccumulator
        from gas.agent import models as m_mod

        orch = AgentOrchestrator.__new__(AgentOrchestrator)
        self.assertFalse(hasattr(orch, "_execute_tool_batch"))
        self.assertFalse(hasattr(orch, "_fold_old_tool_outputs"))

        ro_cache = ReadOnlyToolCache()
        ro_cache.put("read_file", {"path": "a.lua"}, {"ok": True, "content": "v1"}, scope="/same/proj:ex1")
        ro_cache.put("read_file", {"path": "a.lua"}, {"ok": True, "content": "v2"}, scope="/same/proj:ex2")
        self.assertEqual(ro_cache.get("read_file", {"path": "a.lua"}, ttl_sec=30.0, scope="/same/proj:ex1")["content"], "v1")
        self.assertEqual(ro_cache.get("read_file", {"path": "a.lua"}, ttl_sec=30.0, scope="/same/proj:ex2")["content"], "v2")

        pol = AgentRuntimePolicy(max_steps_per_turn=4, max_tokens_per_turn=8000, keep_recent_messages=2, tool_output_fold_chars=200, tool_output_preview_chars=80)
        self.assertFalse(pol.check_turn_budget(1, 8000)[0])
        self.assertTrue(pol.check_turn_budget(1, 7999)[0])
        self.assertEqual(m_mod._mark_key_cooldown("test_r2_300", "sk-r2-300", 429, "300"), 300.0)

        # Verify paired tool message pruning/validation holds across all 4 protocols.
        proto_cases = [
            ("openai", [
                {"role": "user", "content": "hi"},
                {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "f", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "c1", "content": "r1"},
                {"role": "user", "content": "next"},
            ]),
            ("responses", [
                {"role": "user", "content": [{"type": "input_text", "text": "hi"}]},
                {"type": "function_call", "call_id": "c1", "name": "f", "arguments": "{}"},
                {"type": "function_call_output", "call_id": "c1", "output": "r1"},
                {"role": "user", "content": [{"type": "input_text", "text": "next"}]},
            ]),
            ("anthropic", [
                {"role": "user", "content": "hi"},
                {"role": "assistant", "content": [{"type": "tool_use", "id": "c1", "name": "f", "input": {}}]},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "c1", "content": "r1"}]},
                {"role": "user", "content": "next"},
            ]),
            ("gemini", [
                {"role": "user", "parts": [{"text": "hi"}]},
                {"role": "model", "parts": [{"functionCall": {"id": "c1", "name": "f", "args": {}}}]},
                {"role": "user", "parts": [{"functionResponse": {"id": "c1", "name": "f", "response": {"result": "r1"}}}]},
                {"role": "user", "parts": [{"text": "next"}]},
            ]),
        ]
        for proto, items in proto_cases:
            pruned = prune_paired_tool_messages(items, protocol=proto, max_messages=3, preserve_head=1)
            ok, err = validate_tool_call_pairs(pruned, protocol=proto)
            self.assertTrue(ok, f"{proto}: {err}")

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
