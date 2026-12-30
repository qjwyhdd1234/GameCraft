"""Offline regressions for Wave 2 context compaction and planner isolation."""

import asyncio
from collections import OrderedDict
import copy
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from gas.agent import models
from gas.agent.runtime import context_budget, loop, planner_pool as pool, turn_transport as tt, vfx_entities
from gas.agent.runtime.providers import Provider
from gas.agent.runtime_policy import AgentRuntimePolicy
from gas.engines.asset_vfx_workbench import VfxWorkbenchManager


class _Process:
    """No OS process. Record any attempt to use loop-bound pipes or waiters."""

    def __init__(self, pid=None):
        self.pid = pid
        self.returncode = None
        self.stdin = SimpleNamespace(close=Mock())
        self.wait_loops = []

    def kill(self):
        self.returncode = -9

    async def wait(self):
        self.wait_loops.append(asyncio.get_running_loop())
        self.returncode = self.returncode or 0
        return self.returncode


class TurnTransportCleanup(unittest.IsolatedAsyncioTestCase):
    async def test_kill_tree_before_closing_parent_stdin(self):
        system = Path.cwd() / "fake-system"
        for platform in ("nt", "posix"):
            with self.subTest(platform=platform):
                turn = tt.TurnTransport("p", "s")
                turn.process = proc = _Process(12345)
                calls = []

                def kill(*args, **kwargs):
                    calls.append((args, proc.stdin.close.called))
                    proc.kill()
                    return subprocess.CompletedProcess(args, 0)

                fake_os = SimpleNamespace(name=platform, killpg=kill, getpid=lambda: 1,
                                          environ={"SystemRoot": str(system)})
                with (patch.object(tt, "os", fake_os), patch.object(subprocess, "run", kill),
                      patch.object(signal, "SIGKILL", 9, create=True)):
                    await turn.close()
                    await turn.close()
                expected = (([str(system / "System32/taskkill.exe"), "/F", "/T", "/PID", "12345"],)
                            if platform == "nt" else (12345, 9))
                self.assertEqual(calls, [(expected, False)])
                self.assertEqual(proc.wait_loops, [asyncio.get_running_loop()])

    async def test_failed_taskkill_falls_back_to_process_kill(self):
        turn = tt.TurnTransport("p", "s")
        turn.process = proc = _Process(12345)
        turn.process_job = job = Mock()
        job.close.return_value = False
        fake_os = SimpleNamespace(name="nt", getpid=lambda: 1, environ={"SystemRoot": str(Path.cwd())})
        with (patch.object(tt, "os", fake_os),
              patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 1)) as launch):
            await turn.close()
        job.close.assert_called_once_with()
        self.assertFalse(launch.call_args.kwargs["shell"])
        self.assertLessEqual(launch.call_args.kwargs["timeout"], 2)
        self.assertEqual(proc.returncode, -9)

    def test_relative_system_root_never_uses_path_search(self):
        proc = _Process(12345)
        fake_os = SimpleNamespace(name="nt", getpid=lambda: 1, environ={"SystemRoot": "relative"})
        with patch.object(tt, "os", fake_os), patch.object(subprocess, "run") as launch:
            tt.terminate_process_tree(proc)
        launch.assert_not_called()
        self.assertEqual(proc.returncode, -9)

    async def test_take_over_preserves_reader_until_new_owner_closes(self):
        parked = tt.TurnTransport("p", "s")
        parked.process = _Process()
        parked.process_job = job = Mock()
        job.close.return_value = True
        parked.stderr_task = reader = asyncio.create_task(asyncio.Event().wait())
        parked.stderr_chunks = chunks = [bytearray(b"first")]
        turn = tt.TurnTransport("p", "s")
        turn.take_over(parked)
        await parked.close()
        job.close.assert_not_called()
        self.assertIsNone(parked.process_job)
        self.assertIs(turn.process_job, job)
        self.assertIsNone(parked.stderr_task)
        self.assertEqual(parked.stderr_chunks, [])
        self.assertIs(turn.stderr_task, reader)
        self.assertIs(turn.stderr_chunks, chunks)
        self.assertFalse(reader.done())
        with patch.object(tt, "_PIPE_EOF_TIMEOUT_SEC", 0.01):
            await asyncio.wait_for(turn.close(), 2)
        await turn.close()
        job.close.assert_called_once_with()
        self.assertIsNone(turn.process_job)
        self.assertTrue(reader.cancelled())
        self.assertIsNone(turn.stderr_task)
        self.assertEqual(turn.stderr_chunks, [])

    async def test_wait_precedes_pipe_eof_and_directory_cleanup(self):
        turn = tt.TurnTransport("p", "s")
        turn.process = proc = _Process()
        turn.process_job = job = Mock()
        job.close.return_value = True
        proc.stdout = asyncio.StreamReader()
        proc.stderr = asyncio.StreamReader()
        proc.stdout.feed_data(b"trailing output")
        turn.stderr_task = reader = asyncio.create_task(proc.stderr.read())
        cleanup = []
        turn.folder = SimpleNamespace(cleanup=lambda: cleanup.append(
            (proc.stdout.at_eof(), proc.stderr.at_eof(), reader.done())))

        async def wait():
            proc.returncode = 1
            loop = asyncio.get_running_loop()
            loop.call_soon(proc.stderr.feed_eof)
            loop.call_soon(proc.stdout.feed_eof)
            return proc.returncode

        proc.wait = wait
        with patch.object(tt, "terminate_process_tree") as fallback:
            await turn.close()
        fallback.assert_not_called()
        job.close.assert_called_once_with()
        self.assertEqual(cleanup, [(True, True, True)])
        self.assertEqual(reader.result(), b"")

    async def test_job_closes_even_after_launcher_exits_and_pipe_never_reaches_eof(self):
        turn = tt.TurnTransport("p", "s")
        turn.process = proc = _Process()
        proc.returncode = 1
        proc.stdout = asyncio.StreamReader()
        proc._transport = Mock()
        turn.process_job = job = Mock()
        job.close.return_value = True
        with patch.object(tt, "_PIPE_EOF_TIMEOUT_SEC", 0.01):
            await asyncio.wait_for(turn.close(), 2)
        job.close.assert_called_once_with()
        proc._transport.close.assert_called_once_with()


class PlannerPoolLoops(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, GAMECRAFT_WARM_CLI_POOL="1"))
        self.enterContext(patch.object(tt, "_credentials", return_value=()))
        self.enterContext(patch.object(pool, "_idle", OrderedDict()))
        self.enterContext(patch.object(pool, "_active", {}))
        self.enterContext(patch.object(pool, "MAX_WARM_PLANNERS", 1))
        self.a, self.b = asyncio.new_event_loop(), asyncio.new_event_loop()
        for loop in (self.a, self.b):
            self.addCleanup(self._shutdown, loop)

    @staticmethod
    def _shutdown(loop):
        if not loop.is_closed():
            try:
                loop.run_until_complete(pool.shutdown())
            finally:
                loop.close()

    @staticmethod
    async def _park(name):
        provider = Provider({}, "cli_agy", "sample", "")
        provider.begin_turn(name, name)
        provider.configure_pool(project_binding="root", mode="agent", read_only=False, preview_only=False)
        turn = provider._turn
        await turn.prepare("sys", '{"tools":{}}', provider.binding)
        turn.terminal = True
        turn.process = proc = _Process()
        provider.settle("completed")
        await provider.end_turn()
        return turn, proc

    def test_lru_and_shutdown_leave_other_open_loop_usable(self):
        _, first = self.a.run_until_complete(self._park("a"))
        _, second = self.b.run_until_complete(self._park("b"))
        _, third = self.b.run_until_complete(self._park("c"))
        self.assertEqual(second.wait_loops, [self.b])
        self.assertIsNone(third.returncode)
        self.b.run_until_complete(pool.shutdown())
        self.assertEqual(third.wait_loops, [self.b])
        self.assertIsNone(first.returncode)
        self.a.run_until_complete(pool.invalidate(session_id="a"))
        self.assertEqual(first.wait_loops, [self.a])

    def test_duplicate_release_in_other_loop_cannot_close_parked_planner(self):
        turn, proc = self.a.run_until_complete(self._park("a"))
        self.b.run_until_complete(pool.release(turn, False))
        self.assertIsNone(proc.returncode)
        self.a.run_until_complete(pool.shutdown())
        self.assertEqual(proc.wait_loops, [self.a])

    def test_closed_loop_lease_reaped_without_touching_async_handles(self):
        turn, proc = self.a.run_until_complete(self._park("a"))
        turn.process_job = job = Mock()
        job.close.side_effect = OSError("job unavailable")
        turn.stderr_task = self.a.create_future()
        turn.stderr_chunks = [bytearray(b"old")]
        turn.folder = folder = Mock()
        self.a.close()
        self.b.run_until_complete(pool.shutdown())
        job.close.assert_called_once_with()
        self.assertIsNone(turn.process_job)
        self.assertEqual(proc.returncode, -9)
        self.assertEqual(proc.wait_loops, [])
        proc.stdin.close.assert_not_called()
        folder.cleanup.assert_called_once()
        self.assertIsNone(turn.stderr_task)
        self.assertEqual(turn.stderr_chunks, [])
        self.assertFalse(pool._idle)

    def test_unpooled_close_leaves_live_foreign_reader_to_its_owner(self):
        turn = tt.TurnTransport("p", "s")
        turn.process = proc = _Process()
        turn.stderr_task = reader = self.a.create_future()
        self.b.run_until_complete(turn.close())
        self.assertFalse(reader.done())
        self.assertIsNone(proc.returncode)
        self.a.close()
        self.b.run_until_complete(turn.close())
        self.assertEqual(proc.returncode, -9)
        self.assertEqual(proc.wait_loops, [])
        self.assertIsNone(turn.stderr_task)


class ProviderCancellation(unittest.IsolatedAsyncioTestCase):
    async def test_inflight_cli_and_http_stop_and_finish_cleanup_before_return(self):
        for provider_id, target, method, kind in (
            ("cli_codex", models, "run_local_cli_turn", "cli"),
            ("openai_compat", models.OpenAICompatAdapter, "chat", "api"),
        ):
            with self.subTest(provider=provider_id):
                event, cleaned = asyncio.Event(), asyncio.Event()

                async def blocked(*args, **kwargs):
                    try:
                        event.set()
                        await asyncio.Event().wait()
                    finally:
                        await asyncio.sleep(0)
                        cleaned.set()

                provider = Provider({"openaiApiKey": "offline"}, provider_id, "sample", "")
                with patch.object(target, method, blocked), self.assertRaises(asyncio.CancelledError) as caught:
                    async with asyncio.timeout(2):
                        await provider.ask("sys", "question", cancel_event=event)
                self.assertTrue(cleaned.is_set())
                self.assertEqual(caught.exception.request_measurement["adapterKind"], kind)
                self.assertEqual(caught.exception.visual_receipt["provider"], provider_id)

    async def test_success_reaps_cancel_waiter(self):
        event = asyncio.Event()
        provider = Provider({"openaiApiKey": "offline"}, "openai_compat", "sample", "")
        before = asyncio.all_tasks()
        response = {"choices": [{"message": {"content": "ok"}}]}
        with patch.object(models.OpenAICompatAdapter, "chat", return_value=response):
            result = await provider.ask("sys", "question", cancel_event=event)
        self.assertEqual(result["text"], "ok")
        self.assertFalse(asyncio.all_tasks() - before)

    async def test_caller_cancellation_reaps_request_and_event_waiter(self):
        started, stopped = asyncio.Event(), asyncio.Event()

        async def blocked(**kwargs):
            try:
                started.set()
                await asyncio.Event().wait()
            finally:
                stopped.set()

        provider = Provider({"openaiApiKey": "offline"}, "openai_compat", "sample", "")
        before = asyncio.all_tasks()
        with patch.object(models.OpenAICompatAdapter, "chat", side_effect=blocked):
            ask = asyncio.create_task(provider.ask("sys", "question", cancel_event=asyncio.Event()))
            await asyncio.wait_for(started.wait(), 2)
            ask.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await ask
        self.assertTrue(stopped.is_set())
        self.assertFalse(asyncio.all_tasks() - before)

    async def test_cancel_during_planner_checkout_prevents_launch(self):
        provider = Provider({}, "cli_agy", "sample", "")
        provider.begin_turn("p", "s")
        self.addAsyncCleanup(provider.end_turn)
        event = asyncio.Event()

        async def prepare(system, prompt, *args, **kwargs):
            # A pending stop callback runs just before the newly scheduled request.
            asyncio.get_running_loop().call_soon(event.set)
            return system, prompt, True

        with (patch.object(provider._turn, "prepare", prepare),
              patch.object(models, "run_local_cli_turn") as launch):
            with self.assertRaises(asyncio.CancelledError):
                await provider.ask("sys", "question", cancel_event=event)
            launch.assert_not_called()


class VfxPresetScope(unittest.IsolatedAsyncioTestCase):
    async def test_only_owner_and_shared_presets_reach_studio_preflight(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        manager = VfxWorkbenchManager(root)
        manager.create_vfx_preset(name="Owner secret", vfx_id="private", project_id="owner",
                                  layers=[{"type": "particle", "params": {"rate": 10}}])
        for pid, preset_id, allowed in (
            ("other", "private", False), (None, "private", False),
            ("owner", "private", True), ("other", "wind_lantern_flame", True),
        ):
            with self.subTest(pid=pid, preset=preset_id):
                # The disconnected bridge stops allowed reads before any real Studio write.
                bridge = SimpleNamespace(list_studios=AsyncMock(return_value=[]))
                ctx = {"dataDir": root, "studioId": "studio", "projectId": pid}
                result = await vfx_entities.invoke(
                    SimpleNamespace(studio_bridge=bridge), "vfx.attach",
                    {"targetObjectId": "lamp", "vfxId": preset_id}, ctx,
                )
                self.assertFalse(result["mutated"])
                self.assertFalse(result["ok"])
                if allowed:
                    self.assertEqual(result["code"], "studio_unavailable")
                else:
                    bridge.list_studios.assert_not_awaited()
                    self.assertNotIn("Owner secret", str(result))


class Wave2ContextBudgetTests(unittest.TestCase):
    def test_compaction_preserves_fragment_envelope_and_entry_provenance(self):
        provenance = {
            "id": "m1", "memoryId": "m1", "source": "host_receipt", "scope": "project",
            "version": 4, "revision": "r3", "authority": "candidate", "state": "unknown",
            "freshness": "stale", "canTreatAsFact": False, "invalidationReason": "revision_unknown",
        }
        fragment = {
            "state": "ok", "refs": [{"memoryId": "m2", "state": "stale"}],
            "memoryEpoch": 7, "dependencyVersions": {"sourceRevision": "r4"},
            "entries": [{**provenance, "title": "Keep tower", "excerpt": "start" + "中" * 2400 + "end"}],
            "omitted": 2, "encodedSize": 3000, "estimatedTokens": 2600,
        }
        original = copy.deepcopy(fragment)
        result = context_budget.enforce_context_budget(
            {"user": "continue", "memoryFragment": fragment}, window_tokens=11_040, enabled=True,
        )
        self.assertEqual(fragment, original)
        self.assertIsNone(result["budget"]["budgetDeficit"])
        projected = result["payload"]["memoryFragment"]
        for key in ("state", "refs", "memoryEpoch", "dependencyVersions", "omitted"):
            self.assertEqual(projected[key], original[key])
        self.assertEqual(len(projected["entries"]), 1)
        entry = projected["entries"][0]
        for key, value in provenance.items():
            self.assertEqual(entry[key], value)
        self.assertTrue(entry["excerpt"].startswith("start"))
        self.assertTrue(entry["excerpt"].endswith("end"))
        self.assertLess(len(entry["excerpt"]), 2400)
        self.assertTrue(projected["trimmedForBudget"])
        self.assertEqual(projected["encodedSize"], len(json.dumps(projected, ensure_ascii=False, separators=(",", ":"))))
        self.assertLess(projected["estimatedTokens"], 800)

    def test_overflow_drops_lower_priority_entries_and_counts_omissions(self):
        fragment = {
            "state": "ok", "refs": [], "memoryEpoch": 9, "omitted": 2,
            "entries": [{"memoryId": f"m{i}", "version": 1, "title": "T" * 50,
                         "excerpt": "text " * 100, "canTreatAsFact": True} for i in range(12)],
        }
        result = context_budget.enforce_context_budget(
            {"memoryFragment": fragment}, window_tokens=10_640, enabled=True,
        )
        self.assertIsNone(result["budget"]["budgetDeficit"])
        projected = result["payload"]["memoryFragment"]
        kept = projected["entries"]
        self.assertGreater(len(kept), 0)
        self.assertLess(len(kept), 12)
        self.assertEqual([e["memoryId"] for e in kept], [f"m{i}" for i in range(len(kept))])
        self.assertEqual(projected["omitted"], 14 - len(kept))
        self.assertTrue(projected["truncated"])

    def test_refs_only_fragment_survives_even_an_unavoidable_deficit(self):
        fragment = {"state": "stale_only", "entries": [], "refs": [{"memoryId": "x", "state": "stale"}],
                    "memoryEpoch": 8}
        payload = {"user": "保留" * 200, "memoryFragment": fragment}
        result = context_budget.enforce_context_budget(payload, window_tokens=10_340, enabled=True)
        self.assertTrue(result["budget"]["budgetDeficit"]["overBudget"])
        self.assertEqual(result["payload"], payload)

    def test_last_memory_keeps_identity_when_only_provenance_fits(self):
        identity = {"memoryId": "m1", "revision": "r5", "version": 3,
                    "freshness": "stale", "canTreatAsFact": False}
        fragment = {"state": "ok", "refs": [], "memoryEpoch": 5,
                    "entries": [{**identity, "excerpt": "长" * 400}]}
        result = context_budget.enforce_context_budget(
            {"memoryFragment": fragment}, window_tokens=10_370, enabled=True,
        )
        self.assertIsNone(result["budget"]["budgetDeficit"])
        projected = result["payload"]["memoryFragment"]
        self.assertEqual(len(projected["entries"]), 1)
        for key, value in identity.items():
            self.assertEqual(projected["entries"][0][key], value)
        self.assertTrue(projected["truncated"])
        self.assertEqual(projected.get("omitted", 0), 0)

    def test_budget_pressure_cannot_change_bytes_before_appended_results(self):
        base = {
            "tools": {"project.read": "{path}"}, "user": "检查", "capabilitySelection": {"domain": "auto"},
            "history": [{"role": "user", "text": "前" * 1000}], "files": [str(i) for i in range(18)],
            "memory": "记" * 1000, "memoryFragment": {"state": "ok", "memoryEpoch": 1, "refs": [],
                                                     "entries": [{"memoryId": "m", "excerpt": "忆" * 1500}]},
            "capabilityAdvice": {"detail": "x" * 3000},
        }
        first = {"tool": "project.read", "ok": True, "content": "first"}
        latest = {"tool": "project.read", "ok": True, "content": "second"}
        wide = context_budget.enforce_context_budget({**base, "results": [first]}, window_tokens=64_000, enabled=True)
        tight = context_budget.enforce_context_budget(
            {**base, "results": [first, latest]}, window_tokens=11_040, latest_batch_size=2, enabled=True,
        )
        self.assertIsNone(tight["budget"]["budgetDeficit"])
        self.assertNotIn("capabilityAdvice", tight["payload"])
        self.assertEqual(tight["payload"]["results"], [first, latest])
        wire = loop.serialize_model_payload(wide["payload"]).encode()
        next_wire = loop.serialize_model_payload(tight["payload"]).encode()
        end = wire.index(b"]", wire.index(b'"results":['))
        self.assertTrue(next_wire.startswith(wire[:end]))

    def test_model_window_is_per_request_even_after_prior_billed_tokens(self):
        policy = AgentRuntimePolicy().clamp()
        for model, provider, allowed in (("gpt-5", "cli_codex", 189_760),
                                         ("gemini-3-flash", "cli_agy", 989_760)):
            with self.subTest(model=model):
                binding = SimpleNamespace(model=model, provider=provider)
                payload = {"user": "中" * 100_000, "budget": {"step": 2, "tokensUsed": 120_000}}
                result = loop._budget_step_payload({}, payload, policy, binding, latest_batch_size=0)
                report = result["budget"]
                self.assertGreater(report["estimatedInputTokens"], 117_760)
                self.assertEqual(report["allowanceTokens"], allowed)
                self.assertEqual(report["remainingTokens"], report["windowTokens"])
                self.assertEqual(report["remainingSource"], "caller_explicit")
                self.assertIsNone(report["budgetDeficit"])
                self.assertEqual(result["payload"]["user"], payload["user"])

    def test_direct_model_resolution_and_explicit_remaining_limit(self):
        automatic = context_budget.enforce_context_budget({"user": "ok"}, model_name="gpt-5")
        self.assertEqual(automatic["budget"]["allowanceTokens"], 189_760)
        capped = context_budget.enforce_context_budget(
            {"user": "中" * 1000}, window_tokens=200_000, remaining_tokens=11_000, image_tokens=100,
        )
        self.assertEqual(capped["budget"]["allowanceTokens"], 660)
        self.assertTrue(capped["budget"]["budgetDeficit"]["overBudget"])

    def test_relief_does_not_reinflate_fixed_planner_memory_or_mask_new_epoch(self):
        policy = AgentRuntimePolicy(model_window_tokens=11_040).clamp()
        binding = SimpleNamespace(model="custom-local", provider="cli_agy")
        source = {"state": "ok", "memoryEpoch": 3, "refs": [],
                  "entries": [{"memoryId": "m1", "excerpt": "旧" * 275}]}
        base = {"memory": "记" * 275, "memoryFragment": source}
        with patch.object(loop, "SYSTEM", ""):
            tight = loop._budget_step_payload(
                base, {**base, "results": [{"content": "读" * 150}]}, policy, binding, latest_batch_size=1,
            )
            self.assertIsNone(tight["budget"]["budgetDeficit"])
            self.assertTrue(tight["payload"]["memoryFragment"]["trimmedForBudget"])
            self.assertEqual(tight["payload"]["memoryFragment"]["entries"][0]["memoryId"], "m1")
            relaxed = loop._budget_step_payload(base, {**base, "results": []}, policy, binding, latest_batch_size=0)
            for key in ("memory", "memoryFragment"):
                self.assertEqual(relaxed["payload"][key], tight["payload"][key])
            self.assertEqual(source["entries"][0]["excerpt"], "旧" * 275)
            base["memoryFragment"] = {"state": "empty", "memoryEpoch": 4, "refs": [], "entries": []}
            changed = loop._budget_step_payload(base, dict(base), policy, binding, latest_batch_size=0)
            self.assertEqual(changed["payload"]["memoryFragment"]["memoryEpoch"], 4)
            self.assertFalse(changed["payload"]["memoryFragment"]["entries"])


class ParkedStderrTests(unittest.IsolatedAsyncioTestCase):
    async def test_parked_child_can_flush_stderr_before_next_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            transport = tt.TurnTransport("project", "session")
            transport.previous = {"tools": {"project.list": "list"}}
            create = asyncio.create_subprocess_exec
            marker = Path(tmp) / "drained"
            script = """
import json,sys,pathlib
for line in sys.stdin:
    print(json.dumps({"event":"step_update","step_update":{"step_type":"user_input"}}), flush=True)
    reply=json.dumps({"kind":"observe","tool":"project.list","args":{}})
    print(json.dumps({"event":"result","result":{"status":"SUCCESS","conversation_id":"cid","response":reply}}),flush=True)
    sys.stderr.buffer.write(b'x'*1024*1024)
    sys.stderr.flush()
    pathlib.Path('drained').write_text('ok')
"""

            async def spawn(*cmd, **kw):
                kw["limit"] = 32768
                return await create(sys.executable, "-u", "-c", script, **kw)

            try:
                with patch.object(models, "find_agy_bin", return_value=sys.executable), \
                        patch.object(asyncio, "create_subprocess_exec", spawn):
                    for _ in range(2):
                        out = await models._stream_cli_process(
                            "cli_agy", "test", Path(tmp), {}, "gemini-4-neon", "",
                            "plan", None, "", False, None, 15, True, {"reported_model": ""}, idle_only=True,
                            planner_agent="fixture", transport=transport,
                        )
                        self.assertTrue(out["ok"], out)
                        for _ in range(100):
                            if marker.is_file() and marker.stat().st_size:
                                break
                            await asyncio.sleep(0.02)
                        self.assertTrue(marker.is_file(), "stderr blocked the parked planner")
                        marker.unlink()
                        self.assertLessEqual(sum(map(len, transport.stderr_chunks)), 256 * 1024)
                reader = transport.stderr_task
                self.assertFalse(reader.done())
            finally:
                await transport.close()
            self.assertTrue(reader.done())


if __name__ == "__main__":
    unittest.main()
