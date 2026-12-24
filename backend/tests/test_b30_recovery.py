"""Batch 3.0 A1.3: Cross-turn task failure recovery, negative guards, and post-undo task state."""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from gas.agent.runtime import contracts, loop
from gas.agent.runtime.journal import Journal
from gas.db import StudioDB
import tests.test_batch29_usability_sprint as _b29


class Batch30RecoveryTests(unittest.TestCase):
    def test_cross_turn_recovery_requires_exact_instance_intent_and_unmutated_status(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "b30_recovery.sqlite3"
            journal = Journal(StudioDB(db_path))
            tid = journal.create_or_update_task("s1", "proj_1", title="Cross-turn recovery")["id"]
            intent_x = contracts.infer_write_intent_digest(
                "scene.patch", {"modelTransform": {"deltaPosition": [1, 0, 0]}}
            )
            intent_y = contracts.infer_write_intent_digest(
                "scene.patch", {"modelTransform": {"deltaPosition": [0, 2, 0]}}
            )
            base = dict(
                runId="run_1",
                projectId="proj_1",
                studioId="studio_A",
                tool="scene.patch",
                effect="modify",
                target="QA_Model_ID",
                writeIntentDigest=intent_x,
                status="rejected",
                mutated=False,
            )
            candidates = [
                {**base, "callId": "ok_cross"},
                {**base, "callId": "diff_studio", "studioId": "studio_OLD"},
                {**base, "callId": "empty_studio", "studioId": ""},
                {**base, "callId": "diff_project", "projectId": "proj_other"},
                {**base, "callId": "diff_intent", "writeIntentDigest": intent_y},
                {**base, "callId": "mutated_true", "mutated": True},
                {**base, "callId": "status_unknown", "status": "unknown"},
                {**base, "callId": "status_sent", "status": "sent"},
                {**base, "callId": "status_partial", "status": "partial"},
                {**base, "callId": "diff_tool", "tool": "scene.create"},
            ]
            for f in candidates:
                journal.record_task_progress(tid, failed_op=f, run_id="run_1")

            verified_turn2 = dict(
                id="call_turn2_ok",
                callId="call_turn2_ok",
                runId="run_2",
                projectId="proj_1",
                studioId="studio_A",
                tool="scene.patch",
                effect="modify",
                target="QA_Model_ID",
                writeIntentDigest=intent_x,
                recoveredCallIds=[],
                recoveredRefs=[{"runId": f["runId"], "callId": f["callId"]} for f in candidates],
            )
            updated = journal.record_task_progress(tid, verified_op=verified_turn2, run_id="run_2")
            remaining_ids = [f["callId"] for f in updated["failedOps"]]
            self.assertNotIn("ok_cross", remaining_ids)
            self.assertEqual(
                remaining_ids,
                [
                    "diff_studio",
                    "empty_studio",
                    "diff_project",
                    "diff_intent",
                    "mutated_true",
                    "status_unknown",
                    "status_sent",
                    "status_partial",
                    "diff_tool",
                ],
            )
            reloaded = Journal(StudioDB(db_path)).get_task(tid, session="s1", project="proj_1")
            self.assertEqual([f["callId"] for f in reloaded["failedOps"]], remaining_ids)

    def test_undo_y_keeps_residual_fail_x_and_scope_revision_does_not_mark_x_completed(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "b30_undo_residual.sqlite3"
            journal = Journal(StudioDB(db_path))
            goal_x = {"id": "gx", "target": "QA_Model_X", "effect": "modify"}
            goal_y = {"id": "gy", "target": "QA_Model_Y", "effect": "modify"}
            tid = journal.create_or_update_task("s1", "proj_1", title="Two edits", goals=[goal_x, goal_y])["id"]
            fail_x = dict(
                runId="r1",
                callId="failX",
                projectId="proj_1",
                studioId="studio_A",
                tool="scene.patch",
                effect="modify",
                target="QA_Model_X",
                writeIntentDigest="digestX",
                status="rejected",
                mutated=False,
            )
            ok_y = dict(
                id="okY",
                callId="okY",
                runId="r1",
                projectId="proj_1",
                studioId="studio_A",
                tool="scene.patch",
                effect="modify",
                target="QA_Model_Y",
                writeIntentDigest="digestY",
                recoveredCallIds=[],
            )
            journal.record_task_progress(tid, failed_op=fail_x, run_id="r1", status="partial")
            journal.record_task_progress(tid, verified_op=ok_y, run_id="r1", status="partial")

            # Undo Y: okY is removed, failX stays pending, task must NOT become 'undone'.
            changed = journal.mark_task_undone("s1", "proj_1", "r1", call_ids=["okY"])
            self.assertEqual(changed, 1)
            after_undo = Journal(StudioDB(db_path)).get_task(tid, session="s1", project="proj_1")
            self.assertEqual(after_undo["completedOps"], [])
            self.assertEqual([f["callId"] for f in after_undo["failedOps"]], ["failX"])
            self.assertNotEqual(after_undo["status"], "undone")

            # User explicitly drops X via scope revision: X must NOT appear in completedOps.
            revised = journal.revise_task_goals(tid, [goal_y], session="s1", project="proj_1")
            self.assertEqual(revised["completedOps"], [])
            self.assertEqual([g["target"] for g in revised["goals"]], ["QA_Model_Y"])

    def test_end_to_end_cross_turn_retry_clears_prior_failure_and_logs_audit_event(self):
        helper = _b29.Batch29UsabilitySprintTests()

        async def run():
            with tempfile.TemporaryDirectory() as td:
                bridge = _b29._SceneMockBridge()
                orig_exec = bridge.execute_luau

                async def _exec_reject_bad_model_id(script_txt, studio_id=None, timeout=25, datamodel_type="Edit"):
                    start = script_txt.find("JSONDecode(")
                    if start >= 0:
                        lb = script_txt.find("[", start)
                        eq_end = script_txt.find("[", lb + 1)
                        eq = script_txt[lb + 1 : eq_end]
                        end_idx = script_txt.find(f"]{eq}]", eq_end + 1)
                        payload = json.loads(script_txt[eq_end + 1 : end_idx])
                        if payload.get("op") == "read" and (payload.get("scope") or {}).get("modelId") == "mdl_1":
                            return {"ok": False, "request": payload["request"], "error": "未找到指定模型。"}
                    return await orig_exec(script_txt, studio_id=studio_id, timeout=timeout, datamodel_type=datamodel_type)

                bridge.execute_luau = _exec_reject_bad_model_id
                agent, sid, data_dir, proj_dir = helper._make_agent(Path(td), bridge)
                orig_resolve = loop.intake.resolve
                active_client = [None]
                req_counter = [0]

                def _fake_resolve(ag, req):
                    req_counter[0] += 1
                    ctx = {
                        "sessionId": sid,
                        "projectId": "proj_1",
                        "requestId": f"req_b30_cross_{req_counter[0]}",
                        "mode": "agent",
                        "origin": "chat",
                        "worker": False,
                        "previewOnly": False,
                        "allowStudio": True,
                        "root": proj_dir,
                        "dataDir": data_dir,
                        "selection": [],
                        "selectionDetails": [],
                        "focusedPartPaths": [],
                        "modelContext": {},
                        "activeTask": agent.journal.get_active_task(sid, "proj_1"),
                        "instruction": req["user_text"],
                        "context_ok": lambda: True,
                    }
                    return ctx, active_client[0]

                loop.intake.resolve = _fake_resolve
                try:
                    # Turn 1: fail X (wrong modelId), succeed Y (valid selection) -> failX persists
                    active_client[0] = _b29._SequenceClient(
                        [
                            {"kind": "observe", "tool": "scene.inspect", "args": {}},
                            {"kind": "call", "tool": "scene.patch", "args": {"modelId": "mdl_1", "modelTransform": {"deltaPosition": [1, 0, 0]}}},
                            {"kind": "call", "tool": "scene.patch", "args": {"modelTransform": {"deltaPosition": [0, 2, 0]}}},
                            {"kind": "finish", "message": "已上移 Y，X 失败。", "outcome": "partial"},
                        ]
                    )
                    res1 = await loop.run(
                        agent,
                        {"session_id": sid, "project_id": "proj_1", "user_text": "上移 2 格并右移 1 格", "mode": "agent"},
                    )
                    self.assertEqual(res1["status"], "partial", res1)
                    task1 = Journal(agent.journal.db).list_tasks(sid, "proj_1")[0]
                    self.assertEqual(len(task1["failedOps"]), 1)
                    self.assertEqual(len(task1["completedOps"]), 1)

                    # Turn 2: retry X on the same Studio instance -> cross-turn recovery clears failX
                    active_client[0] = _b29._SequenceClient(
                        [
                            {"kind": "observe", "tool": "scene.inspect", "args": {}},
                            {"kind": "call", "tool": "scene.patch", "args": {"modelTransform": {"deltaPosition": [1, 0, 0]}}},
                            {"kind": "finish", "message": "已补完右移 1 格。", "outcome": "completed"},
                        ]
                    )
                    res2 = await loop.run(
                        agent,
                        {"session_id": sid, "project_id": "proj_1", "user_text": "继续把刚才失败的右移 1 格补上", "mode": "agent"},
                    )
                    self.assertEqual(res2["status"], "completed", res2)
                    self.assertEqual(res2["operationReceipt"]["recoveredFailureCount"], 1)
                    task2 = Journal(agent.journal.db).list_tasks(sid, "proj_1")[0]
                    self.assertEqual(task2["failedOps"], [])
                    self.assertEqual(len(task2["completedOps"]), 2)
                    self.assertEqual(loop._task_prompt_view(task2)["failedOps"], [])

                    # Verify durable audit event exists in agent_events
                    with agent.journal.connect() as c:
                        rows = c.execute(
                            "SELECT kind, data FROM agent_events WHERE kind='task.cross_turn_failure_recovered'"
                        ).fetchall()
                    self.assertEqual(len(rows), 1)
                    ev_data = json.loads(rows[0]["data"])
                    self.assertEqual(len(ev_data["recovered"]), 1)
                finally:
                    loop.intake.resolve = orig_resolve

        asyncio.run(run())

    def test_p1a_scene_undo_plan_ignores_selection_and_pins_model_root_id(self):
        from gas.agent.runtime import scene as _scene

        orig_transform = {
            "plan": {
                "action": "model_transform",
                "scope": {},
                "before": {
                    "modelRootId": "debug:0_999111",
                    "modelPivot": [20.0, 10.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0],
                    "parts": [{"id": "debug:0_111", "revision": ""}],
                },
            },
            "after": {
                "modelRootId": "debug:0_999111",
                "parts": [{"id": "debug:0_111", "revision": "tok_1"}],
            },
        }
        up = _scene._undo_plan(orig_transform)
        self.assertEqual(up["action"], "model_transform_restore")
        self.assertTrue(up["ignoreSelection"])
        self.assertEqual(up["scope"]["ids"], ["debug:0_999111"])
        self.assertTrue(up["scope"].get("debug"))

        orig_patch = {
            "plan": {
                "action": "patch",
                "scope": {},
                "changes": [{"id": "debug:0_111", "set": {"color": "#ffffff"}}],
                "before": {"parts": [{"id": "debug:0_111", "color": "#000000"}]},
            },
            "after": {"parts": [{"id": "debug:0_111", "color": "#ffffff"}]},
        }
        up_patch = _scene._undo_plan(orig_patch)
        self.assertTrue(up_patch["ignoreSelection"])
        self.assertEqual(up_patch["scope"]["ids"], ["debug:0_111"])

    def test_p1b_mixed_script_sync_and_playtest_control_remains_undoable(self):
        from gas.agent.runtime import delivery as _delivery

        summary = _delivery.summarize_turn(
            exit_kind="finish",
            reply="已修复并试玩验证通过。",
            outcome="completed",
            verified_writes=[
                {
                    "id": "call_1",
                    "tool": "playtest.control",
                    "target": "studio_A",
                    "effect": "run",
                    "undoToken": None,
                },
                {
                    "id": "call_2",
                    "tool": "script.sync",
                    "target": "ServerScriptService.GateCheck",
                    "effect": "modify",
                    "undoToken": "script_undo_123",
                },
                {
                    "id": "call_3",
                    "tool": "playtest.control",
                    "target": "studio_A",
                    "effect": "run",
                    "undoToken": None,
                },
            ],
            unresolved_failures=[],
            goals=[{"id": "g1", "target": "ServerScriptService.GateCheck", "effect": "modify"}],
        )
        self.assertEqual(summary["status"], "completed")
        self.assertTrue(summary["ok"])
        self.assertTrue(summary["undoable"])


if __name__ == "__main__":
    unittest.main()
