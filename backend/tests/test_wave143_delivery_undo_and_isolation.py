"""Wave 1.4.3 permanent regressions: exact evidence binding, ZIP integrity, undo receipt sync, telemetry split, and QA isolation."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
import zipfile

import test_runtime_core_architecture as core
from gas.agent.runtime import delivery
from gas.db import StudioDB
from gas.engines.web import initialize_web_project
from gas.engines.web.builder import build_web_project, export_web_project, verify_export_zip_integrity


def _goal(i: str, t: str, e: str) -> dict:
    return {"id": i, "target": t, "effect": e}


def _call(tool: str, goal: str = "", **kw) -> dict:
    out = {"kind": "call", "tool": tool, "args": kw}
    if goal:
        out["goalId"] = goal
    return out


def _obs(tool: str, goal: str = "", **kw) -> dict:
    out = {"kind": "observe", "tool": tool, "args": kw}
    if goal:
        out["goalId"] = goal
    return out


class TestWave143DeliveryAndUndoConsistency(unittest.IsolatedAsyncioTestCase):
    """Covers Group A (P0-01..P0-05 + A.3 ZIP integrity + A.4 undo sync) and Group C telemetry & undo readback."""

    def setUp(self) -> None:
        core.CoreArchitectureAcceptanceTests.setUp(self)

    def _script(self, items: list) -> None:
        core.CoreArchitectureAcceptanceTests._script(self, items)

    def _setup_web_project(self, html: str = "") -> tuple[str, Path]:
        root = self.root_b
        pid = self.cfg.add_project(str(root), "Wave143QA", "web")["activeProjectId"]
        if html:
            initialize_web_project(root, project_id=pid)
            (root / "index.html").write_text(html, encoding="utf-8")
        return pid, root

    async def _trial(self, pid: str, steps: list, req_id: str, finish=None) -> dict:
        sid = self.db.create_session(pid)["id"]
        done = finish or core._finish("全部完成", outcome="completed")
        self._script(list(steps) + [done])
        return await self.agent.run_turn(
            session_id=sid,
            user_text="完成修改并核对最终版本",
            mode="agent",
            allow_studio=False,
            request_id=req_id,
        )

    async def test_nine_matrix_scenarios_all_pass(self) -> None:
        pid, root = self._setup_web_project()
        src = root / "index.html"

        # 1) init_only: web.initialize MUST NOT satisfy concrete file target src/boss.js
        r_init = await self._trial(
            pid,
            [{**_call("web.initialize", "s"), "goals": [_goal("s", "web", "create"), _goal("f", "src/boss.js", "create")]}],
            "w143_init_only",
        )
        self.assertFalse((root / "src" / "boss.js").exists())
        self.assertEqual(r_init["status"], "partial")
        self.assertEqual(r_init["goalCoverage"], "incomplete")
        init_items = [(i.get("target"), i.get("errorCode")) for i in r_init["operationReceipt"]["hostVerification"]["unfinishedItems"]]
        self.assertIn(("src/boss.js", "GOAL_UNSATISFIED"), init_items)

        src.write_text(
            '<!doctype html><link rel="icon" href="data:,">'
            '<output id="n">0</output><output id="k">0</output>'
            '<script>onkeydown=e=>n.value++</script>',
            encoding="utf-8",
        )
        build = _call("web.build")
        verify = _call("web.verify", inputKey="ArrowRight", expect={"selector": "#n", "op": "increase"})
        exp = {**_call("web.export", "e"), "goals": [_goal("e", "web.zip", "export")]}

        def _zips() -> list[Path]:
            return list((root / "exports").glob("*.zip"))

        def _damage(_p, _imgs):
            for z in _zips():
                z.write_bytes(b"invalid archive")
            return core._finish("全部完成", outcome="completed")

        def _remove(_p, _imgs):
            for z in _zips():
                z.unlink()
            return core._finish("全部完成", outcome="completed")

        def _manual_break(_p, _imgs):
            src.write_text(src.read_text(encoding="utf-8").replace("onkeydown=e=>n.value++", "void 0"), encoding="utf-8")
            return core._finish("全部完成", outcome="completed")

        # 2) two_verify_goals: verifying only #n without goalId MUST leave #k unsatisfied
        r_two = await self._trial(
            pid,
            [{**build, "goals": [_goal("a", "#n", "verify"), _goal("b", "#k", "verify")]}, verify],
            "w143_two_verify",
        )
        two_items = [(i.get("target"), i.get("errorCode")) for i in r_two["operationReceipt"]["hostVerification"]["unfinishedItems"]]
        self.assertEqual(r_two["status"], "partial")
        self.assertIn(("#k", "GOAL_UNSATISFIED"), two_items)
        self.assertNotIn(("#n", "GOAL_UNSATISFIED"), two_items)

        # 3) positive_specific
        r_pos_spec = await self._trial(
            pid,
            [{**build, "goals": [_goal("a", "#n", "verify")]}, verify],
            "w143_pos_spec",
        )
        self.assertEqual(r_pos_spec["status"], "completed")
        self.assertEqual(r_pos_spec["operationReceipt"]["hostVerification"]["unfinishedItems"], [])

        # 4) positive_export
        r_pos_exp = await self._trial(pid, [build, exp], "w143_pos_exp")
        self.assertEqual(r_pos_exp["status"], "completed")
        self.assertEqual(r_pos_exp["operationReceipt"]["hostVerification"]["unfinishedItems"], [])

        # 5) positive_unlisted
        r_pos_un = await self._trial(pid, [build, _call("web.export")], "w143_pos_unlisted")
        self.assertEqual(r_pos_un["status"], "completed")
        self.assertEqual(r_pos_un["operationReceipt"]["hostVerification"]["unfinishedItems"], [])

        # 6) damaged_export
        r_dmg = await self._trial(pid, [build, exp], "w143_damaged", finish=_damage)
        self.assertEqual(r_dmg["status"], "partial")
        self.assertTrue(r_dmg["operationReceipt"]["hostVerification"]["unfinishedItems"])

        # 7) deleted_export_no_goals
        r_del_ng = await self._trial(pid, [build, _call("web.export")], "w143_del_no_goals", finish=_remove)
        self.assertEqual(r_del_ng["status"], "partial")
        self.assertTrue(r_del_ng["operationReceipt"]["hostVerification"]["unfinishedItems"])

        # 8) deleted_export_explicit
        r_del_ex = await self._trial(pid, [build, exp], "w143_del_explicit", finish=_remove)
        self.assertEqual(r_del_ex["status"], "partial")
        self.assertTrue(r_del_ex["operationReceipt"]["hostVerification"]["unfinishedItems"])

        # 9) external_after_verify
        r_ext = await self._trial(
            pid,
            [build, {**verify, "goalId": "v", "goals": [_goal("v", "web.browser", "verify")]}],
            "w143_ext_verify",
            finish=_manual_break,
        )
        self.assertEqual(r_ext["status"], "partial")
        self.assertTrue(r_ext["operationReceipt"]["hostVerification"]["unfinishedItems"])

    async def test_descriptive_abstract_goals_and_midturn_external_edit_recovery(self) -> None:
        html = (
            '<!doctype html><link rel="icon" href="data:,">'
            '<output id="n">0</output><script>onkeydown=()=>n.value++</script>'
        )
        pid, root = self._setup_web_project(html)
        src = root / "index.html"

        # 1) Descriptive abstract goal explicitly bound via goalId succeeds (not forced into CSS selector)
        r_desc = await self._trial(
            pid,
            [
                {**_call("web.build"), "goals": [_goal("v_move", "player_movement", "verify")]},
                _call("web.verify", "v_move", inputKey="ArrowRight", expect={"selector": "#n", "op": "increase"}),
            ],
            "w143_desc_bound",
        )
        self.assertEqual(r_desc["status"], "completed")
        self.assertEqual(r_desc["goalCoverage"], "satisfied")

        # 2) Two descriptive goals with ONE unbound web.verify MUST NOT both pass
        r_two_desc = await self._trial(
            pid,
            [
                {**_call("web.build"), "goals": [_goal("v1", "movement", "verify"), _goal("v2", "shooting", "verify")]},
                _call("web.verify", inputKey="ArrowRight", expect={"selector": "#n", "op": "increase"}),
            ],
            "w143_two_desc_unbound",
        )
        self.assertEqual(r_two_desc["status"], "partial")

        # 3) Mid-turn external edit surfaces evidenceGaps in ledger; model autonomously re-verifies -> completed!
        seen_gap_in_ledger = []

        def _after_first_verify_edit_externally(p, _imgs):
            # External user edits index.html (keeping keyboard working, changing title)
            src.write_text(src.read_text(encoding="utf-8") + "\n<!-- external user edit -->\n", encoding="utf-8")
            return _obs("project.list")

        def _inspect_ledger_and_reverify(p, _imgs):
            gaps = (p.get("ledger") or {}).get("evidenceGaps") or []
            seen_gap_in_ledger.extend(gaps)
            return _call("web.verify", "v", inputKey="ArrowRight", expect={"selector": "#n", "op": "increase"})

        r_recover = await self._trial(
            pid,
            [
                {**_call("web.build"), "goals": [_goal("v", "web.browser", "verify")]},
                _call("web.verify", "v", inputKey="ArrowRight", expect={"selector": "#n", "op": "increase"}),
                _after_first_verify_edit_externally,
                _inspect_ledger_and_reverify,
            ],
            "w143_midturn_ext_recover",
        )
        self.assertTrue(any(g.get("code") in ("STALE_VERIFICATION", "STALE_EVIDENCE") for g in seen_gap_in_ledger))
        self.assertEqual(r_recover["status"], "completed")
        # External user edit was preserved, never overwritten
        self.assertIn("external user edit", src.read_text(encoding="utf-8"))

    async def test_a4_undo_receipt_consistency_sqlite_reload_partial_and_same_file_conflict(self) -> None:
        html = '<!doctype html><link rel="icon" href="data:,"><output id="n">0</output>'
        pid, root = self._setup_web_project(html)

        # Turn 1: create two files (a.js and b.js) so we can test partial undo -> full undo -> SQLite reload
        sid = self.db.create_session(pid)["id"]
        self._script(
            [
                core._create("a.js", "export const A = 1;\n", final=False),
                core._create("b.js", "export const B = 2;\n", final=False),
                core._finish("已创建两个文件", outcome="completed"),
            ]
        )
        r1 = await self.agent.run_turn(
            session_id=sid,
            user_text="创建两个文件",
            mode="agent",
            allow_studio=False,
            request_id="w143_undo_turn1",
        )
        self.assertEqual(r1["status"], "completed")
        self.assertTrue(r1["undoable"])
        self.assertTrue(r1["operationReceipt"]["hostVerification"]["undoable"])
        rid1 = r1["runId"]
        ops = self.agent.journal.list_recent_operations(sid, pid, limit=10)
        op_a = next(o for o in ops if o["target"] == "a.js")
        op_b = next(o for o in ops if o["target"] == "b.js")

        # Partial undo: undo only a.js via operation.undo -> check readback & partial undoable=True
        u_part = await self.agent.undo_turn(pid, sid, rid1, operation_id=op_a["operationId"], scope="operation")
        self.assertTrue(u_part["ok"])
        self.assertTrue(u_part["partialUndo"])
        self.assertTrue(u_part.get("restoredFiles"))
        self.assertEqual(u_part["restoredFiles"][0]["path"], "a.js")
        self.assertEqual(u_part["restoredFiles"][0]["restoredAction"], "deleted")

        # Check persisted SQLite messages & agent_runs after partial undo
        reloaded_db = StudioDB(self.data / "db.sqlite")
        msgs_part = reloaded_db.list_messages(sid)
        asst_part = [m for m in msgs_part if m["role"] == "assistant"][-1]
        self.assertTrue(asst_part["meta"]["undoable"])
        self.assertTrue(asst_part["meta"]["operationReceipt"]["hostVerification"]["currentUndoable"])

        # Perform full undo of remaining op_b -> ALL nested undoable flags MUST be False!
        u_full = await self.agent.undo_turn(pid, sid, rid1)
        self.assertTrue(u_full["ok"], u_full)

        # Reopen fresh SQLite connection and verify both agent_runs replay and messages table!
        fresh_db = StudioDB(self.data / "db.sqlite")
        msgs_after = fresh_db.list_messages(sid)
        asst_after = [m for m in msgs_after if m["role"] == "assistant"][-1]
        meta_after = asst_after["meta"]
        self.assertFalse(meta_after["undoable"])
        self.assertFalse(meta_after["operationReceipt"]["undoable"])
        self.assertFalse(meta_after["operationReceipt"]["hostVerification"]["undoable"])
        self.assertFalse(meta_after["operationReceipt"]["hostVerification"]["currentUndoable"])
        self.assertTrue(meta_after["operationReceipt"]["hostVerification"]["initialUndoable"])
        self.assertTrue(meta_after["operationReceipt"]["hostVerification"]["undone"])
        self.assertFalse(meta_after["workflow"]["undoable"])
        self.assertFalse(meta_after["workflow"]["hostVerification"]["undoable"])
        for rec in meta_after["operationReceipt"].get("recoveries") or []:
            if rec.get("kind") == "undo":
                self.assertFalse(rec["undoable"])
                self.assertTrue(rec["undone"])

        # Idempotent replay of rid1 also reports undoable=False everywhere
        replay = await self.agent.run_turn(
            session_id=sid,
            user_text="创建两个文件",
            mode="agent",
            allow_studio=False,
            request_id="w143_undo_turn1",
        )
        self.assertEqual(replay["status"], "undone")
        self.assertFalse(replay["undoable"])
        self.assertFalse(replay["operationReceipt"]["hostVerification"]["undoable"])

        # Dedicated turn: same-file manual edit conflict on c.js MUST refuse undo without overwriting user edit
        self._script(
            [
                core._create("c.js", "export const C = 3;\n", final=False),
                core._finish("已创建 c.js", outcome="completed"),
            ]
        )
        r_c = await self.agent.run_turn(
            session_id=sid,
            user_text="创建 c.js",
            mode="agent",
            allow_studio=False,
            request_id="w143_undo_conflict_turn",
        )
        self.assertEqual(r_c["status"], "completed")
        (root / "c.js").write_text("export const C = 999; // manual user edit\n", encoding="utf-8")
        u_conflict = await self.agent.undo_turn(pid, sid, r_c["runId"])
        self.assertFalse(u_conflict["ok"])
        self.assertIn("999", (root / "c.js").read_text(encoding="utf-8"))

    async def test_c1_telemetry_splits_build_verify_and_playable_honestly(self) -> None:
        html = (
            '<!doctype html><link rel="icon" href="data:,">'
            '<output id="n">0</output><script>onkeydown=()=>n.value++</script>'
        )
        pid, _ = self._setup_web_project(html)

        # Build-only turn: firstBuildSec set, firstInteractionVerifiedSec and firstPlayableSec MUST stay None!
        r_build = await self._trial(pid, [_call("web.build")], "w143_tel_build")
        ep_b = r_build["workflow"]["metrics"]["efficiencyProfile"]
        self.assertIsNotNone(ep_b["firstBuildSec"])
        self.assertIsNone(ep_b["firstInteractionVerifiedSec"])
        self.assertIsNone(ep_b["firstPlayableSec"])

        # Build + verify turn (no web.preview): firstInteractionVerifiedSec set, firstPlayableSec STILL None!
        r_ver = await self._trial(
            pid,
            [
                _call("web.build"),
                _call("web.verify", inputKey="ArrowRight", expect={"selector": "#n", "op": "increase"}),
            ],
            "w143_tel_verify",
        )
        ep_v = r_ver["workflow"]["metrics"]["efficiencyProfile"]
        self.assertIsNotNone(ep_v["firstBuildSec"])
        self.assertIsNotNone(ep_v["firstInteractionVerifiedSec"])
        self.assertIsNone(ep_v["firstPlayableSec"])

    async def test_empty_preview_server_without_client_never_counts_as_playable(self) -> None:
        from gas.agent.runtime.web import get_preview_manager
        pid, _ = self._setup_web_project("<!doctype html><title>Empty</title><body></body>")
        manager = get_preview_manager()
        try:
            r = await self._trial(pid, [_call("web.build"), _call("web.preview")], "ready_only")
            state = manager.status(project_id=pid)
            self.assertTrue(state["running"])
            self.assertFalse(state["pageConnected"])
            self.assertFalse(state["frameVisible"])
            metrics = r["workflow"]["metrics"]
            tel = metrics["turnTelemetry"]
            self.assertIn("previewServerReady", tel["eventsMs"])
            self.assertIsNone(metrics["efficiencyProfile"]["firstPlayableSec"])
            self.assertIsNone(tel["firstPlayableMs"])
            self.assertIsNone(tel["firstRenderMs"])
            self.assertNotIn("frameVisible", tel["eventsMs"])
            self.assertIsNotNone(tel["firstBuildMs"])
            self.assertIsNone(tel["firstWriteMs"])
        finally:
            manager.stop(project_id=pid)

    async def test_headless_verify_does_not_set_visible_user_frame(self) -> None:
        html = ('<!doctype html><link rel="icon" href="data:,">'
                '<output id="n">0</output><script>onkeydown=()=>n.value++</script>')
        pid, _ = self._setup_web_project(html)
        r = await self._trial(pid, [
            _call("web.verify", inputKey="ArrowRight", expect={"selector": "#n", "op": "increase"}),
        ], "isolated_only")
        m = r["workflow"]["metrics"]
        t = m["turnTelemetry"]
        self.assertIsNotNone(t["firstInteractionVerifiedMs"])
        self.assertIn("goalVerified", t["eventsMs"])
        self.assertIn("isolatedRenderVerified", t["eventsMs"])
        self.assertNotIn("frameVisible", t["eventsMs"])
        self.assertNotEqual(t["milestoneKind"], "preview")
        self.assertIsNone(t["firstPlayableMs"])
        self.assertIsNone(m["efficiencyProfile"]["firstPlayableSec"])
        self.assertIsNotNone(t["firstBuildMs"])
        self.assertIsNone(t["firstRenderMs"])
        self.assertIsNone(m["efficiencyProfile"]["firstRenderSec"])

    def test_visible_preview_pairs_only_with_current_verified_content(self) -> None:
        from gas.agent.runtime.loop import _record_user_preview
        from gas.agent.runtime.telemetry import TurnTelemetry
        t = TurnTelemetry(turn_id="live", project_id="p")
        frame = dict(ok=True, projectId="p", instanceKind="user_preview", pageConnected=True,
                     frameVisible=True, frameId="f", previewGeneration=7, artifactDigest="current")
        v = dict(ok=True, verifiedLevel="interaction_verified", artifactDigest="current")
        for change in (dict(projectId="other"), dict(reusedObservation=True), dict(frameVisible=False),
                       dict(instanceKind="isolated_verify"), dict(showingStalePreview=True), dict(frameId="")):
            _record_user_preview(t, dict(frame, **change), v)
        self.assertIsNone(t.summary()["firstRenderMs"])
        for evidence in (None, dict(v, stale=True), dict(v, artifactDigest="older"),
                         dict(v, ok=False), dict(v, verifiedLevel="render_verified")):
            _record_user_preview(t, frame, evidence)
            self.assertIsNone(t.summary()["firstPlayableMs"])
        self.assertIsNotNone(t.summary()["firstRenderMs"])
        _record_user_preview(t, frame, v)
        self.assertIsNotNone(t.summary()["firstPlayableMs"])

    def test_a3_atomic_zip_publish_and_integrity_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            initialize_web_project(root, project_id="p_zip")
            built = build_web_project(root, project_id="p_zip")
            self.assertTrue(built["ok"])
            exported = export_web_project(root, artifact_id=built["artifactId"], project_id="p_zip")
            self.assertTrue(exported["ok"])
            self.assertTrue(exported.get("zipSha256"))
            zpath = Path(exported["exportZipPath"])
            # No leftover .tmp files
            self.assertEqual(list(zpath.parent.glob("*.tmp")), [])
            ok, sha, err = verify_export_zip_integrity(zpath, expected_sha256=exported["zipSha256"])
            self.assertTrue(ok, err)
            self.assertEqual(sha, exported["zipSha256"])

            # Tamper with one entry inside ZIP -> integrity check rejects!
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr("index.html", "tampered")
            ok_bad, _, err_bad = verify_export_zip_integrity(zpath, expected_sha256=exported["zipSha256"])
            self.assertFalse(ok_bad)
            self.assertTrue(err_bad)

    async def test_wave1431_persistent_disk_issues_multi_pack_and_export_recovery(self) -> None:
        pid, root = self._setup_web_project()
        initialize_web_project(root, project_id=pid)
        src = root / "index.html"
        build = _call("web.build")

        def _edit(_p, _imgs):
            src.write_text(src.read_text(encoding="utf-8") + "\n<!-- manual edit -->", encoding="utf-8")
            return _obs("project.list")

        def _remove_all(_p, _imgs):
            for pack in (root / "exports").glob("*.zip"):
                pack.unlink()
            return _obs("project.list")

        def _damage_all(_p, _imgs):
            for pack in (root / "exports").glob("*.zip"):
                pack.write_bytes(b"corrupted zip bytes")
            return _obs("project.list")

        seen_gaps: list = []

        def _capture_gaps_and_done(p, _imgs):
            seen_gaps.append([(g.get("code"), g.get("target")) for g in (p.get("ledger") or {}).get("evidenceGaps", [])])
            return core._finish("全部完成", outcome="completed")

        # 1) build_then_edit + multiple read-only observations -> STALE_BUILD persists across reads!
        r_be = await self._trial(
            pid,
            [build, _edit, _obs("project.list"), _obs("project.list")],
            "w1431_build_then_edit",
            finish=_capture_gaps_and_done,
        )
        self.assertEqual(r_be["status"], "partial")
        self.assertIn(("STALE_BUILD", "web"), seen_gaps[-1])
        self.assertTrue(
            any(i.get("errorCode") == "STALE_BUILD" for i in r_be["operationReceipt"]["hostVerification"]["unfinishedItems"])
        )

        # 2) pinned historical export + external source edit -> still completed (exempt from source drift)
        aid1 = build_web_project(root, project_id=pid)["artifactId"]
        r_pin_edit = await self._trial(
            pid,
            [_call("web.export", artifactId=aid1), _edit],
            "w1431_pinned_edit",
            finish=_capture_gaps_and_done,
        )
        self.assertEqual(r_pin_edit["status"], "completed")

        # 3) pinned historical export + ZIP deleted + project.list -> EXPORT_CHANGED persists!
        r_pin_del = await self._trial(
            pid,
            [_call("web.export", artifactId=aid1), _remove_all],
            "w1431_pinned_del",
            finish=_capture_gaps_and_done,
        )
        self.assertEqual(r_pin_del["status"], "partial")
        self.assertIn(("EXPORT_CHANGED", "web.zip"), seen_gaps[-1])
        self.assertTrue(
            any(i.get("errorCode") == "EXPORT_CHANGED" for i in r_pin_del["operationReceipt"]["hostVerification"]["unfinishedItems"])
        )

        # 4) pinned historical export + ZIP deleted + explicit recovery re-export -> completed & new valid ZIP exists!
        r_pin_rec = await self._trial(
            pid,
            [_call("web.export", artifactId=aid1), _remove_all, _call("web.export", artifactId=aid1)],
            "w1431_pinned_reexport",
            finish=_capture_gaps_and_done,
        )
        self.assertEqual(r_pin_rec["status"], "completed")
        self.assertEqual(r_pin_rec["operationReceipt"]["hostVerification"]["unfinishedItems"], [])
        recovered_zips = list((root / "exports").glob(f"*{aid1}.zip"))
        self.assertEqual(len(recovered_zips), 1)
        self.assertTrue(verify_export_zip_integrity(recovered_zips[0])[0])

        # 5) Intact duplicate export MUST STILL be blocked by idempotency (not weakened!)
        r_dup = await self._trial(
            pid,
            [_call("web.export", artifactId=aid1), _call("web.export", artifactId=aid1)],
            "w1431_intact_dup_blocked",
        )
        self.assertEqual(r_dup["status"], "partial")
        self.assertIn("禁止重复提交", str(r_dup.get("error") or r_dup.get("reply") or ""))

        # 6) Damaged export -> rebuild & re-export clears issue cleanly
        r_dmg_fix = await self._trial(
            pid,
            [_call("web.export"), _damage_all, _call("web.build"), _call("web.export")],
            "w1431_damage_then_rebuild_export",
        )
        self.assertEqual(r_dmg_fix["status"], "completed")
        self.assertEqual(r_dmg_fix["operationReceipt"]["hostVerification"]["unfinishedItems"], [])

        # 7) Multi-pack in same turn: Pack A (aid1) + Pack B (aid2), delete Pack A while Pack B stays intact -> partial!
        src.write_text(src.read_text(encoding="utf-8") + "\n<!-- v2 -->", encoding="utf-8")
        aid2 = build_web_project(root, project_id=pid)["artifactId"]

        def _delete_only_aid1(_p, _imgs):
            for pack in (root / "exports").glob(f"*{aid1}.zip"):
                pack.unlink()
            return _obs("project.list")

        r_multi = await self._trial(
            pid,
            [_call("web.export", artifactId=aid1), _call("web.export", artifactId=aid2), _delete_only_aid1],
            "w1431_multi_pack_one_missing",
        )
        self.assertEqual(r_multi["status"], "partial")
        self.assertTrue(
            any(i.get("errorCode") == "EXPORT_CHANGED" for i in r_multi["operationReceipt"]["hostVerification"]["unfinishedItems"])
        )

    def test_b_qa_project_scope_guard_blocks_mismatch_with_zero_model_calls(self) -> None:
        # Shared QA scope guard used by both tests and real-model runner scripts.
        def _guard(expected_pid: str, expected_root: Path, expected_engine: str, session_id: str) -> None:
            from qa_scope_guard import assert_isolated_qa_project

            assert_isolated_qa_project(
                self.cfg,
                self.db,
                expected_project_id=expected_pid,
                expected_root=expected_root,
                expected_engine=expected_engine,
                session_id=session_id,
            )

        # 1) Polluted multi-project workspace MUST raise locally before any LLM call
        pid_web = self.cfg.add_project(str(self.root_b), "TargetWeb", "web")["activeProjectId"]
        sid = self.db.create_session(pid_web)["id"]
        with self.assertRaisesRegex(RuntimeError, "QA_SCOPE_POLLUTED"):
            _guard(pid_web, self.root_b, "web", sid)

        # Isolate config to a single valid Web project -> positive control MUST PASS!
        st = self.cfg.load()
        st["projects"] = [p for p in (st.get("projects") or []) if p.get("id") == pid_web]
        st["activeProjectId"] = pid_web
        self.cfg.save(st)
        _guard(pid_web, self.root_b, "web", sid)

        # 2) Wrong project ID -> blocked
        with self.assertRaisesRegex(RuntimeError, "QA_SCOPE_MISMATCH"):
            _guard("wrong_pid", self.root_b, "web", sid)

        # 3) Wrong root path -> blocked
        with self.assertRaisesRegex(RuntimeError, "QA_ROOT_MISMATCH"):
            _guard(pid_web, self.root, "web", sid)

        # 4) Wrong engine kind -> blocked
        with self.assertRaisesRegex(RuntimeError, "QA_ENGINE_MISMATCH"):
            _guard(pid_web, self.root_b, "roblox", sid)

        # 5) Wrong session binding -> blocked
        other_sid = self.db.create_session("other_project_id")["id"]
        with self.assertRaisesRegex(RuntimeError, "QA_SESSION_MISMATCH"):
            _guard(pid_web, self.root_b, "web", other_sid)

        # Verify zero Provider.ask calls occurred across all mismatch checks
        self.assertEqual(self.ask_mock.await_count, 0)


if __name__ == "__main__":
    unittest.main()
