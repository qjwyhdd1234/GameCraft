import unittest

from gas.agent.runtime.result_projector import extract_diff_stats


class OutputRuntimePolishTests(unittest.TestCase):
    def test_exact_diff_stats_for_patch(self):
        stats = extract_diff_stats("project.patch", {"oldText": "a\nb\n", "newText": "a\nc\nd\n"}, {})
        self.assertEqual(stats, {"linesAdded": 2, "linesRemoved": 1})

    def test_missing_sides_do_not_fabricate_diff(self):
        self.assertEqual(extract_diff_stats("project.replace_file", {"path": "x"}, {"changedLines": "L1"}), {})

    def test_explicit_receipt_stats_are_forwarded(self):
        self.assertEqual(extract_diff_stats("project.commit_stage", {}, {"data": {"linesAdded": 4, "linesRemoved": 2}}), {"linesAdded": 4, "linesRemoved": 2})
