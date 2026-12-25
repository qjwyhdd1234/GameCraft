"""Wave 1.4.2 permanent regressions: delivery trustworthiness, staleness invalidation, and preview bridge causality."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

import test_runtime_core_architecture as core
from gas.agent.runtime import delivery
from gas.engines.web import initialize_web_project
from gas.engines.web.preview import (
    _PREVIEW_BRIDGE_JS,
    start_ephemeral_preview,
    verify_web_preview,
)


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


class TestWave142GoalEvidenceUnit(unittest.TestCase):
    """Unit tests for strict host-verified goal evidence & staleness rules."""

    def test_wrong_project_and_missing_zip_cannot_satisfy_export_goal(self) -> None:
        goals = [{"id": "exp", "target": "web.zip", "effect": "export"}]
        with tempfile.TemporaryDirectory() as tmp:
            real_zip = Path(tmp) / "ok.zip"
            real_zip.write_bytes(b"PK\x05\x06" + b"\x00" * 18)

            # Wrong projectId rejected
            cov_wrong_proj, unsat_proj = delivery.evaluate_goals(
                goals,
                goal_evidence=[
                    {
                        "callId": "c1",
                        "goalId": "exp",
                        "projectId": "other_proj",
                        "tool": "web.export",
                        "effect": "export",
                        "target": "web.zip",
                        "mutated": True,
                        "verified": True,
                        "exportZipPath": str(real_zip),
                        "stale": False,
                    }
                ],
                project_id="proj_a",
            )
            self.assertEqual(cov_wrong_proj, "incomplete")
            self.assertEqual(len(unsat_proj), 1)

            # Missing zip file on disk rejected
            cov_no_file, unsat_file = delivery.evaluate_goals(
                goals,
                goal_evidence=[
                    {
                        "callId": "c2",
                        "goalId": "exp",
                        "projectId": "proj_a",
                        "tool": "web.export",
                        "effect": "export",
                        "target": "web.zip",
                        "mutated": True,
                        "verified": True,
                        "exportZipPath": str(Path(tmp) / "does_not_exist.zip"),
                        "stale": False,
                    }
                ],
                project_id="proj_a",
            )
            self.assertEqual(cov_no_file, "incomplete")
            self.assertEqual(len(unsat_file), 1)

            # Valid project + real zip file succeeds
            cov_ok, unsat_ok = delivery.evaluate_goals(
                goals,
                goal_evidence=[
                    {
                        "callId": "c3",
                        "goalId": "exp",
                        "projectId": "proj_a",
                        "tool": "web.export",
                        "effect": "export",
                        "target": "web.zip",
                        "mutated": True,
                        "verified": True,
                        "exportZipPath": str(real_zip),
                        "stale": False,
                    }
                ],
                project_id="proj_a",
            )
            self.assertEqual(cov_ok, "satisfied")
            self.assertEqual(unsat_ok, [])

    def test_independent_file_goals_and_no_goal_chat(self) -> None:
        # Two independent concrete file goals succeed without requiring web.verify
        s_indep = delivery.summarize_turn(
            exit_kind="finish",
            outcome="completed",
            reply="两个文件均已修改完成",
            project_id="p1",
            goals=[
                {"id": "g1", "target": "src/a.js", "effect": "modify"},
                {"id": "g2", "target": "src/b.js", "effect": "modify"},
            ],
            verified_writes=[
                {"id": "c1", "tool": "project.patch", "target": "src/a.js", "effect": "modify", "goalId": "g1"},
                {"id": "c2", "tool": "project.patch", "target": "src/b.js", "effect": "modify", "goalId": "g2"},
            ],
        )
        self.assertEqual(s_indep["status"], "completed")
        self.assertEqual(s_indep["goalCoverage"], "satisfied")
        self.assertTrue(s_indep["ok"])

        # Pure Q&A without goals remains answered
        s_chat = delivery.summarize_turn(
            exit_kind="finish",
            outcome="answer",
            reply="当前工程包含 3 个脚本文件。",
            project_id="p1",
        )
        self.assertEqual(s_chat["status"], "answered")
        self.assertEqual(s_chat["goalCoverage"], "unlisted")
        self.assertTrue(s_chat["ok"])


class TestWave142OrchestratorDeliveryTrust(unittest.IsolatedAsyncioTestCase):
    """End-to-end orchestrator + real tool execution + real headless Chrome regressions."""

    def setUp(self) -> None:
        core.CoreArchitectureAcceptanceTests.setUp(self)

    def _script(self, items: list) -> None:
        core.CoreArchitectureAcceptanceTests._script(self, items)

    def _setup_web_project(self, html: str, extra: dict[str, str] | None = None) -> tuple[str, Path]:
        root = self.root_b
        pid = self.cfg.add_project(str(root), "Wave142QA", "web")["activeProjectId"]
        initialize_web_project(root, project_id=pid)
        (root / "index.html").write_text(html, encoding="utf8")
        for rel, content in (extra or {}).items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf8")
        return pid, root

    async def _run_scripted(
        self,
        pid: str,
        steps: list[dict],
        req_id: str,
        user_text: str = "执行任务",
    ) -> dict:
        sid = self.db.create_session(pid)["id"]
        self._script(steps)
        return await self.agent.run_turn(
            session_id=sid,
            user_text=user_text,
            mode="agent",
            allow_studio=False,
            request_id=req_id,
        )

    async def test_p0_01_missing_read_wrong_write_and_real_export(self) -> None:
        html = (
            '<!doctype html><link rel="icon" href="data:,"><output id="n">0</output>'
            '<script>onkeydown=()=>n.value++</script>'
        )
        pid, root = self._setup_web_project(html)
        goals = [
            {"id": "a", "target": "a.js", "effect": "create"},
            {"id": "b", "target": "web.zip", "effect": "export"},
        ]

        # 1) missing_export: only creates a.js, skips export -> partial + unfinishedItems lists b
        r_miss = await self._run_scripted(
            pid,
            [
                core._create("a.js", "export const x=1;\n", goals=goals, goal_id="a", final=False),
                core._finish("done", outcome="completed"),
            ],
            "w142_miss",
        )
        hv_miss = r_miss["operationReceipt"]["hostVerification"]
        self.assertEqual(r_miss["status"], "partial")
        self.assertEqual(r_miss["goalCoverage"], "incomplete")
        self.assertTrue(hv_miss["conflictWithModelReply"])
        self.assertEqual(len(list(root.rglob("*.zip"))), 0)
        self.assertTrue(
            any(it.get("goalId") == "b" and it.get("errorCode") == "GOAL_UNSATISFIED" for it in hv_miss["unfinishedItems"])
        )

        # 2) read_as_export: project.list tagged with goalId="b" MUST NOT satisfy export
        r_read = await self._run_scripted(
            pid,
            [
                core._create(
                    "b.js",
                    "export const x=1;\n",
                    goals=[{"id": "a", "target": "b.js", "effect": "create"}, goals[1]],
                    goal_id="a",
                    final=False,
                ),
                _obs("project.list", goal="b"),
                core._finish("done", outcome="completed"),
            ],
            "w142_read",
        )
        hv_read = r_read["operationReceipt"]["hostVerification"]
        self.assertEqual(r_read["status"], "partial")
        self.assertEqual(r_read["goalCoverage"], "incomplete")
        self.assertTrue(hv_read["conflictWithModelReply"])
        self.assertEqual(len(list(root.rglob("*.zip"))), 0)

        # 3) wrong_write: project.create("other.js") tagged with goalId="b" MUST NOT satisfy export
        r_wrong = await self._run_scripted(
            pid,
            [
                core._create("other.js", "export const y=2;\n", goals=[goals[1]], goal_id="b", final=False),
                core._finish("done", outcome="completed"),
            ],
            "w142_wrong",
        )
        hv_wrong = r_wrong["operationReceipt"]["hostVerification"]
        self.assertEqual(r_wrong["status"], "partial")
        self.assertEqual(r_wrong["goalCoverage"], "incomplete")
        self.assertTrue(hv_wrong["conflictWithModelReply"])
        self.assertEqual(len(list(root.rglob("*.zip"))), 0)

        # 4) real_export control: actual web.build + web.verify + web.export -> completed & satisfied
        r_ok = await self._run_scripted(
            pid,
            [
                core._create(
                    "c.js",
                    "export const z=3;\n",
                    goals=[{"id": "a", "target": "c.js", "effect": "create"}, goals[1]],
                    goal_id="a",
                    final=False,
                ),
                _call("web.build"),
                _call("web.verify", inputKey="ArrowRight", holdMs=120, expect={"selector": "#n", "op": "increase"}),
                _call("web.export", goal="b"),
                core._finish("done", outcome="completed"),
            ],
            "w142_ok",
        )
        hv_ok = r_ok["operationReceipt"]["hostVerification"]
        self.assertEqual(r_ok["status"], "completed")
        self.assertEqual(r_ok["goalCoverage"], "satisfied")
        self.assertFalse(hv_ok["conflictWithModelReply"])
        self.assertEqual(hv_ok["unfinishedItems"], [])
        self.assertEqual(len(list(root.rglob("*.zip"))), 1)

    async def test_p0_01_different_verify_targets_do_not_clear_each_other(self) -> None:
        html = (
            '<!doctype html><link rel="icon" href="data:,">'
            '<output id="n">0</output><output id="k">0</output>'
            '<script>onkeydown=()=>n.value++</script>'
        )
        pid, _ = self._setup_web_project(html)
        r_diff = await self._run_scripted(
            pid,
            [
                _call("web.build"),
                _call("web.verify", inputKey="ArrowRight", holdMs=120, expect={"selector": "#k", "op": "increase"}),
                _call("web.verify", inputKey="ArrowRight", holdMs=120, expect={"selector": "#n", "op": "increase"}),
                core._finish("done", outcome="completed"),
            ],
            "w142_diff",
        )
        self.assertEqual(r_diff["status"], "partial")
        self.assertGreaterEqual(r_diff["operationReceipt"]["hostVerification"]["blockingFailuresCount"], 1)

    async def test_p0_02_stale_verify_rejected_and_reverify_passes(self) -> None:
        html = (
            '<!doctype html><link rel="icon" href="data:,">'
            '<output id="n">0</output><script>onkeydown=()=>n.value++</script>'
        )
        pid, root = self._setup_web_project(html)
        goals = [
            {"id": "build", "target": "web", "effect": "build"},
            {"id": "verify", "target": "web.browser", "effect": "verify"},
        ]

        def _patch_break(p, _imgs):
            return _call(
                "project.patch",
                path="index.html",
                oldText="onkeydown=()=>n.value++",
                newText="/* broken */",
                baseVersion=p["results"][-1]["version"],
            )

        def _patch_fix(p, _imgs):
            return _call(
                "project.patch",
                path="index.html",
                oldText="n.value++",
                newText="n.value = Number(n.value) + 2",
                baseVersion=p["results"][-1]["version"],
            )

        # 1) Break after verify without re-verifying -> partial + STALE_EVIDENCE + conflict
        r_stale = await self._run_scripted(
            pid,
            [
                {**_call("web.build", goal="build"), "goals": goals},
                _call("web.verify", goal="verify", inputKey="ArrowRight", holdMs=120, expect={"selector": "#n", "op": "increase"}),
                _obs("project.read", path="index.html"),
                _patch_break,
                core._finish("已完成并验证", outcome="completed"),
            ],
            "w142_stale",
        )
        hv = r_stale["operationReceipt"]["hostVerification"]
        self.assertEqual(r_stale["status"], "partial")
        self.assertEqual(r_stale["goalCoverage"], "incomplete")
        self.assertTrue(hv["conflictWithModelReply"])
        self.assertTrue(any(it.get("errorCode") == "STALE_EVIDENCE" for it in hv["unfinishedItems"]))
        self.assertNotIn("onkeydown", (root / "index.html").read_text(encoding="utf8"))

        # Restore working index.html for next subcases
        (root / "index.html").write_text(html, encoding="utf8")

        # 2) Unlisted goals: verify then edit without re-verify -> STILL partial with STALE_VERIFICATION
        r_unlisted = await self._run_scripted(
            pid,
            [
                _call("web.build"),
                _call("web.verify", inputKey="ArrowRight", holdMs=120, expect={"selector": "#n", "op": "increase"}),
                _obs("project.read", path="index.html"),
                _patch_break,
                core._finish("done", outcome="completed"),
            ],
            "w142_unlisted",
        )
        hv_u = r_unlisted["operationReceipt"]["hostVerification"]
        self.assertEqual(r_unlisted["status"], "partial")
        self.assertTrue(hv_u["conflictWithModelReply"])
        self.assertTrue(any(it.get("errorCode") == "STALE_VERIFICATION" for it in hv_u["unfinishedItems"]))

        # Restore working index.html
        (root / "index.html").write_text(html, encoding="utf8")

        # 3) Repair after edit and re-verify -> completed & satisfied
        r_fixed = await self._run_scripted(
            pid,
            [
                {**_call("web.build", goal="build"), "goals": goals},
                _call("web.verify", goal="verify", inputKey="ArrowRight", holdMs=120, expect={"selector": "#n", "op": "increase"}),
                _obs("project.read", path="index.html"),
                _patch_fix,
                _call("web.build", goal="build"),
                _call("web.verify", goal="verify", inputKey="ArrowRight", holdMs=120, expect={"selector": "#n", "op": "increase"}),
                core._finish("已重建并重新验证", outcome="completed"),
            ],
            "w142_fixed",
        )
        hv_f = r_fixed["operationReceipt"]["hostVerification"]
        self.assertEqual(r_fixed["status"], "completed")
        self.assertEqual(r_fixed["goalCoverage"], "satisfied")
        self.assertFalse(hv_f["conflictWithModelReply"])
        self.assertEqual(hv_f["unfinishedItems"], [])

    async def test_p0_02_explicit_historical_artifact_export_remains_valid(self) -> None:
        html = '<!doctype html><link rel="icon" href="data:,"><output id="n">0</output>'
        pid, root = self._setup_web_project(html)
        from gas.engines.web.builder import build_web_project

        built = build_web_project(root, project_id=pid)
        art_id = str(built["artifactId"])
        goals = [
            {"id": "exp_old", "target": "web.zip", "effect": "export"},
            {"id": "note", "target": "notes.txt", "effect": "create"},
        ]
        res = await self._run_scripted(
            pid,
            [
                {**_call("web.export", goal="exp_old", artifactId=art_id), "goals": goals},
                core._create("notes.txt", "changelog\n", goal_id="note", final=False),
                core._finish("已导出指定历史快照并记录备注", outcome="completed"),
            ],
            "w142_hist_export",
        )
        self.assertEqual(res["status"], "completed")
        self.assertEqual(res["goalCoverage"], "satisfied")
        self.assertFalse(res["operationReceipt"]["hostVerification"]["conflictWithModelReply"])


class TestWave142PreviewBridgeAndCausalVerifier(unittest.TestCase):
    """Real Chrome & bridge contract regressions for P0-03 and P1-01."""

    def test_preview_bridge_contract_non_invasive_and_trusted_input_only(self) -> None:
        src = _PREVIEW_BRIDGE_JS.decode("utf-8")
        # P0-03: must sample via detached probeCanvas, never call c.getContext("2d") on game canvas
        self.assertIn('document.createElement("canvas")', src)
        self.assertNotIn('c.getContext("2d")', src)
        # P1-01 Scene A: synthetic input must be ignored
        self.assertGreaterEqual(src.count("if (!ev.isTrusted)"), 2)
        # P1-01 Scene B: continuous idle drift monitor and multi-input monotonic sequence
        self.assertIn("idleMonitorId", src)
        self.assertIn("sampleIdleDrift", src)
        self.assertIn("lastEmittedSeq", src)

    def test_backend_verifier_excludes_1100ms_timer_repeatedly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "index.html").write_text(
                '<!doctype html><link rel="icon" href="data:,">'
                '<output id="counter">0</output>'
                '<script>setInterval(()=>counter.value++,1100)</script>',
                encoding="utf8",
            )
            url, srv = start_ephemeral_preview(root)
            try:
                for i in range(2):
                    with self.subTest(run=i):
                        r = verify_web_preview(
                            url=url,
                            hold_ms=500,
                            expect={"selector": "#counter", "op": "increase"},
                        )
                        self.assertFalse(r["ok"], f"1.1s pure timer falsely passed on run {i}: {r}")
                        self.assertEqual(r["code"], "PASSIVE_DRIFT_EXCLUDED")
            finally:
                srv.shutdown()
                srv.server_close()

    def test_backend_verifier_preserves_delayed_webgl2_context(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "index.html").write_text(
                '<!doctype html><link rel="icon" href="data:,">'
                '<canvas id="c" width="200" height="120"></canvas>'
                '<output id="hostctx">clean</output>'
                '<output id="hits">0</output>'
                '<script>'
                'const cv=document.getElementById("c");'
                'const orig=cv.getContext.bind(cv);'
                'let gameCalling=false;'
                'cv.getContext=function(kind,...rest){'
                'if(!gameCalling){document.getElementById("hostctx").value="host_stole_"+kind;}'
                'return orig(kind,...rest);};'
                'setTimeout(()=>{gameCalling=true;orig("webgl2");gameCalling=false;},450);'
                'onkeydown=()=>{const h=document.getElementById("hits");h.value=String(Number(h.value)+1);};'
                '</script>',
                encoding="utf8",
            )
            url, srv = start_ephemeral_preview(root)
            try:
                r = verify_web_preview(
                    url=url,
                    hold_ms=200,
                    expect={"selector": "#hits", "op": "increase"},
                )
                self.assertTrue(r["ok"], f"delayed canvas page failed verify: {r}")
                self.assertEqual((r.get("afterDom") or {}).get("#hostctx"), "clean")
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
