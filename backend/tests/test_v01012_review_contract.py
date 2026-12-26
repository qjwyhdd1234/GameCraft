"""Permanent repository contract checks migrated from Codex c9c322a-audit/test_review_contract.py.

Preserves all 11 assertion meanings without requiring live models, desktop, or Studio.
"""

from __future__ import annotations

import json
import unittest

import test_v01012_desktop_journey as base
from gas.agent.runtime import evidence, tasks
from test_v01012_desktop_journey import _call, _finish, _observe


def _find_field(tree, key):
    if isinstance(tree, dict) and key in tree:
        return tree[key]
    if isinstance(tree, (dict, list)):
        values = tree.values() if isinstance(tree, dict) else tree
        for v in values:
            found = _find_field(v, key)
            if found is not None:
                return found
    return None


def _compact(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


class ReviewContractTests(unittest.IsolatedAsyncioTestCase):
    _script = base.V01012DesktopJourneyAcceptanceTests._script
    _turn = base.V01012DesktopJourneyAcceptanceTests._turn

    def setUp(self) -> None:
        base.V01012DesktopJourneyAcceptanceTests.setUp(self)
        self.pid = self.pid_a
        self.old = self.sid_a
        self.new = self.db.create_session(self.pid, "Day2")["id"]
        self.j = self.agent.journal
        self.path = self.root_a / "game.js"
        self.path.write_bytes(b"const speed = 660;\n")

    def ctx(self, sid: str) -> dict:
        return dict(
            dataDir=self.data,
            projectId=self.pid,
            sessionId=sid,
            context_ok=lambda: True,
            root=self.root_a,
        )

    async def seed(self) -> str:
        def edit(p):
            v = p["results"][-1]["version"]
            return _call("project.patch", path="game.js", oldText="660", newText="760", baseVersion=v)

        out = await self._turn("seed", "加快速度", [_observe("project.read", path="game.js"), edit, _finish("完成")])
        self.assertTrue(out["ok"])
        self.assertEqual(self.path.read_bytes(), b"const speed = 760;\n")
        return out["runId"]

    async def read(self, key: str, args: dict) -> dict:
        await self._turn(key, "检查回执", [_observe("evidence.read", **args), _finish("已检查", "answer")])
        return self.prompts[-1]["results"][-1]

    async def test_receipt_is_usable_in_next_request(self) -> None:
        rid = await self.seed()
        r = await self.read("receipt", dict(runId=rid, kind="receipt"))
        self.assertTrue(r["ok"])
        self.assertNotIn("undoToken", _compact(r))
        self.assertNotIn("const speed", _compact(r))
        public = r["data"].get("receiptSummary") or r["data"].get("operationReceipt")
        self.assertTrue(public, "Successful lookup lacks a scoped receipt summary")
        self.assertIn("game.js", _compact(public))

    async def test_last_run_not_null(self) -> None:
        rid = await self.seed()
        r = await self.read("list", dict(kind="list"))
        last = r["data"]["lastRun"]
        self.assertTrue(
            last.get("runId") == rid and last.get("state") == "completed",
            "Last completed run and state should be available",
        )

    async def test_current_receipt_not_falsely_verified(self) -> None:
        r = await self.read("not_ready", dict(kind="receipt"))
        self.assertFalse(r.get("verified") and not (_find_field(r, "receiptSummary") or _find_field(r, "operationReceipt")))

    async def test_events_must_not_claim_a_partial_count_as_total(self) -> None:
        rid = await self.seed()
        for n in range(501):
            self.j.event(rid, "status", {"n": n})
        last = self.j.event(rid, "status", {"n": 501})
        r = await evidence.invoke(self.agent, "evidence.read", dict(kind="events", runId=rid, limit=4), self.ctx(self.old))
        d = r["data"]
        self.assertTrue(
            d.get("hasMore") or d.get("events", [])[-1]["seq"] == last,
            "Neither true tail nor more pages",
        )
        with self.j.connect() as con:
            actual = con.execute("select count(*) from agent_events where run=?", (rid,)).fetchone()[0]
        if d.get("totalEvents") is not None:
            self.assertEqual(d["totalEvents"], actual)

    async def test_no_foreign_handles_in_next_model_request(self) -> None:
        made = await tasks.invoke(self.agent, "task.create", dict(title="接着做速度调整"), self.ctx(self.old))
        tid = made["data"]["task"]["id"]
        await self._turn(
            "fresh",
            "看看这个工程之前的进度",
            [_observe("task.inspect", scope="project"), _finish("已看", "answer")],
            session_id=self.new,
        )
        prompt = self.prompts[-1]
        self.assertTrue(prompt["results"][-1]["ok"])
        self.assertIn("接着做速度调整", _compact(prompt))
        self.assertFalse(
            any(k in _compact(prompt) for k in (tid, self.old)),
            "Foreign task/session handle reached next model request",
        )

    async def test_original_session_keeps_ownership(self) -> None:
        made = await tasks.invoke(self.agent, "task.create", dict(title="继续搭建"), self.ctx(self.old))
        tid = made["data"]["task"]["id"]
        await tasks.invoke(self.agent, "task.resume", dict(scope="project", taskId=tid), self.ctx(self.new))
        self.assertTrue(self.j.get_task(tid, session=self.old, project=self.pid), "Original task moved")

    async def test_explicit_old_id_cannot_revive_cancelled_task(self) -> None:
        t = await tasks.invoke(self.agent, "task.create", dict(title="已放弃"), self.ctx(self.old))
        tid = t["data"]["task"]["id"]
        c = await tasks.invoke(self.agent, "task.cancel", dict(taskId=tid), self.ctx(self.old))
        self.assertTrue(c["ok"])
        await tasks.invoke(self.agent, "task.resume", dict(scope="project", taskId=tid), self.ctx(self.new))
        self.assertEqual(self.j.get_task(tid, project=self.pid)["status"], "cancelled")

    async def test_same_activity_does_not_reset_progress(self) -> None:
        batch = dict(kind="observe", calls=[dict(tool="operation.history", args={}), dict(tool="task.inspect", args={})])
        res = await self._turn("repeat", "检查当前进展", [batch] * 4 + [_finish("已读", "answer")])
        self.assertEqual(self.path.read_bytes(), b"const speed = 660;\n")
        self.assertGreaterEqual(_find_field(res, "maxNoNewInfoStreak") or 0, 2, "Repeated empty observations look new")

    async def test_longer_readable_slices_are_new_information(self) -> None:
        reads = [_observe("project.read_range", path="game.js", startLine=1, endLine=1, maxChars=n) for n in (6, 10, 14, 18)]
        res = await self._turn("slices", "检查这行的内容", reads + [_finish("已读", "answer")])
        self.assertEqual([len(p["results"][-1]["content"]) for p in self.prompts[1:]], [6, 10, 14, 18])
        self.assertEqual(_find_field(res, "maxNoNewInfoStreak"), 0)

    async def test_control_undo_preserves_changed_bytes(self) -> None:
        rid = await self.seed()
        op = next(x["id"] for x in self.j.writes(rid) if x["tool"] == "project.patch")
        user = b"const speed = 795;\n// edited by hand\n"
        self.path.write_bytes(user)
        fail = await self._turn("undo", "只撤销原修改", [_call("operation.undo", operationId=op, scope="operation"), _finish("有冲突", "answer")])
        self.assertFalse(fail["ok"])
        self.assertEqual(self.path.read_bytes(), user)
        self.assertFalse(fail["mutated"])

    async def test_control_own_session_history(self) -> None:
        rid = await self.seed()
        await self._turn("history", "看修改历史", [_observe("operation.history"), _finish("已读", "answer")])
        results = _compact(self.prompts[-1]["results"])
        self.assertIn(rid, results)
        self.assertIn("game.js", results)
        self.assertNotIn("undoToken", results)


if __name__ == "__main__":
    unittest.main(verbosity=2)
