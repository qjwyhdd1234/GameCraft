"""Reproduce the penultimate write and slow CLI shutdown without a network or a real project."""
import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from gas.agent import models
from gas.agent.diagnostics import analyze_turn_diagnostics
from gas.agent.runtime import loop, providers, web
from backend.tests.test_r5_r7_main_chain_runtime import _make_agent


class CliDeadlineDelivery(unittest.IsolatedAsyncioTestCase):
    def test_preserved_changes_after_timeout_are_not_a_crash(self):
        def classify(category):
            return analyze_turn_diagnostics({
                "status":"partial", "error":"wait", "metrics":{"turnTelemetry":{"errorCategory":category}}
            })[0]
        self.assertEqual(classify("PROVIDER_TIMEOUT")["code"], "turn_timeout")
        self.assertEqual(classify("PROVIDER_TIMEOUT")["severity"], "P1")
        self.assertEqual(classify("INTERNAL_ERROR")["code"], "turn_exception")

    async def simulate(self, *, terminal=15.2, exit_at=18.35, rc=0, late_error=False,
                       out_of_order=False, second_reply=False, idle_only=False, terminal_error=None, preceding_error=None):
        now = [0.0]
        events = []
        lines = [
            (2, {"type": "thread.started", "thread_id": "test"}),
            (15, {"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}}),
        ]
        if terminal is not None:
            lines.append((terminal, {"type": "turn.completed", "usage": {"input_tokens": 123}}))
        if out_of_order:
            lines[1], lines[2] = (15, lines[2][1]), (15.2, lines[1][1])
        if second_reply:
            lines.append((15.5, {"type": "item.completed", "item": {"type": "agent_message", "text": "second"}}))
        if terminal_error is not None:
            lines[1:] = [(3, {"type": "turn.failed", "error": {"message": terminal_error}})]
            if preceding_error:
                lines.insert(1, (2.5, {"type": "error", "message": preceding_error}))

        async def readline():
            if lines:
                now[0], event = lines.pop(0)
                return json.dumps(event).encode() + b"\n"
            now[0] = exit_at
            await asyncio.sleep(.01)  # stdout still open after the provider's terminal event
            if late_error and not getattr(proc, "sent_error", False):
                proc.sent_error = True
                return b'{"type":"error","message":"upstream failed"}\n'
            return b""

        async def capture(e):
            events.append(e)

        proc = SimpleNamespace(stdout=SimpleNamespace(readline=readline), stderr=None, stdin=None,
                               wait=AsyncMock(return_value=rc), returncode=rc)
        with (tempfile.TemporaryDirectory() as tmp,
              patch.object(models, "find_codex_bin", return_value="codex"),
              patch.object(models, "check_codex_login"),
              patch.object(models, "codex_exec_args", return_value=["codex", "exec", "-"]),
              patch.object(models.asyncio, "create_subprocess_exec", new=AsyncMock(return_value=proc)),
              patch.object(models, "time", SimpleNamespace(perf_counter=lambda: now[0], time=time.time))):
            result = await models.run_local_cli_turn("cli_codex", "hi", Path(tmp), engine_cfg={},
                model="gpt-test", effort="high", mode="ask", editor_only=True, timeout=17, emit=capture, idle_only=idle_only)
        return result, events

    async def test_progress_renews_idle_deadline_but_silence_does_not(self):
        # Text at t=15, terminal at t=25. Both gaps are under 17 seconds.
        ok,_ = await self.simulate(terminal=25,exit_at=25.1,idle_only=True)
        self.assertTrue(ok["ok"],ok)
        late,_ = await self.simulate(terminal=35,exit_at=35.1,idle_only=True)
        self.assertFalse(late["ok"])
        self.assertTrue(late["timed_out"])

    async def test_active_planner_drain_uses_idle_timeout_and_rejects_late_errors(self):
        r,_ = await self.simulate(terminal=15.2,exit_at=23,idle_only=True)
        self.assertTrue(r["ok"])
        for tweak in (dict(late_error=True), dict(rc=1), dict(exit_at=40), dict(second_reply=True)):
            r,_ = await self.simulate(**dict({"terminal":15.2, "exit_at":23, "idle_only":True},**tweak))
            self.assertFalse(r["ok"])

    async def test_terminal_in_time_allows_bounded_drain(self):
        result, events = await self.simulate()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["text"], "ok")
        self.assertEqual([e.get("code") for e in events if e.get("type") == "status"].count("connected"), 1)

    async def test_partial_late_error_bad_exit_or_stalled_pipe_never_succeed(self):
        for kwargs in ({"terminal": None}, {"terminal": 17.3}, {"rc": 1},
                       {"late_error": True}, {"exit_at": 21}, {"second_reply": True},
                       {"out_of_order": True, "exit_at": 16}):
            with self.subTest(kwargs=kwargs):
                result, _ = await self.simulate(**kwargs)
                self.assertFalse(result["ok"], result)
                if "rc" in kwargs or "late_error" in kwargs:
                    self.assertFalse(result.get("timed_out"))

    def test_planning_preview_never_opens_or_cleans_up_a_window(self):
        mgr = web.WebPreviewManager()
        with (patch.object(web, "_PREVIEW_MGR", mgr),
              patch.object(mgr, "_is_ext_window_alive", side_effect=AssertionError("window cleanup"))):
            self.assertFalse(web.preview_context("new-project")["running"])
            self.assertNotIn("new-project", mgr._states)

    async def test_preview_hint_only_projects_live_client_and_never_blocks(self):
        mgr = web.WebPreviewManager()
        mgr._sessions["p"] = SimpleNamespace(thread=SimpleNamespace(is_alive=lambda: True), artifact_digest="v1")
        mgr._generations["p"] = 2
        clients = mgr._state("p").clients
        clients["a"] = {"lastSeenAt": time.time(), "visible": True, "generation": 2,
                        "artifactDigest": "v1", "url": "private"}
        self.assertEqual(mgr.peek_availability(project_id="p"),
                         {"running": True, "pageConnected": True, "frameVisible": True})
        for change in ({"generation": 1}, {"artifactDigest": "v0"}, {"lastSeenAt": 0}):
            clients["a"] = {**clients["a"], "generation": 2, "artifactDigest": "v1", **change}
            self.assertEqual(mgr.peek_availability(project_id="p"),
                             {"running": True, "pageConnected": False, "frameVisible": False})
            self.assertIn("a", clients)
        with mgr._lock:
            hint = await asyncio.wait_for(asyncio.to_thread(mgr.peek_availability, project_id="p"), timeout=1)
            self.assertEqual(hint, {})

    async def test_empty_terminal_failure_keeps_previous_provider_reason(self):
        result, _ = await self.simulate(terminal_error="", preceding_error="out of credits private-marker")
        self.assertNotIn("private-marker", str(result))
        self.assertEqual(providers.PlanningFailure(result["error"], result).error_category, "PROVIDER_QUOTA")

    async def test_provider_rejection_does_not_wait_for_process_timeout_or_expose_details(self):
        for reason, category in (("Your workspace is out of credits", "PROVIDER_QUOTA"),
                                 ("429 too many requests", "PROVIDER_RATE_LIMIT")):
            with self.subTest(category=category):
                result, _ = await self.simulate(terminal_error=reason + " private-marker", exit_at=90)
                self.assertFalse(result["ok"])
                self.assertFalse(result.get("timed_out"))
                self.assertNotIn("private-marker", str(result))
                self.assertEqual(providers.PlanningFailure(result["error"], result).error_category, category)

    async def test_actual_cli_failure_envelopes_on_main_chain(self):
        for failure, category, expected in [
            ({"error": "Codex 额度用尽或请求受限，请检查用量后重试。"}, "PROVIDER_QUOTA", "额度"),
            ({"error": "CLI 执行超时", "timed_out": True, "ttft_sec": None,
              "first_transport_sec": 0.21, "duration_sec": 381.25}, "PROVIDER_TIMEOUT", "未收到模型正文"),
        ]:
            with self.subTest(category=category), tempfile.TemporaryDirectory() as folder:
                agent, _, _, _, _, sid, _, _, _ = _make_agent(Path(folder))
                cli = AsyncMock(return_value={"ok": False, **failure})
                with patch.object(models, "run_local_cli_turn", new=cli):
                    result = await agent.run_turn(session_id=sid, user_text="Test", provider_override="cli_codex",
                        model_override="gpt-test", allow_studio=False)
                self.assertEqual(cli.await_count, 1)
                self.assertEqual(result["status"], "blocked")
                self.assertFalse(result["undoable"])
                metrics = result["workflow"]["metrics"]
                self.assertEqual(metrics["turnTelemetry"]["errorCategory"], category)
                self.assertIn(expected, result["error"])
                findings = analyze_turn_diagnostics({"status": "blocked", "error": result["error"], "metrics": metrics})
                self.assertEqual(findings[0]["code"], "turn_timeout" if failure.get("timed_out") else "provider_quota")

    def test_verified_writes_preserve_tools_and_evidence(self):
        base = {"tools":{"project.read":"available"}, "ledger":{"verifiedWrites":[{"target":"a.js"}]},
                "results":[{"tool":"web.verify","ok":False,"errorCode":"BROWSER_UNAVAILABLE"}]}
        view, _ = loop._compact_prompt_payload(base)
        for key in base:
            self.assertEqual(view[key],base[key])

    def test_batch_and_single_read_fold_only_the_same_file_slice(self):
        read = {"tool": "project.read_range", "ok": True, "path": "x.js", "version": "v1",
                "content": "unique-slice", "startLine": 3, "endLine": 4, "eof": True}
        item = dict(read)
        item["revision"] = item.pop("version")
        item.pop("tool")
        other = dict(item, path="other.js", content="unrelated")
        batch = {"tool": "project.read_many", "ok": True, "items": [item, other]}
        for group in ([batch, read], [read, batch], [batch, dict(batch, items=[item])]):
            result = loop._compact_results_list(group)
            self.assertEqual(json.dumps(result).count("unique-slice"), 1)
            self.assertIn("unrelated", json.dumps(result))
            self.assertIn("supersededByNewerRead", json.dumps(result[0]))
        for change in ({"version": "v2"}, {"charOffset": 1}, {"nextCursor": "more"},
                       {"content": "different"}, {"startLine": 2}, {"ok": False}, {"eof": False}):
            older = loop._compact_results_list([batch, {**read, **change}])[0]
            self.assertEqual(older["items"][0]["content"], "unique-slice")
        self.assertEqual(batch["items"][0]["content"], "unique-slice")

    async def run_turn(self, last, *, failure=None, expect_fatal=False):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        agent, _, _, pid, _, sid, _, root, _ = _make_agent(Path(tmp.name))
        steps, statuses, errors = [], [], []

        async def sink(event):
            if event.get("type") == "status":
                statuses.append(event["text"])
            if event.get("type") == "model_error":
                errors.append(event)

        async def cli(_provider, prompt, *args, **kwargs):
            data = json.loads(prompt.splitlines()[-1])
            steps.append((data, kwargs["timeout"]))
            await kwargs["emit"]({"type": "status", "code": "connected"})
            if failure and len(steps) > 1:
                return {"ok": False, **failure}
            if len(steps)>2: return {"ok":True, "text":json.dumps({"kind":"finish","message":"done"})}
            reply = ({"kind":"call", "tool":"project.create", "args":{"path":"first.txt", "content":"first"}}
                     if len(steps) == 1 else last)
            await kwargs["emit"]({"type":"token", "delta":json.dumps(reply)})
            return {"ok":True, "text":json.dumps(reply)}

        with (patch.object(models, "run_local_cli_turn", new=cli), 
              patch.object(web._PREVIEW_MGR, "peek_availability", return_value={
                  "running":True, "pageConnected":False, "frameVisible":False,
              })):
            result = await agent.run_turn(session_id=sid, user_text="Make a file", provider_override="cli_codex",
                model_override="gpt-test", allow_studio=False, emit=sink)
        self.assertEqual((root/"first.txt").read_text(), "first", result.get("reply"))
        self.assertIn(len(steps), (2,3))
        self.assertEqual(bool(errors), expect_fatal, errors)
        return result, steps, statuses, root

    async def test_no_forced_receipt_after_verified_write(self):
        result, steps, statuses, _ = await self.run_turn({"kind":"finish", "message":"Saved."})
        self.assertNotIn("replyOnly", steps[1][0]["budget"])
        self.assertIn("project.create", steps[1][0]["tools"])
        self.assertGreaterEqual(steps[1][1], 39)
        self.assertTrue(steps[0][0]["webPreview"]["running"])
        self.assertTrue(any("已连接" in s for s in statuses))
        self.assertTrue(any("接收" in s for s in statuses))
        self.assertNotIn('"kind"', str(statuses))
        self.assertTrue(result["undoable"])

    async def test_provider_interruption_after_verified_write_is_partial_not_fatal(self):
        for failure, category in [
            ({"error": "Codex 额度不足，请检查当前账号或工作区的可用额度。"}, "PROVIDER_QUOTA"),
            ({"error": "Codex 请求过于频繁，请稍后重试。"}, "PROVIDER_RATE_LIMIT"),
            ({"error": "CLI 执行超时", "timed_out": True}, "PROVIDER_TIMEOUT"),
        ]:
            with self.subTest(category=category):
                result, _, statuses, _ = await self.run_turn(None, failure=failure)
                self.assertEqual(result["workflow"]["metrics"]["turnTelemetry"]["errorCategory"], category)
                self.assertEqual(result["status"], "partial")
                self.assertTrue(result["undoable"])
                self.assertFalse(result.get("reply"))
                self.assertIn("已核验 1 项写入", statuses[-1])

    async def test_unrelated_planning_failure_is_still_fatal(self):
        result, _, _, _ = await self.run_turn(None, failure={"error": "模型不一致"}, expect_fatal=True)
        # The unified delivery summary still records a partial mutation.
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["undoable"])

    async def test_reject_unauthorized_overwrite_after_verified_write(self):
        _, _, _, root = await self.run_turn({"kind":"call","tool":"project.create",
                                              "args":{"path":"notes.txt","content":"bad"}})
        self.assertEqual((root/"notes.txt").read_text(),"hello world")
