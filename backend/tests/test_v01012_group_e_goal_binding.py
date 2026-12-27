"""Group E (v0.10.12) permanent tests: goal binding decoupling, revision history, and delivery evidence consistency."""

from __future__ import annotations

import json
import unittest

from gas.agent.runtime import contracts, delivery


class TestGroupEGoalBindingAndRevision(unittest.TestCase):
    def test_validate_goal_binding_accepts_concrete_targets_and_decouples_description(self) -> None:
        valid_cases = [
            {
                "id": "g_speed",
                "label": "恢复玩家移动速度",
                "description": "用户改主意要求将速度恢复为原值",
                "target": "src/game.js",
                "effect": "modify",
            },
            {"goalId": "g_title", "target": "index.html", "effect": "patch"},
            {"id": "g_case", "target": "ServerScriptService.GateCheck", "effect": "modify"},
            {"id": "g_sel", "target": "#score", "effect": "verify"},
            {"id": "g_zip", "target": "web.zip", "effect": "export"},
            {"id": "g_slug", "target": "player_movement", "effect": "verify"},
            {"id": "g_cjk_short", "target": "红色尖顶屋", "effect": "create"},
            {"id": "g_cjk_path", "target": "scripts/主角.lua", "effect": "modify"},
            {"id": "g_spaced_path", "target": "assets/my game.png", "effect": "create"},
        ]
        for raw in valid_cases:
            with self.subTest(raw=raw):
                res = contracts.validate_goal_binding(raw)
                self.assertTrue(res["valid"], res)
                self.assertEqual(res["code"], "ok")
                norm = res["normalized"]
                self.assertEqual(norm["id"], norm["goalId"])
                if raw.get("target") == "ServerScriptService.GateCheck":
                    self.assertEqual(norm["target"], "ServerScriptService.GateCheck")
                if raw.get("label"):
                    self.assertEqual(norm["label"], raw["label"])
                if raw.get("description"):
                    self.assertEqual(norm["description"], raw["description"])

    def test_validate_goal_binding_rejects_illegal_effect_and_keeps_target_opaque(self) -> None:
        bad_effects = ["", "speed_up", "fix_everything", "magic"]
        for eff in bad_effects:
            with self.subTest(effect=eff):
                res = contracts.validate_goal_binding(
                    {"id": "g1", "target": "src/game.js", "effect": eff}
                )
                self.assertFalse(res["valid"])
                self.assertEqual(res["code"], "invalid_effect")
                self.assertEqual(res["field"], "effect")
                self.assertTrue(res["reason"])
                self.assertTrue(res["hint"])

        opaque_targets = [
            "把玩家移动速度调快一点",
            "把标题改成星河远航",
            "恢复到原值660",
            "恢复速度。",
            "speed up player movement",
            "update title in index.html",
            "修改 index.html，保留后缀",
            "update src/game.js to be faster than before",
        ]
        for tgt in opaque_targets:
            with self.subTest(target=tgt):
                res = contracts.validate_goal_binding(
                    {"id": "g_prose", "target": tgt, "effect": "modify"}
                )
                self.assertTrue(res["valid"], res)
                self.assertEqual(res["code"], "ok")
                self.assertEqual(res["normalized"]["target"], tgt)

                cov, unsat = delivery.evaluate_goals([res["normalized"]], goal_evidence=[{
                    "tool": "project.patch", "goalId": "g_prose", "target": "src/game.js",
                    "effect": "modify", "mutated": True, "verified": True,
                }])
                self.assertEqual(cov, "incomplete")
                self.assertEqual(unsat[0]["goalId"], "g_prose")

        unbound = contracts.validate_goal_binding(
            {"id": "g_desc", "label": "把标题改成星河远航", "target": "", "effect": "modify"}
        )
        self.assertFalse(unbound["valid"])
        self.assertEqual(unbound["code"], "unbound_target")
        self.assertEqual(unbound["field"], "target")

        bad_status = contracts.validate_goal_binding(
            {"id": "g_st", "target": "src/game.js", "effect": "modify", "status": "done_ish"}
        )
        self.assertFalse(bad_status["valid"])
        self.assertEqual(bad_status["code"], "invalid_status")

        missing_id = contracts.validate_goal_binding({"target": "src/game.js", "effect": "modify"})
        self.assertFalse(missing_id["valid"])
        self.assertEqual(missing_id["code"], "missing_id")

    def test_binding_checks_schema_and_exact_target_without_word_rules(self) -> None:
        goal = {"id":"g","target":"场景/这是一个长名字，路径 with spaces.js","effect":"modify"}
        self.assertTrue(contracts.validate_goal_binding(goal)["valid"])
        for patch in ({"id":7}, {"goalId":"other"}, {"target":["file"]}, {"target":"./"}, {"target":"\x00"}):
            self.assertFalse(contracts.validate_goal_binding({**goal, **patch})["valid"])
        ev = {"goalId":"g","tool":"project.patch","mutated":True,"verified":True,
              "effect":"patch","target":goal["target"]}
        self.assertEqual(delivery.evaluate_goals([goal], goal_evidence=[ev])[0],"satisfied")
        for target in ("project", "wrong.js"):
            self.assertEqual(delivery.evaluate_goals([{**goal, "target":target}], goal_evidence=[ev])[0],"incomplete")

    def test_stage_rollback_cannot_be_resurrected_by_alias_or_changed_paths(self) -> None:
        goal = {"id":"g","target":"a.js","effect":"modify"}
        ev = {"tool":"project.commit_stage","mutated":True,"verified":True,"status":"committed",
              "effect":"modify","goalId":"g","target":"a.js","targetAliases":["a.js"]}
        for detail in ({}, {"changes":[]}, {"changes":[{"path":"a.js","op":"patch","status":"rolled_back"}],
                       "committedPaths":["a.js"],"changedPaths":["a.js"]}):
            self.assertEqual(delivery.evaluate_goals([goal], goal_evidence=[{**ev, **detail}])[0],"incomplete")

    def test_revise_goals_replace_keep_cancel_add_preserves_history(self) -> None:
        initial = [
            {
                "id": "g_speed_up",
                "label": "把速度调快",
                "target": "src/game.js",
                "effect": "modify",
                "status": "pending",
            },
            {
                "id": "g_title",
                "label": "标题改成星河远航",
                "target": "index.html",
                "effect": "modify",
                "status": "pending",
            },
        ]
        ts = "2026-12-26T16:00:00+00:00"
        rev = contracts.revise_goals(
            initial,
            [
                {
                    "action": "replace",
                    "goalId": "g_speed_up",
                    "newGoal": {
                        "id": "g_speed_restore",
                        "label": "恢复速度到原值",
                        "target": "src/game.js",
                        "effect": "modify",
                    },
                },
                {"action": "keep", "goalId": "g_title"},
            ],
            now_iso=ts,
        )
        self.assertTrue(rev["ok"], rev["errors"])
        self.assertEqual(rev["supersededIds"], ["g_speed_up"])
        self.assertEqual(rev["keptIds"], ["g_title"])
        self.assertEqual(rev["addedIds"], ["g_speed_restore"])
        self.assertEqual([g["goalId"] for g in rev["activeGoals"]], ["g_title", "g_speed_restore"])

        by_id = {g["goalId"]: g for g in rev["goals"]}
        self.assertEqual(by_id["g_speed_up"]["status"], "superseded")
        self.assertEqual(by_id["g_speed_up"]["supersededBy"], "g_speed_restore")
        self.assertEqual(by_id["g_speed_up"]["revisedAt"], ts)
        self.assertEqual(by_id["g_speed_restore"]["status"], "pending")
        self.assertEqual(by_id["g_speed_restore"]["replaces"], "g_speed_up")

        # Cancel preserves history and excludes from activeGoals
        rev2 = contracts.revise_goals(
            rev["goals"],
            [{"action": "cancel", "goalId": "g_title", "reason": "用户取消改标题"}],
            now_iso=ts,
        )
        self.assertTrue(rev2["ok"])
        self.assertEqual(rev2["cancelledIds"], ["g_title"])
        self.assertEqual([g["goalId"] for g in rev2["activeGoals"]], ["g_speed_restore"])
        by_id2 = {g["goalId"]: g for g in rev2["goals"]}
        self.assertEqual(by_id2["g_title"]["status"], "cancelled")
        self.assertEqual(by_id2["g_title"]["cancelReason"], "用户取消改标题")

    def test_revise_goals_refuses_invalid_replacement_resurrection_and_self_complete(self) -> None:
        initial = [{"id": "g1", "target": "src/game.js", "effect": "modify"}]

        # Invalid replacement must NOT supersede g1
        bad = contracts.revise_goals(
            initial,
            [
                {
                    "action": "replace",
                    "goalId": "g1",
                    "newGoal": {"id": "g2", "target": "把速度调快一点", "effect": "speed_up"},
                }
            ],
        )
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["supersededIds"], [])
        self.assertEqual(bad["goals"][0]["status"], "pending")

        # Same-ID replacement rejected
        same_id = contracts.revise_goals(
            initial,
            [
                {
                    "action": "replace",
                    "goalId": "g1",
                    "newGoal": {"id": "g1", "target": "src/game.js", "effect": "modify"},
                }
            ],
        )
        self.assertFalse(same_id["ok"])
        self.assertEqual(same_id["errors"][0]["code"], "invalid_replacement_id")

        # Model cannot self-declare action="complete"
        self_done = contracts.revise_goals(initial, [{"action": "complete", "goalId": "g1"}])
        self.assertFalse(self_done["ok"])
        self.assertEqual(self_done["errors"][0]["code"], "invalid_action")

        # Cannot resurrect superseded goal
        superseded = contracts.revise_goals(
            initial, [{"action": "cancel", "goalId": "g1"}]
        )["goals"]
        resurrect = contracts.revise_goals(superseded, [{"action": "keep", "goalId": "g1"}])
        self.assertFalse(resurrect["ok"])
        self.assertEqual(resurrect["errors"][0]["code"], "goal_already_inactive")

        # Unrelated goals are never automatically cleared
        two = [
            {"id": "g1", "target": "a.js", "effect": "modify"},
            {"id": "g2", "target": "b.js", "effect": "modify"},
        ]
        keep_one = contracts.revise_goals(two, [{"action": "cancel", "goalId": "g1"}])
        self.assertEqual([g["goalId"] for g in keep_one["activeGoals"]], ["g2"])

    def test_decision_parse_backward_compat_and_new_goal_fields(self) -> None:
        legacy = json.dumps(
            {
                "kind": "call",
                "tool": "project.patch",
                "args": {"path": "src/game.js"},
                "goals": [{"id": "g1", "target": "src/game.js", "effect": "modify"}],
            }
        )
        d_legacy = contracts.Decision.parse(legacy)
        self.assertEqual(d_legacy.goals, ({"id": "g1", "target": "src/game.js", "effect": "modify"},))

        extended = json.dumps(
            {
                "kind": "call",
                "tool": "project.patch",
                "args": {"path": "src/game.js"},
                "goals": [
                    {
                        "id": "g_old",
                        "goalId": "g_old",
                        "label": "提速",
                        "target": "src/game.js",
                        "effect": "modify",
                        "status": "superseded",
                        "supersededBy": "g_new",
                        "revisedAt": "2026-12-26T16:00:00Z",
                    }
                ],
            }
        )
        d_ext = contracts.Decision.parse(extended)
        self.assertEqual(d_ext.goals[0]["status"], "superseded")
        self.assertEqual(d_ext.goals[0]["supersededBy"], "g_new")
        self.assertEqual(d_ext.goals[0]["label"], "提速")

        with self.assertRaises(ValueError):
            contracts.Decision.parse(
                json.dumps(
                    {
                        "kind": "call",
                        "tool": "project.patch",
                        "args": {},
                        "goals": [{"id": "g1", "target": "a.js", "effect": "modify", "status": "bogus"}],
                    }
                )
            )


class TestGroupEDeliveryEvidenceConsistency(unittest.TestCase):
    def test_b06_superseded_goal_does_not_block_while_active_goal_still_blocks(self) -> None:
        base_goals = [
            {"id": "g_speed_up", "label": "提速", "target": "src/speed.js", "effect": "modify"},
            {"id": "g_title", "label": "标题改成星河远航", "target": "index.html", "effect": "modify"},
        ]
        # Without explicit revision, old goal still honestly blocks -> partial!
        writes_no_speed = [
            {"callId": "c1", "tool": "project.patch", "target": "index.html", "effect": "modify", "mutated": True, "verified": True}
        ]
        s_block = delivery.summarize_turn(
            exit_kind="finish",
            outcome="completed",
            reply="完成",
            goals=base_goals,
            verified_writes=writes_no_speed,
        )
        self.assertEqual(s_block["status"], "partial")
        self.assertEqual(s_block["goalCoverage"], "incomplete")
        self.assertEqual(s_block["unsatisfiedGoals"][0]["goalId"], "g_speed_up")

        # After explicit revision replacing g_speed_up with g_speed_restore on src/game.js:
        rev = contracts.revise_goals(
            base_goals,
            [
                {
                    "action": "replace",
                    "goalId": "g_speed_up",
                    "newGoal": {
                        "id": "g_speed_restore",
                        "label": "恢复速度",
                        "target": "src/game.js",
                        "effect": "modify",
                    },
                }
            ],
        )
        writes_after = [
            {"callId": "c1", "tool": "project.patch", "target": "index.html", "effect": "modify", "mutated": True, "verified": True},
            {"callId": "c2", "tool": "project.patch", "target": "src/game.js", "effect": "modify", "mutated": True, "verified": True},
        ]
        s_ok = delivery.summarize_turn(
            exit_kind="finish",
            outcome="completed",
            reply="已完成",
            goals=rev["goals"],
            verified_writes=writes_after,
        )
        self.assertEqual(s_ok["status"], "completed")
        self.assertEqual(s_ok["goalCoverage"], "satisfied")
        self.assertEqual(s_ok["historicalGoalIds"], ["g_speed_up"])
        self.assertTrue(s_ok["codeWriteVerified"])
        self.assertFalse(s_ok["playtestVerified"])
        self.assertEqual(s_ok["missingEvidenceDetails"], [])

    def test_all_inactive_goals_return_unlisted_and_self_completed_still_requires_evidence(self) -> None:
        all_cancelled = [
            {"id": "g1", "target": "a.js", "effect": "modify", "status": "cancelled"},
            {"id": "g2", "target": "b.js", "effect": "modify", "status": "superseded", "supersededBy": "g3"},
        ]
        cov, unsat = delivery.evaluate_goals(all_cancelled)
        self.assertEqual(cov, "unlisted")
        self.assertEqual(unsat, [])

        # Self-declared status="completed" with zero host evidence MUST stay incomplete!
        faked = [{"id": "g1", "target": "a.js", "effect": "modify", "status": "completed"}]
        cov2, unsat2 = delivery.evaluate_goals(faked)
        self.assertEqual(cov2, "incomplete")
        self.assertEqual(len(unsat2), 1)
        self.assertEqual(unsat2[0]["goalId"], "g1")

    def test_commit_stage_per_item_evidence_and_rolled_back_rejected(self) -> None:
        goals = [
            {"id": "ga", "target": "src/a.js", "effect": "create"},
            {"id": "gb", "target": "src/b.js", "effect": "modify"},
            {"id": "gc", "target": "src/c.js", "effect": "create"},
        ]
        commit_ev = {
            "callId": "cs1",
            "tool": "project.commit_stage",
            "effect": "modify",
            "target": "src/a.js,src/b.js,src/c.js",
            "status": "committed",
            "mutated": True,
            "verified": True,
            "committedPaths": ["src/a.js", "src/b.js"],
            "changes": [
                {"op": "create", "path": "src/a.js"},
                {"op": "patch", "path": "src/b.js"},
                {"op": "create", "path": "src/c.js", "status": "rolled_back"},
            ],
        }
        s = delivery.summarize_turn(
            exit_kind="finish",
            outcome="completed",
            reply="完成",
            goals=goals,
            verified_writes=[commit_ev],
            goal_evidence=[commit_ev],
        )
        self.assertEqual(s["status"], "partial")
        self.assertEqual(s["goalCoverage"], "incomplete")
        self.assertEqual(s["verifiedTargets"], ["src/a.js", "src/b.js"])
        self.assertTrue(s["codeWriteVerified"])
        self.assertEqual([g["goalId"] for g in s["unsatisfiedGoals"]], ["gc"])
        self.assertEqual(s["missingEvidenceDetails"][0]["goalId"], "gc")
        self.assertEqual(s["missingEvidenceDetails"][0]["missingKinds"], ["write", "readback"])

        # Per-item op check: patch on b.js must NOT satisfy create b.js
        cov_b, unsat_b = delivery.evaluate_goals(
            [{"id": "gb_create", "target": "src/b.js", "effect": "create"}],
            goal_evidence=[commit_ev],
        )
        self.assertEqual(cov_b, "incomplete")
        self.assertEqual(unsat_b[0]["errorCode"], "EVIDENCE_MISMATCH")

        # Rolled-back commit_stage proves nothing
        rb_ev = dict(commit_ev, status="rolled_back", mutated=False, verified=False)
        cov_rb, unsat_rb = delivery.evaluate_goals(goals[:2], goal_evidence=[rb_ev])
        self.assertEqual(cov_rb, "incomplete")
        self.assertEqual(len(unsat_rb), 2)

    def test_read_search_and_stage_never_impersonate_writes(self) -> None:
        goals = [{"id": "g_write", "target": "src/game.js", "effect": "modify"}]
        fake_ops = [
            {"callId": "r1", "tool": "project.read", "target": "src/game.js", "effect": "read", "mutated": False, "verified": True},
            {"callId": "s1", "tool": "project.search", "target": "src/game.js", "effect": "read", "mutated": False, "verified": True},
            {"callId": "st1", "tool": "project.stage", "target": "src/game.js", "effect": "write", "mutated": False, "staged": True, "verified": True},
        ]
        s = delivery.summarize_turn(
            exit_kind="finish",
            outcome="completed",
            reply="已修改",
            goals=goals,
            verified_writes=[],
            goal_evidence=fake_ops,
        )
        self.assertEqual(s["status"], "blocked")
        self.assertEqual(s["goalCoverage"], "incomplete")
        self.assertFalse(s["codeWriteVerified"])
        self.assertFalse(s["playtestVerified"])
        self.assertEqual(s["unsatisfiedGoals"][0]["errorCode"], "READ_OR_STAGE_ONLY")
        detail = s["missingEvidenceDetails"][0]
        self.assertEqual(detail["goalId"], "g_write")
        self.assertEqual(detail["missingKinds"], ["write", "readback"])
        self.assertIn("未落盘提交", detail["observed"])

    def test_code_write_vs_playtest_and_probe_failed_missing_evidence_details(self) -> None:
        goals = [
            {"id": "g_code", "target": "src/game.js", "effect": "modify"},
            {"id": "g_play", "target": "#score", "effect": "verify"},
        ]
        write_ev = {
            "callId": "w1",
            "tool": "project.patch",
            "target": "src/game.js",
            "effect": "modify",
            "mutated": True,
            "verified": True,
        }
        render_only_ev = {
            "callId": "v1",
            "tool": "web.verify",
            "target": "#score",
            "effect": "verify",
            "verified": True,
            "verifiedLevel": "render_verified",
        }
        s_render = delivery.summarize_turn(
            exit_kind="finish",
            outcome="completed",
            reply="完成",
            goals=goals,
            verified_writes=[write_ev],
            goal_evidence=[write_ev, render_only_ev],
        )
        self.assertEqual(s_render["status"], "partial")
        self.assertTrue(s_render["codeWriteVerified"])
        self.assertFalse(s_render["playtestVerified"])
        self.assertEqual(s_render["missingEvidenceDetails"][0]["goalId"], "g_play")
        self.assertEqual(s_render["missingEvidenceDetails"][0]["errorCode"], "EVIDENCE_MISMATCH")
        self.assertEqual(s_render["missingEvidenceDetails"][0]["missingKinds"], ["playtest"])

        # PROBE_FAILED in unresolved_failures stays partial with explicit missingKinds=["playtest"]
        s_probe = delivery.summarize_turn(
            exit_kind="finish",
            outcome="completed",
            reply="完成",
            goals=goals,
            verified_writes=[write_ev],
            goal_evidence=[write_ev],
            unresolved_failures=[
                {
                    "tool": "web.verify",
                    "target": "#score",
                    "goalId": "g_play",
                    "effect": "read",
                    "optional": True,  # must NOT be downgraded as optional read!
                    "errorCode": "PROBE_FAILED",
                    "summary": "按键后分数未增加",
                }
            ],
        )
        self.assertEqual(s_probe["status"], "partial")
        self.assertTrue(s_probe["codeWriteVerified"])
        self.assertFalse(s_probe["playtestVerified"])
        self.assertEqual(s_probe["missingEvidenceDetails"][0]["goalId"], "g_play")
        self.assertEqual(s_probe["missingEvidenceDetails"][0]["errorCode"], "PROBE_FAILED")
        self.assertEqual(s_probe["missingEvidenceDetails"][0]["missingKinds"], ["playtest"])

        # PROBE_FAILED on goal_evidence even with verified=True must never pass
        cov_pf, unsat_pf = delivery.evaluate_goals(
            [{"id": "g_play", "target": "#score", "effect": "verify"}],
            goal_evidence=[
                {
                    "callId": "v_pf",
                    "tool": "web.verify",
                    "target": "#score",
                    "effect": "verify",
                    "verified": True,
                    "verifiedLevel": "interaction_verified",
                    "errorCode": "PROBE_FAILED",
                }
            ],
        )
        self.assertEqual(cov_pf, "incomplete")
        self.assertEqual(unsat_pf[0]["errorCode"], "PROBE_FAILED")

        # Interaction verified playtest succeeds alongside code write
        interaction_ev = {
            "callId": "v_ok",
            "tool": "web.verify",
            "target": "#score",
            "effect": "verify",
            "verified": True,
            "verifiedLevel": "interaction_verified",
        }
        s_full = delivery.summarize_turn(
            exit_kind="finish",
            outcome="completed",
            reply="完成",
            goals=goals,
            verified_writes=[write_ev],
            goal_evidence=[write_ev, interaction_ev],
        )
        self.assertEqual(s_full["status"], "completed")
        self.assertTrue(s_full["codeWriteVerified"])
        self.assertTrue(s_full["playtestVerified"])
        self.assertEqual(s_full["verificationSummary"], {"codeWriteVerified": True, "playtestVerified": True})
        self.assertEqual(s_full["missingEvidenceDetails"], [])

    def test_unverified_write_reports_missing_readback(self) -> None:
        cov, unsat = delivery.evaluate_goals(
            [{"id": "g1", "target": "src/game.js", "effect": "modify"}],
            goal_evidence=[
                {
                    "callId": "w1",
                    "tool": "project.patch",
                    "target": "src/game.js",
                    "effect": "modify",
                    "mutated": True,
                    "verified": False,
                }
            ],
        )
        self.assertEqual(cov, "incomplete")
        self.assertEqual(unsat[0]["errorCode"], "UNVERIFIED_EVIDENCE")
        details = delivery.build_missing_evidence_details(unsat)
        self.assertEqual(details[0]["missingKinds"], ["readback"])
        self.assertEqual(details[0]["goalId"], "g1")


class TestB06T3StaleBatchEvidenceAndConsistency(unittest.IsolatedAsyncioTestCase):
    """Exact B06 T3 replay + strict negative controls for stale historical batch queries."""

    def _assert_summary_consistent(self, s: dict) -> None:
        self.assertEqual(s["blockingFailuresCount"], len(s["blockingFailures"]))
        self.assertEqual(len(s["unresolvedFailures"]), s["blockingFailuresCount"])
        self.assertEqual(s["gate"]["blockingFailuresCount"], s["blockingFailuresCount"])
        self.assertEqual(s["gate"]["unresolvedFailures"], s["unresolvedFailures"])
        self.assertEqual(s["gate"]["staleQueryWarningsCount"], s["staleQueryWarningsCount"])
        self.assertEqual(len(s["gate"]["staleQueryWarnings"]), s["staleQueryWarningsCount"])
        self.assertEqual(s["hostVerification"]["blockingFailuresCount"], s["blockingFailuresCount"])
        self.assertEqual(s["hostVerification"]["unresolvedFailures"], s["unresolvedFailures"])
        self.assertEqual(s["hostVerification"]["staleQueryWarningsCount"], s["staleQueryWarningsCount"])
        self.assertEqual(s["hostVerification"]["status"], s["status"])
        self.assertEqual(s["hostVerification"]["ok"], s["ok"])

    async def test_b06_t3_end_to_end_replay_and_external_edit_negative_control(self) -> None:
        import tempfile
        from pathlib import Path
        from gas.agent.runtime import operations, project
        from gas.agent.runtime.contracts import digest
        from gas.agent.runtime.journal import Journal
        from gas.config import ConfigStore
        from gas.db import StudioDB

        with tempfile.TemporaryDirectory(prefix="gc_b06_t3_") as td:
            base = Path(td).resolve()
            data_dir = base / "data"
            data_dir.mkdir()
            root = base / "proj"
            root.mkdir()
            target_file = root / "src" / "game.js"
            target_file.parent.mkdir(parents=True)
            target_file.write_text("export const speed = 660;\n", encoding="utf-8")

            cfg = ConfigStore(data_dir / "config.json")
            pid = cfg.add_project(str(root), "B06T3", "web")["activeProjectId"]
            db = StudioDB(data_dir / "db.sqlite")
            journal = Journal(db)
            sid = db.create_session(pid)["id"]
            active_proj = cfg.get_project(pid)

            class _StubAgent:
                def __init__(self) -> None:
                    self.config_store = cfg
                    self.db = db
                    self.journal = journal

                def get_active_session(self) -> str:
                    return sid

            agent = _StubAgent()

            def _make_ctx(run_id: str, call_id: str) -> dict:
                return {
                    "projectId": pid,
                    "sessionId": sid,
                    "runId": run_id,
                    "callId": call_id,
                    "root": root,
                    "dataDir": data_dir,
                    "engineKind": "web",
                    "projectBinding": digest(active_proj),
                    "context_ok": lambda: True,
                }

            # Turn 1: stage & commit src/game.js (660 -> 860)
            r_t1, _ = journal.accept(sid, pid, "req_t1", "h_t1", {})
            ctx_t1 = _make_ctx(r_t1, "call_stage")
            r_read0 = await project.invoke(agent, "project.read", {"path": "src/game.js"}, ctx_t1)
            v0 = r_read0["version"]
            r_stage = await project.invoke(
                agent,
                "project.stage",
                {
                    "items": [
                        {
                            "op": "patch",
                            "path": "src/game.js",
                            "baseVersion": v0,
                            "oldText": "660",
                            "newText": "860",
                        }
                    ]
                },
                ctx_t1,
            )
            self.assertTrue(r_stage["ok"], r_stage)
            op_key = journal.reserve(r_t1, "project.commit_stage", "fp_t1", 1)
            r_commit = await project.invoke(
                agent,
                "project.commit_stage",
                {"stageId": r_stage["stageId"], "manifestDigest": r_stage["manifestDigest"]},
                ctx_t1,
            )
            self.assertTrue(r_commit["ok"], r_commit)
            v1 = r_commit["changes"][0]["version"]
            journal.mark(op_key, "verified", {**r_commit, "target": "src/game.js", "effect": "modify"})
            journal.finish(r_t1, "completed", {"runId": r_t1, "status": "completed"})

            # Turn 3: read old batch diff -> patch 860 -> 660 -> readback -> re-query old batch diff
            r_t3, _ = journal.accept(sid, pid, "req_t3", "h_t3", {})
            ctx_t3 = _make_ctx(r_t3, "call_hist_1")
            hist1 = await operations.invoke(
                agent, "operation.history", {"operationId": op_key, "path": "src/game.js"}, ctx_t3
            )
            self.assertTrue(hist1["ok"], hist1)
            self.assertIn("-export const speed = 660;", hist1["data"]["diffPreview"])
            self.assertIn("+export const speed = 860;", hist1["data"]["diffPreview"])

            patch_key = journal.reserve(r_t3, "project.patch", "fp_patch_t3", 2)
            r_patch = await project.invoke(
                agent,
                "project.patch",
                {"path": "src/game.js", "baseVersion": v1, "oldText": "860", "newText": "660"},
                _make_ctx(r_t3, "call_patch_t3"),
            )
            self.assertTrue(r_patch["ok"], r_patch)
            v2 = r_patch["version"]
            self.assertNotEqual(v1, v2)
            patch_ev = {
                **r_patch,
                "id": patch_key,
                "tool": "project.patch",
                "target": "src/game.js",
                "effect": "patch",
            }
            journal.mark(patch_key, "verified", patch_ev)

            # Readback verification confirms 660 at v2
            r_read2 = await project.invoke(agent, "project.read", {"path": "src/game.js"}, _make_ctx(r_t3, "call_rb_t3"))
            self.assertTrue(r_read2["ok"])
            self.assertEqual(r_read2["version"], v2)
            self.assertIn("660", r_read2["content"])

            # Re-query old batch diff after local verified write -> rejected with structured stale metadata
            hist2 = await operations.invoke(
                agent, "operation.history", {"operationId": op_key, "path": "src/game.js"}, _make_ctx(r_t3, "call_hist_2")
            )
            self.assertFalse(hist2["ok"])
            self.assertTrue(hist2["staleBatchQuery"])
            self.assertEqual(hist2["errorCode"], "STALE_BATCH_AFTER_LOCAL_WRITE")
            self.assertEqual(hist2["staleReason"], "superseded_by_newer_version")
            self.assertEqual(hist2["expectedBatchAfterVersion"], v1)
            self.assertEqual(hist2["currentVersion"], v2)
            self.assertEqual(hist2["applicableScope"], "historical_batch_pre_current_write")
            self.assertFalse(hist2["needsReverify"])
            self.assertEqual(hist2["data"]["supersededByOperationId"], patch_key)
            self.assertEqual(hist2["data"]["supersededByBaseVersion"], v1)
            self.assertEqual(hist2["data"]["supersededByVersion"], v2)

            # Legacy verified_batch_diff still refuses and returns None
            self.assertIsNone(project.verified_batch_diff(ctx_t3, r_commit["undoToken"], "src/game.js"))

            # Summarize turn -> stale batch query becomes non-blocking warning, status=completed, 100% consistent
            stale_fail = {
                "tool": "operation.history",
                "target": "src/game.js",
                "effect": "read",
                "errorCode": hist2["errorCode"],
                "staleBatchQuery": hist2["staleBatchQuery"],
                "staleReason": hist2["staleReason"],
                "expectedBatchAfterVersion": hist2["expectedBatchAfterVersion"],
                "currentVersion": hist2["currentVersion"],
                "applicableScope": hist2["applicableScope"],
                "needsReverify": hist2["needsReverify"],
                "summary": hist2["summary"],
            }
            s_ok = delivery.summarize_turn(
                exit_kind="finish",
                outcome="completed",
                reply="已恢复速度为 660。",
                goals=[{"id": "g_speed", "target": "src/game.js", "effect": "modify"}],
                verified_writes=[patch_ev],
                unresolved_failures=[stale_fail],
            )
            self._assert_summary_consistent(s_ok)
            self.assertEqual(s_ok["status"], "completed")
            self.assertTrue(s_ok["ok"])
            self.assertEqual(s_ok["unresolvedFailures"], [])
            self.assertEqual(s_ok["blockingFailuresCount"], 0)
            self.assertEqual(s_ok["staleQueryWarningsCount"], 1)
            self.assertEqual(s_ok["gate"]["staleQueryWarnings"], ["src/game.js"])

            # Negative control: external edit to v3 with NO verified local write matching v3 -> STALE_BATCH_VERSION_MISMATCH, needsReverify=True
            target_file.write_text("export const speed = 795;\n", encoding="utf-8")
            hist_ext = await operations.invoke(
                agent, "operation.history", {"operationId": op_key, "path": "src/game.js"}, _make_ctx(r_t3, "call_hist_ext")
            )
            self.assertFalse(hist_ext["ok"])
            self.assertTrue(hist_ext["staleBatchQuery"])
            self.assertEqual(hist_ext["errorCode"], "STALE_BATCH_VERSION_MISMATCH")
            self.assertTrue(hist_ext["needsReverify"])
            self.assertNotEqual(hist_ext["currentVersion"], v2)

            ext_fail = {
                "tool": "operation.history",
                "target": "src/game.js",
                "effect": "read",
                "errorCode": hist_ext["errorCode"],
                "staleBatchQuery": hist_ext["staleBatchQuery"],
                "expectedBatchAfterVersion": hist_ext["expectedBatchAfterVersion"],
                "currentVersion": hist_ext["currentVersion"],
                "needsReverify": hist_ext["needsReverify"],
                "summary": hist_ext["summary"],
            }
            s_ext = delivery.summarize_turn(
                exit_kind="finish",
                outcome="completed",
                reply="完成",
                goals=[{"id": "g_speed", "target": "src/game.js", "effect": "modify"}],
                verified_writes=[patch_ev],
                unresolved_failures=[ext_fail],
            )
            self._assert_summary_consistent(s_ext)
            self.assertEqual(s_ext["status"], "partial")
            self.assertEqual(s_ext["blockingFailuresCount"], 1)
            self.assertEqual(s_ext["staleQueryWarningsCount"], 0)

    def test_stale_batch_query_negative_controls_strictly_block(self) -> None:
        write_ev = {
            "callId": "w1",
            "tool": "project.patch",
            "target": "src/game.js",
            "effect": "patch",
            "baseVersion": "v1",
            "version": "v2",
            "mutated": True,
            "verified": True,
        }
        stale_fail = {
            "tool": "operation.history",
            "target": "src/game.js",
            "effect": "read",
            "errorCode": "STALE_BATCH_AFTER_LOCAL_WRITE",
            "staleBatchQuery": True,
            "expectedBatchAfterVersion": "v1",
            "currentVersion": "v2",
            "applicableScope": "historical_batch_pre_current_write",
            "needsReverify": False,
        }

        # 1. No verified write in this turn -> MUST stay blocked
        s_no_write = delivery.summarize_turn(
            exit_kind="finish",
            outcome="completed",
            reply="完成",
            verified_writes=[],
            unresolved_failures=[stale_fail],
        )
        self._assert_summary_consistent(s_no_write)
        self.assertEqual(s_no_write["status"], "blocked")
        self.assertEqual(s_no_write["blockingFailuresCount"], 1)
        self.assertEqual(s_no_write["staleQueryWarningsCount"], 0)

        # 2. Active goal unsatisfied -> MUST stay partial and keep blockingFailuresCount=1
        s_unsat = delivery.summarize_turn(
            exit_kind="finish",
            outcome="completed",
            reply="完成",
            goals=[
                {"id": "g1", "target": "src/game.js", "effect": "modify"},
                {"id": "g2", "target": "index.html", "effect": "modify"},
            ],
            verified_writes=[write_ev],
            unresolved_failures=[stale_fail],
        )
        self._assert_summary_consistent(s_unsat)
        self.assertEqual(s_unsat["status"], "partial")
        self.assertEqual(s_unsat["blockingFailuresCount"], 1)
        self.assertEqual(s_unsat["staleQueryWarningsCount"], 0)

        # 3. Another real read failure exists -> MUST stay partial and NOT downgrade either
        real_read_fail = {
            "tool": "project.read",
            "target": "src/missing.js",
            "effect": "read",
            "errorCode": "ENOENT",
            "summary": "File not found",
        }
        s_other_fail = delivery.summarize_turn(
            exit_kind="finish",
            outcome="completed",
            reply="完成",
            verified_writes=[write_ev],
            unresolved_failures=[stale_fail, real_read_fail],
        )
        self._assert_summary_consistent(s_other_fail)
        self.assertEqual(s_other_fail["status"], "partial")
        self.assertEqual(s_other_fail["blockingFailuresCount"], 2)
        self.assertEqual(s_other_fail["staleQueryWarningsCount"], 0)

        # 4. Write conflict / write failure -> MUST stay partial
        write_conflict = {
            "tool": "project.patch",
            "target": "src/other.js",
            "effect": "patch",
            "errorCode": "VERSION_CONFLICT",
            "summary": "Conflict",
        }
        s_conflict = delivery.summarize_turn(
            exit_kind="finish",
            outcome="completed",
            reply="完成",
            verified_writes=[write_ev],
            unresolved_failures=[stale_fail, write_conflict],
        )
        self._assert_summary_consistent(s_conflict)
        self.assertEqual(s_conflict["status"], "partial")
        self.assertEqual(s_conflict["blockingFailuresCount"], 2)
        self.assertEqual(s_conflict["staleQueryWarningsCount"], 0)

        # 5. Version mismatch between stale query currentVersion and verified write version -> MUST stay partial
        s_ver_mismatch = delivery.summarize_turn(
            exit_kind="finish",
            outcome="completed",
            reply="完成",
            verified_writes=[write_ev],
            unresolved_failures=[{**stale_fail, "currentVersion": "v3_external"}],
        )
        self._assert_summary_consistent(s_ver_mismatch)
        self.assertEqual(s_ver_mismatch["status"], "partial")
        self.assertEqual(s_ver_mismatch["blockingFailuresCount"], 1)
        self.assertEqual(s_ver_mismatch["staleQueryWarningsCount"], 0)

        # 6. Plain read failure (not marked stale) -> MUST stay partial
        s_plain_read = delivery.summarize_turn(
            exit_kind="finish",
            outcome="completed",
            reply="完成",
            verified_writes=[write_ev],
            unresolved_failures=[
                {"tool": "operation.history", "target": "src/game.js", "effect": "read", "errorCode": "batch_diff_unavailable"}
            ],
        )
        self._assert_summary_consistent(s_plain_read)
        self.assertEqual(s_plain_read["status"], "partial")
        self.assertEqual(s_plain_read["blockingFailuresCount"], 1)
        self.assertEqual(s_plain_read["staleQueryWarningsCount"], 0)

        # 7. Permission / conflict / needsReverify=True -> MUST stay partial
        for bad_override in (
            {"needsReverify": True},
            {"staleBatchQuery": False},
            {"errorCode": "PROBE_FAILED"},
            {"errorCode": "EVIDENCE_MISMATCH"},
            {"errorCode": "permission_denied"},
        ):
            with self.subTest(bad_override=bad_override):
                s_bad = delivery.summarize_turn(
                    exit_kind="finish",
                    outcome="completed",
                    reply="完成",
                    verified_writes=[write_ev],
                    unresolved_failures=[{**stale_fail, **bad_override}],
                )
                self._assert_summary_consistent(s_bad)
                self.assertEqual(s_bad["status"], "partial")
                self.assertEqual(s_bad["blockingFailuresCount"], 1)
                self.assertEqual(s_bad["staleQueryWarningsCount"], 0)


if __name__ == "__main__":
    unittest.main()
