"""Real Journal, filesystem and transactions. Only Studio transport is simulated."""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from gas.agent.runtime import loop, project, transactions, scripts
from gas.agent.runtime.contracts import digest
from gas.agent.runtime.journal import Journal
from test_r5_r7_main_chain_runtime import _make_agent
from test_batch28_script_playtest_loop import _FakeStudioScriptBridge


async def _crash_during_link(db_path, pid, sid):
    """Child process only: die between publishing a link and removing its temp name."""
    from gas.config import ConfigStore
    from gas.db import StudioDB

    db = StudioDB(Path(db_path))
    active = ConfigStore(db.path.parent / "config.json").get_project(pid)
    journal = Journal(db)
    run, _ = journal.accept(sid, pid, "crash", "crash", {"projectBinding": digest(active), "studio": {}})
    agent = SimpleNamespace(journal=journal, write_lock=asyncio.Lock())
    ctx = dict(sessionId=sid, projectId=pid, mode="agent", root=Path(active["root"]),
               runId=run, dataDir=db.path.parent, context_ok=lambda: True, engineKind="roblox")

    async def call(name, args):
        decision = SimpleNamespace(tool=name, args=args, kind="call")
        return await transactions.execute(agent, ctx, decision, {name: ("", project.invoke)}, 1)

    stage = await call("project.stage", {"items": [
        {"op": "create", "path": name, "content": "child"} for name in ("a.txt", "b.txt")]})
    link = os.link

    def crash(*args, **kwargs):
        link(*args, **kwargs)
        os._exit(73)

    with patch.object(project.os, "link", side_effect=crash):
        result = await call("project.commit_stage", {k: stage[k] for k in ("stageId", "manifestDigest")})
    raise AssertionError(result)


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
        active = self.agent.config_store.get_project(self.ctx["projectId"])
        self.ctx["runId"], _ = self.agent.journal.accept(
            self.ctx["sessionId"], self.ctx["projectId"], key, key,
            {"projectBinding": digest(active), "studio": {}})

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

    async def test_stage_cannot_publish_over_unobserved_file(self):
        await self.lose_ack("project.create",{"path":"sample.txt","content":"first"})
        version = (await project.invoke(self.agent,"project.read",{"path":"sample.txt"},self.ctx))["version"]
        stage = await self.call("project.stage",{"items":[
            {"op":"create","path":"a.txt","content":"batch"},
            {"op":"replace","path":"sample.txt","baseVersion":version,"content":"later"}]})
        self.assertTrue(stage["ok"],stage)
        commit = {key:stage[key] for key in ("stageId","manifestDigest")}
        blocked = await self.call("project.commit_stage",commit)
        self.assertEqual(blocked.get("code") or blocked.get("errorCode"),"WRITE_RECONCILIATION_REQUIRED")
        self.assertFalse((self.root/"a.txt").exists())
        self.assertEqual(self.fence_count(), 1)  # No leaked claim on the first target.
        self.assertEqual((self.root/"sample.txt").read_text(),"first")
        await self.call("project.read",{"path":"sample.txt"})
        self.renew("fresh")
        self.assertTrue((await self.call("project.commit_stage",commit))["verified"])
        self.assertEqual(self.fence_count(), 0)

    def fence_count(self):
        with self.agent.journal.connect() as c:
            return c.execute("SELECT count(*) FROM agent_write_fences").fetchone()[0]

    async def stage(self, *items):
        stage = await self.call("project.stage", {"items": list(items)})
        self.assertTrue(stage["ok"], stage)
        return {key: stage[key] for key in ("stageId", "manifestDigest")}

    async def test_process_death_mid_link_recovers_only_owned_files(self):
        pid, sid = self.ctx["projectId"], self.ctx["sessionId"]
        script = ("import asyncio,sys; from test_write_continuity import _crash_during_link; "
                  "asyncio.run(_crash_during_link(*sys.argv[1:]))")
        env = dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path))
        child = await asyncio.to_thread(subprocess.run, [sys.executable, "-c", script, str(self.db.path), pid, sid],
                                        env=env, capture_output=True, timeout=30)
        self.assertEqual(child.returncode, 73, child.stderr)
        self.assertEqual((self.root / "a.txt").read_text(), "child")
        self.assertFalse((self.root / "b.txt").exists())
        self.renew("restart")
        j = self.agent.journal
        run, prior = j.accept(sid, pid, "crash", "crash", {})
        self.assertFalse(prior["running"])
        op, = [o for o in j.writes(run) if o["tool"] == "project.commit_stage"]
        self.assertEqual(op["state"], "unknown")
        self.assertEqual(self.fence_count(), 2)
        blocked = await self.call("project.create", {"path": "b.txt", "content": "retry"})
        self.assertEqual(blocked["code"], "WRITE_RECONCILIATION_REQUIRED")
        rec = await transactions.reconcile(self.agent, pid, sid, run)
        self.assertEqual(rec["stageReconcile"][0]["state"], "rolled_back", rec)
        self.assertFalse((self.root / "a.txt").exists())
        self.assertFalse((self.root / "b.txt").exists())
        self.assertFalse(list(self.root.glob(".gc-*")))
        self.assertEqual(self.fence_count(), 0)
        again = await transactions.reconcile(self.agent, pid, sid, run)
        self.assertNotIn("stageReconcile", again)
        self.assertEqual(again.get("stageStatus"), "rolled_back")

    def test_cleanup_does_not_unlink_an_external_alias(self):
        path = self.root / "notes.txt"
        alias = self.root / (".gc-" + "a" * 32)
        external = self.root / "manual.txt"
        info = path.stat()
        item = dict(publishState="publishing", publishTemp=alias.name, afterContent=path.read_text(),
                    expectedAfterVersion=project._version(info, path.read_text()))
        os.link(path, alias)
        os.link(path, external)
        from contextlib import ExitStack
        with ExitStack() as stack:
            directory = project._directory(stack, self.root, [], self.db.path.parent)
            project._remove_interrupted_create_link(directory, path.name, item)
            self.assertTrue(alias.samefile(path))
            alias.unlink()
            alias.write_text("external")
            project._remove_interrupted_create_link(directory, path.name, item)
            self.assertEqual(alias.read_text(), "external")
            self.assertTrue(external.samefile(path))

    async def test_legacy_recovery_never_assigns_another_batch_to_the_same_operation(self):
        run = self.ctx["runId"]
        j = self.agent.journal
        by_id = {}
        for name in ("a.txt", "b.txt", "c.txt"):
            batch = await self.stage({"op": "create", "path": name, "content": "one"})
            snap = project._snapshot

            def unreadable(*args, **kw):
                if (self.root / name).exists():
                    raise OSError("no readback")
                return snap(*args, **kw)

            with patch.object(project, "_snapshot", side_effect=unreadable):
                self.assertEqual((await self.call("project.commit_stage", batch))["status"], "unknown")
            op, = [o for o in j.writes(run) if o["fingerprint"] == digest(["project.commit_stage", batch])]
            by_id[op["id"]] = batch["stageId"]
            # Old interrupted writes had no receipt or commit operation in the manifest.
            manifest_path = self.db.path.parent / ".project-stages" / (batch["stageId"] + ".json")
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest.pop("commitOperationId", None)
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            with j.connect() as c:
                result = json.dumps({"stageId": "invalid"}) if name == "c.txt" else None
                c.execute("UPDATE agent_operations SET result=? WHERE id=?", (result, op["id"]))
        j.finish(run, "unknown", {})
        rec = await transactions.reconcile(self.agent, self.ctx["projectId"], self.ctx["sessionId"], run)
        self.assertTrue((self.root / "c.txt").exists())
        self.assertEqual(rec["stageStatus"], "unknown")
        self.assertEqual(self.fence_count(), 1)
        events = [e["data"] for e in j.events(run) if e["kind"] == "reconciled"]
        self.assertEqual(len(events), 2)
        for event in events:
            self.assertEqual(event["stageId"], by_id[event["callId"]])
        self.assertFalse((self.root / "a.txt").exists())
        self.assertFalse((self.root / "b.txt").exists())

    async def test_truncated_read_preserves_reconciliation_status(self):
        await self.lose_ack("project.create", {"path": "large.txt", "content": "x\n" * 7000})
        result = await self.call("project.read", {"path": "large.txt"})
        compact = loop.summarize(result)
        self.assertTrue(compact["truncated"])
        self.assertEqual(compact.get("reconciliation"), result["reconciliation"])
        self.assertEqual(loop._compact_result_entry(compact).get("reconciliation"), result["reconciliation"])

    async def test_lost_batch_ack_requires_independent_observations(self):
        run = self.ctx["runId"]
        before = (await self.call("project.read", {"path": "notes.txt"}))["version"]
        batch = await self.stage(
            {"op":"create", "path":"a.txt", "content":"one"},
            {"op":"replace", "path":"notes.txt", "baseVersion":before, "content":"two"})
        await self.lose_ack("project.commit_stage", batch)
        self.assertEqual(self.fence_count(), 2)
        replay = await self.call("project.commit_stage", batch)
        self.assertTrue(replay["replayed"])
        self.assertFalse(replay["mutated"])
        writes = [{"path":x["path"], "baseVersion":x["version"], "oldText":old, "newText":"new"}
                  for x, old in zip(replay["changes"], ["one", "two"])]
        for args in writes:
            self.assertEqual((await self.call("project.patch", args))["code"], "WRITE_RECONCILIATION_REQUIRED")
        read = await self.call("project.read_range", {"path":"a.txt", "startLine":1, "endLine":1})
        self.assertEqual(read["reconciliation"], {"observed":"intended", "released":True, "priorWriteVerified":False})
        self.assertTrue((await self.call("project.patch", writes[0]))["verified"])
        self.renew("third")
        self.assertEqual((await self.call("project.patch", writes[1]))["code"], "WRITE_RECONCILIATION_REQUIRED")
        self.assertEqual((self.root/"notes.txt").read_text(), "two")
        read = await self.call("project.read", {"path":"notes.txt"})
        self.assertEqual(read["reconciliation"]["observed"], "intended")
        self.assertEqual(self.fence_count(), 0)
        j = self.agent.journal
        op, = [o for o in j.writes(run) if o["tool"] == "project.commit_stage"]
        self.assertEqual(op["state"], "unknown")
        self.assertEqual(json.loads(op["result"])["stageId"], batch["stageId"])
        notes = [e["data"] for e in j.events(run) if e["kind"] == "write.reconciled"]
        self.assertEqual(len({n["resource"] for n in notes}), 2)

    async def test_stage_preflight_conflict_and_rollback_leave_no_claims(self):
        batch = await self.stage({"op":"create", "path":"a.txt", "content":"one"},
                                 {"op":"create", "path":"b.txt", "content":"two"})
        (self.root/"b.txt").write_text("manual")
        result = await self.call("project.commit_stage", batch)
        self.assertEqual(result["errorCode"], "STAGING_CONFLICT")
        self.assertEqual(self.fence_count(), 0)
        self.assertFalse((self.root/"a.txt").exists())
        self.assertEqual((self.root/"b.txt").read_text(), "manual")
        other = await self.stage({"op":"create", "path":"a.txt", "content":"one"})
        link = project.os.link

        def interrupted(*args, **kw):
            link(*args, **kw)
            raise OSError("failed after creating the destination link")

        with patch.object(project.os, "link", side_effect=interrupted):
            result = await self.call("project.commit_stage", other)
        self.assertEqual(result["mutationStatus"], "rolled_back", result)
        self.assertFalse((self.root/"a.txt").exists())
        self.assertEqual(self.fence_count(), 0)

    async def test_recovery_preserves_identical_external_replacement(self):
        run = self.ctx["runId"]
        path = self.root / "notes.txt"
        before = (await self.call("project.read", {"path":path.name}))["version"]
        batch = await self.stage({"op":"replace", "path":path.name, "baseVersion":before, "content":"edited"})
        snapshot = project._snapshot

        def fail_after_publish(*args, **kw):
            if path.read_text() == "edited":
                raise OSError("readback unavailable")
            return snapshot(*args, **kw)

        with patch.object(project, "_snapshot", side_effect=fail_after_publish):
            result = await self.call("project.commit_stage", batch)
        self.assertEqual(result["status"], "unknown", result)
        self.agent.journal.finish(run, "unknown", {})
        replacement = self.root / "external.txt"
        replacement.write_text("edited")
        replacement.replace(path)
        self.renew("after-restart")
        rec = await transactions.reconcile(self.agent, self.ctx["projectId"], self.ctx["sessionId"], run)
        self.assertEqual(path.read_text(), "edited")
        self.assertEqual(rec["stageReconcile"][0]["state"], "partial")
        self.assertEqual(rec.get("stageStatus"), "partial")
        self.assertEqual(rec["affectedFiles"], ["notes.txt"])
        self.assertEqual(self.fence_count(), 1)
        again = await transactions.reconcile(self.agent, self.ctx["projectId"], self.ctx["sessionId"], run)
        self.assertEqual(again["affectedFiles"], rec["affectedFiles"])
        self.assertEqual(again["conflicts"], rec["conflicts"])
        self.assertNotIn("stageReconcile", again)
        read = await self.call("project.read", {"path":path.name})
        self.assertEqual(read["reconciliation"]["observed"], "different")
        self.assertEqual(self.fence_count(), 0)

    async def test_stage_replay_does_not_claim_a_model_draft_was_saved(self):
        j = self.agent.journal
        run = self.ctx["runId"]
        pid, sid = self.ctx["projectId"], self.ctx["sessionId"]
        j.finish(run, "interrupted", {})
        recovery = {"type": "stage_reconcile", "status": "rolled_back", "stageReconcile": []}
        j.update_run_recovery(run, deliverable=recovery, session=sid, project=pid, state="rolled_back")
        _, replay = j.accept(sid, pid, "a", "a", {})
        self.assertNotIn("savedDraft", replay)
        self.assertEqual(replay["mutationStatus"], "rolled_back")
        self.assertFalse(replay["mutated"])
        self.assertFalse(replay["ok"])
        self.assertEqual(replay["operationReceipt"]["verifiedCount"], 0)
        self.assertEqual(replay["stageReconcile"], [])

    def test_stage_replay_updates_existing_aggregate_receipts_not_other_operations(self):
        j = self.agent.journal
        run = self.ctx["runId"]
        pid, sid = self.ctx["projectId"], self.ctx["sessionId"]
        receipt = dict(turnId=run, operationId="aggregate", mutationStatus="unknown", status="unknown", mutated=True)
        other = dict(turnId=run, operationId="other", mutationStatus="none")
        workflow = dict(operationReceipt=receipt, mutationStatus="unknown", mutated=True)
        msg = dict(content="model reply", meta=dict(operationReceipt=receipt, workflow=workflow))
        j.finish(run, "unknown", dict(reply="model reply", assistantMessage=msg, workflow=workflow,
                                      operationReceipt=receipt, receipts=[receipt, other]))
        recovery = {"type":"stage_reconcile", "status":"rolled_back", "stageReconcile":[]}
        j.update_run_recovery(run, deliverable=recovery, session=sid, project=pid, state="rolled_back")
        _, replay = j.accept(sid, pid, "a", "a", {})
        meta = replay["assistantMessage"]["meta"]
        for obj in (replay, replay["workflow"], meta["workflow"], replay["operationReceipt"], replay["receipts"][0],
                    replay["workflow"]["operationReceipt"], meta["operationReceipt"], meta["workflow"]["operationReceipt"]):
            self.assertEqual(obj["mutationStatus"], "rolled_back")
            self.assertFalse(obj["mutated"])
        self.assertEqual(replay["reply"], "model reply")
        self.assertEqual(replay["receipts"][1], other)

    async def test_upgrade_from_single_file_reservation_preserves_pending_lock(self):
        j=self.agent.journal
        key=j.reserve(self.ctx["runId"], "project.create", "pending", 1,resource="locked")
        proof = {"before":"v1", "after":"v2"}
        j.mark(key,"unknown")
        with j.connect() as c:
            c.execute("DROP TABLE agent_write_fences")
            c.execute("CREATE TABLE agent_write_fences(resource TEXT PRIMARY KEY, "
                      "operation TEXT UNIQUE NOT NULL REFERENCES agent_operations(id), proof TEXT)")
            c.execute("INSERT INTO agent_write_fences VALUES (?,?,?)", ("locked", key, json.dumps(proof)))
        self.renew("upgraded")
        self.renew("reopened")
        j=self.agent.journal
        stage=j.reserve(self.ctx["runId"],"project.commit_stage","stage",1)
        self.assertEqual(j.pending_fence("locked"), (key, proof))
        self.assertIsNone(j.claim_stage_resources(stage, "stage", [("first", "a"), ("second", "b")]))
        j.mark(stage,"no_change")
        self.assertEqual(j.pending_fence("locked")[0],key)
