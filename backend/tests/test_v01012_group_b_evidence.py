"""Permanent unit tests for Group B: evidence.read receipts, lastRun, and true tail/cursor events pagination."""

from __future__ import annotations

import json
import unittest

import test_v01012_desktop_journey as base
from gas.agent.runtime import evidence, loop as agent_loop
from test_v01012_desktop_journey import _call, _finish, _observe


def _dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


class GroupBEvidenceTests(unittest.IsolatedAsyncioTestCase):
    _script = base.V01012DesktopJourneyAcceptanceTests._script
    _turn = base.V01012DesktopJourneyAcceptanceTests._turn

    def setUp(self):
        base.V01012DesktopJourneyAcceptanceTests.setUp(self)
        self.pid = self.pid_a
        self.root_b = self.root_a.parent / "proj_b"
        self.root_b.mkdir(parents=True, exist_ok=True)
        self.pid_other = self.cfg.add_project(str(self.root_b))["activeProjectId"]
        self.cfg.save({**self.cfg.load(), "activeProjectId": self.pid})
        self.sid = self.sid_a
        self.sid_other = self.db.create_session(self.pid, "OtherSession")["id"]
        self.sid_proj_b = self.db.create_session(self.pid_other, "ProjBSession")["id"]
        self.j = self.agent.journal
        self.path = self.root_a / "game.js"
        self.path.write_bytes(b"const speed = 660;\n")

    def _ctx(self, *, project_id=None, session_id=None, run_id=""):
        pid = project_id or self.pid
        sid = session_id or self.sid
        root = self.root_a if pid == self.pid else self.root_b
        return {
            "dataDir": self.data,
            "projectId": pid,
            "sessionId": sid,
            "runId": run_id,
            "context_ok": lambda: True,
            "root": root,
        }

    async def _seed_patch(self, old="660", new="760"):
        def edit(p):
            v = p["results"][-1]["version"]
            return _call("project.patch", path="game.js", oldText=old, newText=new, baseVersion=v)

        out = await self._turn(
            f"seed_{old}_{new}",
            "加快速度",
            [_observe("project.read", path="game.js"), edit, _finish("完成")],
        )
        self.assertTrue(out["ok"])
        return out["runId"]

    def _insert_run(self, rid, *, session=None, project=None, state="completed", response=None, updated=None):
        import time

        ts = float(updated if updated is not None else time.time())
        sess = session or self.sid
        proj = project or self.pid
        with self.j.connect() as conn:
            conn.execute(
                "INSERT INTO agent_runs(run,session,project,request,hash,state,updated,response,scope) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (rid, sess, proj, f"req_{rid}", f"hash_{rid}", state, ts, response, json.dumps({})),
            )
        return rid

    def _insert_op(self, op_id, rid, tool, state, result, sequence=1):
        with self.j.connect() as conn:
            conn.execute(
                "INSERT INTO agent_operations(id,run,tool,fingerprint,state,result,sequence) "
                "VALUES(?,?,?,?,?,?,?)",
                (op_id, rid, tool, f"fp_{op_id}", state, json.dumps(result, ensure_ascii=False), sequence),
            )

    async def test_receipt_reads_response_column_and_redacts_secrets_and_source(self):
        rid = await self._seed_patch()
        r = await evidence.invoke(
            self.agent,
            "evidence.read",
            {"kind": "receipt", "runId": rid},
            self._ctx(),
        )
        self.assertTrue(r["ok"])
        self.assertTrue(r["verified"])
        self.assertEqual(r["data"]["receiptState"], "verified")
        self.assertEqual(r["data"]["runId"], rid)
        self.assertEqual(r["data"]["targetKind"], "explicit")
        self.assertNotIn("operationReceipt", r["data"])
        self.assertNotIn("workflow", r["data"])
        s = r["data"]["receiptSummary"]
        self.assertLessEqual(len(json.dumps(s, ensure_ascii=False)), 4000)
        self.assertEqual(s["runId"], rid)
        self.assertEqual(s["state"], "completed")
        self.assertGreaterEqual(s["operationsCount"], 1)
        self.assertGreaterEqual(s["writesCount"], 1)
        self.assertGreaterEqual(s["verifiedWritesCount"], 1)
        self.assertEqual(s["undoRequestedCount"], 0)
        self.assertGreaterEqual(s["currentlyUndoableCount"], 1)
        dumped = _dump(r)
        self.assertNotIn("undoToken", dumped)
        self.assertNotIn("const speed", dumped)
        self.assertNotIn("oldText", dumped)
        self.assertNotIn("newText", dumped)
        self.assertIn("game.js", dumped)

        patch_op = next(op for op in s["operations"] if op["tool"] == "project.patch")
        for key in (
            "operationId",
            "tool",
            "target",
            "status",
            "verified",
            "mutated",
            "versionAfter",
            "changedLines",
            "undoable",
            "directUndoAvailable",
            "conflictReason",
            "recoveryEligible",
        ):
            self.assertIn(key, patch_op)
        self.assertTrue(patch_op["verified"])
        self.assertTrue(patch_op["mutated"])
        self.assertTrue(patch_op["undoable"])
        self.assertTrue(patch_op["directUndoAvailable"])

    async def test_receipt_scrubs_embedded_undo_token_from_text_fields(self):
        rid = self._insert_run(
            "run_tok_scrub",
            state="completed",
            response=json.dumps({"status": "completed", "reply": "done"}),
        )
        secret_tok = "project_deadbeefcafebabe0123456789abcdef"
        self._insert_op(
            "call_tok_1",
            rid,
            "project.patch",
            "verified",
            {
                "target": f"src/game.js {secret_tok}",
                "changedLines": f"L1 ({secret_tok}) 1 line",
                "version": "ver_123",
                "undoToken": secret_tok,
                "content": "SECRET_SOURCE_BODY",
                "oldText": "OLD_SOURCE",
                "newText": "NEW_SOURCE",
                "mutated": True,
            },
            sequence=1,
        )
        r = await evidence.invoke(self.agent, "evidence.read", {"kind": "receipt", "runId": rid}, self._ctx())
        dumped = _dump(r)
        self.assertNotIn(secret_tok, dumped)
        self.assertNotIn("undoToken", dumped)
        self.assertNotIn("SECRET_SOURCE_BODY", dumped)
        self.assertNotIn("OLD_SOURCE", dumped)
        self.assertNotIn("NEW_SOURCE", dumped)

    async def test_receipt_state_grading_never_falsely_verifies(self):
        # 1. Active in-progress run (omitted runId with ctx.runId)
        self._insert_run("run_inflight", state="running", response=None)
        r_cur = await evidence.invoke(
            self.agent,
            "evidence.read",
            {"kind": "receipt"},
            self._ctx(run_id="run_inflight"),
        )
        self.assertTrue(r_cur["ok"])
        self.assertFalse(r_cur["verified"])
        self.assertEqual(r_cur["data"]["receiptState"], "in_progress")
        self.assertEqual(r_cur["data"]["targetKind"], "current_in_progress")

        # 2. Explicit in-progress run
        r_exp = await evidence.invoke(
            self.agent,
            "evidence.read",
            {"kind": "receipt", "runId": "run_inflight"},
            self._ctx(),
        )
        self.assertTrue(r_exp["ok"])
        self.assertFalse(r_exp["verified"])
        self.assertEqual(r_exp["data"]["receiptState"], "in_progress")
        self.assertEqual(r_exp["data"]["targetKind"], "explicit")

        # 3. Missing response (NULL)
        self._insert_run("run_no_resp", state="interrupted", response=None)
        r_null = await evidence.invoke(
            self.agent,
            "evidence.read",
            {"kind": "receipt", "runId": "run_no_resp"},
            self._ctx(),
        )
        self.assertFalse(r_null["verified"])
        self.assertEqual(r_null["data"]["receiptState"], "not_found")

        # 4. Empty response and two empty objects (must NEVER report verified=True)
        self._insert_run("run_empty_objs", state="completed", response=json.dumps({"operationReceipt": {}, "workflow": {}}))
        r_empty = await evidence.invoke(
            self.agent,
            "evidence.read",
            {"kind": "receipt", "runId": "run_empty_objs"},
            self._ctx(),
        )
        self.assertFalse(r_empty["verified"])
        self.assertEqual(r_empty["data"]["receiptState"], "not_found")

        # 5. Corrupted JSON response
        self._insert_run("run_corrupt", state="completed", response="{broken json")
        r_bad = await evidence.invoke(
            self.agent,
            "evidence.read",
            {"kind": "receipt", "runId": "run_corrupt"},
            self._ctx(),
        )
        self.assertFalse(r_bad["ok"])
        self.assertFalse(r_bad["verified"])
        self.assertEqual(r_bad["data"]["receiptState"], "corrupted")
        self.assertEqual(r_bad["errorCode"], "receipt_corrupted")

        # 6. Completed read-only run
        self._insert_run(
            "run_readonly",
            state="completed",
            response=json.dumps({"status": "completed", "conversationStatus": "completed", "reply": "已检查"}),
        )
        r_ro = await evidence.invoke(
            self.agent,
            "evidence.read",
            {"kind": "receipt", "runId": "run_readonly"},
            self._ctx(),
        )
        self.assertTrue(r_ro["ok"])
        self.assertTrue(r_ro["verified"])
        self.assertEqual(r_ro["data"]["receiptState"], "completed_read_only")
        self.assertEqual(r_ro["data"]["writesCount"], 0)
        self.assertEqual(r_ro["data"]["receiptSummary"]["operationsCount"], 0)
        self.assertEqual(r_ro["data"]["receiptSummary"]["writesCount"], 0)

    async def test_cross_scope_rejection_does_not_leak_existence(self):
        self._insert_run(
            "run_foreign_sess",
            session=self.sid_other,
            project=self.pid,
            state="completed",
            response=json.dumps({"status": "completed"}),
        )
        self._insert_run(
            "run_foreign_proj",
            session=self.sid_proj_b,
            project=self.pid_other,
            state="completed",
            response=json.dumps({"status": "completed"}),
        )
        for kind in ("receipt", "events"):
            r_missing = await evidence.invoke(
                self.agent, "evidence.read", {"kind": kind, "runId": "run_does_not_exist"}, self._ctx()
            )
            r_sess = await evidence.invoke(
                self.agent, "evidence.read", {"kind": kind, "runId": "run_foreign_sess"}, self._ctx()
            )
            r_proj = await evidence.invoke(
                self.agent, "evidence.read", {"kind": kind, "runId": "run_foreign_proj"}, self._ctx()
            )
            for res in (r_missing, r_sess, r_proj):
                self.assertFalse(res["ok"])
                self.assertFalse(res["verified"])
                self.assertEqual(res["error"], "run_not_found_or_forbidden")
                self.assertEqual(res["errorCode"], "run_not_found_or_forbidden")
                self.assertEqual(res["summary"], r_missing["summary"])
                self.assertEqual(res["data"]["receiptState"], "not_found_or_forbidden")

    async def test_receipt_summary_caps_at_4000_chars_and_survives_loop_summarize(self):
        rid = self._insert_run(
            "run_many_ops",
            state="completed",
            response=json.dumps({"status": "completed", "workflow": {"huge": "x" * 20000}}),
        )
        for i in range(30):
            self._insert_op(
                f"call_many_{i:02d}",
                rid,
                "project.patch",
                "verified",
                {
                    "target": f"src/modules/gameplay/level_{i:02d}/controller_with_long_name_{i:02d}.js",
                    "changedLines": f"L{i + 1}-L{i + 4} (4 lines updated in module {i:02d} with extra metadata)",
                    "version": f"ver_{i:02d}_" + "a" * 32,
                    "undoToken": f"project_{i:032x}",
                    "mutated": True,
                },
                sequence=i + 1,
            )
        r = await evidence.invoke(self.agent, "evidence.read", {"kind": "receipt", "runId": rid}, self._ctx())
        self.assertTrue(r["ok"])
        s = r["data"]["receiptSummary"]
        self.assertLessEqual(len(json.dumps(s, ensure_ascii=False)), 4000)
        self.assertTrue(s.get("operationsTruncated"))
        self.assertGreater(s.get("operationsOmittedCount", 0), 0)
        self.assertEqual(s["operationsCount"], 30)
        self.assertEqual(s["writesCount"], 30)
        self.assertEqual(s["verifiedWritesCount"], 30)
        self.assertEqual(s["currentlyUndoableCount"], 30)
        self.assertNotIn("undoToken", _dump(r))
        # Must survive loop.summarize without truncation
        summarized = agent_loop.summarize(r)
        self.assertNotIn("excerpt", summarized)
        self.assertEqual(summarized["data"]["receiptSummary"]["operationsCount"], 30)

    async def test_receipt_reflects_later_undo_conflict_and_already_undone(self):
        r1 = self._insert_run(
            "run_write_c",
            state="completed",
            response=json.dumps({"status": "completed"}),
            updated=100.0,
        )
        self._insert_op(
            "call_orig_1",
            r1,
            "project.patch",
            "verified",
            {"target": "game.js", "version": "v1", "undoToken": "project_" + "1" * 32, "mutated": True},
            sequence=1,
        )
        self._insert_op(
            "call_orig_2",
            r1,
            "project.patch",
            "verified",
            {"target": "ui.js", "version": "v2", "undoToken": "project_" + "2" * 32, "mutated": True},
            sequence=2,
        )
        r2 = self._insert_run(
            "run_undo_c",
            state="blocked",
            response=json.dumps({"status": "blocked"}),
            updated=200.0,
        )
        self._insert_op(
            "call_undo_conflict",
            r2,
            "operation.undo",
            "rejected",
            {
                "operationId": "call_orig_1",
                "code": "undo_conflict",
                "conflictDiagnostics": {
                    "operationId": "call_orig_1",
                    "directUndoAvailable": False,
                    "reason": "overlapping_manual_edit",
                    "partialRecoveryEligible": False,
                },
            },
            sequence=1,
        )
        self._insert_op(
            "call_undo_done",
            r2,
            "operation.undo",
            "verified",
            {"targetOperationId": "call_orig_2"},
            sequence=2,
        )
        res = await evidence.invoke(self.agent, "evidence.read", {"kind": "receipt", "runId": r1}, self._ctx())
        ops = {op["operationId"]: op for op in res["data"]["receiptSummary"]["operations"]}
        self.assertTrue(ops["call_orig_1"]["undoable"])
        self.assertFalse(ops["call_orig_1"]["directUndoAvailable"])
        self.assertEqual(ops["call_orig_1"]["conflictReason"], "overlapping_manual_edit")
        self.assertFalse(ops["call_orig_1"]["recoveryEligible"])

        self.assertFalse(ops["call_orig_2"]["undoable"])
        self.assertFalse(ops["call_orig_2"]["directUndoAvailable"])
        self.assertEqual(ops["call_orig_2"]["conflictReason"], "already_undone")
        self.assertFalse(ops["call_orig_2"]["recoveryEligible"])
        self.assertEqual(res["data"]["receiptSummary"]["currentlyUndoableCount"], 0)
        self.assertEqual(res["data"]["receiptSummary"]["undoableCount"], 1)

    async def test_list_last_run_and_current_run_id_preserve_journal_last_signature(self):
        # Empty session
        r0 = await evidence.invoke(self.agent, "evidence.read", {"kind": "list"}, self._ctx())
        self.assertTrue(r0["ok"])
        self.assertIsNone(r0["data"]["lastRun"])
        self.assertIsNone(r0["data"]["currentRunId"])

        # Finished run + foreign run + active run
        rid = await self._seed_patch()
        self._insert_run(
            "run_foreign_newer",
            session=self.sid_other,
            state="completed",
            response=json.dumps({"status": "completed"}),
            updated=9999999999.0,
        )
        self._insert_run("run_active_now", state="running", response=None, updated=9999999998.0)

        r1 = await evidence.invoke(self.agent, "evidence.read", {"kind": "list"}, self._ctx())
        self.assertTrue(r1["ok"])
        last = r1["data"]["lastRun"]
        self.assertEqual(last["runId"], rid)
        self.assertEqual(last["state"], "completed")
        self.assertIsNotNone(last["finishedAt"])
        self.assertGreaterEqual(last["writesCount"], 1)
        self.assertEqual(r1["data"]["currentRunId"], "run_active_now")

        # Verify Journal.last() original contract untouched
        jl = self.j.last(self.sid, self.pid)
        self.assertEqual(set(jl.keys()), {"run", "scope"})
        self.assertEqual(jl["run"], rid)

    async def test_events_true_tail_and_cursor_pagination_over_500_rows(self):
        rid = self._insert_run("run_many_events", state="completed", response=json.dumps({"status": "completed"}))
        seqs = []
        for i in range(525):
            payload = {"n": i}
            if i == 524:
                payload["undoToken"] = "project_secret_should_strip"
                payload["content"] = "RAW_FILE_BODY_SHOULD_STRIP"
            seqs.append(self.j.event(rid, "status", payload))

        # Default tail page
        r_tail = await evidence.invoke(
            self.agent, "evidence.read", {"kind": "events", "runId": rid, "limit": 5}, self._ctx()
        )
        self.assertTrue(r_tail["ok"])
        d = r_tail["data"]
        self.assertEqual(d["totalEvents"], 525)
        self.assertEqual([e["seq"] for e in d["events"]], seqs[-5:])
        self.assertEqual(d["pageStartSeq"], seqs[-5])
        self.assertEqual(d["pageEndSeq"], seqs[-1])
        self.assertTrue(d["hasMore"])
        self.assertTrue(d["hasOlder"])
        self.assertFalse(d["hasNewer"])
        self.assertTrue(d["truncated"])
        self.assertIsNone(d["nextCursor"])
        self.assertEqual(d["prevCursor"], f"before:{seqs[-5]}")
        self.assertNotIn("undoToken", _dump(r_tail))
        self.assertNotIn("RAW_FILE_BODY_SHOULD_STRIP", _dump(r_tail))

        # Walk backward completely via prevCursor: zero gaps, zero duplicates
        seen_back = [e["seq"] for e in d["events"]]
        cursor = d["prevCursor"]
        while cursor:
            page = await evidence.invoke(
                self.agent,
                "evidence.read",
                {"kind": "events", "runId": rid, "limit": 100, "cursor": cursor},
                self._ctx(),
            )
            self.assertTrue(page["ok"])
            pd = page["data"]
            self.assertEqual(pd["totalEvents"], 525)
            page_seqs = [e["seq"] for e in pd["events"]]
            self.assertEqual(page_seqs, sorted(page_seqs))
            self.assertTrue(set(page_seqs).isdisjoint(seen_back))
            seen_back = page_seqs + seen_back
            cursor = pd["prevCursor"]
        self.assertEqual(seen_back, seqs)

        # Walk forward completely from start via tail=False and nextCursor
        seen_fwd = []
        r_fwd = await evidence.invoke(
            self.agent,
            "evidence.read",
            {"kind": "events", "runId": rid, "limit": 100, "tail": False},
            self._ctx(),
        )
        self.assertTrue(r_fwd["ok"])
        fd = r_fwd["data"]
        self.assertTrue(fd["hasMore"])
        self.assertFalse(fd["hasOlder"])
        self.assertTrue(fd["hasNewer"])
        seen_fwd.extend(e["seq"] for e in fd["events"])
        cursor = fd["nextCursor"]
        while cursor:
            page = await evidence.invoke(
                self.agent,
                "evidence.read",
                {"kind": "events", "runId": rid, "limit": 100, "cursor": cursor},
                self._ctx(),
            )
            self.assertTrue(page["ok"])
            pd = page["data"]
            seen_fwd.extend(e["seq"] for e in pd["events"])
            cursor = pd["nextCursor"]
        self.assertEqual(seen_fwd, seqs)

        # Conflicting cursor params rejected cleanly
        bad = await evidence.invoke(
            self.agent,
            "evidence.read",
            {"kind": "events", "runId": rid, "afterSeq": 1, "beforeSeq": 10},
            self._ctx(),
        )
        self.assertFalse(bad["ok"])

        # Explicit afterSeq & beforeSeq work
        r_after = await evidence.invoke(
            self.agent,
            "evidence.read",
            {"kind": "events", "runId": rid, "afterSeq": seqs[10], "limit": 3},
            self._ctx(),
        )
        self.assertEqual([e["seq"] for e in r_after["data"]["events"]], seqs[11:14])
        r_before = await evidence.invoke(
            self.agent,
            "evidence.read",
            {"kind": "events", "runId": rid, "beforeSeq": seqs[10], "limit": 3},
            self._ctx(),
        )
        self.assertEqual([e["seq"] for e in r_before["data"]["events"]], seqs[7:10])


if __name__ == "__main__":
    unittest.main(verbosity=2)
