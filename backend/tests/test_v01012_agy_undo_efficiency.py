"""v0.10.12 regression tests: enriched operation.history metadata for faster undo convergence."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from gas.agent.runtime import operations
from gas.agent.runtime.journal import Journal
from gas.db import StudioDB


class _StubAgent:
    def __init__(self, journal: Journal) -> None:
        self.journal = journal


class TestAgyUndoEfficiency(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="gc_v01012_undo_eff_")
        self.data_dir = Path(self._tmp.name)
        self.db = StudioDB(self.data_dir / "db.sqlite")
        self.journal = Journal(self.db)
        self.pid_a = "proj_a"
        self.sid_a = "sess_a"
        self.pid_b = "proj_b"
        self.sid_b = "sess_b"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _seed_turn(
        self,
        session: str,
        project: str,
        request_id: str,
        ops: list[tuple[str, str, dict]],
        reply: str,
        *,
        state: str = "completed",
    ) -> str:
        rid, _ = self.journal.accept(session, project, request_id, f"hash_{request_id}", {})
        for seq, (tool, op_state, result) in enumerate(ops, start=1):
            key = self.journal.reserve(rid, tool, f"fp_{request_id}_{seq}", seq)
            self.journal.mark(key, op_state, result)
        self.journal.finish(rid, state, {"runId": rid, "status": state, "reply": reply})
        return rid

    def test_operation_history_includes_turn_summary_count_and_changed_lines_without_token(self) -> None:
        self._seed_turn(
            self.sid_a,
            self.pid_a,
            "req_patch_speed",
            [
                (
                    "project.patch",
                    "verified",
                    {
                        "ok": True,
                        "verified": True,
                        "effect": "patch",
                        "target": "src/game.js",
                        "summary": "project.patch verified",
                        "changedLines": "L8: const PLAYER_SPEED = 720;\n",
                        "undoToken": "secret_undo_token_123",
                    },
                )
            ],
            "已将 src/game.js 第 8 行 PLAYER_SPEED 从 660 改为 720。\n未改动 index.html。",
        )
        rows = self.journal.list_recent_operations(self.sid_a, self.pid_a, limit=10, undoable_only=True)
        self.assertEqual(len(rows), 1)
        item = rows[0]
        self.assertEqual(item["target"], "src/game.js")
        self.assertEqual(item["summary"], "project.patch verified")
        self.assertEqual(item["changedLines"], "L8: const PLAYER_SPEED = 720;")
        self.assertEqual(item["turnOperationCount"], 1)
        self.assertEqual(
            item["turnSummary"],
            "已将 src/game.js 第 8 行 PLAYER_SPEED 从 660 改为 720。 未改动 index.html。",
        )
        self.assertTrue(item["undoable"])
        self.assertNotIn("undoToken", json.dumps(item, ensure_ascii=False))
        self.assertNotIn("secret_undo_token_123", json.dumps(item, ensure_ascii=False))

    def test_turn_summary_redacts_if_reply_echoes_undo_token_and_stays_isolated(self) -> None:
        token = "project_secret_tok_xyz"
        self._seed_turn(
            self.sid_a,
            self.pid_a,
            "req_leak_guard",
            [
                (
                    "project.patch",
                    "verified",
                    {
                        "ok": True,
                        "effect": "patch",
                        "target": "a.js",
                        "summary": "project.patch verified",
                        "undoToken": token,
                    },
                ),
                (
                    "project.patch",
                    "verified",
                    {
                        "ok": True,
                        "effect": "patch",
                        "target": "b.js",
                        "summary": "project.patch verified",
                        "undoToken": "project_other_tok",
                    },
                ),
            ],
            f"Modified a.js and b.js with leaked {token}",
        )
        rows_a = self.journal.list_recent_operations(self.sid_a, self.pid_a, limit=10)
        self.assertEqual(len(rows_a), 2)
        op_a = next(r for r in rows_a if r["target"] == "a.js")
        self.assertEqual(op_a["turnOperationCount"], 2)
        self.assertNotIn("turnSummary", op_a)
        self.assertNotIn(token, json.dumps(rows_a, ensure_ascii=False))

        # Cross-session/project isolation: project B must not see project A history.
        rows_b = self.journal.list_recent_operations(self.sid_b, self.pid_b, limit=10)
        self.assertEqual(rows_b, [])

    def test_turn_operation_count_ignores_limit_cutoff_and_excludes_undo_ops(self) -> None:
        rid = self._seed_turn(
            self.sid_a,
            self.pid_a,
            "req_multi_op",
            [
                (
                    "project.create",
                    "verified",
                    {"ok": True, "effect": "create", "target": "f1.js", "undoToken": "tok1"},
                ),
                (
                    "project.create",
                    "verified",
                    {"ok": True, "effect": "create", "target": "f2.js", "undoToken": "tok2"},
                ),
            ],
            "Created f1.js and f2.js.",
        )
        # Add an operation.undo row in the same run (should not inflate turnOperationCount).
        undo_key = self.journal.reserve(rid, "operation.undo", "fp_undo_in_same_run", 3)
        self.journal.mark(undo_key, "verified", {"ok": True, "effect": "undo", "target": "f2.js"})

        rows = self.journal.list_recent_operations(self.sid_a, self.pid_a, limit=1, undoable_only=True)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["turnOperationCount"], 2)
        self.assertEqual(rows[0]["turnSummary"], "Created f1.js and f2.js.")

    def test_turn_summary_truncates_and_handles_missing_or_malformed_response(self) -> None:
        long_reply = "修改说明 " * 80
        rid_long = self._seed_turn(
            self.sid_a,
            self.pid_a,
            "req_long_reply",
            [
                (
                    "project.patch",
                    "verified",
                    {"ok": True, "effect": "patch", "target": "x.js", "undoToken": "tok_long"},
                )
            ],
            long_reply,
        )
        rid_bad, _ = self.journal.accept(self.sid_a, self.pid_a, "req_bad_json", "hash_bad", {})
        bad_key = self.journal.reserve(rid_bad, "project.patch", "fp_bad_1", 1)
        self.journal.mark(bad_key, "verified", {"ok": True, "effect": "patch", "target": "y.js", "undoToken": "tok_bad"})
        with self.journal.connect() as conn:
            conn.execute("UPDATE agent_runs SET state='completed', response='{not valid json' WHERE run=?", (rid_bad,))

        rows = self.journal.list_recent_operations(self.sid_a, self.pid_a, limit=10)
        row_long = next(r for r in rows if r["turnId"] == rid_long)
        row_bad = next(r for r in rows if r["turnId"] == rid_bad)
        self.assertLessEqual(len(row_long["turnSummary"]), 160)
        self.assertNotIn("turnSummary", row_bad)
        self.assertEqual(row_bad["turnOperationCount"], 1)

    async def test_operations_invoke_history_surfaces_enriched_metadata(self) -> None:
        self._seed_turn(
            self.sid_a,
            self.pid_a,
            "req_ops_invoke",
            [
                (
                    "project.patch",
                    "verified",
                    {
                        "ok": True,
                        "effect": "patch",
                        "target": "src/game.js",
                        "summary": "project.patch verified",
                        "undoToken": "secret_via_invoke",
                    },
                )
            ],
            "仅调整了飞船速度 PLAYER_SPEED: 660 -> 720。",
        )
        out = await operations.invoke(
            _StubAgent(self.journal),
            "operation.history",
            {"limit": 5, "undoableOnly": True},
            {"sessionId": self.sid_a, "projectId": self.pid_a},
        )
        self.assertTrue(out["ok"])
        op = out["data"]["operations"][0]
        self.assertEqual(op["turnSummary"], "仅调整了飞船速度 PLAYER_SPEED: 660 -> 720。")
        self.assertEqual(op["turnOperationCount"], 1)
        self.assertNotIn("secret_via_invoke", json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
