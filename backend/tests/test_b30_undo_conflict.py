"""Batch 3.0 Round 2 A1-03: Partial undo conflict persistence and user-edit protection."""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from gas.agent.runtime import loop, transactions
from gas.agent.runtime.journal import Journal
from gas.db import StudioDB
import tests.test_batch29_usability_sprint as _b29


class Batch30UndoConflictTests(unittest.TestCase):
    def _run_two_file_undo(self, *, tamper_first_file: bool):
        async def _go():
            with tempfile.TemporaryDirectory() as td:
                root = Path(td).resolve()
                proj_dir = root / "proj"
                data_dir = root / "data"
                proj_dir.mkdir(parents=True, exist_ok=True)
                data_dir.mkdir(parents=True, exist_ok=True)

                db = StudioDB(data_dir / "gamecraft.db")
                journal = Journal(db)
                cfg = _b29._FakeConfigStore("proj_1", proj_dir)
                sess = db.create_session("proj_1", "undo-conflict", "test_mock")
                sid = sess["id"]

                agent = SimpleNamespace(
                    db=db,
                    journal=journal,
                    config_store=cfg,
                    rules_store=_b29._FakeRulesStore(),
                    policy_store=_b29._FakePolicyStore(),
                    steer_broker=_b29._FakeSteerBroker(),
                    studio_bridge=None,
                    write_lock=asyncio.Lock(),
                    running={},
                    viewport_stream=None,
                    control_plane=None,
                    usage_ledger=SimpleNamespace(record_turn=lambda *a, **kw: None),
                )

                client = _b29._SequenceClient(
                    [
                        {
                            "kind": "call",
                            "tool": "project.create",
                            "args": {"path": "a.lua", "content": "-- file A\nreturn 1\n"},
                        },
                        {
                            "kind": "call",
                            "tool": "project.create",
                            "args": {"path": "b.lua", "content": "-- file B\nreturn 2\n"},
                        },
                        {"kind": "finish", "message": "已创建 a.lua 和 b.lua。", "outcome": "completed"},
                    ]
                )

                orig_resolve = loop.intake.resolve

                def _fake_resolve(ag, req):
                    ctx = {
                        "sessionId": sid,
                        "projectId": "proj_1",
                        "requestId": "req_undo_conflict_1",
                        "mode": "agent",
                        "origin": "chat",
                        "worker": False,
                        "previewOnly": False,
                        "allowStudio": False,
                        "root": proj_dir,
                        "dataDir": data_dir,
                        "selection": [],
                        "selectionDetails": [],
                        "focusedPartPaths": [],
                        "modelContext": {},
                        "activeTask": agent.journal.get_active_task(sid, "proj_1"),
                        "instruction": req["user_text"],
                        "context_ok": lambda: True,
                    }
                    return ctx, client

                loop.intake.resolve = _fake_resolve
                try:
                    res = await loop.run(
                        agent,
                        {"session_id": sid, "project_id": "proj_1", "user_text": "创建 a.lua 和 b.lua", "mode": "agent"},
                    )
                finally:
                    loop.intake.resolve = orig_resolve

                self.assertEqual(res["status"], "completed")
                self.assertTrue(res["undoable"])
                rid = res["runId"]
                file_a = proj_dir / "a.lua"
                file_b = proj_dir / "b.lua"
                self.assertTrue(file_a.is_file())
                self.assertTrue(file_b.is_file())

                ops_before = {
                    json.loads(op["result"] or "{}").get("target"): op["id"]
                    for op in journal.writes(rid)
                }
                op_a = ops_before["a.lua"]
                op_b = ops_before["b.lua"]

                if tamper_first_file:
                    file_a.write_text("-- manual user edit\nreturn 999\n", encoding="utf-8")

                undo_res = await transactions.undo(agent, "proj_1", sid, rid)
                reloaded_journal = Journal(StudioDB(data_dir / "gamecraft.db"))
                ops_after = {op["id"]: op["state"] for op in reloaded_journal.writes(rid)}
                saved_run = reloaded_journal.lookup(sid, "proj_1", rid)
                saved_response = json.loads(saved_run["response"])
                tasks_after = reloaded_journal.list_tasks(sid, "proj_1")

                return {
                    "undo_res": undo_res,
                    "a_exists": file_a.is_file(),
                    "a_text": file_a.read_text(encoding="utf-8") if file_a.is_file() else None,
                    "b_exists": file_b.is_file(),
                    "op_a": op_a,
                    "op_b": op_b,
                    "ops_after": ops_after,
                    "saved_response": saved_response,
                    "tasks_after": tasks_after,
                }

        return asyncio.run(_go())

    def test_a1_03_partial_undo_conflict_persists_receipt_and_protects_user_edit(self):
        out = self._run_two_file_undo(tamper_first_file=True)
        undo_res = out["undo_res"]
        op_a, op_b = out["op_a"], out["op_b"]

        self.assertFalse(undo_res["ok"])
        self.assertTrue(out["a_exists"])
        self.assertIn("manual user edit", out["a_text"] or "")
        self.assertFalse(out["b_exists"])
        self.assertEqual(out["ops_after"][op_b], "undone")
        self.assertEqual(out["ops_after"][op_a], "verified")

        self.assertEqual(undo_res["undoneOperationIds"], [op_b])
        self.assertEqual(undo_res["remainingOperationIds"], [op_a])
        self.assertEqual(undo_res["failedOperationId"], op_a)
        self.assertTrue(undo_res["partialUndo"])
        self.assertEqual(undo_res["remainingCount"], 1)

        # Every persisted receipt copy must mark op_b undone/non-undoable and retain op_a.
        saved = out["saved_response"]
        receipt_copies = [
            saved["operationReceipt"],
            saved["workflow"]["operationReceipt"],
            saved["assistantMessage"]["meta"]["operationReceipt"],
            saved["assistantMessage"]["meta"]["workflow"]["operationReceipt"],
        ]
        for rec in receipt_copies:
            self.assertTrue(rec["undoable"])
            self.assertTrue(rec["partialUndo"])
            self.assertEqual(rec["remainingOperationIds"], [op_a])
            self.assertIn(op_b, rec["undoneOperationIds"])
            by_id = {item["operationId"]: item for item in rec.get("recoveries") or []}
            self.assertFalse(by_id[op_b]["undoable"])
            self.assertTrue(by_id[op_b]["undone"])
            self.assertTrue(by_id[op_a]["undoable"])
            self.assertFalse(by_id[op_a]["undone"])

        # Task completedOps must also remove op_b while keeping op_a.
        completed_ids = [op.get("callId") for op in out["tasks_after"][0]["completedOps"]]
        self.assertNotIn(op_b, completed_ids)
        self.assertIn(op_a, completed_ids)

    def test_a1_03_clean_turn_undo_without_conflict_marks_all_undone(self):
        out = self._run_two_file_undo(tamper_first_file=False)
        self.assertTrue(out["undo_res"]["ok"])
        self.assertFalse(out["a_exists"])
        self.assertFalse(out["b_exists"])
        self.assertEqual(out["ops_after"][out["op_a"]], "undone")
        self.assertEqual(out["ops_after"][out["op_b"]], "undone")
        self.assertFalse(out["saved_response"]["operationReceipt"]["undoable"])
        self.assertEqual(out["saved_response"]["operationReceipt"]["status"], "undone")

    def test_a1_03_exception_after_first_undo_persists_partial_receipt(self):
        from unittest.mock import patch
        from gas.agent.runtime import project as _project

        async def _go():
            with tempfile.TemporaryDirectory() as td:
                root = Path(td).resolve()
                proj_dir = root / "proj"
                data_dir = root / "data"
                proj_dir.mkdir(parents=True, exist_ok=True)
                data_dir.mkdir(parents=True, exist_ok=True)

                db = StudioDB(data_dir / "gamecraft.db")
                journal = Journal(db)
                cfg = _b29._FakeConfigStore("proj_1", proj_dir)
                sess = db.create_session("proj_1", "undo-exc", "test_mock")
                sid = sess["id"]

                agent = SimpleNamespace(
                    db=db,
                    journal=journal,
                    config_store=cfg,
                    rules_store=_b29._FakeRulesStore(),
                    policy_store=_b29._FakePolicyStore(),
                    steer_broker=_b29._FakeSteerBroker(),
                    studio_bridge=None,
                    write_lock=asyncio.Lock(),
                    running={},
                    viewport_stream=None,
                    control_plane=None,
                    usage_ledger=SimpleNamespace(record_turn=lambda *a, **kw: None),
                )

                client = _b29._SequenceClient(
                    [
                        {"kind": "call", "tool": "project.create", "args": {"path": "a.lua", "content": "return 1\n"}},
                        {"kind": "call", "tool": "project.create", "args": {"path": "b.lua", "content": "return 2\n"}},
                        {"kind": "finish", "message": "已创建 a.lua 和 b.lua。", "outcome": "completed"},
                    ]
                )
                orig_resolve = loop.intake.resolve

                def _fake_resolve(ag, req):
                    return {
                        "sessionId": sid, "projectId": "proj_1", "requestId": "req_undo_exc_1",
                        "mode": "agent", "origin": "chat", "worker": False, "previewOnly": False,
                        "allowStudio": False, "root": proj_dir, "dataDir": data_dir,
                        "selection": [], "selectionDetails": [], "focusedPartPaths": [],
                        "modelContext": {}, "activeTask": agent.journal.get_active_task(sid, "proj_1"),
                        "instruction": req["user_text"], "context_ok": lambda: True,
                    }, client

                loop.intake.resolve = _fake_resolve
                try:
                    res = await loop.run(
                        agent,
                        {"session_id": sid, "project_id": "proj_1", "user_text": "创建 a.lua 和 b.lua", "mode": "agent"},
                    )
                finally:
                    loop.intake.resolve = orig_resolve

                rid = res["runId"]
                file_a, file_b = proj_dir / "a.lua", proj_dir / "b.lua"
                file_a.write_text("return 9\n", encoding="utf-8")
                ops_before = {json.loads(op["result"] or "{}").get("target"): op["id"] for op in journal.writes(rid)}
                op_a, op_b = ops_before["a.lua"], ops_before["b.lua"]

                orig_invoke = _project.invoke

                async def _boom_on_second(ag, name, args, ctx):
                    if name == "project.undo" and not file_b.exists():
                        raise RuntimeError("injected exception after first undo")
                    return await orig_invoke(ag, name, args, ctx)

                with patch.object(_project, "invoke", _boom_on_second):
                    with self.assertRaisesRegex(RuntimeError, "injected exception after first undo"):
                        await transactions.undo(agent, "proj_1", sid, rid, scope="turn")

                reopened = Journal(StudioDB(data_dir / "gamecraft.db"))
                states = {op["id"]: op["state"] for op in reopened.writes(rid)}
                self.assertFalse(file_b.exists())
                self.assertEqual(file_a.read_text(encoding="utf-8"), "return 9\n")
                self.assertEqual(states[op_b], "undone")
                self.assertEqual(states[op_a], "unknown")

                saved = json.loads(reopened.lookup(sid, "proj_1", rid)["response"])["operationReceipt"]
                by_id = {i["operationId"]: i for i in saved.get("recoveries", [])}
                self.assertTrue(by_id[op_b]["undone"])
                self.assertFalse(by_id[op_b]["undoable"])

        asyncio.run(_go())


if __name__ == "__main__":
    unittest.main()
