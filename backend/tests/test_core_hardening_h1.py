"""Native provider boundary, real transaction journal and isolated projects."""
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from gas.agent.runtime import evidence, intake
from gas.agent.runtime.native_loop import _collect_native_attachments
from test_r5_r7_main_chain_runtime import _ScriptedNativeAdapter, _make_agent


def call(name, cid="a", **args):
    return dict(type="tool_call", callId=cid, name=name, args=args)


DONE = [{"type": "text", "text": "完成。"}]


class Capture(_ScriptedNativeAdapter):
    def __init__(self, scripts):
        super().__init__(scripts)
        self.requests = []

    async def run_turn(self, session, request):
        self.requests.append((session.handle_id, request))
        async for event in super().run_turn(session, request):
            yield event


class NativeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.agent, _, self.db, self.pid, _, self.sid, _, self.root, _ = _make_agent(self.tmp)

    async def turn(self, adapter, **kwargs):
        return await self.agent.run_turn(session_id=self.sid, user_text="原话", mode="agent",
                                         allow_studio=False, tool_mode="native",
                                         provider_adapter=adapter, **kwargs)

    def test_visual_limits_integrity_and_scope(self):
        folder = self.tmp / "evidence"
        folder.mkdir()
        files = []
        for i in range(6):
            p = folder / f"{i}.png"
            p.write_bytes(bytes([i]))
            files.append({"path": p})
        big = folder / "big.png"
        with big.open("wb") as f:
            f.truncate(10 * 1024 * 1024 + 1)
        outside = self.tmp / "outside.png"
        outside.write_bytes(b"outside")
        ctx = dict(dataDir=self.tmp, _pendingVisualAttachments=[
            {"path": big, "bytes": 1}, {"path": outside}, {"path": files[4]["path"], "sha256": "bad"},
            files[0], *files])
        self.assertEqual([a["bytes_data"] for a in _collect_native_attachments(ctx)],
                         [bytes([i]) for i in range(4)])
        self.assertNotIn("_pendingVisualAttachments", ctx)
        ctx["_pendingVisualAttachments"] = files[:4]
        self.assertEqual(_collect_native_attachments(ctx), [])

    def test_text_only_provider(self):
        ctx = dict(providerCapabilities={"visionInput": False}, _pendingVisualAttachments=[{"path": "p.png"}])
        self.assertEqual(_collect_native_attachments(ctx), [])
        self.assertTrue(ctx["visualInputUnsupported"])
        self.assertNotIn("_pendingVisualAttachments", ctx)

    async def test_evidence_is_consumed_on_next_request_only(self):
        img = self.tmp / "data/evidence/p.png"
        img.parent.mkdir(exist_ok=True)
        img.write_bytes(b"pixels")
        adapter = Capture([[call("tools.load", domain="evidence")],
                           [call("tools.call", "b", tool="evidence.read", argsJson="{}")],
                           [call("tools.call", "c", tool="evidence.read", argsJson="{}")], DONE])
        raw = dict(ok=True, verified=True, data={}, _visualAttachment=dict(path=img, evidenceId="ev"))
        resolve = intake.resolve_model_binding

        def vision(*args, **kwargs):
            binding, caps = resolve(*args, **kwargs)
            return binding, replace(caps, vision_input=True)

        with patch.object(evidence, "invoke", return_value=raw), patch.object(intake, "resolve_model_binding", vision):
            await self.turn(adapter)
        self.assertEqual([len(r.attachments) for _, r in adapter.requests], [0, 0, 1, 0])
        self.assertEqual(adapter.requests[2][1].attachments[0]["bytes_data"], b"pixels")
        self.assertNotIn("pixels", str(self.agent.journal.events(adapter.requests[0][1].turn_id)))

    async def test_pause_resume_and_replay(self):
        args = dict(path="a.txt", content="original")
        first = Capture([[call("project.create", **args),
                          call("project.create", "b", path="b.txt", content="forbidden")], DONE])
        required = ["project.create"]
        paused = await self.turn(first, require_approval_tools=required, request_id="pause")
        self.assertEqual(paused["status"], "awaiting_approval")
        self.assertEqual(len(first.requests), 1)
        self.assertIsNone(paused["assistantMessage"])
        aid = paused["operationReceipt"]["pendingApproval"]["id"]
        self.assertEqual(paused["approvalContext"]["id"], aid)
        self.assertNotIn(aid, str(first.submitted_results))
        self.assertEqual((await self.turn(first, require_approval_tools=required, request_id="pause"))
                         ["approvalContext"], paused["approvalContext"])
        self.assertFalse((self.root / "a.txt").exists())
        self.assertFalse((self.root / "b.txt").exists())
        bad = Capture([[call("project.create", path="a.txt", content="different")], DONE])
        await self.turn(bad, require_approval_tools=required, approval_id=aid)
        self.assertFalse((self.root / "a.txt").exists())
        resume = Capture([[call("project.create", **args)], DONE])
        result = await self.turn(resume, require_approval_tools=required, approval_id=aid)
        self.assertTrue(result["mutated"])
        self.assertEqual((self.root / "a.txt").read_text(), "original")
        self.assertEqual(self.agent.journal.get_approval(aid)["state"], "consumed")

    async def test_retry_reopens_session_without_replaying_write(self):
        for _ in range(6):
            self.db.add_message(self.sid, "user", "old" * 500)
        adapter = Capture([[call("project.create", path="a.txt", content="once")],
                           [{"type": "error", "message": "maximum context length"}], DONE])
        result = await self.turn(adapter)
        self.assertEqual(len(adapter.submitted_results), 1)
        self.assertEqual(adapter.open_count, 2)
        key, retry = adapter.requests[2]
        self.assertNotEqual(adapter.requests[1][0], key)
        self.assertFalse(retry.continuation)
        self.assertEqual(retry.user_text, "原话")
        self.assertLess(len(json.dumps(retry.context_projection["recentHistory"])), 1000)
        self.assertIn("a.txt", str(retry.context_projection["dynamic"]["recovery"]))
        tel = result["workflow"]["metrics"]["turnTelemetry"]
        self.assertEqual((tel["compactionCount"], tel["sessionRebuildCount"], tel["providerCalls"]), (1, 1, 3))

    async def test_retry_is_bounded(self):
        adapter = Capture([[dict(type="error", code="SESSION_INVALID", message="lost")]])
        result = await self.turn(adapter)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual((adapter.open_count, len(adapter.requests)), (2, 2))

    async def test_engine_hint_only_from_structured_card(self):
        adapter = Capture([[call("user.ask", question="切换？", options="A\nB", suggestedEngine="roblox")]])
        result = await self.turn(adapter)
        self.assertEqual(result["workflow"]["suggestedEngine"], "roblox")

    async def test_token_budget_blocks_dispatch(self):
        policy = replace(self.agent.policy_store.load(), max_tokens_per_turn=1)
        adapter = Capture([[dict(type="usage", **{"in": 10}), call("project.create", path="x.txt", content="x")]])
        with patch.object(self.agent.policy_store, "load", return_value=policy):
            result = await self.turn(adapter)
        report = result["operationReceipt"]["budgetReport"]
        self.assertEqual(report["stopReason"], "token_budget")
        self.assertGreaterEqual(report["tokensUsed"], 10)
        self.assertFalse((self.root / "x.txt").exists())
