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

    async def test_read_only_backlog_keeps_recent_correction_without_charging_a_summary(self):
        for i in range(102):
            self.db.add_message(self.sid_a,"user" if i%2==0 else "assistant",
                                f"note_{i:03} " + "long text "*18)
        self.db.upsert_session_memory(session_id=self.sid_a, project_id=self.pid_a,
                                      summary_md="original decision", facts={}, compacted_count=10)
        checkpoint = self.db.get_session_memory(self.sid_a)
        requests = []
        async def answer(system, prompt, images=(), **kwargs):
            data = json.loads(prompt)
            requests.append(data)
            value = ({"summary":"automatic","keep":[1]} if "compactSource" in data
                     else base._finish("ok","answer"))
            return {"text":json.dumps(value)}
        self.ask_mock.side_effect = answer
        for mode, preview in [("ask",False),("agent",True)]:
            start = len(requests)
            result = await self.agent.run_turn(session_id=self.sid_a, mode=mode, preview_only=preview,
                                               user_text="look up previous decision", allow_studio=False)
            self.assertTrue(result["ok"])
            self.assertEqual(len(requests)-start,1)
            memory = requests[-1]["memory"]
            self.assertIn("original decision",memory)
            self.assertIn("note_010",memory)
            self.assertIn("note_094",memory)
            self.assertLessEqual(len(memory),1600)
            self.assertEqual(self.db.get_session_memory(self.sid_a),checkpoint)
            self.assertFalse(result["workflow"]["memoryCompacted"])
        await self.agent.run_turn(session_id=self.sid_a,mode="agent",allow_studio=False,user_text="continue")
        self.assertTrue(any("compactSource" in p for p in requests))
        self.assertEqual(self.db.get_session_memory(self.sid_a)["compacted_count"],58)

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


    async def test_restart_after_long_history_only_completes_outstanding_goal(self):
        from test_runtime_p1_foundation import _decision_create, _decision_clarify
        goals = [{"id":"a","target":"a.txt","effect":"create"},
                 {"id":"b","target":"b.txt","effect":"create"}]
        primary = []
        async def answer(system, prompt, images=(), **kw):
            data = json.loads(prompt)
            if "compactSource" in data:
                response = {"keep":[1], "summary":"historical context"}
            else:
                primary.append(data)
                response = [
                    _decision_create("a.txt","first",final=False,goals=goals,goal_id="a"),
                    _decision_clarify("Which color for b.txt?"),
                    _decision_create("b.txt","blue",final=True,goal_id="b"),
                ][len(primary)-1]
            return {"text":json.dumps(response),"reported_model":"gpt-test"}
        self.ask_mock.side_effect = answer
        common = dict(session_id=self.sid_a, mode="agent", allow_studio=False)
        first = await self.agent.run_turn(**common, user_text="Create a.txt and b.txt", request_id="first")
        self.assertEqual(first["status"],"waiting_user")
        initial = self.root_a/"a.txt"
        stat = initial.stat()
        for i in range(202):
            self.db.add_message(self.sid_a, "user" if i%2==0 else "assistant",f"history {i} " + "x"*70)
        self.agent = base.AgentOrchestrator(self.cfg, base.StudioDB(self.data/"db.sqlite"), self.bridge)
        async def resume():
            return await self.agent.run_turn(**common, user_text="blue", request_id="last")
        second = await resume()
        self.assertEqual(second["status"], "completed")
        self.assertEqual(second["operationReceipt"]["goalCoverage"], "satisfied")
        self.assertEqual(len(primary),3)
        task=primary[-1]["task"]
        self.assertIn("b.txt",task["openQuestion"])
        self.assertIn("a.txt",json.dumps(task["completedOps"]))
        self.assertNotIn("undoToken",json.dumps(task))
        self.assertEqual((self.root_a/"b.txt").read_text(), "blue")
        self.assertEqual((initial.stat().st_ino,initial.stat().st_mtime_ns),(stat.st_ino,stat.st_mtime_ns))
        self.assertEqual(initial.read_text(),"first")
        self.assertEqual((await resume())["status"], "completed")
        self.assertEqual(len(primary),3)
        with self.agent.journal.connect() as con:
            writes = con.execute("SELECT state FROM agent_operations WHERE tool='project.create'").fetchall()
        self.assertEqual([row[0] for row in writes], ["verified","verified"])


class ToolBudgetTests(unittest.TestCase):
    def test_compact_signature_preserves_literals_and_nested_fields(self):
        from gas.agent.runtime.tools import compact_prompt_tools
        desc = """{items: [{name: 'a, b', nested: {tag: "left, right"}}], cursor?: string} read entries"""
        result = compact_prompt_tools({"probe":(desc, None)})
        self.assertEqual(result["probe"], """{items:[{name:'a, b',nested:{tag:"left, right"}}],cursor?:string}""")
