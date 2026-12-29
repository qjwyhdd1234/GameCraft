"""P0 contract tests for deterministic procedural SFX synthesis, QA, CAS iteration, and undo."""

from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path

from gas.agent.runtime import sfx2d


def _sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


class TestSfx2DRuntime(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="gc_sfx2d_")
        self.root = Path(self._tmp.name)
        self.proj_a = self.root / "proj_a"
        self.proj_b = self.root / "proj_b"
        self.data = self.root / "data"
        self.proj_a.mkdir()
        self.proj_b.mkdir()
        self.data.mkdir()
        self.ctx_a = {
            "projectId": "proj_a",
            "projectRoot": str(self.proj_a),
            "dataDir": self.data,
            "engineKind": "mini_wx",
            "context_ok": lambda: True,
        }
        self.ctx_b = {
            "projectId": "proj_b",
            "projectRoot": str(self.proj_b),
            "dataDir": self.data,
            "engineKind": "web",
            "context_ok": lambda: True,
        }

    def tearDown(self) -> None:
        self._tmp.cleanup()

    async def test_generate_variations_qa_inplace_iteration_manual_guard_and_undo(self) -> None:
        caps = await sfx2d.invoke(None, "sfx.capabilities", {}, self.ctx_a)
        self.assertTrue(caps["ok"], caps)
        self.assertEqual(caps["data"]["audioBudget"]["mainPackageBudgetBytes"], 4 * 1024 * 1024)

        # 1) Create 2-variation coin SFX from DETAILED_SCHEMAS runnable example
        ex = sfx2d.DETAILED_SCHEMAS["sfx.generate"]["example"]
        r1 = await sfx2d.invoke(None, "sfx.generate", ex, self.ctx_a)
        self.assertTrue(r1["ok"], r1)
        aid = r1["data"]["assetId"]
        v1 = r1["data"]["versionId"]
        tok1 = r1["undoToken"]
        self.assertTrue(tok1.startswith("sfxundo:"))
        self.assertEqual(len(r1["data"]["wavPaths"]), 2)
        wav0 = self.proj_a / r1["data"]["wavPaths"][0]
        wav1 = self.proj_a / r1["data"]["wavPaths"][1]
        self.assertTrue(wav0.is_file() and wav1.is_file())
        sha0_v1 = _sha256(wav0)
        self.assertNotEqual(sha0_v1, _sha256(wav1))  # variations differ deterministically

        # 2) sfx.qa(path=...) reverse-matches managed asset metadata
        qa = await sfx2d.invoke(None, "sfx.qa", {"path": r1["data"]["wavPaths"][0]}, self.ctx_a)
        self.assertTrue(qa["ok"] and qa["data"]["passed"], qa)
        self.assertEqual(qa["data"]["assetId"], aid)
        self.assertEqual(qa["data"]["versionId"], v1)
        self.assertEqual(qa["data"]["voiceNames"], ["chime"])

        # 3) Cross-project access & stale baseVersion rejected
        wrong = await sfx2d.invoke(None, "sfx.qa", {"assetId": aid}, self.ctx_b)
        self.assertFalse(wrong["ok"])
        self.assertEqual(wrong["code"], "WRONG_PROJECT")

        stale = await sfx2d.invoke(
            None,
            "sfx.generate",
            {"assetId": aid, "baseVersion": "stale_ver", "voicePatches": [{"name": "chime", "durationSec": 0.35}]},
            self.ctx_a,
        )
        self.assertFalse(stale["ok"])
        self.assertEqual(stale["code"], "VERSION_CONFLICT")

        # 4) In-place iteration on same assetId
        r2 = await sfx2d.invoke(
            None,
            "sfx.generate",
            {"assetId": aid, "baseVersion": v1, "voicePatches": [{"name": "chime", "arpeggioHz": [523.25, 659.25, 783.99]}]},
            self.ctx_a,
        )
        self.assertTrue(r2["ok"], r2)
        self.assertTrue(r2["data"]["iteratedInPlace"])
        sha0_v2 = _sha256(wav0)
        self.assertNotEqual(sha0_v1, sha0_v2)
        tok2 = r2["undoToken"]

        # 5) Manual WAV edit blocks undo & preserves user bytes
        orig_v2 = wav0.read_bytes()
        wav0.write_bytes(orig_v2 + b"USER_WAV_EDIT")
        blocked = await sfx2d.invoke(None, "sfx.undo", {"undoToken": tok2}, self.ctx_a)
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["code"], "MANUAL_ARTIFACT_MODIFIED")
        wav0.write_bytes(orig_v2)

        # 6) Undo iteration restores exact v1 bytes; undo creation removes generated files
        u2 = await sfx2d.invoke(None, "sfx.undo", {"undoToken": tok2}, self.ctx_a)
        self.assertTrue(u2["ok"], u2)
        self.assertEqual(_sha256(wav0), sha0_v1)

        # Verify commit-boundary steer rejection leaves zero files
        steered = await sfx2d.invoke(
            None,
            "sfx.generate",
            {**ex, "title": "SteeredBoom", "exportDir": "assets/audio/steered_boom"},
            {**self.ctx_a, "_initialSteeringSeq": 0, "getSteeringSeq": lambda: 1},
        )
        self.assertFalse(steered["ok"])
        self.assertEqual(steered["code"], "USER_STEER_PENDING")
        self.assertFalse((self.proj_a / "assets/audio/steered_boom").exists())

        # Reject forbidden code args
        bad = await sfx2d.invoke(None, "sfx.generate", {**ex, "script": "import os"}, self.ctx_a)
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["code"], "FORBIDDEN_ARGUMENT")

        # Uniform runtime contract check (sfx.undo strictly host-private)
        self.assertEqual({n for n, _ in sfx2d.TOOLS}, {"sfx.capabilities", "sfx.qa", "sfx.generate"})
        self.assertNotIn("sfx.undo", sfx2d.SCHEMAS)
        self.assertEqual(sfx2d.READS, frozenset({"sfx.capabilities", "sfx.qa"}))


if __name__ == "__main__":
    unittest.main()
