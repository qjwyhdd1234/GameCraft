"""Goal and receipt identity must preserve the spelling of Studio objects."""
import tempfile
import unittest
from pathlib import Path

from gas.agent.runtime import delivery, loop
from gas.agent.runtime.journal import Journal
from gas.db import StudioDB


class RuntimeGoalCaseTests(unittest.TestCase):
    a = {"id": "one", "target": "ServerScriptService.GateCheck", "effect": "modify"}
    b = {"id": "two", "target": "ServerScriptService.gatecheck", "effect": "modify"}

    def test_merge_keeps_case_distinct_targets_and_deduplicates_identical_goals(self):
        for merge in (loop._merge_goals, Journal._merge_goals):
            with self.subTest(merge=merge.__qualname__):
                self.assertEqual(merge([self.a], [self.b, self.b]), [self.a, self.b])

    def test_one_script_cannot_satisfy_a_second_case_distinct_goal(self):
        common = dict(exit_kind="finish", outcome="completed", reply="", verified_writes=[self.a])
        summary = delivery.summarize_turn(**common, goals=[self.a, self.b])
        self.assertEqual(summary["goalCoverage"], "incomplete")
        self.assertEqual(summary["status"], "partial")
        control = delivery.summarize_turn(**common, goals=[self.a])
        self.assertEqual(control["goalCoverage"], "satisfied")
        self.assertEqual(control["status"], "completed")

    def test_progress_and_revision_keep_the_two_scripts_separate(self):
        with tempfile.TemporaryDirectory() as folder:
            journal = Journal(StudioDB(Path(folder) / "goals.sqlite3"))
            task = journal.create_or_update_task("s", "p", goals=[self.a, self.b])
            tid = task["id"]
            failed = dict(self.b, callId="b", tool="script.sync", runId="r")
            ok = dict(self.a, callId="a", tool="script.sync", runId="r")
            journal.record_task_progress(tid, failed_op=failed)
            after = journal.record_task_progress(tid, verified_op=ok)
            self.assertEqual(after["failedOps"], [failed])
            revised = journal.revise_task_goals(tid, [self.b], session="s", project="p")
            self.assertEqual(revised["failedOps"], [failed])
            self.assertEqual(revised["completedOps"], [])
