"""Group A (v0.10.12) permanent tests: cross-session task ownership, whitelist views, and continuationRef protocol."""

from __future__ import annotations

import asyncio
from contextlib import closing
import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from gas.agent.runtime import evidence, operations, tasks
from gas.agent.runtime.journal import Journal
from gas.db import StudioDB


def _dump(val) -> str:
    return json.dumps(val, ensure_ascii=False, sort_keys=True)


def _make_png(width: int = 16, height: int = 16, payload: bytes = b"px") -> bytes:
    return (
        b"\x89PNG\r\n\x1a\n"
        + b"\x00\x00\x00\rIHDR"
        + width.to_bytes(4, "big")
        + height.to_bytes(4, "big")
        + b"\x08\x02\x00\x00\x00"
        + payload
    )


class GroupASessionTasksTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name).resolve()
        self.data_dir = self.tmp / "data"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.root_a = self.tmp / "proj_a"
        self.root_a.mkdir(parents=True, exist_ok=True)
        self.db = StudioDB(self.data_dir / "studio.db")
        self.journal = Journal(self.db)
        self.pid_a = "proj_a"
        self.pid_b = "proj_b"
        self.sid_old = self.db.create_session(self.pid_a, "Day 1")["id"]
        self.sid_new = self.db.create_session(self.pid_a, "Day 2")["id"]
        self.sid_other_proj = self.db.create_session(self.pid_b, "Other")["id"]
        self.agent = SimpleNamespace(
            db=self.db,
            journal=self.journal,
            data_dir=self.data_dir,
            write_lock=asyncio.Lock(),
            get_active_session=lambda: self.sid_old,
        )

    def tearDown(self):
        self._tmp.cleanup()

    def _ctx(self, sid: str, pid: str | None = None, **extra) -> dict:
        return {
            "dataDir": self.data_dir,
            "projectId": pid or self.pid_a,
            "sessionId": sid,
            "runId": "run_ctx_curr",
            "context_ok": lambda: True,
            "root": self.root_a,
            **extra,
        }

    def _seed_rich_task(self, sid: str, title: str = "调整玩家速度") -> dict:
        task = self.journal.create_or_update_task(
            sid,
            self.pid_a,
            title=title,
            status="active",
            goals=[
                {"id": "g1", "target": "src/game.js", "effect": "modify"},
                {"id": "g2", "target": "index.html", "effect": "modify"},
            ],
            open_question=f"确认是否保留 {sid} 的 run_secret123 和 call_secret456？",
            run_id="run_old_999",
        )
        task = self.journal.record_task_progress(
            task["id"],
            verified_op={
                "runId": "run_old_999",
                "callId": "call_old_777",
                "operationId": "op_old_888",
                "tool": "project.patch",
                "target": "src/game.js",
                "effect": "modify",
                "undoToken": "tok_super_secret",
                "writeIntentDigest": "dig_super_secret",
                "undoable": True,
                "after": "const speed = 999;",
            },
            failed_op={
                "runId": "run_old_999",
                "callId": "call_fail_555",
                "tool": "project.patch",
                "target": "index.html",
                "reason": "stale version",
            },
            run_id="run_old_999",
        )
        return task

    async def test_dual_view_same_session_vs_cross_session_whitelist(self):
        task = self._seed_rich_task(
            self.sid_old,
            title=f"继续 {self.sid_old} task_legacy42 run_abc99 call_xyz11 的速度调整",
        )
        tid = task["id"]
        evidence.save_screenshot_evidence(
            self.data_dir,
            self.pid_a,
            self.sid_old,
            "run_old_999",
            _make_png(),
            label="snap_sess_old_run_old_999",
        )

        # Same-session view retains public refs and own completedOps (internal undoToken still scrubbed)
        same = await tasks.invoke(self.agent, "task.inspect", {"taskId": tid}, self._ctx(self.sid_old))
        self.assertTrue(same["ok"])
        same_task = same["data"]["task"]
        self.assertEqual(same_task["id"], tid)
        self.assertEqual(len(same_task["completedOps"]), 1)
        self.assertEqual(same_task["completedOps"][0]["callId"], "call_old_777")
        self.assertTrue(same_task["completedOps"][0]["undoable"])
        self.assertNotIn("tok_super_secret", _dump(same))

        # Cross-session project view is a brand-new strict whitelist object
        cross = await tasks.invoke(self.agent, "task.inspect", {"scope": "project"}, self._ctx(self.sid_new))
        self.assertTrue(cross["ok"])
        raw = _dump(cross)

        forbidden = (
            tid,
            self.sid_old,
            "run_old_999",
            "call_old_777",
            "call_fail_555",
            "op_old_888",
            "tok_super_secret",
            "dig_super_secret",
            "const speed = 999;",
            "task_legacy42",
            "run_abc99",
            "call_xyz11",
            "run_secret123",
            "call_secret456",
            "sess_old",
            "resumedFromSession",
        )
        for bad in forbidden:
            self.assertNotIn(bad, raw, f"Foreign token leaked in cross-session view: {bad}")

        view = cross["data"]["task"]
        expected_allowed = {
            "title",
            "status",
            "goalSummaries",
            "pendingItems",
            "completedCount",
            "failedCount",
            "pendingCount",
            "openQuestion",
            "canContinue",
            "crossSession",
            "undoable",
            "inheritsApprovals",
            "updatedAt",
            "continuationRef",
            "continuationExpiresAt",
        }
        self.assertTrue(set(view.keys()).issubset(expected_allowed), set(view.keys()) - expected_allowed)
        self.assertEqual(view["completedCount"], 1)
        self.assertEqual(view["failedCount"], 1)
        self.assertTrue(view["canContinue"])
        self.assertTrue(view["crossSession"])
        self.assertFalse(view["undoable"])
        self.assertFalse(view["inheritsApprovals"])
        self.assertTrue(view["continuationRef"].startswith("cont_"))
        self.assertIn("的速度调整", view["title"])

        # Cross-session recentEvidence has no foreign evidenceId/sessionId
        ev_items = cross["data"]["continuity"]["recentEvidence"]
        self.assertEqual(len(ev_items), 1)
        self.assertNotIn("evidenceId", ev_items[0])
        self.assertNotIn("sessionId", ev_items[0])
        self.assertEqual(ev_items[0]["accessStatus"], "requires_rebind")
        self.assertEqual(cross["data"]["continuity"]["crossSessionEvidenceCount"], 1)

        # Cross-session recentTasks also has no foreign id/session/lastRunId
        for rt in cross["data"]["continuity"]["recentTasks"]:
            self.assertNotIn("id", rt)
            self.assertNotIn("session", rt)
            self.assertNotIn("lastRunId", rt)
            self.assertNotIn("completedOps", rt)

    async def test_continuation_ref_binding_expiry_stale_and_idempotency(self):
        task = self._seed_rich_task(self.sid_old, title="关卡加载优化")
        tid = task["id"]
        old_version = task["version"]

        # Unexpired ref is reused on repeated inspect (no noisy handle churn)
        i1 = await tasks.invoke(self.agent, "task.inspect", {"scope": "project"}, self._ctx(self.sid_new))
        i2 = await tasks.invoke(self.agent, "task.inspect", {"scope": "project"}, self._ctx(self.sid_new))
        ref1 = i1["data"]["task"]["continuationRef"]
        ref2 = i2["data"]["task"]["continuationRef"]
        self.assertEqual(ref1, ref2)

        # Cannot be used in wrong session, wrong project, or scope='session'
        wrong_sess = await tasks.invoke(
            self.agent,
            "task.resume",
            {"scope": "project", "continuationRef": ref1},
            self._ctx(self.sid_old),
        )
        self.assertFalse(wrong_sess["ok"])

        wrong_proj = await tasks.invoke(
            self.agent,
            "task.resume",
            {"scope": "project", "continuationRef": ref1},
            self._ctx(self.sid_other_proj, pid=self.pid_b),
        )
        self.assertFalse(wrong_proj["ok"])

        wrong_scope = await tasks.invoke(
            self.agent,
            "task.resume",
            {"scope": "session", "continuationRef": ref1},
            self._ctx(self.sid_new),
        )
        self.assertFalse(wrong_scope["ok"])

        # Cannot be used as an operation.undo handle or task.cancel target
        undo_try = await operations.invoke(
            self.agent, "operation.undo", {"operationId": ref1}, self._ctx(self.sid_new)
        )
        self.assertFalse(undo_try["ok"])
        cancel_try = await tasks.invoke(
            self.agent, "task.cancel", {"taskId": ref1}, self._ctx(self.sid_new)
        )
        self.assertFalse(cancel_try["ok"])

        # Version change invalidates existing continuationRef
        self.journal.record_task_progress(tid, open_question="有新进展")
        stale = await tasks.invoke(
            self.agent, "task.resume", {"scope": "project", "continuationRef": ref1}, self._ctx(self.sid_new)
        )
        self.assertFalse(stale["ok"])
        self.assertEqual(stale["data"].get("code"), "source_stale")
        self.assertTrue(stale["data"].get("refreshRequired"))

        # Re-inspect yields a fresh ref for the new version
        i3 = await tasks.invoke(self.agent, "task.inspect", {"scope": "project"}, self._ctx(self.sid_new))
        ref3 = i3["data"]["task"]["continuationRef"]
        self.assertNotEqual(ref3, ref1)

        # Expired ref is rejected
        expired_ref = self.journal.issue_task_continuation(
            tid, project=self.pid_a, target_session=self.sid_new, ttl_sec=0.01
        )
        with self.journal.connect() as c:
            c.execute(
                "UPDATE agent_task_continuations SET expires_at=? WHERE ref=?",
                (time.time() - 10.0, ref3),
            )
        self.assertIsNotNone(expired_ref)
        exp = await tasks.invoke(
            self.agent, "task.resume", {"scope": "project", "continuationRef": ref3}, self._ctx(self.sid_new)
        )
        self.assertFalse(exp["ok"])
        self.assertEqual(exp["data"].get("code"), "expired")

        # Fresh ref continues into a brand-new task in sid_new while keeping original intact
        i4 = await tasks.invoke(self.agent, "task.inspect", {"scope": "project"}, self._ctx(self.sid_new))
        ref4 = i4["data"]["task"]["continuationRef"]
        src_before = self.journal.get_task(tid, session=self.sid_old, project=self.pid_a)
        self.assertGreater(src_before["version"], old_version)

        res1 = await tasks.invoke(
            self.agent, "task.resume", {"scope": "project", "continuationRef": ref4}, self._ctx(self.sid_new)
        )
        self.assertTrue(res1["ok"], res1)
        new_task = res1["data"]["task"]
        self.assertNotEqual(new_task["id"], tid)
        self.assertEqual(new_task["session"], self.sid_new)
        self.assertEqual(new_task["completedOps"], [])
        self.assertEqual(new_task["failedOps"], [])
        self.assertEqual(new_task["lastRunId"], "")
        self.assertTrue(res1["data"]["continued"])
        self.assertFalse(res1["data"]["idempotent"])
        self.assertTrue(res1["data"]["sourcePreserved"])
        self.assertFalse(res1["data"]["inheritsVerifiedOps"])
        self.assertNotIn("resumedFromSession", res1["data"])
        self.assertNotIn(tid, _dump(res1))
        self.assertNotIn(self.sid_old, _dump(res1))

        # Original row untouched
        src_after = self.journal.get_task(tid, session=self.sid_old, project=self.pid_a)
        self.assertEqual(src_after, src_before)

        # Repeated resume (via continuationRef OR legacy taskId) is idempotent
        res2 = await tasks.invoke(
            self.agent, "task.resume", {"scope": "project", "continuationRef": ref4}, self._ctx(self.sid_new)
        )
        self.assertTrue(res2["ok"])
        self.assertTrue(res2["data"]["idempotent"])
        self.assertEqual(res2["data"]["task"]["id"], new_task["id"])

        res3 = await tasks.invoke(
            self.agent, "task.resume", {"scope": "project", "taskId": tid}, self._ctx(self.sid_new)
        )
        self.assertTrue(res3["ok"])
        self.assertTrue(res3["data"]["idempotent"])
        self.assertEqual(res3["data"]["task"]["id"], new_task["id"])

    async def test_terminal_tasks_cannot_be_revived_same_or_cross_session(self):
        for terminal in ("cancelled", "completed", "superseded"):
            t = self.journal.create_or_update_task(self.sid_old, self.pid_a, title=f"终态-{terminal}")
            tid = t["id"]
            self.journal.close_task(tid, status=terminal)
            before = self.journal.get_task(tid, project=self.pid_a)

            # Same-session resume refused
            r_same = await tasks.invoke(
                self.agent, "task.resume", {"taskId": tid}, self._ctx(self.sid_old)
            )
            self.assertFalse(r_same["ok"], terminal)
            self.assertEqual(r_same["data"].get("code"), "source_terminal")

            # Cross-session project resume refused
            r_cross = await tasks.invoke(
                self.agent, "task.resume", {"scope": "project", "taskId": tid}, self._ctx(self.sid_new)
            )
            self.assertFalse(r_cross["ok"], terminal)
            self.assertEqual(r_cross["data"].get("code"), "source_terminal")

            # Direct journal.resume_task also refused
            self.assertIsNone(self.journal.resume_task(tid, self.sid_new, self.pid_a, allow_cross_session=True))
            self.assertIsNone(self.journal.resume_task(tid, self.sid_old, self.pid_a))

            after = self.journal.get_task(tid, project=self.pid_a)
            self.assertEqual(after["status"], terminal)
            self.assertEqual(after["session"], self.sid_old)
            self.assertEqual(after["version"], before["version"])

            # Cross-session inspect exposes canContinue=False and NO continuationRef
            insp = await tasks.invoke(
                self.agent, "task.inspect", {"scope": "project", "taskId": tid}, self._ctx(self.sid_new)
            )
            self.assertTrue(insp["ok"])
            self.assertFalse(insp["data"]["task"]["canContinue"])
            self.assertNotIn("continuationRef", insp["data"]["task"])

    async def test_multiple_cross_session_candidates_prompt_selection(self):
        t1 = self.journal.create_or_update_task(self.sid_old, self.pid_a, title="候选A")
        sid_old2 = self.db.create_session(self.pid_a, "Day 1B")["id"]
        t2 = self.journal.create_or_update_task(sid_old2, self.pid_a, title="候选B")

        res = await tasks.invoke(self.agent, "task.resume", {"scope": "project"}, self._ctx(self.sid_new))
        self.assertFalse(res["ok"])
        self.assertEqual(res["data"].get("code"), "multiple_candidates")
        cands = res["data"]["candidates"]
        self.assertEqual(len(cands), 2)
        raw = _dump(res)
        self.assertNotIn(t1["id"], raw)
        self.assertNotIn(t2["id"], raw)
        self.assertNotIn(self.sid_old, raw)
        self.assertNotIn(sid_old2, raw)
        self.assertTrue(all(c.get("continuationRef", "").startswith("cont_") for c in cands))

    async def test_build_session_task_context_for_loop_isolation(self):
        src = self._seed_rich_task(self.sid_old, title="跨会话隔离测试")

        # Foreign active_task passed in is strictly blocked
        blocked = tasks.build_session_task_context(
            self.agent,
            self.pid_a,
            self.sid_new,
            active_task=src,
            include_project_continuity=True,
        )
        self.assertIsNone(blocked["activeTask"])
        self.assertEqual(blocked["taskId"], "")
        self.assertIsNone(blocked["taskPromptView"])
        self.assertEqual(blocked["priorVerified"], [])
        self.assertEqual(blocked["turnGoals"], [])
        self.assertIsNotNone(blocked["projectContinuity"])
        self.assertNotIn(src["id"], _dump(blocked))
        self.assertNotIn(self.sid_old, _dump(blocked))

        # After cross-session continuation, new session gets its own task with EMPTY priorVerified
        cont = self.journal.continue_task_cross_session(src["id"], self.sid_new, self.pid_a)
        self.assertTrue(cont["ok"])
        ctx_new = tasks.build_session_task_context(self.agent, self.pid_a, self.sid_new)
        self.assertEqual(ctx_new["taskId"], cont["task"]["id"])
        self.assertEqual(ctx_new["priorVerified"], [])
        self.assertEqual(ctx_new["taskPromptView"]["completedOps"], [])
        self.assertIn("backgroundSummary", ctx_new["taskPromptView"])
        self.assertNotIn(src["id"], _dump(ctx_new))
        self.assertNotIn(self.sid_old, _dump(ctx_new))

        # Same-session task with an injected foreign op filters it out of priorVerified
        t_mixed = self.journal.create_or_update_task(self.sid_new, self.pid_a, title="本会话混合")
        t_mixed = self.journal.record_task_progress(
            t_mixed["id"],
            verified_op={"callId": "call_own", "target": "a.js", "sessionId": self.sid_new},
        )
        t_mixed = self.journal.record_task_progress(
            t_mixed["id"],
            verified_op={"callId": "call_foreign", "target": "b.js", "sessionId": self.sid_old},
        )
        ctx_mixed = tasks.build_session_task_context(self.agent, self.pid_a, self.sid_new, active_task=t_mixed)
        self.assertEqual([op["callId"] for op in ctx_mixed["priorVerified"]], ["call_own"])

    async def test_unowned_drafts_only_report_count_in_public_view(self):
        class _FakeStore:
            def reload_state(self):
                pass

            def list_drafts(self):
                return [
                    {"draftId": "d_unowned_secret", "versionId": "v1", "name": "Legacy", "status": "ready", "parts": [1]},
                    {"draftId": "d_mine", "versionId": "v1", "name": "Mine", "status": "ready", "parts": [1], "projectId": "proj_a"},
                ]

        with mock.patch("gas.agent.creator_workbench_tools.workbench_service", return_value=_FakeStore()):
            insp = await tasks.invoke(self.agent, "task.inspect", {"scope": "project"}, self._ctx(self.sid_new))
        self.assertTrue(insp["ok"])
        cont = insp["data"]["continuity"]
        self.assertEqual(cont["unownedDraftCount"], 1)
        self.assertNotIn("unownedDrafts", cont)
        self.assertNotIn("d_unowned_secret", _dump(insp))
        self.assertEqual([d["draftId"] for d in cont["recentDrafts"]], ["d_mine"])

    def test_journal_last_signature_and_legacy_db_migration(self):
        # Legacy DB without background_summary_json migrates cleanly
        legacy_path = self.tmp / "legacy.db"
        legacy_db = StudioDB(legacy_path)
        with closing(sqlite3.connect(legacy_path)) as con, con:
            con.execute(
                """CREATE TABLE agent_tasks(
                id TEXT PRIMARY KEY,session TEXT NOT NULL,project TEXT NOT NULL,
                status TEXT NOT NULL,title TEXT NOT NULL DEFAULT '',
                goals_json TEXT NOT NULL DEFAULT '[]',
                completed_ops_json TEXT NOT NULL DEFAULT '[]',
                failed_ops_json TEXT NOT NULL DEFAULT '[]',
                open_question TEXT NOT NULL DEFAULT '',
                last_run_id TEXT NOT NULL DEFAULT '',
                version INTEGER NOT NULL DEFAULT 1,
                created_at REAL NOT NULL,updated_at REAL NOT NULL)"""
            )
            con.execute(
                "INSERT INTO agent_tasks VALUES('task_leg','s1','p1','paused','老任务','[]','[]','[]','','',2,1.0,2.0)"
            )
        j = Journal(legacy_db)
        loaded = j.get_task("task_leg", session="s1", project="p1")
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded["title"], "老任务")
        self.assertEqual(loaded["version"], 2)

        # Journal.last() preserves original return keys {'run', 'scope'}
        rid, _ = self.journal.accept(self.sid_old, self.pid_a, "req_1", "h1", {"k": "v"})
        self.journal.finish(rid, "completed", {"ok": True})
        last = self.journal.last(self.sid_old, self.pid_a)
        self.assertEqual(set(last.keys()), {"run", "scope"})
        self.assertEqual(last["run"], rid)


if __name__ == "__main__":
    unittest.main()
