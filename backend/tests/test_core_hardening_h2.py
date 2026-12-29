"""Exercise both loops with an isolated project, real journal and local tools."""
import asyncio
import hashlib
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from gas.agent.runtime import authz, godot4, intake, project, readonly_worker, transactions
from gas.agent.runtime.provider_contracts import ToolCallEnvelope
from gas.agent.runtime.tool_bridge import ToolBridge
from test_core_hardening_h1 import Capture, DONE, call
from test_r5_r7_main_chain_runtime import _make_agent


class HardeningTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.agent, _, _, self.pid, _, self.sid, _, self.root, _ = _make_agent(self.base)
        self.ctx = dict(projectId=self.pid, sessionId=self.sid, engineKind="web", mode="agent",
                        context_ok=lambda: True, root=self.root, dataDir=self.base / "data", runId="test")

    async def native(self, adapter, **kwargs):
        return await self.agent.run_turn(session_id=self.sid, user_text="测试", mode="agent",
                                         allow_studio=False, tool_mode="native",
                                         provider_adapter=adapter, **kwargs)

    async def scene_write(self):
        (self.root / "project.godot").write_text('[application]\nconfig/name="Test"\n')
        self.scene = self.root / "scenes/main.tscn"
        self.scene.parent.mkdir()
        self.original = ('\ufeff[gd_scene format=3]\r\n\r\n[node name="Root" type="Node2D"]\r\n').encode()
        self.scene.write_bytes(self.original)
        args = dict(path="scenes/main.tscn", ops=[dict(op="add_node", name="Child", type="Node", parent=".")])
        adapter = Capture([[call("tools.load", domain="godot")],
                           [call("tools.call", "b", tool="godot.patch_scene", argsJson=json.dumps(args))], DONE])
        await self.native(adapter)
        load, write = adapter.submitted_results
        self.assertIn("godot.patch_scene", str(load.data))
        self.assertNotIn("godot.undo", str(load.data))
        self.assertTrue(write.ok and write.verified and write.undoable, write)
        self.assertNotIn("godotundo:", str(write.to_model_payload()))
        self.assertIn(b"Child", self.scene.read_bytes())
        return write.operation_id

    async def undo(self, oid):
        adapter = Capture([[call("operation.undo", "u", operationId=oid, scope="operation")], DONE])
        await self.native(adapter)
        return adapter.submitted_results[0]

    async def test_unified_undo_restores_exact_bytes_and_readback(self):
        oid = await self.scene_write()
        undo = await self.undo(oid)
        self.assertTrue(undo.ok and undo.verified, undo)
        self.assertEqual(self.scene.read_bytes(), self.original)
        restored = undo.data["restoredFiles"][0]
        self.assertEqual(restored["operationId"], oid)
        self.assertEqual(restored["path"], "scenes/main.tscn")
        self.assertEqual(restored["sha256"], hashlib.sha256(self.original).hexdigest())
        self.assertFalse((await self.undo(oid)).ok)

    async def test_unified_undo_preserves_manual_edit(self):
        oid = await self.scene_write()
        manual = self.scene.read_bytes().replace(b"\n", b"\r\n")
        self.scene.write_bytes(manual)
        result = await self.undo(oid)
        self.assertFalse(result.ok)
        self.assertEqual(self.scene.read_bytes(), manual)
        self.assertEqual(result.data["code"], "VERSION_CONFLICT")

    async def test_scene_lock_scope_and_commit_race(self):
        args = dict(path="a.tscn", ops=[dict(op="add_node", name="Child", type="Node", parent=".")])
        scene = self.root / "a.tscn"
        scene.write_text('[gd_scene format=3]\n\n[node name="Root" type="Node"]\n')
        for flags in (dict(lockedObjects=["a.tscn"]), dict(worker=True), dict(previewOnly=True), dict(readOnly=True)):
            self.assertFalse(authz.authorize_operation({**self.ctx, **flags}, "godot.patch_scene", args)["allowed"])
        self.assertFalse(authz.authorize_operation(self.ctx, "godot.undo", {})["allowed"])

        def human_save():
            scene.write_bytes(b"manual")

        self.ctx["_checkCommitBoundary"] = human_save
        result = await godot4.invoke(None, "godot.patch_scene", args, self.ctx)
        self.assertEqual(result["code"], "VERSION_CONFLICT")
        self.assertEqual(scene.read_bytes(), b"manual")

    def calls(self, names):
        return [ToolCallEnvelope(call_id=str(i), provider_call_id=str(i), project_id=self.pid,
                                 session_id=self.sid, scope_epoch="", name=name, arguments={"path": str(i)})
                for i, name in enumerate(names)]

    async def test_bridge_barriers_and_deterministic_order(self):
        order = []
        active = peak = 0

        async def trace(agent, ctx, decision, reg, step, **kwargs):
            nonlocal active, peak
            i = int(decision.args["path"])
            if decision.tool == "project.read":
                active += 1
                peak = max(active, peak)
                order.append((i, ctx["worker"], ctx["mode"], ctx["readOnly"]))
                await asyncio.sleep(.03 if i == 0 else .002)
                active -= 1
            else:
                order.append((i, active, ctx.get("worker"), ctx["mode"]))
            return dict(ok=True, verified=True, mutated=False, summary=str(i))

        calls = self.calls(["project.read"] * 4 + ["project.create"] + ["project.read"] * 2)
        with patch.object(transactions, "execute", trace):
            results = await ToolBridge().execute_batch(self.agent, self.ctx, calls, step=1)
        self.assertEqual(peak, 3)
        self.assertEqual(order[4], (4, 0, None, "agent"))
        self.assertTrue(all(row[1:] == (True, "ask", True) for row in order if row[0] != 4))
        self.assertEqual([r.summary for r in results], list("0123456"))
        self.assertNotIn("worker", self.ctx)

    async def test_stateful_observations_stay_serial(self):
        observed = []

        async def trace(i, ctx):
            observed.append((i, ctx is self.ctx))
            await asyncio.sleep(.001)
            observed.append(i)

        await readonly_worker.run_read_batch(self.agent, self.ctx, [("evidence.read", {}), ("tools.describe", {})],
                                             trace, None)
        self.assertEqual(observed, [(0, True), 0, (1, True), 1])

    async def test_pending_reconciliation_never_runs_in_worker(self):
        calls = [("project.read", {"path": f"{i}.txt"}) for i in range(2)]

        async def check(i, ctx):
            return (i, ctx is self.ctx)

        with patch.object(self.agent.journal, "pending_fence", return_value=("key", {})):
            result = await readonly_worker.run_read_batch(self.agent, self.ctx, calls, check, None)
        self.assertEqual(result, [(0, True), (1, True)])

    async def test_bridge_timeout_is_local(self):
        async def trace(agent, ctx, decision, *args, **kwargs):
            if decision.args["path"] == "0":
                await asyncio.sleep(2)
            return dict(ok=True, verified=True)

        pool = readonly_worker.ReadOnlyWorkerPool(timeout_sec=.05)
        with patch.object(transactions, "execute", trace), patch.object(readonly_worker, "ReadOnlyWorkerPool", return_value=pool):
            rows = await ToolBridge().execute_batch(self.agent, self.ctx, self.calls(["project.read"] * 2), step=1)
        self.assertEqual(rows[0].error_code, "READ_TIMEOUT")
        self.assertTrue(rows[1].ok)

    async def test_native_real_parallel_io(self):
        original = project._invoke
        barrier = threading.Barrier(2, timeout=2)
        threads = set()

        def trace(name, args, ctx, pending):
            if name == "project.read":
                threads.add(threading.get_ident())
                barrier.wait()
            return original(name, args, ctx, pending)

        (self.root / "b.txt").write_text("two")
        adapter = Capture([[call("project.read", path="notes.txt"), call("project.read", "b", path="b.txt")], DONE])
        with patch.object(project, "_invoke", trace):
            await self.native(adapter)
        self.assertEqual(len(threads), 2)
        self.assertEqual([r.data.get("content") for r in adapter.submitted_results], ["hello world", "two"])

    async def test_compat_observe_order(self):
        from test_batch29_usability_sprint import _SequenceClient
        (self.root / "b.txt").write_text("two")
        client = _SequenceClient([
            dict(kind="observe", calls=[dict(tool="project.read", args=dict(path=p)) for p in ("notes.txt", "b.txt")]),
            dict(kind="finish", message="完成。", outcome="answer")])
        resolve = intake.resolve
        real = project.invoke
        completed = []

        async def trace(agent, name, args, ctx):
            if args["path"] == "notes.txt":
                await asyncio.sleep(.04)
            result = await real(agent, name, args, ctx)
            completed.append((args["path"], ctx.get("worker"), result["ok"]))
            return result

        with patch.object(intake, "resolve", lambda a, r: (resolve(a, r)[0], client)), patch.object(project, "invoke", trace):
            res = await self.agent.run_turn(session_id=self.sid, user_text="测试", mode="agent", allow_studio=False)
        self.assertEqual(completed, [("b.txt", True, True), ("notes.txt", True, True)])
        events = self.agent.journal.events(res["runId"])
        self.assertEqual([e["data"]["target"] for e in events if e["kind"] == "tool"], ["notes.txt", "b.txt"])
