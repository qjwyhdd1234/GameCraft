"""Wave 1.3.2 permanent regression tests covering Round 10 P1-01..P1-03 and P2-01."""

from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
import unittest
import uuid
from pathlib import Path

from gas.agent.runtime import loop, project


def _ctx(root: Path, data_dir: Path, *, engine_kind: str = "web") -> dict:
    return {
        "root": root.resolve(),
        "projectRoot": str(root.resolve()),
        "dataDir": data_dir.resolve(),
        "projectId": "proj_w132",
        "sessionId": "sess_w132",
        "runId": "run_w132",
        "callId": "call_init",
        "mode": "agent",
        "engineKind": engine_kind,
        "context_ok": lambda: True,
    }


def _call(name: str, args: dict, ctx: dict) -> dict:
    ctx["callId"] = f"call_{uuid.uuid4().hex[:12]}"
    return asyncio.run(project.invoke(None, name, args, ctx))


class TestWave132Round10(unittest.TestCase):
    def test_cross_volume_create_and_undo_remains_safe(self) -> None:
        """A project on E: must work with GameCraft data on C: or same volume."""
        root_parent = Path.cwd()
        data_parent = Path(tempfile.gettempdir())
        if os.path.splitdrive(str(root_parent))[0].lower() == os.path.splitdrive(str(data_parent))[0].lower():
            self.skipTest("test host exposes only one volume")
        root = Path(tempfile.mkdtemp(prefix="gc-r8-root-", dir=str(root_parent)))
        data_dir = Path(tempfile.mkdtemp(prefix="gc-r8-data-", dir=str(data_parent)))
        try:
            ctx = _ctx(root, data_dir)
            created = _call("project.create", {"path": "src/game.js", "content": "export const v = 1;\n"}, ctx)
            self.assertTrue(created["ok"], created)
            target = root / "src" / "game.js"
            self.assertTrue(target.is_file())
            undone = _call("project.undo", {"undoToken": created["undoToken"]}, ctx)
            self.assertTrue(undone["ok"], undone)
            self.assertFalse(target.exists())
        finally:
            shutil.rmtree(root, ignore_errors=True)
            shutil.rmtree(data_dir, ignore_errors=True)

    def test_timeout_after_verified_write_is_recoverable_partial(self) -> None:
        self.assertEqual(loop._timeout_delivery_state(timed_out=True, verified_write_count=1), ("partial", "partial", True))
        self.assertEqual(loop._timeout_delivery_state(timed_out=True, verified_write_count=0), ("timeout", "blocked", False))
        self.assertEqual(loop._timeout_delivery_state(timed_out=False, verified_write_count=1), ("error", "blocked", False))

    def test_p1_01_and_p1_02_parallel_delivery_json_retry_and_real_read_many_compaction(self) -> None:
        # 4 x 7000-char results (> 24k total) must all stay full on first delivery.
        four = [
            {"tool": "project.read", "ok": True, "path": f"f{i}.js", "content": chr(97 + i) * 7000, "eof": True}
            for i in range(4)
        ]
        compact_first, _ = loop._compact_prompt_payload({"results": four}, latest_batch_size=4)
        self.assertEqual([len(r.get("content", "")) for r in compact_first["results"]], [7000, 7000, 7000, 7000])

        # After one failed JSON decision appends a diagnostic, latest_batch_size=5 keeps all 4 reads + error.
        with_err = [*four, {"ok": False, "errorCode": "DECISION_JSON", "summary": "JSON 语法错误"}]
        compact_retry, _ = loop._compact_prompt_payload({"results": with_err}, latest_batch_size=5)
        self.assertEqual(len(compact_retry["results"]), 5)
        self.assertEqual([len(r.get("content", "")) for r in compact_retry["results"][:4]], [7000, 7000, 7000, 7000])
        self.assertEqual(compact_retry["results"][4]["errorCode"], "DECISION_JSON")

        # Real production project.read_many return dict compacts with top-level items preserved in itemsSummary.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "w"
            data_dir = Path(tmp) / "d"
            root.mkdir()
            data_dir.mkdir()
            for idx in range(4):
                (root / f"m{idx}.js").write_text(f"export const v{idx} = {idx};\n", encoding="utf-8")
            res = _call("project.read_many", {"paths": [f"m{i}.js" for i in range(4)]}, _ctx(root, data_dir))
            self.assertTrue(res["ok"])
            self.assertIn("items", res)
            compacted = loop._compact_result_entry({"tool": "project.read_many", **res})
            summary_items = compacted.get("data", {}).get("itemsSummary") or []
            self.assertEqual(len(summary_items), 4)
            self.assertEqual([it["path"] for it in summary_items], [f"m{i}.js" for i in range(4)])

    def test_p1_03_web_64k_profile_and_roblox_32k_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "web_p"
            data_dir = Path(tmp) / "data"
            root.mkdir()
            data_dir.mkdir()
            ctx = _ctx(root, data_dir, engine_kind="web")
            target = root / "game.js"
            target.write_text("// init\n", encoding="utf-8")

            # Read initial version.
            init_read = _call("project.read", {"path": "game.js"}, ctx)
            self.assertTrue(init_read["ok"])
            v0 = init_read["version"]

            # 39 KiB UTF-8 CJK replace_file succeeds on Web.
            body_39k = "// 太空飞船\n" + ("const 中文 = '陨石';\n" * 1625)
            self.assertGreater(len(body_39k.encode("utf-8")), 32768)
            self.assertLessEqual(len(body_39k.encode("utf-8")), 65536)
            rep = _call("project.replace_file", {"path": "game.js", "baseVersion": v0, "content": body_39k}, ctx)
            self.assertTrue(rep["ok"], rep)

            # Stale version conflict is still rejected.
            stale = _call("project.replace_file", {"path": "game.js", "baseVersion": v0, "content": "// x"}, ctx)
            self.assertFalse(stale["ok"])

            # 65,536 bytes exact create succeeds; 65,537 bytes fails with exact UTF-8 byte count.
            ok64 = _call("project.create", {"path": "exact64.js", "content": "a" * 65536}, ctx)
            self.assertTrue(ok64["ok"], ok64)
            over64 = _call("project.create", {"path": "over64.js", "content": "a" * 65537}, ctx)
            self.assertFalse(over64["ok"])
            self.assertIn("65537", over64.get("summary", ""))

            # Undo replace_file restores original content.
            undone = _call("project.undo", {"undoToken": rep["undoToken"]}, ctx)
            self.assertTrue(undone["ok"], undone)
            self.assertEqual(target.read_text(encoding="utf-8"), "// init\n")

            # Roblox profile remains strictly capped at 32,768 bytes.
            rb_ctx = _ctx(root, data_dir, engine_kind="roblox")
            rb_over = _call("project.create", {"path": "big.luau", "content": "x" * 32769}, rb_ctx)
            self.assertFalse(rb_over["ok"])
            self.assertIn("32768", rb_over.get("summary", ""))
            self.assertIn("32769", rb_over.get("summary", ""))


if __name__ == "__main__":
    unittest.main()
