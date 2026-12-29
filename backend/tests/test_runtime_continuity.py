"""Integration probes with the real orchestrator, isolated workspaces and controlled providers."""
import asyncio
import json
import unittest
import test_v01012_desktop_journey as base
from gas.agent.telemetry import TurnMetricsAccumulator


class BackgroundTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        base.V01012DesktopJourneyAcceptanceTests.setUp(self)
        for i in range(16):
            self.db.add_message(self.sid_a, "assistant" if i % 2 else "user",
                                f"rule_{i} " + "notes " * 76)

    async def run_turn(self):
        return await self.agent.run_turn(session_id=self.sid_a, request_id="main", mode="agent",
                                         user_text="continue", allow_studio=False)

    async def test_background_summary_overlaps_primary_and_accounts_separately(self):
        main = asyncio.Event()
        async def model(system, prompt, images=(), **kw):
            if "compactSource" in json.loads(prompt):
                await asyncio.wait_for(main.wait(), 1)
                return {"text":json.dumps({"summary":"safe context","keep":[1]}),
                        "usage":{"prompt_tokens":302, "completion_tokens":17}}
            main.set()
            self.prompts.append(json.loads(prompt))
            await asyncio.sleep(0.06)
            return {"text":json.dumps(base._finish("ready","answer")),
                    "usage":{"prompt_tokens":100, "completion_tokens":3}}
        self.ask_mock.side_effect = model
        out = await self.run_turn()
        self.assertTrue(out["ok"], out.get("reply"))
        info = out["workflow"]["metrics"]
        self.assertEqual(info["compaction"]["mode"], "model")
        self.assertTrue(info["compaction"]["background"])
        self.assertEqual(info["compaction"]["tokens"],319)
        self.assertEqual(info["usageByPurpose"]["primary"]["totalTokens"],103)
        self.assertEqual(info["usageByPurpose"]["compaction"]["totalTokens"],319)
        self.assertEqual(info["totalTokens"],422)
        self.assertIn("rule_0", self.prompts[0]["memory"])
        self.assertIn("safe context", self.db.get_session_memory(self.sid_a)["summary_md"])

    async def test_primary_finishes_before_background_and_leaves_no_worker(self):
        done = asyncio.Event()
        async def model(system, prompt, images=(), **kw):
            if "compactSource" in json.loads(prompt):
                try:
                    await asyncio.sleep(1.5)
                finally:
                    done.set()
                raise TimeoutError
            return {"text":json.dumps(base._finish("finished","answer")),
                    "usage":{"prompt_tokens":50,"completion_tokens":2}}
        self.ask_mock.side_effect = model
        out = await asyncio.wait_for(self.run_turn(), 1.2)
        self.assertTrue(done.is_set())
        m = out["workflow"]["metrics"]
        self.assertEqual(m["compaction"]["mode"], "extract")
        self.assertTrue(m["compaction"]["installed"])
        self.assertEqual(m["modelRequests"], 2)
        self.assertIsNone(m["usageByPurpose"]["compaction"]["totalTokens"])
        self.assertIsNone(m["costUsd"])
        self.assertIsNone(m["cacheHitPct"])

    def test_accounting_keeps_cache_and_missing_fields_separate(self):
        acc=TurnMetricsAccumulator(provider="openai",model="gpt-4o")
        acc.add_usage({"prompt_tokens":100,"completion_tokens":4,
                       "prompt_tokens_details":{"cached_tokens":60}})
        acc.add_usage(None, responded=False, purpose="compaction")
        info = acc.finalize()
        primary = info["usageByPurpose"]["primary"]
        self.assertEqual(primary["uncachedInputTokens"], 40)
        self.assertEqual(primary["cacheHitPct"], 60)
        self.assertIsNone(info["cacheHitPct"])
        self.assertIsNone(info["usageByPurpose"]["compaction"]["costUsd"])
        self.assertIsNone(info["completeTotalTokens"])
        from gas.agent.telemetry import AgentUsageLedger
        ledger = AgentUsageLedger(self.data)
        item = ledger.record_turn(info)
        self.assertIsNone(item["totalTokens"])
        self.assertEqual(item["knownTokens"], 104)
        self.assertIsNone(ledger.summarize()["totalTokens"])
        self.assertIsNone(ledger.summarize()["totalCostUsd"])
        self.assertEqual(ledger.summarize()["turnsWithUsage"], 0)

class ContinuityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        base.V01012DesktopJourneyAcceptanceTests.setUp(self)

    async def test_hundred_turns_restart_recall_first_middle_and_latest(self):
        from gas.agent.runtime import tools
        from gas.agent.runtime.loop import summarize
        prompts = []
        async def answer(system, prompt, images=(), **kw):
            data = json.loads(prompt)
            if "compactSource" in data:
                return {"text":json.dumps({"keep":[1],"summary":"Historical data only"})}
            prompts.append(data)
            return {"text":json.dumps(base._finish("reply", "answer"))}
        self.ask_mock.side_effect = answer
        for i in range(101):
            if i == 61:
                self.agent = base.AgentOrchestrator(self.cfg, base.StudioDB(self.data/"db.sqlite"), self.bridge)
            note = {0:"Keep SPAWN_601", 42:"Fence CORAL_42", 95:"Fence VIOLET_95"}.get(i, f"step {i}")
            result = await self.agent.run_turn(session_id=self.sid_a, request_id=f"u{i}",
                                               user_text=note, allow_studio=False)
            self.assertTrue(result["ok"])
        self.assertEqual(len(prompts),101)
        self.assertIn("SPAWN_601", prompts[-1]["memory"])
        self.assertLessEqual(len(prompts[-1]["memory"]),1600)
        ctx = {"projectId":self.pid_a, "sessionId":self.sid_a, "context_ok":lambda:True}
        fn = tools.registry(ctx)["session.history"][1]
        result = await fn(self.agent,"session.history",{"query":"Fence"},ctx)
        self.assertTrue(result["ok"])
        hits = summarize(result)["data"]["items"]
        self.assertEqual([x["text"] for x in hits],["Fence VIOLET_95","Fence CORAL_42"])
        self.assertEqual(self.db.count_messages(self.sid_a),202)

    async def test_recall_scope_and_private_fields(self):
        from gas.agent.runtime import tools
        ctx = {"projectId":self.pid_a, "sessionId":self.sid_a, "context_ok":lambda:True}
        self.db.add_message(self.sid_a,"user","Authorization: Bearer PRIVATE_123456",meta={"undoToken":"FAKE"})
        self.db.add_message(self.sid_a,"assistant","SECRET_ASSISTANT_MESSAGE")
        for i in range(9):
            self.db.add_message(self.sid_a,"user",f"request {i}")
        fn = tools.registry(ctx)["session.history"][1]
        self.assertIn("session.history",tools.READS)
        for extra in ({"worker":True},{"memoryExplicitlyDisabled":True}):
            self.assertNotIn("session.history", tools.registry({**ctx,**extra}))
            self.assertFalse((await fn(self.agent,"session.history",{}, {**ctx,**extra}))["ok"])
        for args, extra in [({"sessionId":"other"},{}),({},{"projectId":"other"}),({},{"context_ok":lambda:False})]:
            self.assertFalse((await fn(self.agent,"session.history",args,{**ctx,**extra}))["ok"])
        first=await fn(self.agent,"session.history",{},ctx)
        self.assertTrue(first["data"]["hasMore"])
        second=await fn(self.agent,"session.history",{"cursor":first["data"]["nextCursor"]},ctx)
        for private in ("PRIVATE_123456","FAKE","SECRET_ASSISTANT_MESSAGE"):
            self.assertNotIn(private,json.dumps([first,second]))
        self.assertEqual(len(first["data"]["items"]+second["data"]["items"]),10)

    async def test_live_user_correction_survives_restart(self):
        from gas.agent.runtime import tools
        count = 0
        async def answer(system, prompt, images=(), **kw):
            nonlocal count
            count += 1
            if count == 1:
                self.agent.steer_broker.push(self.sid_a, "change to BLUE_791")
            return {"text":json.dumps(base._finish("reply","answer"))}
        self.ask_mock.side_effect=answer
        await self.agent.run_turn(session_id=self.sid_a,user_text="make it red",allow_studio=False)
        rows = self.db.list_messages(self.sid_a)
        self.assertEqual([m["content"] for m in rows if m["role"]=="user"],["make it red","change to BLUE_791"])
