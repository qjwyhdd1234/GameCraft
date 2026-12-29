"""P0 contract tests for Cross-Session Feature Progress Ledger runtime tools."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from gas.agent.runtime import progress_tools


class TestProgressLedgerRuntime(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="gc_prog_ledger_")
        self.root = Path(self._tmp.name)
        self.proj_a = self.root / "proj_a"
        self.proj_b = self.root / "proj_b"
        self.proj_a.mkdir()
        self.proj_b.mkdir()
        self.ctx_a = {"projectId": "proj_a", "projectRoot": str(self.proj_a), "context_ok": lambda: True}
        self.ctx_b = {"projectId": "proj_b", "projectRoot": str(self.proj_b), "context_ok": lambda: True}

    def tearDown(self) -> None:
        self._tmp.cleanup()

    async def test_plan_verify_evidence_dependencies_cas_and_undo(self) -> None:
        # 1) Empty initial read
        r0 = await progress_tools.invoke(None, "progress.read", {}, self.ctx_a)
        self.assertTrue(r0["ok"], r0)
        self.assertEqual(r0["data"]["counts"]["total"], 0)

        # 2) Plan 2 features with dependency
        plan = await progress_tools.invoke(
            None,
            "progress.plan",
            progress_tools.DETAILED_SCHEMAS["progress.plan"]["example"],
            self.ctx_a,
        )
        self.assertTrue(plan["ok"], plan)
        v1 = plan["data"]["versionId"]
        tok1 = plan["undoToken"]
        self.assertTrue(tok1.startswith("progundo:"))
        self.assertTrue((self.proj_a / ".gamecraft" / "progress_ledger.json").is_file())
        self.assertTrue((self.proj_a / ".gamecraft" / "PROGRESS.md").is_file())

        # 3) Anti-fake-success: verified without concrete evidence REJECTED
        no_ev = await progress_tools.invoke(
            None,
            "progress.update",
            {"featureId": "F01_sprite", "status": "verified", "baseVersion": v1},
            self.ctx_a,
        )
        self.assertFalse(no_ev["ok"])
        self.assertEqual(no_ev["code"], "VERIFICATION_EVIDENCE_REQUIRED")

        # 4) Dependency gate: verifying F02 before F01 REJECTED
        unmet = await progress_tools.invoke(
            None,
            "progress.update",
            {
                "featureId": "F02_movement",
                "status": "verified",
                "baseVersion": v1,
                "evidence": {"testCommand": "web.verify", "verifiedLevel": "interaction_verified"},
            },
            self.ctx_a,
        )
        self.assertFalse(unmet["ok"])
        self.assertEqual(unmet["code"], "DEPENDENCY_NOT_VERIFIED")

        # 5) Verify F01 with real evidence -> succeeds, nextReady advances to F02
        ok_f1 = await progress_tools.invoke(
            None,
            "progress.update",
            {
                "featureId": "F01_sprite",
                "status": "verified",
                "baseVersion": v1,
                "evidence": {"artifactPath": "assets/knight/sheet.png", "verifiedLevel": "render_verified"},
            },
            self.ctx_a,
        )
        self.assertTrue(ok_f1["ok"], ok_f1)
        v2 = ok_f1["data"]["versionId"]
        tok2 = ok_f1["undoToken"]

        r_after = await progress_tools.invoke(None, "progress.read", {}, self.ctx_a)
        self.assertEqual(r_after["data"]["nextReadyFeatureIds"], ["F02_movement"])
        md = (self.proj_a / ".gamecraft" / "PROGRESS.md").read_text(encoding="utf-8")
        self.assertIn("[x] **F01_sprite**", md)

        # 6) Stale baseVersion rejected with VERSION_CONFLICT
        stale = await progress_tools.invoke(
            None,
            "progress.update",
            {"featureId": "F02_movement", "status": "in_progress", "baseVersion": v1},
            self.ctx_a,
        )
        self.assertFalse(stale["ok"])
        self.assertEqual(stale["code"], "VERSION_CONFLICT")

        # 7) Cross-project undo rejected
        wrong = await progress_tools.invoke(None, "progress.undo", {"undoToken": tok2}, self.ctx_b)
        self.assertFalse(wrong["ok"])
        self.assertEqual(wrong["code"], "WRONG_PROJECT")

        # 8) Undo F01 verify -> restores v1; then undo plan -> cleans initial ledger files
        u2 = await progress_tools.invoke(None, "progress.undo", {"undoToken": tok2}, self.ctx_a)
        self.assertTrue(u2["ok"], u2)
        self.assertEqual(u2["data"]["restoredVersionId"], v1)

        u1 = await progress_tools.invoke(None, "progress.undo", {"undoToken": tok1}, self.ctx_a)
        self.assertTrue(u1["ok"], u1)
        self.assertFalse((self.proj_a / ".gamecraft" / "progress_ledger.json").exists())

    async def test_steer_commit_boundary_aborts_cleanly_and_exports_match(self) -> None:
        steered = await progress_tools.invoke(
            None,
            "progress.plan",
            progress_tools.DETAILED_SCHEMAS["progress.plan"]["example"],
            {**self.ctx_a, "_initialSteeringSeq": 0, "getSteeringSeq": lambda: 1},
        )
        self.assertFalse(steered["ok"])
        self.assertEqual(steered["code"], "USER_STEER_PENDING")
        self.assertFalse((self.proj_a / ".gamecraft" / "progress_ledger.json").exists())

        expected = {"progress.read", "progress.plan", "progress.update"}
        self.assertEqual({n for n, _ in progress_tools.TOOLS}, expected)
        self.assertEqual(set(progress_tools.SCHEMAS.keys()), expected)
        self.assertNotIn("progress.undo", progress_tools.SCHEMAS)
        self.assertEqual(progress_tools.READS, frozenset({"progress.read"}))


if __name__ == "__main__":
    unittest.main()
