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

    def test_a1_01_model_context_and_task_inspect_strip_internal_fields_and_bound_prompt_size(self):
        from gas.agent.runtime import tasks as _tasks

        marker = "SECRET_UNDO_TOKEN_MARKER_A101"
        raw_task = {
            "id": "task_1",
            "status": "partial",
            "title": "Long task",
            "goals": [{"id": "g1", "target": "Workspace.Tree", "effect": "modify"}],
            "completedOps": [
                {
                    "id": f"call_{i}",
                    "callId": f"call_{i}",
                    "tool": "scene.patch",
                    "target": f"Workspace.Part_{i}",
                    "effect": "modify",
                    "undoToken": f"{marker}_{i}",
                    "before": {"x": i},
                    "after": {"x": i + 1},
                }
                for i in range(100)
            ],
            "failedOps": [{"callId": "f1", "tool": "scene.patch", "target": "Workspace.Z", "effect": "modify"}],
            "openQuestion": "",
            "version": 101,
        }
        view = loop._task_prompt_view(raw_task)
        view_text = json.dumps(view, ensure_ascii=False)
        self.assertNotIn("undoToken", view_text)
        self.assertNotIn(marker, view_text)
        self.assertEqual(view["completedCount"], 100)
        self.assertTrue(view.get("completedOpsTruncated"))
        self.assertEqual(len(view["completedOps"]), loop._MAX_PROMPT_COMPLETED_OPS)
        self.assertTrue(view["completedOps"][-1]["undoable"])

        # Truncated (>36KB) tool result excerpt must also never leak undoToken
        big_payload = _tasks._ok("ok", raw_task, "inspect")
        big_text = json.dumps(big_payload, ensure_ascii=False)
        self.assertNotIn("undoToken", big_text)
        self.assertNotIn(marker, big_text)

        huge_raw = {
            "ok": True,
            "summary": "big",
            "data": {"task": raw_task, "blob": "x" * 40000},
        }
        summarized = loop.summarize(huge_raw)
        self.assertTrue(summarized.get("truncated"))
        self.assertNotIn("undoToken", json.dumps(summarized, ensure_ascii=False))
        self.assertNotIn(marker, json.dumps(summarized, ensure_ascii=False))

    def test_a1_02_cross_turn_partial_recovery_keeps_task_partial_until_all_failures_resolved(self):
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
                        "requestId": f"req_a1_02_{req_counter[0]}",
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
                    # Turn 1: fail X and Z, succeed Y
                    active_client[0] = _b29._SequenceClient(
                        [
                            {"kind": "observe", "tool": "scene.inspect", "args": {}},
                            {"kind": "call", "tool": "scene.patch", "args": {"modelId": "mdl_1", "modelTransform": {"deltaPosition": [1, 0, 0]}}},
                            {"kind": "call", "tool": "scene.patch", "args": {"modelTransform": {"deltaPosition": [0, 2, 0]}}},
                            {"kind": "call", "tool": "scene.patch", "args": {"modelId": "mdl_1", "modelTransform": {"deltaPosition": [0, 0, 3]}}},
                            {"kind": "finish", "message": "已移动 Y，X 和 Z 失败。", "outcome": "partial"},
                        ]
                    )
                    r1 = await loop.run(
                        agent,
                        {"session_id": sid, "project_id": "proj_1", "user_text": "移动 X、Y、Z", "mode": "agent"},
                    )
                    self.assertEqual(r1["status"], "partial")

                    # Turn 2: retry ONLY X and claim completed -> MUST stay partial because Z is still unresolved
                    active_client[0] = _b29._SequenceClient(
                        [
                            {"kind": "observe", "tool": "scene.inspect", "args": {}},
                            {"kind": "call", "tool": "scene.patch", "args": {"modelTransform": {"deltaPosition": [1, 0, 0]}}},
                            {"kind": "finish", "message": "已完成。", "outcome": "completed"},
                        ]
                    )
                    r2 = await loop.run(
                        agent,
                        {"session_id": sid, "project_id": "proj_1", "user_text": "先补上 X", "mode": "agent"},
                    )
                    self.assertEqual(r2["status"], "partial", r2)
                    self.assertEqual(r2["mutationStatus"], "partial")
                    self.assertTrue(r2["undoable"])
                    t2 = Journal(agent.journal.db).get_active_task(sid, "proj_1")
                    self.assertIsNotNone(t2)
                    self.assertEqual(t2["status"], "partial")
                    self.assertEqual(len(t2["failedOps"]), 1)

                    # Turn 3: retry Z -> now all failures resolved, completes cleanly
                    active_client[0] = _b29._SequenceClient(
                        [
                            {"kind": "observe", "tool": "scene.inspect", "args": {}},
                            {"kind": "call", "tool": "scene.patch", "args": {"modelTransform": {"deltaPosition": [0, 0, 3]}}},
                            {"kind": "finish", "message": "全部完成。", "outcome": "completed"},
                        ]
                    )
                    r3 = await loop.run(
                        agent,
                        {"session_id": sid, "project_id": "proj_1", "user_text": "把剩下的 Z 补上", "mode": "agent"},
                    )
                    self.assertEqual(r3["status"], "completed", r3)
                    self.assertIsNone(Journal(agent.journal.db).get_active_task(sid, "proj_1"))
                finally:
                    loop.intake.resolve = orig_resolve

        asyncio.run(run())

    def test_a1_04_exploratory_read_failures_are_warnings_when_goals_satisfied(self):
        from gas.agent.runtime import delivery as _delivery

        writes = [
            {"id": "c1", "tool": "script.sync", "target": "ServerScriptService/GateCheck", "effect": "modify", "undoToken": "u1"},
            {"id": "c2", "tool": "playtest.control", "target": "playtest", "effect": "run", "undoToken": None},
        ]
        goals = [{"id": "g1", "target": "ServerScriptService/GateCheck", "effect": "modify"}]
        read_fails = [
            {"tool": "scene.overview", "target": "StarterPlayer", "effect": "read", "exploratory": True, "summary": "root not found"},
            {"tool": "scene.overview", "target": "ServerScriptService", "effect": "read", "exploratory": True, "summary": "root not found"},
        ]
        s_ok = _delivery.summarize_turn(
            exit_kind="finish",
            reply="已修复并通过试玩。",
            outcome="completed",
            verified_writes=writes,
            unresolved_failures=read_fails,
            goals=goals,
        )
        self.assertEqual(s_ok["status"], "completed")
        self.assertTrue(s_ok["ok"])
        self.assertEqual(s_ok["mutationStatus"], "verified")
        self.assertTrue(s_ok["undoable"])
        self.assertEqual(len(s_ok["warnings"]), 2)
        self.assertEqual(s_ok["blockingFailures"], [])

        # Required verification read failure (not marked optional/exploratory) MUST keep status=partial
        req_miss = [{"tool": "playtest.output", "target": "Studio", "effect": "read", "summary": "Output unavailable"}]
        s_req_with_goal = _delivery.summarize_turn(
            exit_kind="finish",
            reply="已修改脚本。",
            outcome="completed",
            verified_writes=[writes[0]],
            unresolved_failures=req_miss,
            goals=goals,
        )
        self.assertEqual(s_req_with_goal["status"], "partial")
        self.assertFalse(s_req_with_goal["ok"])
        self.assertEqual(len(s_req_with_goal["blockingFailures"]), 1)

        s_req_no_goal = _delivery.summarize_turn(
            exit_kind="finish",
            reply="已修改脚本。",
            outcome="completed",
            verified_writes=[writes[0]],
            unresolved_failures=req_miss,
            goals=[],
        )
        self.assertEqual(s_req_no_goal["status"], "partial")
        self.assertFalse(s_req_no_goal["ok"])

        # Write failure still forces partial
        s_fail = _delivery.summarize_turn(
            exit_kind="finish",
            reply="部分完成。",
            outcome="completed",
            verified_writes=writes,
            unresolved_failures=[
                {"tool": "script.sync", "target": "ServerScriptService/Other", "effect": "modify", "summary": "conflict"}
            ],
            goals=goals,
        )
        self.assertEqual(s_fail["status"], "partial")
        self.assertFalse(s_fail["ok"])
        self.assertEqual(s_fail["mutationStatus"], "partial")

    def test_r2_unlisted_verified_writes_downgrade_read_misses_while_readonly_stays_blocked(self):
        from gas.agent.runtime import delivery as _delivery

        read_fails = [
            {"tool": "scene.overview", "target": "OptionalFolder", "effect": "read", "exploratory": True, "summary": "Overview root not found"},
        ]
        # Read-only turn with unresolved read failure stays blocked (preserves P1-02 contract)
        s_blk = _delivery.summarize_turn(
            exit_kind="finish",
            reply="当前场景包含雨夜营地与 3 盏灯。",
            outcome="answer",
            verified_writes=[],
            unresolved_failures=read_fails,
            has_verified_reads=True,
        )
        self.assertEqual(s_blk["status"], "blocked")
        self.assertFalse(s_blk["ok"])
        self.assertEqual(len(s_blk["blockingFailures"]), 1)

        # Unlisted goals with verified writes downgrade explicitly exploratory read misses to warnings
        s_unlisted = _delivery.summarize_turn(
            exit_kind="finish",
            reply="已修复脚本并完成试玩验证。",
            outcome="completed",
            verified_writes=[
                {"id": "c1", "tool": "script.sync", "target": "ServerScriptService.R2_QA_BuggyGate", "effect": "modify", "undoToken": "u1"}
            ],
            unresolved_failures=read_fails,
            goals=[],
        )
        self.assertEqual(s_unlisted["status"], "completed")
        self.assertTrue(s_unlisted["ok"])
        self.assertEqual(len(s_unlisted["warnings"]), 1)
        self.assertEqual(s_unlisted["blockingFailures"], [])

    def test_r21_target_aliases_exclude_unmodified_selected_roots(self):
        from gas.agent.runtime import delivery as _delivery

        data = {
            "changedIds": ["a"],
            "changedPaths": ["Workspace.A"],
            "rootPaths": ["Workspace.A", "Workspace.B"],
            "parts": [{"id": "a", "path": "Workspace.A"}, {"id": "b", "path": "Workspace.B"}],
        }
        aliases = sorted(loop._verified_write_targets("a", data))
        writes = [{"tool": "scene.patch", "target": "a", "effect": "patch", "targetAliases": aliases}]
        r_a = _delivery.summarize_turn(
            exit_kind="finish", outcome="completed", reply="done", verified_writes=writes,
            goals=[{"target": "Workspace.A", "effect": "modify"}],
        )
        r_b = _delivery.summarize_turn(
            exit_kind="finish", outcome="completed", reply="done", verified_writes=writes,
            goals=[{"target": "Workspace.B", "effect": "modify"}],
        )
        self.assertEqual(r_a["status"], "completed")
        self.assertEqual(r_a["goalCoverage"], "satisfied")
        self.assertEqual(r_b["status"], "partial")
        self.assertEqual(r_b["goalCoverage"], "incomplete")

    def test_r2_goal_coverage_matches_path_aliases_and_patch_modify_equivalence(self):
        from gas.agent.runtime import delivery as _delivery

        writes = [
            {
                "id": "c_roof",
                "tool": "scene.patch",
                "target": "debug:0_4153348",
                "targetAliases": [
                    "debug:0_4153348",
                    "Workspace.GameCraftQA_0103_1219.R2_InnerGroup.Roof",
                ],
                "effect": "patch",
                "undoToken": "scene_tok_1",
            }
        ]
        goals = [
            {"id": "roof_color", "target": "Workspace.GameCraftQA_0103_1219.R2_InnerGroup.Roof", "effect": "modify"}
        ]
        s_ok = _delivery.summarize_turn(
            exit_kind="finish",
            reply="已把屋顶改成纯红色。",
            outcome="completed",
            verified_writes=writes,
            goals=goals,
        )
        self.assertEqual(s_ok["status"], "completed")
        self.assertEqual(s_ok["goalCoverage"], "satisfied")
        self.assertTrue(s_ok["ok"])
        self.assertTrue(s_ok["undoable"])

        # Unmatched goal still stays incomplete/partial
        s_inc = _delivery.summarize_turn(
            exit_kind="finish",
            reply="完成。",
            outcome="completed",
            verified_writes=writes,
            goals=[
                *goals,
                {"id": "other", "target": "Workspace.GameCraftQA_0103_1219.R2_Neighbor", "effect": "modify"},
            ],
        )
        self.assertEqual(s_inc["status"], "partial")
        self.assertEqual(s_inc["goalCoverage"], "incomplete")
        self.assertFalse(s_inc["ok"])

    def test_r2_scene_luau_resolve_path_supports_top_level_services(self):
        from gas.agent.runtime import scene_luau as _sl

        self.assertIn("game:GetService(first)", _sl.SCRIPT)
        self.assertIn("game:FindFirstChild(first)", _sl.SCRIPT)


if __name__ == "__main__":
    unittest.main()
