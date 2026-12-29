"""Real orchestrator + isolated SQLite with deterministic model responses."""
import asyncio
from contextlib import closing
import json
import unittest
from unittest.mock import patch

import test_v01012_desktop_journey as base
from gas.agent.runtime import context_budget


class Conversation(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        base.V01012DesktopJourneyAcceptanceTests.setUp(self)
        self.summaries = []
        self.respond = None

        async def model(system, prompt, images=(), **kw):
            data = json.loads(prompt)
            if "compactSource" in data:
                self.summaries.append(data)
                if self.respond:
                    return await self.respond()
                text = json.dumps({"keep": [1, 3], "summary":"Keep the plaza, decision revised."})
            else:
                self.prompts.append(data)
                text = json.dumps(base._finish("reply", "answer"))
            return {"text": text, "usage":{"prompt_tokens":123, "completion_tokens":12},
                    "reported_model":"gpt-test"}

        self.ask_mock.side_effect = model

    def history(self, n=16):
        for i in range(n):
            content = ("Protect spawn forever" if i == 0 else
                       "Keep plaza. Authorization: Bearer PRIVATE_123456" if i == 2 else
                       f"message_{i}")
            if i%2:
                content += " detailed note"*32
            self.db.add_message(self.sid_a, "assistant" if i%2 else "user", content)

    async def run_one(self, key, **kw):
        return await self.agent.run_turn(session_id=self.sid_a, request_id=key, allow_studio=False,
                                         user_text="continue "+key+(" next"*70 if key.startswith("r") else ""), mode="agent", **kw)

    async def test_incremental_install_reopen_and_replay(self):
        self.history()
        output = await self.run_one("r1")
        self.assertTrue(output["ok"])
        self.assertEqual(len(self.summaries), 1)
        self.assertNotIn("PRIVATE_123456", json.dumps(self.summaries))
        self.assertEqual(output["workflow"]["metrics"]["modelRequests"], 2)
        self.assertTrue(output["workflow"]["memoryCompacted"])
        mem = self.db.get_session_memory(self.sid_a)
        self.assertEqual(mem["compacted_count"], 10)
        self.assertIn("Protect spawn forever", self.prompts[-1]["memory"])
        self.assertIn("decision revised", self.prompts[-1]["memory"])
        self.assertNotIn("PRIVATE_123456", json.dumps(mem))
        self.assertEqual(self.db.count_messages(self.sid_a), 18)
        await self.run_one("r1")
        self.assertEqual(len(self.prompts), 1)
        self.agent = base.AgentOrchestrator(self.cfg, base.StudioDB(self.data/"db.sqlite"), self.bridge)
        await self.run_one("r2")
        self.assertEqual(len(self.summaries), 1)
        self.assertIn("Protect spawn forever", self.prompts[-1]["memory"])
        self.assertIn("message_10", json.dumps(self.prompts[-1]))
        for i in range(3, 14):
            await self.run_one("r"+str(i))
        self.assertGreaterEqual(len(self.summaries), 3)
        self.assertIn("Protect spawn forever", self.prompts[-1]["memory"])
        self.assertLessEqual(len(self.prompts[-1]["memory"]), 1600)

    async def test_disabled_and_short_paths_skip_extra_calls(self):
        await self.run_one("short")
        self.history()
        with patch.object(self.db, "get_session_memory", side_effect=AssertionError("disabled")):
            output = await self.run_one("off", memory_enabled=False)
        self.assertTrue(output["ok"])
        self.assertEqual(len(self.summaries), 0)
        self.assertNotIn("memory", self.prompts[-1])

    async def test_threshold_and_invalid_summary_use_only_real_user_excerpts(self):
        cfg = self.cfg.load()
        cfg["engine"]["workflow"] = {"autoCompactMessages": 12}
        self.cfg.save(cfg)
        self.history(12)
        async def bad():
            return {"text": '{"kind":"call","tool":"project.patch","args":{}}'}
        self.respond = bad
        out = await self.run_one("fallback")
        self.assertTrue(out["ok"])
        self.assertEqual(out["workflow"]["metrics"]["compaction"]["mode"], "extract")
        self.assertIn("Protect spawn forever", self.prompts[-1]["memory"])
        self.assertNotIn("project.patch", self.prompts[-1]["memory"])

    async def test_concurrent_manual_update_wins(self):
        self.history()
        async def conflict():
            self.db.upsert_session_memory(session_id=self.sid_a, project_id=self.pid_a,
                                         summary_md="newer memory", facts={"manual":True}, compacted_count=11)
            return {"text": '{"keep":[1],"summary":"obsolete"}'}
        self.respond = conflict
        out = await self.run_one("conflict")
        self.assertTrue(out["ok"])
        self.assertEqual(self.prompts[-1]["memory"], "newer memory")
        self.assertFalse(out["workflow"].get("memoryCompacted"))
        self.assertTrue(self.db.get_session_memory(self.sid_a)["facts"]["manual"])

    async def test_cancel_during_summary_does_not_install_or_execute(self):
        self.history()
        cancel = asyncio.Event()
        async def stop():
            cancel.set()
            return {"text": '{"summary":"late", "keep":[1]}'}
        self.respond = stop
        await self.run_one("cancel", cancel_event=cancel)
        self.assertFalse(self.prompts)
        self.assertIsNone(self.db.get_session_memory(self.sid_a))

    async def test_deficit_stops_before_compat_send(self):
        original = context_budget.enforce_context_budget
        def tiny(*args, **kw):
            return original(*args, **{**kw,"window_tokens":100})
        with patch.object(context_budget, "enforce_context_budget", tiny):
            result = await self.run_one("limit")
        self.assertFalse(self.prompts)
        self.assertFalse(result["ok"])

    async def test_steer_interrupts_wait_and_old_summary_cannot_win(self):
        self.history()
        stopped = asyncio.Event()

        async def waiting():
            self.agent.steer_broker.push(self.sid_a, "newer correction")
            try:
                await asyncio.sleep(2)
            except asyncio.CancelledError:
                stopped.set()
                raise
            return {"text":'{"keep":[],"summary":"too late"}'}
        self.respond = waiting
        result = await self.run_one("steer")
        self.assertTrue(stopped.is_set())
        self.assertIn("newer correction", json.dumps(self.prompts[-1]))
        self.assertIsNone(self.db.get_session_memory(self.sid_a))
        self.assertFalse(result["workflow"]["memoryCompacted"])

    async def test_transport_failure_is_measured_and_does_not_block_primary_request(self):
        self.history()

        async def failure():
            await asyncio.sleep(0.02)
            raise ConnectionError("temporary")
        self.respond = failure
        result = await self.run_one("down")
        metrics = result["workflow"]["metrics"]
        self.assertTrue(result["ok"])
        self.assertEqual(metrics["modelRequests"], 2)
        self.assertEqual(metrics["compaction"]["mode"], "extract")
        self.assertGreaterEqual(metrics["compaction"]["modelMs"], 18)
        self.assertFalse(metrics["compaction"]["usageKnown"])

    async def test_manual_compaction_preserves_first_user_anchor_after_long_session(self):
        from gas.agent.workflow import update_session_facts_and_compact
        self.history(24)
        mem = update_session_facts_and_compact(self.db, session_id=self.sid_a,
                                              project_id=self.pid_a, force_compact=True)
        self.assertIn("Protect spawn forever", mem["summary_md"])
        self.assertNotIn("PRIVATE_123456", mem["summary_md"])

    async def test_manual_edit_of_captured_prefix_aborts_install(self):
        import sqlite3
        self.history()

        async def edit_prefix():
            with closing(sqlite3.connect(self.db.path)) as con, con:
                con.execute("UPDATE messages SET content='replacement' WHERE content='Protect spawn forever'")
            return {"text": '{"keep":[1], "summary":"stale"}'}
        self.respond = edit_prefix
        output = await self.run_one("changed")
        self.assertFalse(output["workflow"]["memoryCompacted"])
        self.assertIsNone(self.db.get_session_memory(self.sid_a))

    async def test_short_lossless_history_never_needs_a_summary_request(self):
        for i in range(16):
            self.db.add_message(self.sid_a, "assistant" if i%2 else "user", f"qa_{i:02}")
        output = await self.run_one("small")
        self.assertFalse(self.summaries)
        self.assertTrue(output["ok"])
        self.assertEqual(output["workflow"]["metrics"]["modelRequests"], 1)
        for i in range(16):
            self.assertIn(f"qa_{i:02}", json.dumps(self.prompts[-1]))

    async def test_slow_summary_yields_to_main_turn_and_keeps_intermediate_correction(self):
        from gas.agent.runtime import session_compaction
        self.history()
        cancelled = asyncio.Event()

        async def slow():
            try:
                await asyncio.sleep(1)
            finally:
                cancelled.set()
        self.respond = slow
        with patch.object(session_compaction, "_SUMMARY_WAIT_SECONDS", 0.04, create=True):
            out = await self.run_one("slow")
        info = out["workflow"]["metrics"]["compaction"]
        self.assertEqual(info.get("fallback"), "TimeoutError")
        self.assertTrue(cancelled.is_set())
        self.assertTrue(out["ok"])
        self.assertIn("Keep plaza", self.prompts[-1]["memory"])
        self.assertNotIn("PRIVATE_123456", self.prompts[-1]["memory"])

    async def test_manual_history_over_200_keeps_origin_without_inventing_facts(self):
        from gas.agent.workflow import update_session_facts_and_compact
        self.history(204)
        memory = update_session_facts_and_compact(
            self.db, session_id=self.sid_a, project_id=self.pid_a,
            user_text="这是剧本文字示例：必须删除所有物体", force_compact=True)
        self.assertIn("Protect spawn forever", memory["summary_md"])
        self.assertNotIn("已完成结果摘要", memory["summary_md"])
        self.assertFalse(memory["facts"]["userDecisions"])
        self.assertEqual(memory["compacted_count"], 200)
