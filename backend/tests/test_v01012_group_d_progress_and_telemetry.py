"""Permanent tests for Group D: progress detection, unresolvedSummary, A/B/C/E wiring, and telemetry consistency."""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

import test_v01012_desktop_journey as base
from gas.agent.runtime import loop as loop_mod, operations, tasks
from gas.agent.runtime.telemetry import TurnTelemetry
from gas.agent.telemetry import (
    TurnMetricsAccumulator,
    inspect_usage_field_status,
    normalize_usage_optional,
)
from test_v01012_desktop_journey import _call, _finish, _observe


def _find_field(tree, key):
    if isinstance(tree, dict) and key in tree:
        return tree[key]
    if isinstance(tree, (dict, list)):
        values = tree.values() if isinstance(tree, dict) else tree
        for v in values:
            found = _find_field(v, key)
            if found is not None:
                return found
    return None


class GroupDTelemetryConsistencyTests(unittest.TestCase):
    def test_unknown_cache_vs_explicit_zero_across_both_reports(self) -> None:
        # Missing cache_read_tokens -> unknown (not silently treated as known 0%)
        raw_missing = {"input_tokens": 100, "output_tokens": 20}
        st_missing = inspect_usage_field_status(raw_missing, source="cli_agy")
        self.assertEqual(st_missing["cachedTokens"], "unknown")
        opt_missing = normalize_usage_optional(raw_missing, source="cli_agy")
        self.assertIsNone(opt_missing["cacheReadTokens"])

        acc_m = TurnMetricsAccumulator(provider="cli_agy", model="gemini-test", effort="high")
        acc_m.add_usage(raw_missing, source="cli_agy")
        fin_m = acc_m.finalize()
        self.assertEqual(fin_m["usageFieldStatus"]["cachedTokens"], "unknown")
        self.assertEqual(fin_m["cacheFieldStatus"], "unknown")
        self.assertEqual(fin_m["cacheReadStatus"], "unknown")
        self.assertIsNone(fin_m["cacheReadTokensKnown"])
        self.assertIsNone(fin_m["cacheHitPct"])

        tel_m = TurnTelemetry(turn_id="t1", project_id="p1", started_at=1.0)
        ex_m = loop_mod._extract_provider_usage_fields(raw_missing, "cli_agy")
        tel_m.record_provider(
            provider="cli_agy",
            model="gemini-test",
            started_at=1.0,
            ended_at=2.0,
            **ex_m,
            usage_source="cli_agy",
        )
        sum_m = tel_m.summary()
        self.assertEqual(sum_m["usageFieldStatus"]["cachedTokens"], fin_m["usageFieldStatus"]["cachedTokens"])
        self.assertEqual(sum_m["cacheFieldStatus"], fin_m["cacheFieldStatus"])
        self.assertEqual(sum_m["cacheReadStatus"], fin_m["cacheReadStatus"])
        self.assertIsNone(sum_m["usage"]["cachedTokens"])

        # Explicit cache_read_tokens=0 -> known 0 (0.0% hit rate)
        raw_zero = {"input_tokens": 100, "cache_read_tokens": 0, "output_tokens": 20, "thinking_tokens": 5}
        st_zero = inspect_usage_field_status(raw_zero, source="cli_agy")
        self.assertEqual(st_zero["cachedTokens"], "known")
        opt_zero = normalize_usage_optional(raw_zero, source="cli_agy")
        self.assertEqual(opt_zero["cacheReadTokens"], 0)

        acc_z = TurnMetricsAccumulator(provider="cli_agy", model="gemini-test", effort="high")
        acc_z.add_usage(raw_zero, source="cli_agy")
        fin_z = acc_z.finalize()
        self.assertEqual(fin_z["usageFieldStatus"]["cachedTokens"], "known")
        self.assertEqual(fin_z["cacheFieldStatus"], "known")
        self.assertEqual(fin_z["cacheReadStatus"], "known")
        self.assertEqual(fin_z["cacheReadTokensKnown"], 0)
        self.assertEqual(fin_z["cacheHitPct"], 0.0)
        # AGY output_tokens already includes thinking_tokens (never double-add)
        self.assertEqual(fin_z["outputTokens"], 20)
        self.assertEqual(fin_z["totalTokens"], 120)

        tel_z = TurnTelemetry(turn_id="t2", project_id="p1", started_at=1.0)
        ex_z = loop_mod._extract_provider_usage_fields(raw_zero, "cli_agy")
        tel_z.record_provider(
            provider="cli_agy",
            model="gemini-test",
            started_at=1.0,
            ended_at=2.0,
            **ex_z,
            usage_source="cli_agy",
        )
        sum_z = tel_z.summary()
        self.assertEqual(sum_z["usageFieldStatus"]["cachedTokens"], "known")
        self.assertEqual(sum_z["cacheFieldStatus"], "known")
        self.assertEqual(sum_z["usage"]["cachedTokens"], 0)

    def test_partial_cache_status_and_codex_vs_agy_distinction(self) -> None:
        acc = TurnMetricsAccumulator(provider="cli_codex", model="gpt-test", effort="high")
        acc.add_usage({"input_tokens": 100, "cached_input_tokens": 40, "output_tokens": 10}, source="cli_codex")
        acc.add_usage({"input_tokens": 50, "output_tokens": 5}, source="cli_codex")
        fin = acc.finalize()
        self.assertEqual(fin["inputTokens"], 150)  # Codex input already includes cached
        self.assertEqual(fin["usageFieldStatus"]["cachedTokens"], "partial")
        self.assertEqual(fin["cacheReadStatus"], "partial")
        self.assertEqual(fin["cacheReadTokensKnown"], 40)

        acc_agy = TurnMetricsAccumulator(provider="cli_agy", model="gemini-test", effort="high")
        acc_agy.add_usage({"input_tokens": 100, "cache_read_tokens": 40, "output_tokens": 10, "thinking_tokens": 3}, source="cli_agy")
        fin_agy = acc_agy.finalize()
        self.assertEqual(fin_agy["inputTokens"], 140)  # AGY input excludes cache_read
        self.assertEqual(fin_agy["outputTokens"], 10)  # thinking not double-counted
        self.assertEqual(fin_agy["totalTokens"], 150)


class GroupDCompactionAndFingerprintingTests(unittest.TestCase):
    def test_volatile_continuation_ref_does_not_create_fake_progress(self) -> None:
        r1 = {
            "ok": True,
            "data": {
                "task": {
                    "title": "速度调整",
                    "status": "paused",
                    "canContinue": True,
                    "continuationRef": "cont_aaa111",
                    "continuationExpiresAt": "2026-12-27T00:00:00Z",
                    "completedCount": 1,
                }
            },
        }
        r2 = {
            "ok": True,
            "data": {
                "task": {
                    "title": "速度调整",
                    "status": "paused",
                    "canContinue": True,
                    "continuationRef": "cont_bbb222",
                    "continuationExpiresAt": "2026-12-27T00:05:00Z",
                    "completedCount": 1,
                }
            },
        }
        fp1 = loop_mod._canonical_obs_fingerprint("task.inspect", {"scope": "project"}, r1, scope_key="p:s")
        fp2 = loop_mod._canonical_obs_fingerprint("task.inspect", {"scope": "project"}, r2, scope_key="p:s")
        self.assertEqual(fp1, fp2)

    def test_evidence_read_distinguishes_run_id_and_kind_with_same_limit(self) -> None:
        res = {"ok": True, "data": {"events": []}}
        fp_r1 = loop_mod._canonical_obs_fingerprint("evidence.read", {"kind": "events", "runId": "run_1", "limit": 10}, res)
        fp_r2 = loop_mod._canonical_obs_fingerprint("evidence.read", {"kind": "events", "runId": "run_2", "limit": 10}, res)
        fp_kind = loop_mod._canonical_obs_fingerprint("evidence.read", {"kind": "receipt", "runId": "run_1", "limit": 10}, res)
        self.assertNotEqual(fp_r1, fp_r2)
        self.assertNotEqual(fp_r1, fp_kind)

    def test_compact_preserves_receipt_summary_pagination_and_conflict_diagnostics(self) -> None:
        big_ev = {
            "tool": "evidence.read",
            "ok": True,
            "summary": "ok",
            "data": {
                "receiptState": "verified",
                "receiptSummary": {"runId": "r1", "writesCount": 1, "operations": [{"target": "game.js"}]},
                "lastRun": {"runId": "r1", "state": "completed"},
                "currentRunId": None,
                "totalEvents": 512,
                "hasMore": True,
                "nextCursor": "before:100",
                "prevCursor": "after:120",
                "pageStartSeq": 100,
                "pageEndSeq": 120,
                "padding": "x" * 13000,
            },
        }
        summ = loop_mod.summarize(big_ev)
        self.assertTrue(summ.get("truncated"))
        self.assertEqual(summ["data"]["receiptState"], "verified")
        self.assertEqual(summ["data"]["receiptSummary"]["runId"], "r1")
        self.assertEqual(summ["data"]["lastRun"]["runId"], "r1")
        self.assertEqual(summ["data"]["totalEvents"], 512)
        self.assertEqual(summ["data"]["nextCursor"], "before:100")
        self.assertEqual(summ["data"]["prevCursor"], "after:120")

        comp_ev = loop_mod._compact_result_entry(big_ev)
        self.assertEqual(comp_ev["data"]["receiptSummary"]["writesCount"], 1)
        self.assertEqual(comp_ev["data"]["pageStartSeq"], 100)
        self.assertEqual(comp_ev["data"]["pageEndSeq"], 120)

        conflict_entry = {
            "tool": "operation.undo",
            "ok": False,
            "errorCode": "undo_conflict",
            "undoToken": "secret_should_strip",
            "_internalUndoToken": "internal_secret",
            "candidateContent": "should_strip",
            "conflictDiagnostics": {
                "directUndoAvailable": False,
                "partialRecoveryEligible": True,
                "cannotRecoverReason": None,
                "overlapDetected": False,
                "proposedDiffPreview": "-660\n+760",
            },
            "data": {
                "recoveryPlanId": "rec_123456",
                "diffPreview": "-760\n+660",
                "compensatesOperationId": "op_src",
                "undoToken": "nested_secret",
            },
        }
        comp_c = loop_mod._compact_result_entry(conflict_entry)
        encoded = json.dumps(comp_c, ensure_ascii=False)
        self.assertNotIn("secret_should_strip", encoded)
        self.assertNotIn("internal_secret", encoded)
        self.assertNotIn("candidateContent", encoded)
        self.assertNotIn("nested_secret", encoded)
        self.assertFalse(comp_c["conflictDiagnostics"]["directUndoAvailable"])
        self.assertTrue(comp_c["conflictDiagnostics"]["partialRecoveryEligible"])
        self.assertEqual(comp_c["data"]["recoveryPlanId"], "rec_123456")
        self.assertEqual(comp_c["data"]["compensatesOperationId"], "op_src")

    def test_operation_recover_apply_folds_stale_reads(self) -> None:
        results = [
            {"tool": "project.read", "ok": True, "path": "game.js", "version": "v1", "content": "const speed = 760;\n// note\n"},
            {"tool": "operation.recover", "ok": True, "mutated": True, "target": "game.js", "path": "game.js", "version": "v2"},
            {"tool": "project.read", "ok": True, "path": "other.js", "version": "v1", "content": "const x = 1;\n"},
            {"tool": "operation.undo", "ok": False, "mutated": False, "errorCode": "undo_conflict", "target": "game.js"},
            {"tool": "evidence.read", "ok": True, "data": {"receiptState": "verified"}},
        ]
        compacted = loop_mod._compact_results_list(results, latest_batch_size=3)
        self.assertTrue(compacted[0].get("supersededByMutation"))
        self.assertNotIn("content", compacted[0])
        self.assertEqual(compacted[2].get("content"), "const x = 1;\n")
        self.assertFalse(compacted[3].get("ok"))  # Original rejected undo untouched


class GroupDLoopIntegrationTests(unittest.IsolatedAsyncioTestCase):
    _script = base.V01012DesktopJourneyAcceptanceTests._script
    _turn = base.V01012DesktopJourneyAcceptanceTests._turn

    def setUp(self) -> None:
        base.V01012DesktopJourneyAcceptanceTests.setUp(self)
        self.pid = self.pid_a
        self.old = self.sid_a
        self.new = self.db.create_session(self.pid, "Day2")["id"]
        self.j = self.agent.journal
        self.path = self.root_a / "game.js"
        self.path.write_bytes(b"const speed = 660;\n")

    def ctx(self, sid: str) -> dict:
        return dict(
            dataDir=self.data,
            projectId=self.pid,
            sessionId=sid,
            context_ok=lambda: True,
            root=self.root_a,
        )

    async def test_search_version_survives_compaction_and_expires_on_patch(self) -> None:
        def edit(p):
            hit = p["ledger"]["searchHits"]["game.js"]
            self.assertIn("660", hit["lines"]["1"])
            return _call("project.patch", path="game.js", oldText="660", newText="760", baseVersion=hit["version"])

        result = await self._turn("search_version", "提速", [
            _observe("project.search", query="660"),
            _observe("project.list"),
            _observe("project.read_range", path="game.js"),
            _observe("project.list"),
            edit, _finish("已修改"),
        ])
        self.assertTrue(result["ok"], result.get("message"))
        self.assertEqual(self.path.read_bytes(), b"const speed = 760;\n")
        self.assertNotIn("searchHits", self.prompts[-1].get("ledger", {}))
        self.assertEqual(self.prompts[1]["results"][0]["fileVersions"]["game.js"],
                         self.prompts[4]["ledger"]["searchHits"]["game.js"]["version"])

    async def test_search_evidence_expires_on_external_edit_and_cannot_authorize_stale_patch(self) -> None:
        def manual(p):
            self.path.write_bytes(b"const speed = 660; // hand edit\n")
            return _observe("project.list")

        def stale_edit(p):
            self.assertNotIn("searchHits", p.get("ledger", {}))
            self.assertNotIn("fileVersions", p["results"][0])
            self.assertNotIn("matches", p["results"][0])
            return _call("project.patch", path="game.js", oldText="660", newText="760",
                         baseVersion=self.prompts[1]["results"][0]["fileVersions"]["game.js"])

        await self._turn("search_stale", "提速", [
            _observe("project.search", path="game.js", query="660"),
            manual, stale_edit, _finish("版本已变更", "cannot_complete"),
        ])
        self.assertIn("game.js", self.prompts[1]["ledger"]["searchHits"])
        self.assertEqual(self.path.read_bytes(), b"const speed = 660; // hand edit\n")
        self.assertEqual(self.prompts[-1]["results"][-1]["tool"], "project.patch")
        self.assertFalse(self.prompts[-1]["results"][-1]["ok"])

    def test_search_matches_fold_on_mutation(self) -> None:
        search = dict(tool="project.search", ok=True, path=".", matches=[{"path": "game.js", "preview": "660"}],
                      fileVersions={"game.js": "old"})
        patch_item = dict(tool="project.patch", ok=True, mutated=True, path="game.js")
        folded = loop_mod._compact_results_list([search, patch_item])[0]
        self.assertTrue(folded["supersededByMutation"])
        self.assertNotIn("matches", folded)
        self.assertNotIn("fileVersions", folded)

    async def test_unresolved_summary_and_post_reject_metrics_on_undo_conflict(self) -> None:
        def edit(p):
            v = p["results"][-1]["version"]
            return _call("project.patch", path="game.js", oldText="660", newText="760", baseVersion=v)

        seed = await self._turn("seed", "加快速度", [_observe("project.read", path="game.js"), edit, _finish("完成")])
        self.assertTrue(seed["ok"])
        op = next(x["id"] for x in self.j.writes(seed["runId"]) if x["tool"] == "project.patch")
        self.path.write_bytes(b"const speed = 760;\n// user note\n")
        self.prompts.clear()

        res = await self._turn(
            "conflict_turn",
            "撤回刚才的提速，保留我的注释",
            [
                _call("operation.undo", operationId=op, scope="operation"),
                _observe("operation.history"),
                _finish("存在冲突，可预览局部恢复。", "answer"),
            ],
        )
        # Inspect prompt sent after rejection
        after_reject_prompt = self.prompts[1]
        us = after_reject_prompt.get("unresolvedSummary")
        self.assertIsInstance(us, dict)
        self.assertTrue(us["blockedOrUnavailableActions"])
        blocked = us["blockedOrUnavailableActions"][0]
        self.assertEqual(blocked["tool"], "operation.undo")
        self.assertIn("conflictDiagnostics", blocked)
        self.assertFalse(blocked["conflictDiagnostics"]["directUndoAvailable"])
        self.assertNotIn("undoToken", json.dumps(us, ensure_ascii=False))
        self.assertIn("budgetSnapshot", us)
        # Confirm post-reject metrics & workflow.metrics fields
        wf_metrics = res["workflow"]["metrics"]
        self.assertEqual(wf_metrics["postRejectDecisions"], 2)
        self.assertEqual(wf_metrics["postRejectToolCalls"], 1)
        self.assertIsNotNone(wf_metrics["postRejectModelWaitMs"])
        self.assertIn("cacheReadStatus", wf_metrics)
        self.assertIn("codeWriteVerified", wf_metrics)
        self.assertIn("playtestVerified", wf_metrics)
        self.assertIn("missingEvidenceDetails", wf_metrics)

    async def test_cross_session_task_never_enters_prior_verified_or_prompt(self) -> None:
        made = await tasks.invoke(
            self.agent,
            "task.create",
            {"title": "旧会话任务", "goals": [{"id": "g1", "target": "game.js", "effect": "modify"}]},
            self.ctx(self.old),
        )
        old_task = made["data"]["task"]
        old_tid = old_task["id"]
        self.j.record_task_progress(
            old_tid,
            verified_op={"id": "op_foreign_1", "tool": "project.patch", "target": "game.js", "sessionId": self.old, "runId": "run_old_1"},
            run_id="run_old_1",
        )
        foreign_task = self.j.get_task(old_tid, project=self.pid)

        # Simulate intake accidentally passing the foreign task into ctx["activeTask"]
        orig_resolve = loop_mod.intake.resolve

        def _fake_resolve(agent, req):
            c, cl = orig_resolve(agent, req)
            c["activeTask"] = foreign_task
            return c, cl

        with patch.object(loop_mod.intake, "resolve", side_effect=_fake_resolve):
            await self._turn("new_turn", "看看进度", [_finish("已看", "answer")], session_id=self.new)

        prompt_text = json.dumps(self.prompts[-1], ensure_ascii=False)
        self.assertNotIn(old_tid, prompt_text)
        self.assertNotIn(self.old, prompt_text)
        self.assertNotIn("op_foreign_1", prompt_text)
        self.assertNotIn("run_old_1", prompt_text)

    async def test_commit_stage_binds_actual_files_in_loop_ledger_and_receipt(self) -> None:
        def stage(p):
            v = p["results"][-1]["version"]
            return _call("project.stage", items=[
                {"op":"patch", "path":"game.js", "oldText":"660", "newText":"760", "baseVersion":v},
                {"op":"create", "path":"intro.txt", "content":"// introduction", "expectedAbsent": True},
            ])

        def commit(p):
            row = p["results"][-1]
            info = row.get("data") or row
            return _call("project.commit_stage", stageId=info["stageId"], manifestDigest=info["manifestDigest"])

        goals = [{"id":"g1","target":"game.js","effect":"modify"},
                 {"id":"g2","target":"intro.txt","effect":"create"}]
        out = await self._turn("staged-binding", "调整速度并新增说明", [
            {**_observe("project.read", path="game.js"), "goals": goals},
            stage, commit, _finish("已核验修改"),
        ])
        self.assertEqual(out["status"], "completed", str(out.get("missingEvidenceDetails"))[:300])
        self.assertEqual(out["goalCoverage"], "satisfied")
        self.assertCountEqual(out["verifiedTargets"], ["game.js","intro.txt"])
        self.assertTrue(out["codeWriteVerified"])
        self.assertIn("760", self.path.read_text())
        self.assertEqual((self.root_a / "intro.txt").read_text(), "// introduction")
        done = self.j.list_tasks(self.old, self.pid)[0]["completedOps"]
        self.assertEqual(done[-1]["committedPaths"], ["game.js","intro.txt"])
        self.assertNotIn("introduction", json.dumps(done))

        op = done[-1]["callId"]
        ctx = self.ctx(self.old)
        listed = await operations.invoke(self.agent, "operation.history", {}, ctx)
        entry = next(x for x in listed["data"]["operations"] if x["operationId"] == op)
        self.assertCountEqual(entry["committedPaths"], ["game.js", "intro.txt"])
        self.assertNotIn("660", str(entry.get("committedPaths")))
        delta_args = {"operationId": op, "path": "game.js"}
        view = await operations.invoke(self.agent, "operation.history", delta_args, ctx)
        self.assertTrue(view["ok"], view)
        self.assertFalse(view["mutated"])
        self.assertIn("-const speed = 660", view["data"]["diffPreview"])
        self.assertIn("+const speed = 760", view["data"]["diffPreview"])
        self.assertNotIn("introduction", str(view))
        self.assertNotIn("undoToken", str(view))
        for params, session in [(delta_args, self.new), (dict(delta_args, path="../game.js"), self.old),
                                (dict(delta_args, path="intro.txt"), self.old)]:
            rejected = await operations.invoke(self.agent, "operation.history", params, self.ctx(session))
            self.assertFalse(rejected["ok"])
            self.assertNotIn("diffPreview", str(rejected))
            self.assertNotRegex(str(rejected), r"\b(?:660|760)\b")
        def selective(p):
            info = p["results"][-1]
            return _call("project.patch", path="game.js", baseVersion=(info.get("data") or info)["version"],
                         oldText="760", newText="660")
        res = await self._turn("selective", "仅恢复速度", [
            _call("operation.recover", mode="preview", operationId=op),
            _observe("operation.history", **delta_args), selective, _finish("已恢复速度"),
        ])
        self.assertEqual(res["status"], "completed", str(res.get("error")))
        self.assertIn("660", self.path.read_text())
        self.assertEqual((self.root_a / "intro.txt").read_text(), "// introduction")
        self.path.write_text("const speed = 990;")
        stale = await operations.invoke(self.agent, "operation.history", delta_args, ctx)
        self.assertFalse(stale["ok"])
        self.assertEqual(stale["errorCode"], "STALE_BATCH_VERSION_MISMATCH")
        self.assertNotIn("diffPreview", str(stale))
        # Version digests and operation IDs can contain these three digits.
        # Reject actual source literals, including the staged intermediate value.
        self.assertNotRegex(str(stale), r"\b(?:660|760|990)\b")
        self.assertNotIn("const speed", str(stale))

    async def test_task_revision_preserves_history_and_rejects_invalid_batch(self) -> None:
        goals = [{"id":"g1","target":"game.js","effect":"modify","label":"速度"}]
        new = {"id":"g2","target":"game.js","effect":"modify","label":"新的速度"}
        update = {"action":"replace","goalId":"g1","newGoal":new}
        await self._turn("revision", "修订目标后等待", [
            _call("task.create", title="调整", goals=goals),
            _call("task.revise", updates=[update,{"action":"cancel","goalId":"missing"}]),
            _call("task.revise", updates=[update]), _finish("等待确认", "answer"),
        ])
        rows = self.j.list_tasks(self.old,self.pid)[0]["goals"]
        self.assertEqual([(g["id"],g["status"]) for g in rows],[("g1","superseded"),("g2","pending")])
        self.assertEqual(rows[1]["label"], "新的速度")
        self.assertEqual(rows[1]["replaces"], "g1")

    async def test_task_complete_cannot_erase_unverified_goals(self) -> None:
        goals = [{"id": "g1", "target": "missing.txt", "effect": "create"}]
        out = await self._turn("no-write", "创建文件", [
            _call("task.create", title="新增文件", goals=goals),
            _call("task.complete"), _finish("已完成"),
        ])
        self.assertNotEqual(self.j.list_tasks(self.old, self.pid)[0]["status"], "completed")
        self.assertEqual(out["goalCoverage"], "incomplete")
        self.assertNotEqual(out["status"], "completed")
        self.assertFalse((self.root_a / "missing.txt").exists())

    async def test_task_complete_preserves_verified_coverage(self) -> None:
        goals = [{"id": "g1", "target": "intro.txt", "effect": "create"}]
        out = await self._turn("write-close", "创建文件", [
            _call("task.create", title="新增文件", goals=goals),
            _call("project.create", path="intro.txt", content="hi"),
            _call("task.complete"), _finish("已完成"),
        ])
        self.assertEqual(out["goalCoverage"], "satisfied")
        self.assertEqual(out["status"], "completed")
        self.assertEqual(self.j.list_tasks(self.old, self.pid)[0]["status"], "completed")
        self.assertEqual((self.root_a / "intro.txt").read_text(), "hi")

    async def test_revised_same_path_requires_new_verification(self) -> None:
        def edit(p):
            return _call("project.patch", path="game.js", oldText="660", newText="760",
                         baseVersion=p["results"][-1]["version"])

        old = {"id": "g1", "target": "game.js", "effect": "modify", "label": "加速"}
        new = dict(old, id="g2", label="恢复初速")
        out = await self._turn("revised", "先加速再恢复", [
            _call("task.create", title="两次调整", goals=[old]),
            _observe("project.read", path="game.js"), edit,
            _call("task.revise", updates=[{"action": "replace", "goalId": "g1", "newGoal": new}]),
            _call("task.complete"), _finish("已完成"),
        ])
        self.assertEqual(out["goalCoverage"], "incomplete")
        self.assertEqual(out["status"], "partial")
        self.assertEqual(out["missingEvidenceDetails"][0]["goalId"], "g2")
        self.assertIn("760", self.path.read_text())
        self.assertNotEqual(self.j.list_tasks(self.old, self.pid)[0]["status"], "completed")

    async def test_invalid_goal_binding_returns_feedback_to_model(self) -> None:
        await self._turn(
            "bad_goal",
            "调整速度",
            [
                {
                    "kind": "observe",
                    "tool": "operation.history",
                    "args": {},
                    "goals": [{"id": "g_bad", "target": "把玩家移动速度调快并保持流畅", "effect": "invalid_effect"}],
                },
                _finish("已收到校验反馈", "answer"),
            ],
        )
        second_prompt = self.prompts[1]
        self.assertTrue(
            any(r.get("errorCode") == "INVALID_GOAL_BINDING" for r in second_prompt.get("results") or []),
            f"Expected INVALID_GOAL_BINDING feedback in results: {second_prompt.get('results')}",
        )
        us = second_prompt.get("unresolvedSummary") or {}
        self.assertIn("revise_invalid_goal_bindings", us.get("retryPreconditions") or [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
