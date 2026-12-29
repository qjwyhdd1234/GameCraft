"""Line-level CAS diagnostics and the sandbox callback/event contract."""
import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gas.agent.runtime import native_tool_schema, project, workspace_exec
from test_core_hardening_h1 import Capture, DONE, call
from test_r5_r7_main_chain_runtime import _make_agent


class PatchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.file = self.root / "main.txt"
        self.before = b"one\r\nsame\r\nthree\r\nsame\r\n"
        self.file.write_bytes(self.before)
        self.ctx = dict(projectId="p", sessionId="s", runId="r", root=self.root, dataDir=self.root / "data",
                        mode="agent", engineKind="web", context_ok=lambda: True)
        self.version = (await project.invoke(None, "project.read", {"path": "main.txt"}, self.ctx))["version"]
        self.seq = 0

    async def edit(self, **overrides):
        self.seq += 1
        args = dict(path="main.txt", baseVersion=self.version, oldText="same", newText="changed")
        return await project.invoke(None, "project.patch", {**args, **overrides}, dict(self.ctx, callId=str(self.seq)))

    async def test_disambiguate_second_match_replay_and_undo(self):
        ambiguous = await self.edit()
        self.assertFalse(ambiguous["ok"])
        self.assertIn("2: same", ambiguous["data"]["contextExcerpt"])
        out = await self.edit(startLine=4, endLine=4)
        self.assertTrue(out["verified"], out)
        self.assertEqual(self.file.read_bytes(), b"one\r\nsame\r\nthree\r\nchanged\r\n")
        record = json.loads((self.ctx["dataDir"] / ".project-ops" / out["undoToken"]).read_text())
        self.assertEqual(record["patchMeta"]["startOffset"], self.before.rfind(b"same"))
        self.seq -= 1
        replay = await self.edit(startLine=4, endLine=4)
        self.assertTrue(replay["replayed"])
        self.seq -= 1
        self.assertIn("Call ID", (await self.edit(startLine=2, endLine=2))["summary"])
        undo = await project.invoke(None, "project.undo", {"undoToken": out["undoToken"]}, dict(self.ctx, callId="u"))
        self.assertTrue(undo["verified"])
        self.assertEqual(self.file.read_bytes(), self.before)

    async def test_inclusive_multiline_anchors_and_crlf(self):
        drift = await self.edit(startLine=2, endLine=2, oldText="same\nthree")
        self.assertFalse(drift["ok"])
        self.assertIn("3: three", drift["data"]["contextExcerpt"])
        out = await self.edit(startLine=2, oldText="same\nthree\n", newText="two\nTHREE\n")
        self.assertTrue(out["ok"], out)
        self.assertEqual(self.file.read_bytes(), b"one\r\ntwo\r\nTHREE\r\nsame\r\n")

    async def test_anchor_miss_never_falls_back_to_global_match(self):
        for anchors in (dict(startLine=2, endLine=2), dict(startLine=5000), dict(endLine=5)):
            result = await self.edit(oldText="three", **anchors)
            self.assertEqual(result["code"], "PATCH_MISMATCH")
            self.assertIn("3: three", result["data"]["contextExcerpt"])
            self.assertFalse(result["mutated"])
        self.assertEqual(self.file.read_bytes(), self.before)

    async def test_manual_edit_blocks_stale_version_and_returns_bounded_snapshot(self):
        manual = ("manual\n" + "X" * 1200 + "\n") * 40
        self.file.write_text(manual)
        out = await self.edit(startLine=43, endLine=43, oldText="manual")
        self.assertEqual(out["code"], "VERSION_CONFLICT")
        excerpt = out["data"]["contextExcerpt"]
        self.assertLess(len(excerpt), 1800)
        self.assertLessEqual(len(excerpt.splitlines()), 7)
        self.assertIn("43: manual", excerpt)
        self.assertNotEqual(out["version"], self.version)
        self.assertEqual(self.file.read_text(), manual)

    async def test_anchors_are_positive_typed_and_require_base_version(self):
        for invalid in ({"startLine": True}, {"startLine": "2"}, {"startLine": 0}, {"endLine": None},
                        {"startLine": 3, "endLine": 2}, {"endLine": -1}, {"startLine": 2, "baseVersion": ""}):
            self.assertFalse((await self.edit(**invalid))["ok"])
        self.assertEqual(self.file.read_bytes(), self.before)
        schema = native_tool_schema._compact_schema_to_json_schema(project.SCHEMAS["project.patch"])
        self.assertEqual(set(schema["required"]), {"path", "oldText", "newText", "baseVersion"})
        for name in ("startLine", "endLine"):
            self.assertEqual(schema["properties"][name]["type"], "integer")

    async def test_missing_text_excerpt_reaches_model(self):
        agent, _, _, _, _, sid, _, root, _ = _make_agent(self.root)
        args = {"path": "notes.txt"}
        version = (await project.invoke(None, "project.read", args, dict(self.ctx, root=root)))["version"]
        adapter = Capture([[call("project.patch", **args, baseVersion=version, oldText="obsolete", newText="y")], DONE])
        await agent.run_turn(session_id=sid, user_text="测试", mode="agent", allow_studio=False,
                             tool_mode="native", provider_adapter=adapter)
        response = adapter.submitted_results[0]
        self.assertFalse(response.ok)
        self.assertEqual(response.data["contextExcerpt"], "1: hello world")
        self.assertEqual(response.data["version"], version)


class StreamingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.events = []
        self.ctx = dict(projectId="p", root=self.root, context_ok=lambda: True, emit=self.emit, callId="c")
        self.result = dict(exe="git", durationMs=10, exitCode=0, timedOut=False, readOnly=True)

    async def emit(self, ev):
        self.events.append(ev)

    async def execute(self, runner):
        with patch.object(workspace_exec, "run_sandboxed_command", runner):
            return await workspace_exec.invoke(None, "exec.run", {"argv": ["git", "status"]}, self.ctx)

    async def test_legacy_runner_unchanged(self):
        async def old(*, project_root, argv, rel_cwd, timeout_sec, read_only_mode):
            return self.result

        self.assertTrue((await self.execute(old))["ok"])
        self.assertFalse(self.events)

    async def test_live_output_before_exit_and_nonzero_receipt(self):
        seen = asyncio.Event()

        async def emit(event):
            self.events.append(event)
            seen.set()

        self.ctx["emit"] = emit

        async def stream(*, on_output_chunk, **kwargs):
            on_output_chunk("stdout", "中")
            await asyncio.wait_for(seen.wait(), 1)
            on_output_chunk("stderr", "err")
            return dict(self.result, exitCode=3)

        self.assertEqual((await self.execute(stream))["code"], "NONZERO_EXIT")
        self.assertEqual(self.events, [dict(type="exec_output", stream=s, chunk=t, toolCallId="c", command="git status")
                                       for s, t in [("stdout", "中"), ("stderr", "err")]])

    async def test_stream_budgets_and_cancellation(self):
        async def stream(*, on_output_chunk, **kwargs):
            on_output_chunk("internal", "forbidden")
            on_output_chunk("stdout", "a" * 100_000)
            return self.result

        self.assertTrue((await self.execute(stream))["ok"])
        self.assertEqual("".join(ev["chunk"] for ev in self.events), "a" * 16384)
        self.assertTrue(all(len(ev["chunk"]) <= 2048 for ev in self.events))
        self.events.clear()

        async def many(*, on_output_chunk, **kwargs):
            for _ in range(1000):
                on_output_chunk("stderr", "e")
            return self.result

        self.assertTrue((await self.execute(many))["ok"])
        self.assertEqual(len(self.events), 64)
        self.events.clear()
        self.ctx["_cancelEvent"] = asyncio.Event()
        self.ctx["_cancelEvent"].set()
        await self.execute(many)
        self.assertFalse(self.events)

    async def test_broken_sink_never_reexecutes_command(self):
        runs = []

        async def stream(*, on_output_chunk, **kwargs):
            runs.append(1)
            on_output_chunk("stderr", "problem")
            return self.result

        async def disconnect(ev):
            raise ConnectionError()

        self.ctx["emit"] = disconnect
        self.assertTrue((await self.execute(stream))["verified"])
        self.assertEqual(runs, [1])

    async def test_compat_stream_matches_timeline(self):
        from gas.agent.runtime import intake
        from test_batch29_usability_sprint import _SequenceClient

        agent, _, _, _, _, sid, _, _, _ = _make_agent(self.root)
        client = _SequenceClient([
            dict(kind="call", tool="exec.run", args=dict(argv=["git", "status"])),
            dict(kind="finish", message="完成。", outcome="answer")])
        resolve = intake.resolve

        async def stream(*, on_output_chunk, **kwargs):
            on_output_chunk("stdout", "ok")
            return self.result

        with patch.object(intake, "resolve", lambda a, r: (resolve(a, r)[0], client)), \
                patch.object(workspace_exec, "run_sandboxed_command", stream):
            await agent.run_turn(session_id=sid, user_text="测试", mode="agent", allow_studio=False, emit=self.emit)
        timeline = [e for e in self.events if e["type"] in ("tool_start", "exec_output", "tool_end")]
        self.assertEqual([e["type"] for e in timeline], ["tool_start", "exec_output", "tool_end"])
        self.assertEqual(timeline[1]["toolCallId"], timeline[0]["id"])
        self.assertEqual(timeline[1]["toolCallId"], timeline[2]["id"])

    @unittest.skipUnless(workspace_exec._streams_output(workspace_exec.run_sandboxed_command), "legacy runner")
    async def test_real_sandbox_command_correlates_native_tool_events(self):
        agent, _, _, _, _, sid, _, root, _ = _make_agent(self.root)
        (root / "data.json").write_text('{"score":42}')
        args = {"argv": [sys.executable, "-m", "json.tool", "data.json"]}
        adapter = Capture([[call("tools.load", domain="exec")],
                           [call("tools.call", "runner", tool="exec.run", argsJson=json.dumps(args))], DONE])
        await agent.run_turn(session_id=sid, user_text="测试", mode="agent", allow_studio=False,
                             tool_mode="native", provider_adapter=adapter, emit=self.emit)
        timeline = [event for event in self.events if event.get("type") == "exec_output"
                    or event.get("tool") == "exec.run" and event["type"] in ("tool_start", "tool_end")]
        self.assertTrue(adapter.submitted_results[-1].ok, adapter.submitted_results[-1])
        self.assertEqual(timeline[0]["type"], "tool_start")
        self.assertEqual(timeline[-1]["type"], "tool_end")
        self.assertEqual(timeline[0]["id"], timeline[-1]["id"])
        self.assertIn('"score": 42', "".join(ev["chunk"] for ev in timeline[1:-1]))
        for ev in timeline[1:-1]:
            self.assertEqual(ev["stream"], "stdout")
            self.assertEqual(ev["toolCallId"], timeline[0]["id"])
