"""Native model observations must honor mid-flight steering before finalization."""
import json
import tempfile
import unittest
from pathlib import Path

from test_r5_r7_main_chain_runtime import _make_agent, _ScriptedNativeAdapter


class SteeringTests(unittest.IsolatedAsyncioTestCase):
    async def test_newer_correction_supersedes_final_and_unexecuted_writes(self):
        for writing in (False, True):
            with self.subTest(writing=writing), tempfile.TemporaryDirectory() as td:
                agent, _, _, _, _, sid, _, root, _ = _make_agent(Path(td))
                first = {"type":"text", "text":"old answer"}
                if writing:
                    first = {"type":"tool_call", "callId":"oldcall", "name":"project.create",
                             "args":{"path":"old.txt","content":"do not create"}}
                pending = []
                class Steer(_ScriptedNativeAdapter):
                    async def run_turn(self, session, request):
                        pending.append(request)
                        async for ev in super().run_turn(session, request):
                            yield ev
                        if len(pending) == 1:
                            agent.steer_broker.push(sid, "new instruction")
                adapter = Steer([[first, {"type":"completed"}],
                                 [{"type":"text","text":"new answer"}, {"type":"completed"}]])
                output = await agent.run_turn(session_id=sid, user_text="first instruction",
                                              mode="agent", allow_studio=False, tool_mode="native",
                                              provider_adapter=adapter)
                self.assertFalse((root/"old.txt").exists())
                self.assertEqual(output["reply"], "new answer")
                self.assertEqual(len(pending), 2)
                self.assertIn("new instruction", json.dumps(pending[-1].context_projection))
                self.assertTrue(output["ok"])
                self.assertEqual(len(adapter.submitted_results), int(writing))
                if writing:
                    old = adapter.submitted_results[0]
                    self.assertEqual(old.call_id, "oldcall")
                    self.assertFalse(old.ok or old.mutated or old.verified)
                    self.assertEqual(old.error_code, "USER_STEER_PENDING")

    async def test_batch_rechecks_scope_and_steering_and_stops_after_uncertain_write(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from gas.agent.runtime.provider_contracts import ToolCallEnvelope, ToolResultEnvelope
        from gas.agent.runtime.tool_bridge import ToolBridge

        for case in ("scope", "steer", "unknown", "partial", "unverified"):
            with self.subTest(case=case):
                ctx = {"scopeEpoch":"a", "sessionId":"s"}
                seen = []
                agent = SimpleNamespace(steer_broker=SimpleNamespace(has_pending=lambda sid: case=="steer" and bool(seen)))
                bridge = ToolBridge()
                async def execute(agent, ctx, call, **kw):
                    seen.append(call.call_id)
                    if case == "scope":
                        ctx["scopeEpoch"] = "b"
                    read = call.name == "project.read"
                    return ToolResultEnvelope(call.call_id, read, read, not read,
                                              "completed" if read or case=="unverified" else case, "test")
                bridge.execute = AsyncMock(side_effect=execute)
                names = ["project.read" if case in ("scope","steer") else "project.patch", "project.create"]
                calls = [ToolCallEnvelope(str(i),None,name,{},"p","s","a") for i,name in enumerate(names)]
                results = await bridge.execute_batch(agent,ctx,calls)
                self.assertEqual(seen, ["0"])
                self.assertEqual([item.call_id for item in results], ["0","1"])
                self.assertFalse(results[1].ok or results[1].mutated)
