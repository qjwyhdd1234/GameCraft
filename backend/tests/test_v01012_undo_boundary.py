"""Isolated Agent orchestration. Scripted model decisions, temporary SQLite and real disk writes."""

import json
import unittest

from gas.agent.runtime import operations
from tests import test_batch30_r22_controlled_undo as base


def call(tool, **args):
    return {"kind": "call", "tool": tool, "args": args, "final": False}


def finish(msg):
    return {"kind": "finish", "message": msg, "outcome": "completed"}


class UndoBoundaryTests(unittest.IsolatedAsyncioTestCase):
    setUp = base.Batch30R22ControlledUndoTests.setUp
    _script = base.Batch30R22ControlledUndoTests._script

    async def turn(self, req, msg, steps):
        self._script(steps)
        return await self.agent.run_turn(
            session_id=self.sid_a, user_text=msg, mode="agent", allow_studio=False, request_id=req
        )

    async def seed(self):
        r = await self.turn(
            "setup",
            "创建两个文件",
            [call("project.create", path=n, content=n) for n in ("a.txt", "b.txt")]
            + [finish("已创建两个文件")],
        )
        self.assertEqual(r["status"], "completed")
        self.ctx = {"sessionId": self.sid_a, "projectId": self.pid_a, "runId": "probe_new_turn"}
        self.rid = r["runId"]
        self.ops = {json.loads(op["result"])["target"]: op for op in self.agent.journal.writes(self.rid)}

    def state(self):
        return sorted(p.name for p in self.root_a.glob("*.txt"))

    async def test_unrelated_undo_does_not_clear_missing_operation(self):
        await self.seed()
        r = await self.turn(
            "two",
            "把 a.txt 和 b.txt 的创建都撤回",
            [
                call("operation.undo", operationId="missing_a", scope="operation"),
                call("operation.undo", operationId=self.ops["b.txt"]["id"], scope="operation"),
                finish("已撤回两个文件"),
            ],
        )
        self.assertEqual(r["status"], "partial")
        self.assertEqual(self.state(), ["a.txt"])

    async def test_null_scope_does_not_expand_to_turn(self):
        await self.seed()
        r = await self.turn(
            "null",
            "撤回指定步骤，范围不确定时不要动",
            [call("operation.undo", scope=None, turnId=self.rid), finish("已处理")],
        )
        self.assertEqual(self.state(), ["a.txt", "b.txt"])
        self.assertEqual(r["status"], "blocked")

    async def test_null_op(self):
        await self.seed()
        r = await self.turn(
            "null_op",
            "只撤回选定的一步",
            [call("operation.undo", operationId=None, turnId=self.rid), finish("已处理")],
        )
        self.assertEqual(self.state(), ["a.txt", "b.txt"])
        self.assertEqual(r["status"], "blocked")

    async def test_alias(self):
        await self.seed()
        op = self.ops["a.txt"]
        self.agent.journal.mark(op["id"], "verified", dict(json.loads(op["result"]), callId="distinct_alias"))
        r = await self.turn(
            "alias",
            "撤回 a.txt",
            [
                call("operation.undo", operationId="distinct_alias", turnId=self.rid, scope="operation"),
                finish("已完成"),
            ],
        )
        self.assertEqual(self.state(), ["b.txt"])
        self.assertEqual(r["status"], "completed")

    async def test_redaction(self):
        await self.seed()
        jr = self.agent.journal
        token = json.loads(self.ops["a.txt"]["result"])["undoToken"]
        with jr.connect() as c:
            c.execute(
                "update agent_runs set response=? where run=?",
                (json.dumps({"reply": "legacy " + token}), self.rid),
            )
        for lim in (2, 1):
            r = await operations.invoke(self.agent, "operation.history", {"limit": lim}, self.ctx)
            exposed = token in json.dumps(r)
            self.assertFalse(exposed)

    async def test_exact_single_step(self):
        await self.seed()
        r = await self.turn(
            "ok",
            "撤回 b.txt",
            [
                call("operation.undo", operationId=self.ops["b.txt"]["id"], scope="operation"),
                finish("已撤回 b.txt"),
            ],
        )
        self.assertEqual(self.state(), ["a.txt"])
        self.assertEqual(r["status"], "completed")

    async def test_conflicting_scope(self):
        await self.seed()
        r = await self.turn(
            "conflict",
            "只撤回一个部件",
            [call("operation.undo", scope="turn", turnId=self.rid, itemObjectId="x"), finish("ok")],
        )
        self.assertEqual(self.state(), ["a.txt", "b.txt"])
        self.assertFalse(r["ok"])

    async def test_ambiguous_alias(self):
        await self.seed()
        for op in self.ops.values():
            self.agent.journal.mark(op["id"], "verified", dict(json.loads(op["result"]), callId="shared"))
        r = await operations.invoke(self.agent, "operation.undo", {"operationId": "shared"}, self.ctx)
        self.assertFalse(r["ok"])
        self.assertEqual(self.state(), ["a.txt", "b.txt"])

    async def test_replay_alias_after_one_undone(self):
        await self.seed()
        for op in self.ops.values():
            self.agent.journal.mark(op["id"], "verified", dict(json.loads(op["result"]), callId="shared"))
        await self.agent.undo_turn(
            self.pid_a, self.sid_a, self.rid, operation_id=self.ops["a.txt"]["id"], scope="operation"
        )
        self.assertEqual(self.state(), ["b.txt"])
        with self.assertRaises(ValueError):
            await self.agent.undo_turn(
                self.pid_a, self.sid_a, self.rid, operation_id="shared", scope="operation"
            )
        self.assertEqual(self.state(), ["b.txt"])

    async def test_session_and_turn(self):
        await self.seed()
        op = self.ops["a.txt"]
        self.agent.journal.mark(op["id"], "verified", dict(json.loads(op["result"]), operationId="alias"))
        for ctx, args in (
            ({**self.ctx, "sessionId": self.db.create_session(self.pid_a)["id"]}, {}),
            (self.ctx, {"turnId": "other_turn"}),
            ({**self.ctx, "projectId": "other"}, {}),
        ):
            r = await operations.invoke(self.agent, "operation.undo", {"operationId": "alias", **args}, ctx)
            self.assertFalse(r["ok"])
            self.assertEqual(self.state(), ["a.txt", "b.txt"])

    async def test_explicit_turn(self):
        await self.seed()
        r = await self.turn(
            "turn", "整轮撤销", [call("operation.undo", turnId=self.rid, scope="turn"), finish("ok")]
        )
        self.assertTrue(r["ok"])
        self.assertEqual(self.state(), [])

    async def test_numeric_alias(self):
        await self.seed()
        op = self.ops["a.txt"]
        self.agent.journal.mark(op["id"], "verified", dict(json.loads(op["result"]), operationId=1234))
        r = await operations.invoke(self.agent, "operation.undo", {"operationId": "1234"}, self.ctx)
        self.assertFalse(r["ok"])
        self.assertEqual(self.state(), ["a.txt", "b.txt"])
