"""Group A permanent tests: A01–A06 observation efficiency, read freshness, and history scope.

Covers:
  - A01: Alternating A/B/A/B repeat detection, independent duplicateCalls/coveredCalls/batchHasNewInfo,
         mixed 3-duplicate + 1-new batch, cross-tool similarity non-confusion, never refusing reads.
  - A02: Same-line ultra-long Chinese incremental reads (6 -> 10 -> 14 -> 18 chars) & cursor pagination,
         re-reading narrower covered slice, exact concatenation hash.
  - A03: Same-length same-mtime_ns replacement, delete/recreate, symlink switch, root switch,
         encoding/truncation boundary uncertainty, pre-hit context_ok check.
  - A04: Parallel read-only observe.calls with slow/fast/error/cancelled items preserving order,
         partial success, and full batch rejection when any write/unknown tool is mixed in.
  - A05: Non-cacheable live facts (operation.history empty -> populated, project.search after external
         file creation, frame generation change), B06 T2 authorized-scope metadata and zero cross-session leakage.
  - A06: Stale evidence invalidation on write/external edit/user steer/target switch, empty result never
         masking error/denied, failed target never cleared by sibling success.
  - Flag rollback: GAMECRAFT_OPT_OBS_SUMMARY=0 disables model view cleanly.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gas.agent.runtime import observation_summary, operations, read_freshness
from gas.agent.runtime.journal import Journal
from gas.db import StudioDB


class _StubAgent:
    def __init__(self, journal: Journal) -> None:
        self.journal = journal


def _file_res(path: str, version: str, content: str, **extra) -> dict:
    base = {
        "ok": True,
        "verified": True,
        "path": path,
        "version": version,
        "content": content,
        "summary": f"read {path}",
    }
    base.update(extra)
    return base


class TestA01AlternatingAndMixedBatch(unittest.TestCase):
    def test_abab_alternating_repeats_are_counted_independently(self) -> None:
        ledger = observation_summary.ObservationLedger()
        res_a = _file_res("src/a.js", "v1a", "export const a = 1;\n", startLine=1, endLine=1, eof=True)
        res_b = _file_res("src/b.js", "v1b", "export const b = 2;\n", startLine=1, endLine=1, eof=True)

        o1 = ledger.record("project.read_range", {"path": "src/a.js", "startLine": 1, "endLine": 1}, res_a, step=1, scope_key="p1:s1")
        o2 = ledger.record("project.read_range", {"path": "src/b.js", "startLine": 1, "endLine": 1}, res_b, step=2, scope_key="p1:s1")
        o3 = ledger.record("project.read_range", {"path": "src/a.js", "startLine": 1, "endLine": 1}, res_a, step=3, scope_key="p1:s1")
        o4 = ledger.record("project.read_range", {"path": "src/b.js", "startLine": 1, "endLine": 1}, res_b, step=4, scope_key="p1:s1")

        self.assertTrue(o1.hasNewInfo and not o1.isDuplicate and not o1.isCovered)
        self.assertTrue(o2.hasNewInfo and not o2.isDuplicate and not o2.isCovered)
        self.assertTrue(o3.isDuplicate and o3.isCovered and not o3.hasNewInfo)
        self.assertTrue(o4.isDuplicate and o4.isCovered and not o4.hasNewInfo)

        m = ledger.metrics()
        self.assertEqual(m["duplicateCalls"], 2)
        self.assertEqual(m["coveredCalls"], 2)
        self.assertEqual(m["newInfoCalls"], 2)
        self.assertEqual(m["consecutiveNoNewInfoBatches"], 2)
        self.assertFalse(m["batchHasNewInfo"])

        view = ledger.build_model_view()
        self.assertIsNotNone(view)
        self.assertIn("stagnationHint", view)
        self.assertIsNotNone(view["stagnationHint"])
        self.assertNotIn("切回原会话", json.dumps(view, ensure_ascii=False))

    def test_mixed_batch_3_duplicates_plus_1_new_keeps_duplicate_count(self) -> None:
        ledger = observation_summary.ObservationLedger()
        a = _file_res("a.js", "v1", "const a = 1;", startLine=1, endLine=1, eof=True)
        b = _file_res("b.js", "v1", "const b = 2;", startLine=1, endLine=1, eof=True)
        c = _file_res("c.js", "v1", "const c = 3;", startLine=1, endLine=1, eof=True)
        d = _file_res("d.js", "v1", "const d = 4;", startLine=1, endLine=1, eof=True)

        # Seed A, B, C
        ledger.record_batch(
            [
                {"tool": "project.read_range", "args": {"path": "a.js"}, "result": a},
                {"tool": "project.read_range", "args": {"path": "b.js"}, "result": b},
                {"tool": "project.read_range", "args": {"path": "c.js"}, "result": c},
            ],
            step=1,
            scope_key="p:s",
            batch_id="1",
        )
        # Mixed batch: A, B, C duplicates + D new
        batch = ledger.record_batch(
            [
                {"tool": "project.read_range", "args": {"path": "a.js"}, "result": a},
                {"tool": "project.read_range", "args": {"path": "b.js"}, "result": b},
                {"tool": "project.read_range", "args": {"path": "c.js"}, "result": c},
                {"tool": "project.read_range", "args": {"path": "d.js"}, "result": d},
            ],
            step=2,
            scope_key="p:s",
            batch_id="2",
        )
        self.assertTrue(batch.batchHasNewInfo)
        self.assertEqual(batch.duplicateCount, 3)
        self.assertEqual(batch.coveredCount, 3)
        self.assertEqual(batch.newInfoCount, 1)
        self.assertEqual([o.hasNewInfo for o in batch.itemOutcomes], [False, False, False, True])

        # Cumulative duplicateCalls must NOT be reset by the 1 new result.
        m = ledger.metrics()
        self.assertEqual(m["duplicateCalls"], 3)
        self.assertEqual(m["coveredCalls"], 3)
        self.assertEqual(m["newInfoCalls"], 4)
        self.assertTrue(m["batchHasNewInfo"])
        self.assertEqual(m["lastBatchDuplicateCount"], 3)
        self.assertEqual(m["lastBatchNewInfoCount"], 1)

    def test_different_tools_with_identical_text_are_not_confused(self) -> None:
        ledger = observation_summary.ObservationLedger()
        same_payload = {"ok": True, "verified": True, "summary": "ok", "content": "identical text 123"}
        o1 = ledger.record("project.read", {"path": "note.txt"}, same_payload, step=1, scope_key="p:s")
        o2 = ledger.record("evidence.read", {"evidenceId": "ev_1"}, same_payload, step=2, scope_key="p:s")
        o3 = ledger.record("task.inspect", {"scope": "project"}, same_payload, step=3, scope_key="p:s")
        self.assertTrue(o1.hasNewInfo and o2.hasNewInfo and o3.hasNewInfo)
        self.assertEqual(ledger.metrics()["duplicateCalls"], 0)
        self.assertEqual(ledger.metrics()["coveredCalls"], 0)

    def test_model_view_bounds_and_redaction(self) -> None:
        ledger = observation_summary.ObservationLedger(
            max_steps=8,
            max_entries=16,
            max_chars=1500,
            foreign_ids=("foreign_secret_sess_99",),
        )
        for step in range(1, 25):
            ledger.record(
                "project.read_range",
                {"path": f"src/file_{step}.js", "startLine": 1, "endLine": 10},
                _file_res(
                    f"src/file_{step}.js",
                    f"ver_{step:02d}_" + "a" * 32,
                    "const SECRET_SOURCE_BODY = 'do_not_expose';\n" * 20,
                    startLine=1,
                    endLine=10,
                    summary=f"/Users/alice/private/proj/src/file_{step}.js undoToken=tok_123 foreign_secret_sess_99 sess_other_abc",
                ),
                step=step,
                scope_key="proj_a:sess_a",
            )
        # Also add an error with sensitive info
        ledger.record(
            "operation.history",
            {"limit": 10},
            {
                "ok": False,
                "errorCode": "forbidden",
                "summary": "Denied at C:\\Users\\bob\\proj undoToken=secret_tok sess_foreign_xyz",
            },
            step=25,
            scope_key="proj_a:sess_a",
        )
        view = ledger.build_model_view()
        self.assertIsNotNone(view)
        raw = json.dumps(view, ensure_ascii=False, separators=(",", ":"))
        self.assertLessEqual(len(raw), 1500)
        self.assertLessEqual(len(view["entries"]), 16)
        self.assertNotIn("SECRET_SOURCE_BODY", raw)
        self.assertNotIn("undoToken", raw)
        self.assertNotIn("secret_tok", raw)
        self.assertNotIn("foreign_secret_sess_99", raw)
        self.assertNotIn("sess_foreign_xyz", raw)
        self.assertNotIn("/Users/alice", raw)
        self.assertNotIn("C:\\Users\\bob", raw)

        # Verify every entry strictly follows contract keys
        expected_keys = {
            "kind",
            "observedAtStep",
            "scopeLabel",
            "coverage",
            "version",
            "resultState",
            "changedSince",
            "availableNextPage",
        }
        for entry in view["entries"]:
            self.assertEqual(set(entry.keys()), expected_keys)
            self.assertIn(entry["resultState"], observation_summary.VALID_RESULT_STATES)

        # Most recent denied entry must remain visible
        self.assertTrue(any(e["resultState"] == "denied" for e in view["entries"]))

    def test_feature_flag_disable_fallback(self) -> None:
        with patch.dict(os.environ, {observation_summary.ENV_OBS_SUMMARY_ENABLED: "0"}):
            self.assertFalse(observation_summary.is_obs_summary_enabled())
            ledger = observation_summary.ObservationLedger()
            out = ledger.record("project.read", {"path": "a.js"}, _file_res("a.js", "v1", "hi"), step=1)
            self.assertTrue(out.hasNewInfo)  # still tracks side-effect free
            self.assertIsNone(ledger.build_model_view())  # zero prompt injection

        with patch.dict(os.environ, {observation_summary.ENV_OBS_SUMMARY_ENABLED: "1"}):
            self.assertTrue(observation_summary.is_obs_summary_enabled())
            ledger2 = observation_summary.ObservationLedger()
            ledger2.record("project.read", {"path": "a.js"}, _file_res("a.js", "v1", "hi"), step=1)
            self.assertIsNotNone(ledger2.build_model_view())


class TestA02SameLineChineseIncrementalRead(unittest.TestCase):
    def test_single_line_chinese_growth_6_10_14_18_and_cursor_pagination(self) -> None:
        line = "欢迎来到游戏世界请使用方向键控制飞船移动并躲避陨石障碍物"
        ledger = observation_summary.ObservationLedger()

        # Incremental growth on the EXACT same line (startLine=1, endLine=1, charOffset=0)
        lengths = [6, 10, 14, 18]
        for idx, length in enumerate(lengths, start=1):
            chunk = line[:length]
            out = ledger.record(
                "project.read_range",
                {"path": "src/intro.js", "startLine": 1, "endLine": 1, "charOffset": 0, "maxChars": length},
                _file_res(
                    "src/intro.js",
                    "v_zh_1",
                    chunk,
                    startLine=1,
                    endLine=1,
                    charOffset=0,
                    returnedChars=length,
                    truncated=True,
                    eof=False,
                    nextCursor=f"offset:{length}",
                ),
                step=idx,
                scope_key="p:s",
            )
            self.assertTrue(out.hasNewInfo, f"length={length} must count as new info")
            self.assertFalse(out.isDuplicate)
            self.assertFalse(out.isCovered)
            self.assertEqual(out.availableNextPage, f"cursor:offset:{length}")

        # Re-reading shorter slice [0, 10) after [0, 18) IS covered (not duplicate args)
        re_short = ledger.record(
            "project.read_range",
            {"path": "src/intro.js", "startLine": 1, "endLine": 1, "charOffset": 0, "maxChars": 10},
            _file_res(
                "src/intro.js",
                "v_zh_1",
                line[:10],
                startLine=1,
                endLine=1,
                charOffset=0,
                returnedChars=10,
                truncated=True,
                eof=False,
            ),
            step=5,
            scope_key="p:s",
        )
        self.assertTrue(re_short.isCovered)
        self.assertFalse(re_short.hasNewInfo)

        # Cursor pagination continuing from offset 18 -> EOF IS new info
        tail = line[18:]
        p_tail = ledger.record(
            "project.read_range",
            {"path": "src/intro.js", "startLine": 1, "endLine": 1, "charOffset": 18, "maxChars": 64},
            _file_res(
                "src/intro.js",
                "v_zh_1",
                tail,
                startLine=1,
                endLine=1,
                charOffset=18,
                returnedChars=len(tail),
                truncated=False,
                eof=True,
            ),
            step=6,
            scope_key="p:s",
        )
        self.assertTrue(p_tail.hasNewInfo)
        self.assertFalse(p_tail.isCovered)
        reconstructed = line[:18] + tail
        self.assertEqual(
            hashlib.sha256(reconstructed.encode("utf-8")).hexdigest(),
            hashlib.sha256(line.encode("utf-8")).hexdigest(),
        )


class TestA03FreshnessAndInvalidation(unittest.IsolatedAsyncioTestCase):
    async def test_same_length_same_mtime_delete_recreate_symlink_and_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "proj"
            root.mkdir()
            target = root / "game.js"
            target.write_text("const spd = '111';", encoding="utf-8")
            st = target.stat()
            cache: dict = {}
            stats: dict[str, int] = {}
            ctx = {
                "projectId": "p1",
                "sessionId": "s1",
                "role": "agent",
                "mode": "agent",
                "root": root,
                "engineKind": "web",
                "context_ok": lambda: True,
            }
            calls = 0

            async def _exec():
                nonlocal calls
                calls += 1
                return {"ok": True, "verified": True, "content": target.read_text(encoding="utf-8"), "summary": "ok"}

            # Populate cache
            r1, hit1, _, _ = await read_freshness.lookup_or_execute(
                cache, tool="project.read", args={"path": "game.js"}, ctx=ctx,
                reads_set={"project.read"}, read_only=False, execute_fn=_exec, stats=stats,
            )
            self.assertFalse(hit1)
            self.assertIn("111", r1["content"])

            # Hit while unchanged
            _, hit2, _, _ = await read_freshness.lookup_or_execute(
                cache, tool="project.read", args={"path": "game.js"}, ctx=ctx,
                reads_set={"project.read"}, read_only=False, execute_fn=_exec, stats=stats,
            )
            self.assertTrue(hit2)
            self.assertEqual(calls, 1)

            # Same-length, exact same mtime_ns replacement
            target.write_text("const spd = '222';", encoding="utf-8")
            os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns))
            r3, hit3, _, inv3 = await read_freshness.lookup_or_execute(
                cache, tool="project.read", args={"path": "game.js"}, ctx=ctx,
                reads_set={"project.read"}, read_only=False, execute_fn=_exec, stats=stats,
            )
            self.assertFalse(hit3)
            self.assertEqual(inv3, "dependency_changed")
            self.assertIn("222", r3["content"])

            # Delete and recreate (new inode)
            target.unlink()
            target.write_text("const spd = '222';", encoding="utf-8")
            _, hit4, _, inv4 = await read_freshness.lookup_or_execute(
                cache, tool="project.read", args={"path": "game.js"}, ctx=ctx,
                reads_set={"project.read"}, read_only=False, execute_fn=_exec, stats=stats,
            )
            self.assertFalse(hit4)
            self.assertEqual(inv4, "dependency_changed")

            # Replace with symlink -> must refuse cache and invalidate prior entry
            outside = Path(td) / "outside.js"
            outside.write_text("const spd = '999';", encoding="utf-8")
            target.unlink()
            target.symlink_to(outside)
            _, hit5, _, inv5 = await read_freshness.lookup_or_execute(
                cache, tool="project.read", args={"path": "game.js"}, ctx=ctx,
                reads_set={"project.read"}, read_only=False, execute_fn=_exec, stats=stats,
            )
            self.assertFalse(hit5)
            self.assertEqual(inv5, "dependency_changed")

            # Regular file again, but context_ok() flips False before cache hit
            target.unlink()
            target.write_text("const spd = '333';", encoding="utf-8")
            ok_flag = True
            ctx_check = {**ctx, "context_ok": lambda: ok_flag}
            await read_freshness.lookup_or_execute(
                cache, tool="project.read", args={"path": "game.js"}, ctx=ctx_check,
                reads_set={"project.read"}, read_only=False, execute_fn=_exec, stats=stats,
            )
            ok_flag = False
            _, hit_bad_ctx, _, inv_bad_ctx = await read_freshness.lookup_or_execute(
                cache, tool="project.read", args={"path": "game.js"}, ctx=ctx_check,
                reads_set={"project.read"}, read_only=False, execute_fn=_exec, stats=stats,
            )
            self.assertFalse(hit_bad_ctx)
            self.assertEqual(inv_bad_ctx, "scope_changed")

            # Role/mode/session/targetRevision scope change must miss
            for diff_field in (
                {"sessionId": "s2"},
                {"role": "worker"},
                {"mode": "ask"},
                {"targetRevision": "rev_9"},
            ):
                ctx_diff = {**ctx, **diff_field}
                _, hit_d, _, _ = await read_freshness.lookup_or_execute(
                    cache, tool="project.read", args={"path": "game.js"}, ctx=ctx_diff,
                    reads_set={"project.read"}, read_only=False, execute_fn=_exec, stats=stats,
                )
                self.assertFalse(hit_d, f"scope change {diff_field} must miss cache")

            # Uncertain truncation/encoding boundary must never be cached
            async def _exec_uncertain():
                return {"ok": True, "verified": True, "content": "abc", "truncated": True, "eof": False}

            _, hit_u1, _, inv_u1 = await read_freshness.lookup_or_execute(
                cache, tool="project.read_range", args={"path": "game.js", "startLine": 1, "endLine": 1},
                ctx=ctx, reads_set={"project.read_range"}, read_only=False, execute_fn=_exec_uncertain,
            )
            self.assertFalse(hit_u1)
            self.assertEqual(inv_u1, "boundary_uncertain")
            _, hit_u2, _, _ = await read_freshness.lookup_or_execute(
                cache, tool="project.read_range", args={"path": "game.js", "startLine": 1, "endLine": 1},
                ctx=ctx, reads_set={"project.read_range"}, read_only=False, execute_fn=_exec_uncertain,
            )
            self.assertFalse(hit_u2)


class TestA04ParallelReadBatch(unittest.IsolatedAsyncioTestCase):
    async def test_parallel_order_partial_failure_cancel_and_write_rejection(self) -> None:
        reads = {"project.read", "project.search", "operation.history", "task.inspect"}
        registry = reads | {"project.patch"}
        ctx = {"projectId": "p1", "sessionId": "s1", "context_ok": lambda: True}
        cache: dict = {}

        # 1. Mixed write request must reject ENTIRE batch without running any item.
        executed: list[str] = []

        async def _sub(tool: str, args: dict) -> dict:
            executed.append(tool)
            return {"ok": True, "verified": True, "summary": tool}

        accepted, out_bad, reason = await read_freshness.execute_observe_batch(
            [
                {"tool": "project.read", "args": {"path": "a.js"}},
                {"tool": "project.patch", "args": {"path": "a.js", "oldText": "1", "newText": "2"}},
            ],
            registry=registry,
            reads_set=reads,
            read_only=False,
            ctx=ctx,
            cache=cache,
            execute_sub_fn=_sub,
        )
        self.assertFalse(accepted)
        self.assertEqual(out_bad, [])
        self.assertIn("project.patch", reason)
        self.assertEqual(executed, [])

        # 2. 4 reads: slow success, fast success, error, exception -> strict order & partial success preserved
        async def _sub_mixed(tool: str, args: dict) -> dict:
            tag = args["tag"]
            if tag == "slow":
                await asyncio.sleep(0.05)
                return {"ok": True, "verified": True, "summary": "slow_ok"}
            if tag == "fast":
                await asyncio.sleep(0.005)
                return {"ok": True, "verified": True, "summary": "fast_ok"}
            if tag == "err":
                return {"ok": False, "verified": False, "errorCode": "missing", "summary": "missing"}
            raise RuntimeError("boom")

        calls = [
            {"tool": "task.inspect", "args": {"tag": "slow"}},
            {"tool": "operation.history", "args": {"tag": "fast"}},
            {"tool": "project.search", "args": {"tag": "err"}},
            {"tool": "project.read", "args": {"tag": "exc"}},
        ]
        accepted2, ordered, _ = await read_freshness.execute_observe_batch(
            calls, registry=registry, reads_set=reads, read_only=False, ctx=ctx, cache=cache, execute_sub_fn=_sub_mixed
        )
        self.assertTrue(accepted2)
        self.assertEqual([e["args"]["tag"] for e in ordered], ["slow", "fast", "err", "exc"])
        self.assertTrue(ordered[0]["result"]["ok"])
        self.assertTrue(ordered[1]["result"]["ok"])
        self.assertFalse(ordered[2]["result"]["ok"])
        self.assertEqual(ordered[2]["result"]["errorCode"], "missing")
        self.assertFalse(ordered[3]["result"]["ok"])
        self.assertEqual(ordered[3]["result"]["errorCode"], "RuntimeError")

        # 3. Cancellation prevents dispatch cleanly
        accepted3, ordered_cancel, _ = await read_freshness.execute_observe_batch(
            [{"tool": "task.inspect", "args": {"tag": "never"}}],
            registry=registry,
            reads_set=reads,
            read_only=False,
            ctx=ctx,
            cache=cache,
            execute_sub_fn=_sub_mixed,
            cancel_check=lambda: True,
        )
        self.assertTrue(accepted3)
        self.assertEqual(ordered_cancel[0]["result"]["status"], "cancelled")
        self.assertIn("observe.calls", read_freshness.PARALLEL_READ_GUIDANCE)
        self.assertIn("project.read_many", read_freshness.PARALLEL_READ_GUIDANCE)


class TestA05NonCacheableLiveFactsAndHistoryScope(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="gc_a05_")
        self.data_dir = Path(self._tmp.name)
        self.db = StudioDB(self.data_dir / "db.sqlite")
        self.journal = Journal(self.db)
        self.pid = "proj_a"
        self.sid_old = "sess_old_secret"
        self.sid_new = "sess_new"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _seed_op(self, sid: str, req_id: str, target: str, token: str) -> str:
        rid, _ = self.journal.accept(sid, self.pid, req_id, f"h_{req_id}", {})
        key = self.journal.reserve(rid, "project.patch", f"fp_{req_id}", 1)
        self.journal.mark(
            key,
            "verified",
            {"ok": True, "verified": True, "effect": "patch", "target": target, "summary": "patched", "undoToken": token},
        )
        self.journal.finish(rid, "completed", {"runId": rid, "status": "completed", "reply": f"edited {target}"})
        return key

    async def test_operation_history_authorized_scope_empty_to_populated_and_zero_leak(self) -> None:
        # Seed secret operation in OTHER session
        old_op = self._seed_op(self.sid_old, "req_old_1", "secret_other.js", "tok_foreign_999")

        # New session queries operation.history -> empty_authorized_scope, ZERO leakage of old session
        r_empty = await operations.invoke(
            _StubAgent(self.journal),
            "operation.history",
            {"limit": 10, "undoableOnly": True},
            {"sessionId": self.sid_new, "projectId": self.pid},
        )
        self.assertTrue(r_empty["ok"])
        d_empty = r_empty["data"]
        self.assertEqual(d_empty["queryScope"], "current_project_and_session")
        self.assertEqual(d_empty["filterApplied"], {"undoableOnly": True, "limit": 10})
        self.assertFalse(d_empty["hasMore"])
        self.assertTrue(d_empty["scopeExhausted"])
        self.assertEqual(d_empty["resultState"], "empty_authorized_scope")
        self.assertEqual(d_empty["currentSessionUndoableCount"], 0)
        self.assertIn("仅反映当前", d_empty["scopeNote"])
        dumped = json.dumps(r_empty, ensure_ascii=False)
        self.assertNotIn(self.sid_old, dumped)
        self.assertNotIn(old_op, dumped)
        self.assertNotIn("secret_other.js", dumped)
        self.assertNotIn("tok_foreign_999", dumped)

        # Now add an operation to the NEW session -> subsequent query MUST return live non_empty
        self._seed_op(self.sid_new, "req_new_1", "src/game.js", "tok_new_1")
        r_pop = await operations.invoke(
            _StubAgent(self.journal),
            "operation.history",
            {"limit": 10, "undoableOnly": True},
            {"sessionId": self.sid_new, "projectId": self.pid},
        )
        self.assertEqual(r_pop["data"]["resultState"], "non_empty")
        self.assertEqual(r_pop["data"]["count"], 1)
        self.assertEqual(r_pop["data"]["currentSessionUndoableCount"], 1)
        self.assertFalse(r_pop["data"]["hasMore"])
        self.assertTrue(r_pop["data"]["scopeExhausted"])

        # Add 2nd op and query with limit=1 -> hasMore=True, scopeExhausted=False, currentSessionUndoableCount=2
        self._seed_op(self.sid_new, "req_new_2", "src/ui.js", "tok_new_2")
        r_page = await operations.invoke(
            _StubAgent(self.journal),
            "operation.history",
            {"limit": 1, "undoableOnly": True},
            {"sessionId": self.sid_new, "projectId": self.pid},
        )
        self.assertEqual(r_page["data"]["count"], 1)
        self.assertTrue(r_page["data"]["hasMore"])
        self.assertFalse(r_page["data"]["scopeExhausted"])
        self.assertEqual(r_page["data"]["currentSessionUndoableCount"], 2)

        # Verify empty_page when undoableOnly=True misses an older undoable op beyond cap*4 scan window
        rid_many, _ = self.journal.accept(self.sid_new, self.pid, "req_noise_ops", "h_noise", {})
        for seq in range(1, 10):
            k = self.journal.reserve(rid_many, "project.patch", f"fp_noise_{seq}", seq)
            self.journal.mark(k, "rejected", {"ok": False, "effect": "patch", "target": "x.js"})
        self.journal.finish(rid_many, "partial", {"runId": rid_many, "status": "partial", "reply": ""})
        r_empty_page = await operations.invoke(
            _StubAgent(self.journal),
            "operation.history",
            {"limit": 1, "undoableOnly": True},
            {"sessionId": self.sid_new, "projectId": self.pid},
        )
        self.assertEqual(r_empty_page["data"]["count"], 0)
        self.assertTrue(r_empty_page["data"]["hasMore"])
        self.assertFalse(r_empty_page["data"]["scopeExhausted"])
        self.assertEqual(r_empty_page["data"]["resultState"], "empty_page")
        self.assertEqual(r_empty_page["data"]["currentSessionUndoableCount"], 2)

    async def test_search_list_and_frame_tools_never_cached(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ctx = {"projectId": "p1", "sessionId": "s1", "root": root, "engineKind": "web", "context_ok": lambda: True}
            for tool in ("project.list", "project.search", "web.inspect", "operation.history", "web.observe_frame"):
                self.assertIsNone(read_freshness.build_result_key(tool, {}, ctx, reads_set={tool}))

            # Search returns empty, then external file is added -> live re-read returns new file
            cache: dict = {}
            async def _search():
                files = sorted(p.name for p in root.glob("*.js"))
                return {"ok": True, "verified": True, "matches": [{"path": f} for f in files]}

            r1, h1, _, _ = await read_freshness.lookup_or_execute(
                cache, tool="project.search", args={"query": "x"}, ctx=ctx,
                reads_set={"project.search"}, read_only=False, execute_fn=_search,
            )
            self.assertFalse(h1)
            self.assertEqual(r1["matches"], [])

            (root / "added.js").write_text("export const x = 1;", encoding="utf-8")
            r2, h2, _, _ = await read_freshness.lookup_or_execute(
                cache, tool="project.search", args={"query": "x"}, ctx=ctx,
                reads_set={"project.search"}, read_only=False, execute_fn=_search,
            )
            self.assertFalse(h2)
            self.assertEqual(r2["matches"], [{"path": "added.js"}])

            # Ledger distinguishes empty -> populated search & frame generation changes
            ledger = observation_summary.ObservationLedger()
            o1 = ledger.record("project.search", {"query": "x"}, r1, step=1, scope_key="p:s")
            o2 = ledger.record("project.search", {"query": "x"}, r2, step=2, scope_key="p:s")
            self.assertEqual(o1.resultState, "empty_authorized_scope")
            self.assertEqual(o2.resultState, "non_empty")
            self.assertTrue(o2.hasNewInfo and not o2.isDuplicate)

            f1 = ledger.record("web.observe_frame", {}, {"ok": True, "frameGeneration": 1, "summary": "f"}, step=3)
            f2 = ledger.record("web.observe_frame", {}, {"ok": True, "frameGeneration": 2, "summary": "f"}, step=4)
            self.assertTrue(f1.hasNewInfo and f2.hasNewInfo)


class TestA06StaleEvidenceAndFailurePreservation(unittest.TestCase):
    def test_empty_never_masks_error_and_invalidation_modes(self) -> None:
        ledger = observation_summary.ObservationLedger()
        # 1. File A fails, file B succeeds -> file A failure stays active in view
        ledger.record(
            "project.read_range",
            {"path": "a.js"},
            {"ok": False, "errorCode": "missing", "summary": "not found"},
            step=1,
            scope_key="p:s",
        )
        ledger.record(
            "project.read_range",
            {"path": "b.js"},
            _file_res("b.js", "v1b", "const b = 1;", startLine=1, endLine=1, eof=True),
            step=2,
            scope_key="p:s",
        )
        # Empty result for same path MUST NOT clear prior error!
        ledger.record(
            "project.read_range",
            {"path": "a.js"},
            {"ok": True, "path": "a.js", "version": "v0", "content": "", "eof": True},
            step=3,
            scope_key="p:s",
        )
        view = ledger.build_model_view()
        assert view is not None
        a_entries = [e for e in view["entries"] if e["scopeLabel"] == "a.js"]
        self.assertTrue(any(e["resultState"] == "error" for e in a_entries))
        self.assertTrue(any(e["resultState"] == "empty_authorized_scope" for e in a_entries))

        # 2. Write / steer / target switch invalidates active coverage so re-read is fresh
        ledger.invalidate_path("b.js", reason="write")
        o_b_after_write = ledger.record(
            "project.read_range",
            {"path": "b.js"},
            _file_res("b.js", "v1b", "const b = 1;", startLine=1, endLine=1, eof=True),
            step=4,
            scope_key="p:s",
        )
        self.assertTrue(o_b_after_write.hasNewInfo)
        self.assertFalse(o_b_after_write.isDuplicate)

        ledger.invalidate_on_user_steer(reason="user_steer")
        o_b_after_steer = ledger.record(
            "project.read_range",
            {"path": "b.js"},
            _file_res("b.js", "v1b", "const b = 1;", startLine=1, endLine=1, eof=True),
            step=5,
            scope_key="p:s",
        )
        self.assertTrue(o_b_after_steer.hasNewInfo)

        ledger.invalidate_on_target_switch(new_target="c.js", reason="target_switch")
        a_err_before = next(r for r in ledger._records if r._norm_path == "a.js" and r.resultState == "error")
        self.assertTrue(a_err_before._active)
        self.assertIsNone(a_err_before.changedSince)
        o_b_after_switch = ledger.record(
            "project.read_range",
            {"path": "b.js"},
            _file_res("b.js", "v1b", "const b = 1;", startLine=1, endLine=1, eof=True),
            step=6,
            scope_key="p:s",
        )
        self.assertTrue(o_b_after_switch.hasNewInfo)

        # 3. Verified non-empty read on a.js clears its earlier error
        ledger.record(
            "project.read_range",
            {"path": "a.js"},
            _file_res("a.js", "v1a", "const a = 1;", startLine=1, endLine=1, eof=True),
            step=7,
            scope_key="p:s",
        )
        a_err_rec = next(r for r in ledger._records if r._norm_path == "a.js" and r.resultState == "error")
        self.assertFalse(a_err_rec._active)
        self.assertEqual(a_err_rec.changedSince, "resolved")

    def test_revalidate_against_root_detects_external_edit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            f = root / "speed.js"
            f.write_text("export const speed = 660;\n", encoding="utf-8")
            ver1 = read_freshness.file_dependency_version(root, "speed.js")
            assert ver1 is not None

            ledger = observation_summary.ObservationLedger()
            ledger.record(
                "project.read_range",
                {"path": "speed.js"},
                _file_res("speed.js", ver1, "export const speed = 660;\n", startLine=1, endLine=1, eof=True),
                step=1,
                scope_key="p:s",
            )
            # External edit
            f.write_text("export const speed = 795;\n", encoding="utf-8")
            stale_count = ledger.revalidate_against_root(root)
            self.assertEqual(stale_count, 1)
            view = ledger.build_model_view()
            assert view is not None
            self.assertEqual(view["entries"][0]["changedSince"], "external_edit")

            # Re-reading same file is treated as new info (even if version string reused)
            ver2 = read_freshness.file_dependency_version(root, "speed.js")
            assert ver2 is not None
            out = ledger.record(
                "project.read_range",
                {"path": "speed.js"},
                _file_res("speed.js", ver2, "export const speed = 795;\n", startLine=1, endLine=1, eof=True),
                step=2,
                scope_key="p:s",
            )
            self.assertTrue(out.hasNewInfo)

    def test_model_view_exposes_known_paths_empty_scopes_missing_facts_and_stale_batch_warnings(self) -> None:
        ledger = observation_summary.ObservationLedger(max_chars=1500, foreign_ids=("sess_secret_99",))

        # Confirmed search hit with fileVersions
        ledger.record(
            "project.search",
            {"query": "speed"},
            {
                "ok": True,
                "verified": True,
                "matches": [{"path": "src/game.js"}],
                "fileVersions": {"src/game.js": "ver_aaa111"},
            },
            step=1,
            scope_key="p:s",
        )
        # Confirmed empty scope
        ledger.record(
            "project.search",
            {"query": "nonexistent", "path": "src/empty"},
            {"ok": True, "verified": True, "matches": []},
            step=2,
            scope_key="p:s",
        )
        # Confirmed read_many version
        ledger.record(
            "project.read_many",
            {"paths": ["index.html"]},
            {
                "ok": True,
                "verified": True,
                "items": [{"ok": True, "path": "index.html", "version": "ver_html222", "content": "<title>ok</title>"}],
            },
            step=3,
            scope_key="p:s",
        )
        # Missing/truncated fact with next page
        ledger.record(
            "project.read_range",
            {"path": "src/big.js", "startLine": 1, "endLine": 20},
            _file_res(
                "src/big.js",
                "ver_big333",
                "line1\n",
                startLine=1,
                endLine=20,
                truncated=True,
                eof=False,
                nextStartLine=21,
            ),
            step=4,
            scope_key="p:s",
        )
        # Real error fact
        ledger.record(
            "project.read",
            {"path": "src/missing.js"},
            {"ok": False, "errorCode": "ENOENT", "summary": "missing sess_secret_99"},
            step=5,
            scope_key="p:s",
        )
        # Stale batch query warning (needsReverify=False -> listed in staleBatchWarnings, NOT missingFacts)
        ledger.record(
            "operation.history",
            {"operationId": "op_1234567890abcdef", "path": "src/game.js"},
            {
                "ok": False,
                "errorCode": "STALE_BATCH_AFTER_LOCAL_WRITE",
                "staleBatchQuery": True,
                "expectedBatchAfterVersion": "ver_aaa111",
                "currentVersion": "ver_bbb222",
                "applicableScope": "historical_batch_pre_current_write",
                "needsReverify": False,
                "target": "src/game.js",
            },
            step=6,
            scope_key="p:s",
        )
        # Verified write version update does NOT affect read counters
        before_total = ledger.total_observations
        before_dups = ledger.duplicate_calls
        ledger.update_known_path("src/game.js", "ver_bbb222", scope_key="p:s")
        self.assertEqual(ledger.total_observations, before_total)
        self.assertEqual(ledger.duplicate_calls, before_dups)

        view = ledger.build_model_view()
        assert view is not None
        raw = json.dumps(view, ensure_ascii=False, separators=(",", ":"))
        self.assertLessEqual(len(raw), 1500)
        self.assertNotIn("sess_secret_99", raw)

        self.assertEqual(view["knownPathsAndVersions"]["src/game.js"], "ver_bbb222")
        self.assertEqual(view["knownPathsAndVersions"]["index.html"], "ver_html222")
        self.assertEqual(view["knownPathsAndVersions"]["src/big.js"], "ver_big333")
        self.assertTrue(any(e["scope"] == "search:src/empty" and e["state"] == "empty_authorized_scope" for e in view["emptyScopes"]))
        self.assertTrue(any(m["scope"] == "src/missing.js" and m["state"] == "error" for m in view["missingFacts"]))
        self.assertTrue(any(m["scope"] == "src/big.js" and m.get("next") == "line:21" for m in view["missingFacts"]))
        self.assertFalse(any(w["errorCode"] == "STALE_BATCH_AFTER_LOCAL_WRITE" for w in view["missingFacts"] if "errorCode" in w))
        self.assertEqual(len(view["staleBatchWarnings"]), 1)
        sw = view["staleBatchWarnings"][0]
        self.assertEqual(sw["errorCode"], "STALE_BATCH_AFTER_LOCAL_WRITE")
        self.assertEqual(sw["expectedVer"], "ver_aaa111")
        self.assertEqual(sw["currentVer"], "ver_bbb222")
        self.assertFalse(sw["needsReverify"])

        # Invalidation drops obsolete path version without deleting unrelated paths
        ledger.invalidate_path("src/game.js", reason="write")
        view2 = ledger.build_model_view()
        assert view2 is not None
        self.assertNotIn("src/game.js", view2.get("knownPathsAndVersions", {}))
        self.assertEqual(view2["knownPathsAndVersions"]["index.html"], "ver_html222")


if __name__ == "__main__":
    unittest.main(verbosity=2)
