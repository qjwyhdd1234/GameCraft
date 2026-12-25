"""Wave 1.3.3 permanent regression tests covering Round 11 P1-02 (web.verify receipt compaction)."""

from __future__ import annotations

import unittest

from gas.agent.runtime import loop


class TestWave133Round11(unittest.TestCase):
    def test_p1_02_web_verify_compaction_keeps_targeted_scalar_receipt(self) -> None:
        entry = {
            "tool": "web.verify",
            "ok": True,
            "summary": "真实浏览器交互验证通过（interaction_verified）",
            "artifactId": "web_123",
            "artifactDigest": "sha256:abc",
            "evidenceId": "ev_123",
            "verifiedLevel": "interaction_verified",
            "changedKeys": ["player.x"],
            "inputKey": "ArrowLeft",
            "holdMs": 350,
            "expect": {"path": "player.x", "op": "decrease"},
            "beforeState": {"player": {"x": 400, "name": "huge" * 500}, "extra": 99},
            "heldState": {"player": {"x": 286.89}, "extra": 100},
            "afterState": {"player": {"x": 248.39}, "extra": 101},
        }
        out = loop._compact_result_entry(entry)
        self.assertTrue(out.get("compacted"))
        self.assertEqual(out["inputKey"], "ArrowLeft")
        self.assertEqual(out["holdMs"], 350)
        self.assertEqual(out["expect"], {"path": "player.x", "op": "decrease"})
        self.assertEqual(out["beforeState"], {"player.x": 400})
        self.assertEqual(out["heldState"], {"player.x": 286.89})
        self.assertEqual(out["afterState"], {"player.x": 248.39})

        # Non-scalar / string expect values are not copied into compacted history.
        text_entry = dict(entry, expect={"path": "player.name", "op": "change"})
        out_text = loop._compact_result_entry(text_entry)
        self.assertNotIn("beforeState", out_text)

        # Other tools are unaffected.
        other = loop._compact_result_entry({"tool": "project.read", "ok": True, "inputKey": "ArrowLeft", "holdMs": 350})
        self.assertNotIn("inputKey", other)
        self.assertNotIn("holdMs", other)


if __name__ == "__main__":
    unittest.main()
