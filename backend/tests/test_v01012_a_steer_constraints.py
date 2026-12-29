"""A-group P0 tests: steer 3-state dispatch classification, write-lock recheck, and full follow-up constraint inheritance."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from gas.agent import editor_tasks as tasks
from gas.agent.orchestrator import AgentOrchestrator
from gas.agent.runtime import authz, intake, transactions
from gas.agent.runtime.contracts import Decision
from gas.config import ConfigStore
from gas.db import StudioDB
from gas.engines.studio_bridge import StudioBridge


class _DummyBridge(StudioBridge):
    def __init__(self) -> None:
        pass


class _FakeControl:
    def __init__(self, response: dict) -> None:
        self._response = response

    async def dispatch_command(self, action, payload, *, source="", wait_ack=True, timeout=6):
        return self._response


class SteerConstraintsAndThreeStateTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data = Path(self._tmp.name) / "data"
        self.data.mkdir(parents=True, exist_ok=True)
        self.root = Path(self._tmp.name) / "proj"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "game.js").write_text("const color = 'brown';\n", encoding="utf-8")

        self.prev_env = {
            k: os.environ.get(k)
            for k in ("GAMECRAFT_DATA_DIR", "GAME_AGENT_STUDIO_DATA_DIR", "DREAMCRAFT_DATA_DIR")
        }
        os.environ["GAMECRAFT_DATA_DIR"] = str(self.data)
        os.environ["GAME_AGENT_STUDIO_DATA_DIR"] = str(self.data)
        os.environ["DREAMCRAFT_DATA_DIR"] = str(self.data)

        self.cfg = ConfigStore(self.data / "config.json")
        raw_cfg = self.cfg.load()
        raw_cfg["engine"]["provider"] = "openai_compat"
        raw_cfg["engine"]["openaiModel"] = "gpt-test"
        raw_cfg["engine"]["openaiApiKey"] = "sk-test-fake"
        raw_cfg["engine"]["openaiBaseUrl"] = "http://127.0.0.1:9"
        self.cfg.save(raw_cfg)
        self.pid = self.cfg.add_project(str(self.root), name="SteerProj", kind="roblox")["activeProjectId"]
        self.db = StudioDB(self.data / "studio.db")
        self.sid = self.db.create_session(self.pid, "Main")["id"]
        self.agent = AgentOrchestrator(self.cfg, self.db, _DummyBridge())

    def tearDown(self) -> None:
        for k, v in self.prev_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()

    def test_followup_inherits_all_constraints_without_fast_downgrade(self) -> None:
        parent = {
            "project_id": self.pid,
            "session_id": self.sid,
            "request_id": "req_parent_1",
            "user_text": "请制作简单测试模型。",
            "mode": "agent",
            "preview_only": False,
            "read_only": False,
            "allow_studio": False,
            "model_frames": True,
            "strict_frame_ack": True,
            "selection": [{"id": "sel_1", "label": "Body"}],
            "selection_details": [{"pickId": "sel_1", "label": "Body", "u": 0.5, "v": 0.5}],
            "focused_part_paths": ["Model.Body"],
            "active_editor": "workbench",
            "model_context": {"draftId": "d_1", "selectedPartName": "Body"},
            "locked_fields": ["WalkSpeed", "MaxHealth"],
            "locked_objects": ["Ground"],
            "locked_part_paths": ["Model.Base"],
            "editable_fields": ["color"],
            "require_approval_tools": ["scene.patch"],
            "approvals": [{"id": "app_1", "tool": "model.patch", "state": "pending"}],
            "provider": "openai_compat",
            "model": "gpt-5",
            "effort": "high",
            "steeringSeq": 2,
        }
        notes = [
            {"id": "st_001", "text": "换成蓝色"},
            {"id": "st_002", "text": "换成蓝色"},
        ]
        followup = intake.build_followup_turn_request(parent, notes, parent_run_id="run_parent_9")

        # Parent-child identifiers & clean user_text preservation
        self.assertNotEqual(followup["request_id"], "req_parent_1")
        self.assertEqual(followup["parentRequestId"], "req_parent_1")
        self.assertEqual(followup["parentRunId"], "run_parent_9")
        self.assertTrue(followup["isFollowupTurn"])
        self.assertEqual(followup["user_text"], "请制作简单测试模型。")
        self.assertNotIn("接续实时插话纠偏", followup["user_text"])
        self.assertNotIn("fast", followup.get("speed", ""))
        self.assertNotIn("speed", followup)

        # Identical-text steer notes tracked by independent noteIds
        self.assertEqual(followup["steerNoteIds"], ["st_001", "st_002"])
        self.assertEqual(len(followup["steeringNotes"]), 2)
        self.assertEqual(followup["steeringNotes"][0]["noteId"], "st_001")
        self.assertEqual(followup["steeringNotes"][1]["noteId"], "st_002")
        self.assertEqual(followup["steeringNotes"][0]["text"], "换成蓝色")
        self.assertEqual(followup["steeringNotes"][1]["text"], "换成蓝色")
        self.assertEqual(followup["steeringSeq"], 4)

        # Full constraint fidelity
        self.assertEqual(followup["project_id"], self.pid)
        self.assertEqual(followup["session_id"], self.sid)
        self.assertEqual(followup["mode"], "agent")
        self.assertFalse(followup["preview_only"])
        self.assertFalse(followup["read_only"])
        self.assertFalse(followup["allow_studio"])
        self.assertTrue(followup["modelFrames"])
        self.assertTrue(followup["model_frames"])
        self.assertTrue(followup["strictFrameAck"])
        self.assertTrue(followup["strict_frame_ack"])
        self.assertEqual(followup["selection"], parent["selection"])
        self.assertEqual(followup["selection_details"], parent["selection_details"])
        self.assertEqual(followup["focused_part_paths"], ["Model.Body"])
        self.assertEqual(followup["active_editor"], "workbench")
        self.assertEqual(followup["model_context"], {"draftId": "d_1", "selectedPartName": "Body"})
        self.assertEqual(followup["locked_fields"], ["WalkSpeed", "MaxHealth"])
        self.assertEqual(followup["locked_objects"], ["Ground"])
        self.assertEqual(followup["locked_part_paths"], ["Model.Base"])
        self.assertEqual(followup["editable_fields"], ["color"])
        self.assertEqual(followup["require_approval_tools"], ["scene.patch"])
        self.assertEqual(followup["approvals"], parent["approvals"])
        self.assertEqual(followup["provider"], "openai_compat")
        self.assertEqual(followup["model"], "gpt-5")
        self.assertEqual(followup["effort"], "high")
        self.assertEqual(followup["effort_override"], "high")

        # Deep-copy isolation: mutating follow-up never mutates parent
        followup["locked_fields"].append("JumpPower")
        followup["model_context"]["draftId"] = "d_mutated"
        self.assertEqual(parent["locked_fields"], ["WalkSpeed", "MaxHealth"])
        self.assertEqual(parent["model_context"]["draftId"], "d_1")

    def test_followup_preserves_explicit_speed_and_auto_generates_unique_note_ids(self) -> None:
        parent = {
            "project_id": self.pid,
            "session_id": self.sid,
            "request_id": "req_p2",
            "user_text": "原始请求",
            "speed": "balanced",
            "modelFrames": False,
        }
        followup = intake.build_followup_turn_request(
            parent,
            [{"text": "换成蓝色"}, {"text": "换成蓝色"}],
            parent_run_id="run_p2",
        )
        self.assertEqual(followup["speed"], "balanced")
        self.assertFalse(followup["modelFrames"])
        self.assertFalse(followup["model_frames"])
        ids = followup["steerNoteIds"]
        self.assertEqual(len(ids), 2)
        self.assertNotEqual(ids[0], ids[1])

        with self.assertRaises(ValueError):
            intake.build_followup_turn_request(
                parent,
                [{"id": "dup_1", "text": "a"}, {"id": "dup_1", "text": "b"}],
            )

    def test_followup_readonly_ask_and_preview_only_cannot_become_writable(self) -> None:
        cases = (
            ("ask", {"mode": "ask", "preview_only": False, "read_only": False}),
            ("previewOnly", {"mode": "agent", "preview_only": True, "read_only": False}),
            ("explicitReadOnly", {"mode": "agent", "preview_only": False, "read_only": True}),
        )
        for label, flags in cases:
            with self.subTest(case=label):
                parent = {
                    "project_id": self.pid,
                    "session_id": self.sid,
                    "request_id": f"req_{label}",
                    "user_text": "查看当前颜色",
                    "allow_studio": False,
                    "model_frames": True,
                    "locked_fields": ["Speed"],
                    "active_editor": "workbench",
                    "effort": "high",
                    **flags,
                }
                followup = intake.build_followup_turn_request(
                    parent,
                    [{"id": f"n_{label}", "text": "换成蓝色"}],
                    parent_run_id=f"run_{label}",
                )
                extracted = intake.extract_turn_constraints(followup)
                self.assertTrue(extracted["read_only"])
                self.assertFalse(extracted["allow_studio"])
                ctx, _client = intake.resolve(self.agent, followup)
                self.assertTrue(authz.is_read_only(ctx))
                self.assertTrue(ctx["readOnly"])
                self.assertEqual(ctx["lockedFields"], ["Speed"])
                self.assertEqual(ctx["activeEditor"], "workbench")
                self.assertEqual(ctx["parentRequestId"], f"req_{label}")
                self.assertEqual(ctx["parentRunId"], f"run_{label}")
                self.assertEqual(ctx["steerNoteIds"], [f"n_{label}"])
                verdict = authz.authorize_operation(
                    ctx,
                    "project.patch",
                    {"path": "game.js", "oldText": "brown", "newText": "blue"},
                )
                self.assertFalse(verdict["allowed"])
                self.assertEqual(verdict["code"], "read_only")

    def test_check_task_guard_and_stage_command_three_state_fields(self) -> None:
        # 1) Pre-dispatch abort via steeringSeq advance
        ctx = {"steeringSeq": 3}
        abort = tasks.check_task_guard(ctx, "apply", initial_steering_seq=2)
        self.assertIsNotNone(abort)
        assert abort is not None
        self.assertEqual(abort["code"], "USER_STEER_PENDING")
        self.assertEqual(abort["status"], "stale_target")
        self.assertTrue(abort["interruptedBySteer"])
        self.assertEqual(abort["steerDispatchState"], "pre_dispatch_aborted")
        self.assertEqual(abort["outcomeState"], "aborted_pre_dispatch")
        self.assertFalse(abort["outcomeUnknown"])
        self.assertFalse(abort["requiresReconcile"])
        self.assertTrue(abort["retryAllowed"])
        self.assertFalse(abort["mutated"])
        self.assertFalse(abort["verified"])

        # 2) Boundary callback passthrough preserves 3-state metadata
        cb_ctx = {"_checkCommitBoundary": lambda: dict(abort)}
        forwarded = tasks.check_task_guard(cb_ctx, "commit")
        assert forwarded is not None
        self.assertEqual(forwarded["steerDispatchState"], "pre_dispatch_aborted")
        self.assertTrue(forwarded["interruptedBySteer"])
        self.assertFalse(forwarded["requiresReconcile"])

        # 3) Classifier covers all 3 states cleanly
        s_pre = tasks.classify_steer_dispatch_outcome(
            dispatched=False, verified_committed=False, interrupted_by_steer=True
        )
        self.assertEqual(s_pre["steerDispatchState"], "pre_dispatch_aborted")
        self.assertEqual(s_pre["outcomeState"], "aborted_pre_dispatch")
        self.assertFalse(s_pre["requiresReconcile"])
        self.assertTrue(s_pre["retryAllowed"])

        s_unk = tasks.classify_steer_dispatch_outcome(
            dispatched=True, verified_committed=False, interrupted_by_steer=True
        )
        self.assertEqual(s_unk["steerDispatchState"], "dispatched_unknown")
        self.assertEqual(s_unk["outcomeState"], "dispatched_unknown")
        self.assertTrue(s_unk["outcomeUnknown"])
        self.assertTrue(s_unk["requiresReconcile"])
        self.assertFalse(s_unk["retryAllowed"])

        s_com = tasks.classify_steer_dispatch_outcome(
            dispatched=True,
            verified_committed=True,
            interrupted_by_steer=True,
            latest_version="v_blue_2",
        )
        self.assertEqual(s_com["steerDispatchState"], "committed_verified")
        self.assertEqual(s_com["outcomeState"], "committed_verified")
        self.assertFalse(s_com["outcomeUnknown"])
        self.assertFalse(s_com["requiresReconcile"])
        self.assertFalse(s_com["retryAllowed"])
        self.assertEqual(s_com["latestVersion"], "v_blue_2")

    async def test_stage_command_timeout_marks_dispatched_unknown_with_steer_flag(self) -> None:
        ctrl = _FakeControl({"ackTimeout": True, "ok": False, "result": {}})
        with self.assertRaises(tasks.StageOutcomeUnknownError) as cm:
            await tasks.stage_command(
                ctrl,
                "agent.stage_apply",
                {"editor": "workbench"},
                post_dispatch_steer_check=lambda: True,
            )
        err = cm.exception
        self.assertTrue(err.interrupted_by_steer)
        self.assertEqual(err.steer_dispatch_state, "dispatched_unknown")
        payload = err.to_dict()
        self.assertTrue(payload["outcomeUnknown"])
        self.assertTrue(payload["requiresReconcile"])
        self.assertFalse(payload["retryAllowed"])
        self.assertTrue(payload["interruptedBySteer"])

    def _begin_run_ctx(self, rid_suffix: str) -> dict:
        rid, existing = self.agent.journal.accept(
            self.sid,
            self.pid,
            f"req_{rid_suffix}",
            f"fp_{rid_suffix}",
            {"studio": {}, "projectBinding": "b", "worker": False, "binding": {}},
        )
        self.assertIsNone(existing)
        return {
            "runId": rid,
            "sessionId": self.sid,
            "projectId": self.pid,
            "root": self.root,
            "projectRoot": str(self.root),
            "engineKind": "roblox",
            "mode": "agent",
            "allowStudio": False,
            "steeringSeq": 0,
            "context_ok": lambda: True,
        }

    async def test_transactions_write_lock_recheck_intercepts_pre_dispatch_steer(self) -> None:
        # Case A: pending steer arrives while waiting for write_lock
        ctx = self._begin_run_ctx("lock_pending")
        called = False

        async def _fake_write(agent, tool, args, c):
            nonlocal called
            called = True
            return {"ok": True, "verified": True, "mutated": True, "version": "v2"}

        registry = {"project.patch": ("desc", _fake_write)}
        dec = Decision(kind="call", tool="project.patch", args={"path": "game.js"}, message="")
        await self.agent.write_lock.acquire()
        try:
            task = asyncio.create_task(transactions.execute(self.agent, ctx, dec, registry, 1))
            await asyncio.sleep(0.02)
            self.agent.steer_broker.push(self.sid, "换成蓝色")
        finally:
            self.agent.write_lock.release()
        res = await task
        self.agent.steer_broker.clear(self.sid)
        self.assertFalse(called)
        self.assertEqual(res["status"], "stale_target")
        self.assertEqual(res["steerDispatchState"], "pre_dispatch_aborted")
        self.assertEqual(res["outcomeState"], "aborted_pre_dispatch")
        self.assertTrue(res["interruptedBySteer"])
        self.assertFalse(res["requiresReconcile"])
        self.assertTrue(res["retryAllowed"])
        self.assertFalse(res["mutated"])
        self.assertEqual(self.agent.journal.writes(ctx["runId"]), [])

        # Case B: steeringSeq already drained & advanced while waiting for write_lock
        ctx2 = self._begin_run_ctx("lock_seq")
        called2 = False

        async def _fake_write2(agent, tool, args, c):
            nonlocal called2
            called2 = True
            return {"ok": True, "verified": True, "mutated": True, "version": "v2"}

        registry2 = {"project.patch": ("desc", _fake_write2)}
        await self.agent.write_lock.acquire()
        try:
            task2 = asyncio.create_task(transactions.execute(self.agent, ctx2, dec, registry2, 1))
            await asyncio.sleep(0.02)
            ctx2["steeringSeq"] = 1
        finally:
            self.agent.write_lock.release()
        res2 = await task2
        self.assertFalse(called2)
        self.assertEqual(res2["steerDispatchState"], "pre_dispatch_aborted")
        self.assertFalse(res2["requiresReconcile"])
        self.assertEqual(res2["initialSteeringSeq"], 0)
        self.assertEqual(res2["steeringSeq"], 1)
        self.assertEqual(self.agent.journal.writes(ctx2["runId"]), [])

    async def test_transactions_three_state_post_execution_and_journal_non_blocking(self) -> None:
        dec = Decision(kind="call", tool="project.patch", args={"path": "game.js"}, message="")

        # 1) Tool returns pre_dispatch_aborted (like editors.py errorCode=USER_STEER_PENDING)
        #    Must be stored as stale_target (NOT unknown!) so it never blocks subsequent operations.
        ctx_pre = self._begin_run_ctx("post_pre")

        async def _fn_pre(agent, tool, args, c):
            return {
                "ok": False,
                "status": "stale_target",
                "errorCode": "USER_STEER_PENDING",
                "mutated": False,
                "verified": False,
                "summary": "拦截于派发前",
            }

        res_pre = await transactions.execute(self.agent, ctx_pre, dec, {"project.patch": ("d", _fn_pre)}, 1)
        self.assertEqual(res_pre["status"], "stale_target")
        self.assertEqual(res_pre["steerDispatchState"], "pre_dispatch_aborted")
        self.assertEqual(res_pre["outcomeState"], "aborted_pre_dispatch")
        self.assertFalse(res_pre["outcomeUnknown"])
        self.assertFalse(res_pre["requiresReconcile"])
        self.assertTrue(res_pre["retryAllowed"])
        ops_pre = self.agent.journal.writes(ctx_pre["runId"])
        self.assertEqual(len(ops_pre), 1)
        self.assertEqual(ops_pre[0]["state"], "stale_target")
        self.assertNotIn(ops_pre[0]["state"], ("unknown", "sent", "prepared", "partial"))
        stored_pre = json.loads(ops_pre[0]["result"])
        self.assertEqual(stored_pre["steerDispatchState"], "pre_dispatch_aborted")
        self.assertFalse(stored_pre["requiresReconcile"])

        # 2) Dispatched unknown during steer
        ctx_unk = self._begin_run_ctx("post_unk")

        async def _fn_unk(agent, tool, args, c):
            c["steeringSeq"] = 1
            return {
                "ok": False,
                "status": "unknown",
                "mutated": False,
                "verified": False,
                "summary": "等待ACK期间收到改口",
            }

        res_unk = await transactions.execute(self.agent, ctx_unk, dec, {"project.patch": ("d", _fn_unk)}, 1)
        self.assertEqual(res_unk["status"], "unknown")
        self.assertTrue(res_unk["interruptedBySteer"])
        self.assertEqual(res_unk["steerDispatchState"], "dispatched_unknown")
        self.assertEqual(res_unk["outcomeState"], "dispatched_unknown")
        self.assertTrue(res_unk["outcomeUnknown"])
        self.assertTrue(res_unk["requiresReconcile"])
        self.assertFalse(res_unk["retryAllowed"])
        ops_unk = self.agent.journal.writes(ctx_unk["runId"])
        self.assertEqual(ops_unk[0]["state"], "unknown")
        stored_unk = json.loads(ops_unk[0]["result"])
        self.assertTrue(stored_unk["requiresReconcile"])
        self.assertFalse(stored_unk["retryAllowed"])

        # Reuse the target only after a fresh read, as required across turns.
        async def reconcile(ctx):
            async def read_current(*_):
                return dict(ok=True, verified=True, mutated=False, path="game.js", version="current")
            read = Decision(kind="observe", tool="project.read", args={"path":"game.js"}, message="")
            observed = await transactions.execute(self.agent, ctx, read, {"project.read": ("d", read_current)}, 1)
            self.assertTrue(observed["reconciliation"]["released"])
            self.assertFalse(observed["reconciliation"]["priorWriteVerified"])

        # 2b) Tool raising StageOutcomeUnknownError persists rich unknown record
        ctx_exc = self._begin_run_ctx("post_exc")
        await reconcile(ctx_exc)

        async def _fn_exc(agent, tool, args, c):
            c["steeringSeq"] = 2
            raise tasks.StageOutcomeUnknownError("画布ACK超时", action="agent.stage_apply", code="ACK_TIMEOUT")

        with self.assertRaises(tasks.StageOutcomeUnknownError):
            await transactions.execute(self.agent, ctx_exc, dec, {"project.patch": ("d", _fn_exc)}, 1)
        ops_exc = self.agent.journal.writes(ctx_exc["runId"])
        self.assertEqual(ops_exc[0]["state"], "unknown")
        stored_exc = json.loads(ops_exc[0]["result"])
        self.assertEqual(stored_exc["steerDispatchState"], "dispatched_unknown")
        self.assertTrue(stored_exc["interruptedBySteer"])
        self.assertTrue(stored_exc["requiresReconcile"])
        self.assertFalse(stored_exc["retryAllowed"])

        # 3) Verified commit completed before steer was acted on
        ctx_ok = self._begin_run_ctx("post_ok")
        await reconcile(ctx_ok)

        async def _fn_ok(agent, tool, args, c):
            c["steeringSeq"] = 1
            return {
                "ok": True,
                "verified": True,
                "mutated": True,
                "version": "v_brown_1",
                "undoToken": "project_tok_1",
                "summary": "已写入棕色",
            }

        res_ok = await transactions.execute(self.agent, ctx_ok, dec, {"project.patch": ("d", _fn_ok)}, 1)
        self.assertEqual(res_ok["status"], "verified")
        self.assertTrue(res_ok["interruptedBySteer"])
        self.assertEqual(res_ok["steerDispatchState"], "committed_verified")
        self.assertEqual(res_ok["outcomeState"], "committed_verified")
        self.assertFalse(res_ok["outcomeUnknown"])
        self.assertFalse(res_ok["requiresReconcile"])
        self.assertFalse(res_ok["retryAllowed"])
        self.assertEqual(res_ok["latestVersion"], "v_brown_1")
        self.assertEqual(res_ok["undoToken"], "project_tok_1")
        ops_ok = self.agent.journal.writes(ctx_ok["runId"])
        self.assertEqual(ops_ok[0]["state"], "verified")
        stored_ok = json.loads(ops_ok[0]["result"])
        self.assertEqual(stored_ok["undoToken"], "project_tok_1")
        self.assertEqual(stored_ok["latestVersion"], "v_brown_1")
        self.assertEqual(stored_ok["steerDispatchState"], "committed_verified")


if __name__ == "__main__":
    unittest.main(verbosity=2)
