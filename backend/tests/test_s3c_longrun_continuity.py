import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from gas.agent.runtime import progress_tools, turn_context


class S3CLongrunTests(unittest.TestCase):
    def test_progress_summary_is_bounded_and_carries_ready_items(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".gamecraft").mkdir()
            (root / ".gamecraft" / "progress_ledger.json").write_text(json.dumps({
                "projectId": "p1", "goal": "Build a long-running game", "versionId": "v1",
                "features": [{"id": "F1", "title": "First feature", "status": "pending", "dependsOn": []}],
            }), encoding="utf-8")
            summary = turn_context.progress_summary({"projectRoot": root, "projectId": "p1"})
            self.assertLessEqual(len(summary), 600)
            self.assertIn("F1", summary)
            self.assertIn("First feature", summary)

    def test_verified_update_requires_current_real_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".gamecraft").mkdir()
            (root / ".gamecraft" / "progress_ledger.json").write_text(json.dumps({
                "projectId": "p1", "versionId": "v1", "features": [{"id": "F1", "title": "First", "status": "pending"}],
            }), encoding="utf-8")
            ctx = {"projectId": "p1", "projectRoot": root, "_turnEvidence": [], "_turnFailures": []}
            result = asyncio.run(progress_tools.invoke(None, "progress.update", {"featureId": "F1", "status": "verified"}, ctx))
            self.assertFalse(result["ok"])
            self.assertEqual(result["errorCode"], "VERIFICATION_EVIDENCE_REQUIRED")

