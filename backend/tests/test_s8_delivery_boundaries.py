"""Checks for real host boundaries. No credentials, Studio, HTTP or model required."""
import asyncio
import hashlib
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import zipfile

from gas.agent.runtime import archive_tools, archive_commit, delivery, turn_lifecycle
from gas.app import _commit_staged_attachment


class ArchiveTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "project"
        self.asset = self.root / "assets"
        self.asset.mkdir(parents=True)
        self.ctx = dict(projectId="project", sessionId="session", root=self.root,
                        dataDir=self.root.parent / "private", mode="agent")
        self.first = self.asset / "a.txt"
        self.second = self.asset / "b.txt"
        self.first.write_text("original")
        with zipfile.ZipFile(self.root / "a.zip", "w") as f:
            f.writestr("a.txt", "a")
            f.writestr("b.txt", "b")

    def extract(self, overwrite=True):
        return archive_tools.invoke(None, "archive.extract",
            dict(path="a.zip", destDir="assets", overwrite=overwrite), self.ctx)

    async def test_type_lock_and_existing_dir_are_preflighted(self):
        self.assertFalse((await self.extract("false"))["ok"])
        self.ctx["lockedObjects"] = ["assets/b.txt"]
        self.assertFalse((await self.extract())["ok"])
        self.ctx.pop("lockedObjects")
        self.second.mkdir()
        r = await self.extract()
        self.assertFalse(r["mutated"])
        self.assertNotIn(str(self.root), str(r))
        self.assertEqual(self.first.read_text(), "original")

    async def test_archive_undo_scope_conflicts_and_replay(self):
        r = await self.extract()
        self.assertTrue(r["verified"])
        args = {"undoToken": r["undoToken"]}
        async def undo(ctx):
            return await archive_commit.undo(None, "archive.undo", args, ctx)
        self.assertFalse((await undo(dict(self.ctx, sessionId="other")))["ok"])
        self.second.write_text("human")
        self.assertFalse((await undo(self.ctx))["ok"])
        self.assertEqual(self.first.read_text(), "a")
        self.assertEqual(self.second.read_text(), "human")
        self.second.write_text("b")
        self.assertTrue((await undo(self.ctx))["verified"])
        self.assertFalse(self.second.exists())
        self.assertEqual(self.first.read_text(), "original")
        self.assertFalse((await undo(self.ctx))["ok"])

    async def test_cancel_inside_overwrite_waits_for_rollback(self):
        barrier, release = threading.Event(), threading.Event()
        orig = Path.replace
        def pause(tmp, dst):
            if dst == self.first:
                barrier.set()
                if not release.wait(5):
                    raise TimeoutError
            return orig(tmp, dst)
        with patch.object(Path, "replace", pause):
            job = asyncio.create_task(self.extract())
            try:
                self.assertTrue(await asyncio.to_thread(barrier.wait, 5))
                job.cancel()
                await asyncio.sleep(0)
                self.assertFalse(job.done())
            finally:
                release.set()
            result = await job
        self.assertFalse(result["mutated"])
        self.assertEqual(self.first.read_text(), "original")
        self.assertFalse(self.second.exists())

    async def test_simultaneous_uploads(self):
        gate = threading.Barrier(2, timeout=5)
        def upload(value):
            tmp = self.root / value
            raw = value.encode()
            tmp.write_bytes(raw)
            gate.wait()
            return _commit_staged_attachment(self.root, "same.txt", tmp, len(raw), hashlib.sha256(raw).hexdigest())
        x, y = await asyncio.gather(*(asyncio.to_thread(upload, v) for v in ("one", "two")))
        self.assertNotEqual(x["path"], y["path"])
        self.assertEqual([(self.root / r["path"]).read_text() for r in (x, y)], ["one", "two"])


class EvidenceTests(unittest.TestCase):
    def test_references_are_not_goals_and_inputs_count(self):
        create = [dict(tool="project.create", target="a.txt")]
        gap = delivery._unaccounted_file_references
        self.assertTrue(gap("a.txt 和 b.txt", create, []))
        self.assertFalse(gap("a.txt 和 b.txt", create, [dict(path="b.txt", ok=True)]))
        self.assertFalse(gap("a.txt", create, []))
        self.assertFalse(gap("a.txt 和 b.txt", [], []))

    def test_repaired_anchor_requires_matching_version_and_observation(self):
        args = dict(path="a.txt", oldText="wrong", newText="new", baseVersion="1")
        f = dict(tool="project.patch", projectId="p", sessionId="s", runId="r", target="a.txt",
                 mutated=False, status="rejected", errorCode="PATCH_MISMATCH", observationOffset=0,
                 casRetryDigest=turn_lifecycle._cas_retry_digest("project.patch", args))
        retry = dict(args, oldText="actual")
        obs = [dict(tool="project.read", path="a.txt", version="1", verified=True, ok=True)]
        def recovered(**changes):
            kw = dict(tool_name="project.patch", op_target="a.txt", data={}, write_intent_digest="new",
                      project_id="p", session_id="s", run_id="r", studio_id="", call_id="c",
                      write_ok=True, write_mutated=True, write_verified=True, args=retry,
                      observations=obs, base_version="1")
            kw.update(changes)
            return bool(turn_lifecycle._reconcile_recovered_write_failures([f], **kw)[1])
        self.assertTrue(recovered())
        for case in (dict(observations=[]), dict(base_version="2"), dict(write_verified=False),
                     dict(args=dict(retry, newText="other")), dict(session_id="other")):
            self.assertFalse(recovered(**case))
