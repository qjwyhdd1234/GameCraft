"""W1-C2 file authorization and Studio prompt regressions. No live services."""

import asyncio
import json
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gas.agent.runtime import authz, loop, operations, project, tools, turn_context


class LockedProjectFiles(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch("gas.agent.runtime.web.emit_web_preview_event"))
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(tmp).resolve() / "workspace"
        self.data = self.root.parent / "data"
        (self.root / "src").mkdir(parents=True)
        self.data.mkdir()
        self.ctx = dict(
            projectId="p", sessionId="s", runId="run_1", callId="call_1",
            mode="agent", engineKind="web", root=self.root, dataDir=self.data,
            context_ok=lambda: True,
        )
        self.items = [
            {"op": "create", "path": "src/a.js", "content": "const a = 1;\n"},
            {"op": "create", "path": "src/b.js", "content": "const b = 2;\n"},
        ]

    def assert_locked(self, result, path):
        self.assertFalse(result["ok"], result)
        self.assertFalse(result["mutated"])
        self.assertFalse(result["verified"])
        self.assertEqual(result["code"], "locked")
        self.assertEqual(result["target"], path)

    async def test_stage_denies_any_member_before_persisting(self):
        for field in ("lockedObjects", "lockedPartPaths"):
            with self.subTest(field=field):
                ctx = {**self.ctx, field: [r".\SRC\B.js"]}
                args = {"items": self.items}
                verdict = authz.authorize_operation(ctx, "project.stage", args)
                self.assertFalse(verdict["allowed"])
                self.assertEqual(verdict["code"], "locked")
                self.assertEqual(verdict["target"], "src/b.js")
                result = await project.invoke(None, "project.stage", args, ctx)
                self.assert_locked(result, "src/b.js")
                self.assertFalse(list((self.data / ".project-stages").glob("*.json")))
                self.assertFalse(list((self.root / "src").iterdir()))

    async def test_stage_requires_a_path_for_every_item_with_locks(self):
        ctx = dict(self.ctx, lockedObjects=["src/other.js"])
        args = {"items": self.items + [{"op": "create", "content": "missing path"}]}
        verdict = authz.authorize_operation(ctx, "project.stage", args)
        self.assertFalse(verdict["allowed"])
        self.assertEqual(verdict["code"], "invalid_arguments")
        self.assertFalse((await project.invoke(None, "project.stage", args, ctx))["ok"])
        self.assertFalse(list((self.data / ".project-stages").glob("*.json")))
        allowed = authz.authorize_operation(ctx, "project.stage", {"items": self.items})
        self.assertTrue(allowed["allowed"], allowed)

    async def test_append_and_commit_recheck_existing_members_without_partial_writes(self):
        stage = await project.invoke(None, "project.stage", {"items": self.items}, self.ctx)
        self.assertTrue(stage["ok"], stage)
        ref = {k: stage[k] for k in ("stageId", "manifestDigest")}
        claim = Mock(return_value=None)
        ctx = dict(self.ctx, callId="commit", lockedPartPaths=["./SRC/b.js"], _claimStagePaths=claim)
        extra = [{"op": "create", "path": "src/c.js", "content": "const c = 3;\n"}]
        append = await project.invoke(None, "project.stage", dict(ref, items=extra), ctx)
        self.assert_locked(append, "src/b.js")
        commit = await project.invoke(None, "project.commit_stage", ref, ctx)
        self.assert_locked(commit, "src/b.js")
        claim.assert_not_called()
        info = await project.invoke(None, "project.stage_info", {"stageId": stage["stageId"]}, ctx)
        self.assertEqual(info["state"], "prepared")
        self.assertEqual(info["manifestDigest"], ref["manifestDigest"])
        self.assertEqual(info["totalFiles"], 2)
        self.assertFalse(list((self.root / "src").iterdir()))

        ctx["lockedPartPaths"] = ["src/b.js.bak"]
        allowed = await project.invoke(None, "project.commit_stage", ref, ctx)
        self.assertTrue(allowed["verified"] and allowed["mutated"], allowed)
        claim.assert_called_once()
        for item in self.items:
            self.assertEqual((self.root / item["path"]).read_bytes(), item["content"].encode())
        replay = await project.invoke(None, "project.commit_stage", ref, ctx)
        self.assertTrue(replay["replayed"])
        self.assertFalse(replay["mutated"])

    async def test_lock_added_during_commit_rolls_back_earlier_file(self):
        stage = await project.invoke(None, "project.stage", {"items": self.items}, self.ctx)
        ref = {k: stage[k] for k in ("stageId", "manifestDigest")}

        def record_proof(path, proof):
            if path == "src/b.js":
                self.ctx["lockedObjects"] = [path]

        self.ctx.update(callId="commit", _recordStageProof=record_proof)
        result = await project.invoke(None, "project.commit_stage", ref, self.ctx)
        self.assertEqual(result["status"], "rolled_back", result)
        self.assert_locked(result, "src/b.js")
        self.assertEqual([item["path"] for item in result["rolledBack"]], ["src/a.js"])
        self.assertFalse(list((self.root / "src").iterdir()))

    async def _seed_patch(self):
        path = "src/game.js"
        target = self.root / path
        target.write_bytes(b"const speed = 660;\nconst jump = 420;\n")
        read = await project.invoke(None, "project.read", {"path": path}, self.ctx)
        patch = await project.invoke(None, "project.patch", {
            "path": path, "baseVersion": read["version"], "oldText": "660", "newText": "760",
        }, self.ctx)
        self.assertTrue(patch["verified"] and patch["mutated"], patch)
        target.write_bytes(b"// manual\n" + target.read_bytes())
        record = dict(undoable=True, operationId="op_1", turnId="run_1", target=path, tool="project.patch")
        self.agent = SimpleNamespace(
            config_store=SimpleNamespace(
                get_project=lambda pid: dict(root=str(self.root), engineKind="web"),
                load=lambda: {"activeProjectId": "p"},
            ),
            db=SimpleNamespace(get_session=lambda sid: {"project_id": "p"}),
            journal=SimpleNamespace(
                find_operation_for_undo=lambda sid, pid, operation_id: record,
                writes=lambda rid: [{"id": "op_1", "result": json.dumps({"undoToken": patch["undoToken"]})}],
            ),
            write_lock=asyncio.Lock(),
        )
        self.ctx.update(runId="run_2", callId="recover")
        return target

    async def _recover(self, **args):
        return await operations.invoke(self.agent, "operation.recover", args, self.ctx)

    async def test_recovery_checks_source_and_plan_then_preserves_manual_edits(self):
        target = await self._seed_patch()
        manual = target.read_bytes()
        self.ctx["lockedObjects"] = [r"SRC\Game.js"]
        preview = await self._recover(mode="preview", operationId="op_1")
        self.assert_locked(preview, "src/game.js")
        self.assertFalse(list((self.data / ".project-recovery").glob("*.json")))

        self.ctx["lockedObjects"] = ["src/other.js"]
        preview = await self._recover(mode="preview", operationId="op_1")
        self.assertTrue(preview["ok"], preview)
        plan = preview["data"]["recoveryPlanId"]
        self.ctx["lockedPartPaths"] = ["./src/GAME.js"]
        denied = await self._recover(mode="apply", recoveryPlanId=plan)
        self.assert_locked(denied, "src/game.js")
        self.assertEqual(target.read_bytes(), manual)
        self.assertNotIn("undoToken", json.dumps(denied))

        self.ctx["lockedPartPaths"] = []
        applied = await self._recover(mode="apply", recoveryPlanId=plan)
        self.assertTrue(applied["verified"] and applied["mutated"], applied)
        self.assertEqual(target.read_bytes(), manual.replace(b"760", b"660"))
        self.assertNotIn("undoToken", json.dumps(applied))

    async def test_recovery_rechecks_permissions_after_waiting_for_write_lock(self):
        target = await self._seed_patch()
        manual = target.read_bytes()
        preview = await self._recover(mode="preview", operationId="op_1")
        plan = preview["data"]["recoveryPlanId"]

        @asynccontextmanager
        async def wait_for_lock():
            self.ctx["readOnly"] = True
            yield

        self.agent.write_lock = wait_for_lock()
        denied = await self._recover(mode="apply", recoveryPlanId=plan)
        self.assertEqual(denied["code"], "read_only")
        self.assertFalse(denied["mutated"])
        self.assertEqual(target.read_bytes(), manual)

    async def test_recovery_rechecks_live_lock_at_commit_boundary(self):
        target = await self._seed_patch()
        manual = target.read_bytes()
        preview = await self._recover(mode="preview", operationId="op_1")
        plan = preview["data"]["recoveryPlanId"]

        def lock_target():
            self.ctx["lockedObjects"] = ["src/game.js"]

        self.ctx["_checkCommitBoundary"] = lock_target
        denied = await self._recover(mode="apply", recoveryPlanId=plan)
        self.assert_locked(denied, "src/game.js")
        self.assertEqual(target.read_bytes(), manual)
        self.assertEqual(len(list((self.data / ".project-ops").glob("project_*"))), 1)


class StudioPromptCatalog(unittest.TestCase):
    def setUp(self):
        self.ctx = dict(engineKind="roblox", allowStudio=True, studioId="studio",
                        studioMode="Play", studioEditBound=False, playtestCrossTurn=True, mode="agent")
        self.window = turn_context.ResultWindow()
        self.scope = None

    def project_prompt(self, *, pending=None, **changes):
        self.ctx.update(changes)
        self.scope = loop._sync_studio_catalog(self.window, self.ctx, self.scope)
        live = tools.registry(self.ctx)
        if pending:
            live.pop(pending)
        base = dict(tools={name: desc for name, (desc, _) in live.items()},
                    results=[dict(tool="playtest.output", ok=True, summary="line 1")])
        return self.window.project(base, {}, live, incremental=False)

    def test_confirmed_rebind_refreshes_catalog_and_keeps_receipts(self):
        play = self.project_prompt()
        edit_tools = {"scene.patch", "script.sync", "script.inspect"}
        self.assertTrue(edit_tools.isdisjoint(play["tools"]))
        self.assertIn("playtest.control", play["tools"])
        self.assertEqual(self.project_prompt()["tools"], play["tools"])
        edit = self.project_prompt(studioMode="Edit", studioEditBound=True, playtestCrossTurn=False)
        self.assertTrue(edit_tools.issubset(edit["tools"]))
        self.assertEqual(edit["results"], play["results"])
        self.assertEqual(self.project_prompt()["tools"], edit["tools"])
        again = self.project_prompt(studioMode="Play", studioEditBound=False)
        self.assertTrue(edit_tools.isdisjoint(again["tools"]))

    def test_late_discovery_keeps_prefix_but_worker_revocation_is_live(self):
        first = self.project_prompt(pending="project.check")
        later = self.project_prompt()
        self.assertEqual(list(first["tools"].items()), list(later["tools"].items()))
        self.assertIn("project.check", later["loadedTools"])
        self.assertIn("project.stage", later["tools"])
        worker = self.project_prompt(worker=True)
        for name in ("project.stage", "project.commit_stage", "operation.recover"):
            self.assertNotIn(name, worker["tools"])
            self.assertNotIn(name, worker.get("loadedTools", {}))

    def test_no_writes_after_unconfirmed_or_read_only_rebind(self):
        self.project_prompt()
        unbound = self.project_prompt(studioMode="UNKNOWN")
        self.assertNotIn("script.inspect", unbound["tools"])
        read_only = self.project_prompt(studioMode="Edit", studioEditBound=True,
                                        playtestCrossTurn=False, readOnly=True)
        self.assertIn("script.inspect", read_only["tools"])
        self.assertNotIn("script.sync", read_only["tools"])
        self.assertNotIn("scene.patch", read_only["tools"])
        self.assertNotIn("script.inspect", self.project_prompt(allowStudio=False)["tools"])
