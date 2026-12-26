"""Two same-line slices from real project.read_range, through the production prompt builder."""

import unittest

from tests import test_batch30_r22_controlled_undo as base


class ReadSlice(unittest.IsolatedAsyncioTestCase):
    setUp = base.Batch30R22ControlledUndoTests.setUp
    _script = base.Batch30R22ControlledUndoTests._script

    async def test_read(self):
        (self.root_a / "x.js").write_text("const alpha = 'important'; const beta = 'more';")
        self._script(
            [
                {
                    "kind": "observe",
                    "calls": [
                        {"tool": "project.read_range", "args": {"path": "x.js", "startLine": 1, "maxChars": n}}
                        for n in (30, 6)
                    ],
                },
                {"kind": "finish", "outcome": "answer", "message": "ok"},
            ]
        )
        r = await self.agent.run_turn(
            session_id=self.sid_a,
            user_text="查看 x.js 两个片段",
            mode="agent",
            allow_studio=False,
            request_id="read_two",
        )
        self.assertEqual(r["status"], "answered")
        slices = self.prompts[-1]["results"]
        self.assertEqual([len(s.get("content") or "") for s in slices], [30, 6])

    def test_version_and_content(self):
        from gas.agent.runtime.loop import _compact_results_list

        r = {
            "tool": "project.read_range",
            "path": "x.js",
            "ok": True,
            "version": "v1",
            "content": "abcdef",
            "startLine": 1,
            "endLine": 1,
        }
        for newer in [
            dict(r, version="v2"),
            dict(r, content="ab"),
            dict(r, content="xyzwuv"),
            dict(r, nextCursor="other"),
        ]:
            self.assertEqual(_compact_results_list([r, newer])[0].get("content"), r["content"])
        self.assertTrue(_compact_results_list([r, dict(r)])[0]["supersededByNewerRead"])
