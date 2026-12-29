"""Real Journal, filesystem and transactions. Only Studio transport is simulated."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from gas.agent.runtime import project, transactions, scripts
from gas.agent.runtime.journal import Journal
from test_r5_r7_main_chain_runtime import _make_agent
from test_batch28_script_playtest_loop import _FakeStudioScriptBridge


class WriteContinuity(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.agent, _, self.db, pid, _, sid, _, self.root, _ = _make_agent(Path(tmp.name))
        self.bridge = self.agent.studio_bridge = _FakeStudioScriptBridge()
        self.ctx = {"sessionId":sid, "projectId":pid, "mode":"agent","root":self.root,
                    "projectRoot":str(self.root),"dataDir":self.db.path.parent,
                    "context_ok":lambda:True, "engineKind":"roblox", "studioMode":"Edit",
                    "allowStudio":True, "studioId":self.bridge.studio_id,
                    "sceneIdentity":self.bridge.identity, "studioFile":self.bridge.file_name}
        self.renew("a")

    def renew(self, key):
        self.agent.journal=Journal(self.db)
        self.ctx["runId"], _ = self.agent.journal.accept(
            self.ctx["sessionId"],self.ctx["projectId"],key,key,{})

    async def call(self, name, args, fn=None):
        handler = fn or (scripts.invoke if name.startswith("script.") else project.invoke)
        decision = SimpleNamespace(tool=name, args=args, kind="call")
        return await transactions.execute(self.agent,self.ctx,decision,{name:("",handler)},1)

    async def lose_ack(self, name, args):
        async def handler(agent, tool, args, ctx):
            actual = await (scripts if tool.startswith("script.") else project).invoke(agent,tool,args,ctx)
            self.assertTrue(actual.get("mutated"),actual)
            raise ConnectionError("lost after write")
        with self.assertRaises(ConnectionError):
            await self.call(name,args,handler)
        self.renew("b")

    async def test_lost_create_reply_blocks_alternate_writer_until_disk_observed(self):
        await self.lose_ack("project.create",{"path":"sample.txt","content":"first"})
        read = await project.invoke(self.agent,"project.read",{"path":"sample.txt"},self.ctx)
        patch = dict(path="sample.txt",baseVersion=read["version"],oldText="first",newText="next")
        blocked = await self.call("project.patch",patch)
        self.assertEqual(blocked.get("code"),"WRITE_RECONCILIATION_REQUIRED")
        self.assertEqual((self.root/"sample.txt").read_text(),"first")
        ok = await self.call("project.create",{"path":"other.txt","content":"independent"})
        self.assertTrue(ok["ok"])
        read = await self.call("project.read",{"path":"sample.txt"})
        self.assertEqual(read["reconciliation"]["observed"],"intended")
        self.assertNotIn("undoToken",str(read["reconciliation"]))
        self.assertTrue((await self.call("project.patch",patch))["verified"])

    async def test_divergent_file_must_never_be_reported_as_verified(self):
        await self.lose_ack("project.create",{"path":"sample.txt","content":"first"})
        (self.root/"sample.txt").write_text("human revision")
        info = await self.call("project.read",{"path":"sample.txt"})
        self.assertEqual(info["reconciliation"]["observed"],"different")
        self.assertFalse(info["reconciliation"]["priorWriteVerified"])
        self.assertEqual((self.root/"sample.txt").read_text(),"human revision")

    async def test_studio_same_name_replacement_does_not_clear_original_handle(self):
        path = "ServerScriptService.Main"
        inspected = (await self.call("script.inspect",{"studioPath":path}))["data"]
        args = dict(studioPath=path, source="print(5)", expectedInstanceHandle=inspected["instanceHandle"],
                    expectedStudioSourceHash=inspected["sourceHash"])
        await self.lose_ack("script.sync",args)
        self.bridge.objects[path]["instanceHandle"]="replacement"
        read = await self.call("script.inspect",{"studioPath":path})
        self.assertEqual(read["reconciliation"]["observed"], "identity_changed")
        self.assertEqual((await self.call("script.sync",args)).get("code"),"WRITE_RECONCILIATION_REQUIRED")
        self.assertEqual(self.bridge.write_count,1)
        self.bridge.objects[path]["instanceHandle"]=inspected["instanceHandle"]
        confirmed = await self.call("script.inspect",{"studioPath":path})
        self.assertEqual(confirmed["reconciliation"]["observed"],"intended")
        self.assertEqual(self.bridge.write_count,1)

    async def test_script_alias_and_missing_transport_ack(self):
        path = "ServerScriptService.Main"
        before = (await self.call("script.inspect",{"studioPath":path}))["data"]
        args = dict(studioPath=path, source="print(8)", expectedInstanceHandle=before["instanceHandle"],
                    expectedStudioSourceHash=before["sourceHash"])
        original = self.bridge.execute_luau
        async def lose(*a,**kw):
            value = await original(*a,**kw)
            return "no reply" if self.bridge.write_count else value
        self.bridge.execute_luau = lose
        self.assertEqual((await self.call("script.sync",args))["status"],"unknown")
        self.renew("b")
        self.bridge.execute_luau = original
        self.assertEqual((await self.call("script.sync",{**args,"studioPath":"Game."+path})).get("code"),
                         "WRITE_RECONCILIATION_REQUIRED")
        self.assertEqual(self.bridge.write_count,1)
        self.assertTrue((await self.call("script.inspect",{"studioPath":path}))["reconciliation"]["released"])

    async def test_dead_owner_blocks_new_write_until_missing_target_observed(self):
        import json
        from unittest.mock import patch
        async def die(agent,tool,args,ctx):
            raise SystemExit("abrupt exit")
        j = self.agent.journal
        name="project.create"
        args={"path":"lost.txt","content":"new"}
        with patch.object(j,"mark",return_value=None), self.assertRaises(SystemExit):
            await self.call(name,args,die)
        with j.connect() as c:
            c.execute("UPDATE agent_runs SET scope=? WHERE run=?", (json.dumps({}),self.ctx["runId"]))
        self.renew("b")
        self.assertEqual((await self.call(name,args)).get("code"), "WRITE_RECONCILIATION_REQUIRED")
        info=await self.call("project.read",{"path":"lost.txt"})
        self.assertEqual(info["reconciliation"]["observed"],"missing")
        self.assertTrue((await self.call(name,args))["ok"])
        self.assertEqual((self.root/"lost.txt").read_text(),"new")
