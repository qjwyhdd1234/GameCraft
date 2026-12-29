"""Exercise real local outputs and host goal matching with scripted model decisions."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_r5_r7_main_chain_runtime import _make_agent, _ScriptedNativeAdapter
from test_sprite2d_p0_gates import _knight_spec


class AssetCompletion(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.agent, _, _, self.pid, _, self.sid, _, self.root, _ = _make_agent(Path(tmp.name))
        adapter = _ScriptedNativeAdapter([
            [dict(type="tool_call", callId="load", name="tools__load", args=dict(domain="sprite2d")),
             dict(type="completed")],
            [dict(type="tool_call", callId="make", name="tools__call",
                  args=dict(tool="sprite.render_spec", argsJson=json.dumps(_knight_spec()))), dict(type="completed")],
            [dict(type="text", text="ok"), dict(type="completed")],
        ])
        await self.agent.run_turn(session_id=self.sid, user_text="make", mode="agent", allow_studio=False,
                                  tool_mode="native", provider_adapter=adapter)
        self.asset = adapter.submitted_results[-1].data
        self.path = self.root / self.asset["previewPath"]

    async def act(self, tool, args, goals):
        replies = iter([dict(kind="call", tool=tool, args=args, goals=goals, goalId=goals[0]["id"]),
                        dict(kind="finish", outcome="completed", message="done")])

        async def decide(*a, **kw):
            return dict(ok=True, text=json.dumps(next(replies)), reported_model="codex-test")

        with patch("gas.agent.models.run_local_cli_turn", new=decide):
            result = await self.agent.run_turn(session_id=self.sid, user_text=goals[0]["id"],
                    mode="agent", allow_studio=False, provider_override="cli_codex", model_override="codex-test")
        return result["status"], result.get("hostSummary")

    async def test_edit(self):
        old = self.path.read_bytes()
        aid = self.asset["assetId"]
        state, reason = await self.act("sprite.render_spec",
            dict(assetId=aid, baseVersion=self.asset["versionId"], palette={"plume":"#ffd700"}),
            [dict(id="color", target=aid, effect="modify")])
        self.assertNotEqual(self.path.read_bytes(), old)
        self.assertEqual(state, "completed", reason)

    async def test_undo(self):
        op = self.agent.journal.list_recent_operations(self.sid, self.pid, undoable_only=True)[0]["operationId"]
        state, reason = await self.act("operation.undo", dict(scope="operation", operationId=op),
                                     [dict(id="restore", target=op, effect="undo")])
        self.assertFalse(self.path.exists())
        self.assertEqual(state, "completed", reason)

    async def test_verify_still_missing(self):
        aid = self.asset["assetId"]
        state, reason = await self.act("sprite.render_spec",
            dict(assetId=aid, baseVersion=self.asset["versionId"], palette={"plume":"#ffd700"}),
            [dict(id="color", target=aid, effect="modify"), dict(id="preview",target="web", effect="verify")])
        self.assertEqual(state, "partial", reason)
