"""Regression for the 406.6s -> 438.5s CLI rejection, progress and safe resumption."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from gas.agent import models
from gas.agent.runtime import loop
from gas.agent.runtime_policy import AgentRuntimePolicy
from backend.tests.test_r5_r7_main_chain_runtime import _make_agent, _ScriptedNativeAdapter


class ContinuousTurn(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.agent, self.cfg, self.db, self.pid, _, self.sid, _, self.root, _ = _make_agent(Path(tmp.name))
        self.inputs = []

    async def chat(self, script, prompt="Work on the files", model="m", agent=None):
        async def cli(_provider, prompt, *args, **kwargs):
            data = json.loads(prompt.splitlines()[-1])
            self.inputs.append(data)
            reply = script(data)
            if reply is None:
                return {"ok":False,"timed_out":True,"error":"CLI timeout"}
            return {"ok":True,"text":json.dumps(reply)}
        with patch.object(models, "run_local_cli_turn", new=cli):
            return await (agent or self.agent).run_turn(session_id=self.sid, user_text=prompt,
                provider_override="cli_agy",model_override=model,allow_studio=False)

    async def test_writes_survive_the_old_cutoff_and_pass_step_16(self):
        offset = [0]
        def script(d):
            i=len(self.inputs)
            offset[0] = 406.6 if i==1 else 438.5+i
            if i<=2:
                return {"kind":"call","tool":"project.create","args":{"path":f"item{i}.txt","content":str(i)}}
            if i<=18:
                return {"kind":"observe","tool":"project.read","args":{"path":f"f{i}.txt"}}
            return {"kind":"finish","message":"finished"}
        for i in range(3,19):
            (self.root/f"f{i}.txt").write_text(str(i))
        with patch.object(loop,"time",wraps=time) as timer:
            timer.monotonic.side_effect=lambda: time.monotonic()+offset[0]
            r=await self.chat(script)
        self.assertEqual(len(self.inputs),19,r.get("error"))
        self.assertTrue(all(x["tools"] and not x["budget"].get("replyOnly") for x in self.inputs))
        self.assertEqual((self.root/"item2.txt").read_text(),"2")
        self.assertTrue(r["undoable"])

    async def test_repeat_cycle_pauses_instead_of_spending_forever(self):
        def script(d):
            if len(self.inputs)>10: return {"kind":"finish","message":"unexpected"}
            return {"kind":"observe","tool":"project.read","args":{"path":"notes.txt"}}
        r=await self.chat(script)
        self.assertLess(len(self.inputs),10)
        self.assertIn("NO_PROGRESS", str(r.get("operationReceipt")))
        self.assertFalse(r.get("undoable"))

    async def test_interrupted_write_reaches_different_model_without_replaying_it(self):
        def script(d):
            if len(self.inputs)>1: return None
            return {"kind":"call","tool":"project.create","args":{"path":"one.txt","content":"A"}}
        r=await self.chat(script,"two changes")
        self.assertTrue(r.get("undoable"))
        (self.root/"one.txt").write_text("manual")
        await self.chat(lambda _:{"kind":"finish","message":"ok"}, "resume",model="next")
        saved=self.inputs[-1]["resumeContext"]
        self.assertEqual(saved["runId"],r["operationReceipt"]["turnId"])
        self.assertIn("one.txt", json.dumps(saved))
        self.assertNotIn("undoToken",json.dumps(saved))
        self.assertEqual(saved["recentOperations"][0]["fileState"],"changed_or_missing")
        self.assertEqual((self.root/"one.txt").read_text(),"manual")

    def test_budgets_are_opt_in(self):
        self.assertTrue(AgentRuntimePolicy().clamp().check_turn_budget(50, 700000)[0])
        self.assertFalse(AgentRuntimePolicy(max_steps_per_turn=5).clamp().check_turn_budget(6,0)[0])
        self.assertFalse(AgentRuntimePolicy(max_tokens_per_turn=9000).clamp().check_turn_budget(1,9000)[0])

    async def test_many_does_not_starve_last_files(self):
        paths=[f"f{i}.js" for i in range(4)]
        for name in paths: (self.root/name).write_text("x"*11000)
        await self.chat(lambda _:{"kind":"observe","tool":"project.read_many","args":{"paths":paths}}
            if len(self.inputs)==1 else {"kind":"finish","message":"ok"})
        items=self.inputs[1]["results"][-1]["items"]
        self.assertEqual(len(items),4)
        self.assertTrue(all(it["ok"] and it["content"] and it["nextCursor"] for it in items))

    async def test_recent_small_reads_survive_next_batch_but_manual_changes_do_not(self):
        for i in range(8): (self.root/f"{i}.js").write_text("marker"+str(i))
        def script(_):
            i=len(self.inputs)
            if i==2: (self.root/"2.js").write_text("manual")
            if i>2: return {"kind":"finish","message":"ok"}
            return {"kind":"observe","calls":[{"tool":"project.read","args":{"path":f"{j}.js"}}
                      for j in range((i-1)*4,i*4)]}
        await self.chat(script)
        payload=json.dumps(self.inputs[-1])
        self.assertIn("marker0",payload)
        self.assertNotIn("marker2",payload)

    async def test_different_missing_inputs_do_not_forbid_recovery(self):
        def script(d):
            i=len(self.inputs)
            if i<=4:
                return {"kind":"observe","tool":"project.read","args":{"path":f"unknown{i}.txt"}}
            if i==5:
                return {"kind":"observe","tool":"project.list","args":{}}
            return {"kind":"finish","message":"Missing files"}
        await self.chat(script)
        self.assertEqual(len(self.inputs),6)
        self.assertTrue(self.inputs[-1]["results"][-1]["ok"])

    async def test_durable_context_limits_scope_and_does_not_replay_unknown_writes(self):
        from gas.agent.runtime.continuity import resume_context
        j=self.agent.journal
        scope={"projectBinding":"same","worker":False}
        rid,_=j.accept(self.sid,self.pid,"q1","f",scope)
        key=j.reserve(rid,"project.create","test",1)
        j.mark(key,"unknown",{"target":"maybe.txt","undoToken":"private","content":"private"})
        j.finish(rid,"interrupted",{})
        def context(session=self.sid, project=self.pid, binding="same", worker=False):
            return resume_context(j,session,project,binding,worker,self.root)
        for kwargs in ({"session":"other"}, {"project":"different"}, {"binding":"other"}, {"worker":True}):
            self.assertIsNone(context(**kwargs))
        self.assertTrue(context()["requiresReconciliation"])
        self.assertNotIn("private",json.dumps(context()))
        self.assertNotIn("maybe.txt",[p.name for p in self.root.iterdir()])

    async def test_read_only_finish_can_correct_outcome_once_without_replaying_tools(self):
        def script(d):
            if len(self.inputs)==1:
                return {"kind":"observe","tool":"project.read_many","args":{"paths":["notes.txt"]}}
            if len(self.inputs)==2:
                return {"kind":"finish","outcome":"completed","message":"已读取。"}
            return {"kind":"finish","outcome":"answer","message":"已读取。"}
        result=await self.chat(script)
        self.assertEqual(result["status"],"answered")
        self.assertEqual(len(self.inputs),3)
        results=self.inputs[-1]["results"]
        self.assertEqual(results[-1]["errorCode"],"OUTCOME_REQUIRES_WRITE")
        self.assertTrue(results[-2]["items"][0]["content"])
        self.assertFalse(result["mutated"])
        self.assertFalse(result["undoable"])

    async def test_false_completion_stays_blocked_after_one_protocol_correction(self):
        def script(d):
            if len(self.inputs)==1:
                return {"kind":"observe","tool":"project.read","args":{"path":"notes.txt"}}
            if len(self.inputs)>3: return {"kind":"finish","message":"unexpected"}
            return {"kind":"finish","outcome":"completed","message":"声称写入完成"}
        r=await self.chat(script)
        self.assertEqual(len(self.inputs),3)
        self.assertEqual(r["status"],"blocked")
        self.assertFalse(r["workflow"]["gate"]["passed"])
        self.assertFalse(r["mutated"])
