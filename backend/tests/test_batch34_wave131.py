"""Wave 1.3.1 permanent regression tests covering Round 9 P1-01 through P1-04."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from gas.agent.runtime import evidence, loop, project
from gas.engines.web.builder import build_web_project
from gas.engines.web.preview import _detect_input_driven_delta, verify_web_preview


def _make_ctx(root: Path, data_dir: Path, *, project_id: str = "proj_w131", session_id: str = "sess_1", run_id: str = "run_1") -> dict:
    return {
        "root": root,
        "dataDir": data_dir,
        "projectId": project_id,
        "sessionId": session_id,
        "runId": run_id,
        "engineKind": "web",
        "context_ok": lambda: True,
    }


class TestWave131Round9(unittest.TestCase):
    def test_p1_01_deterministic_delta_and_invalid_args(self) -> None:
        # Passive drift between idle_before and idle_after is excluded.
        changed, keys = _detect_input_driven_delta(
            {"n": 1, "player": {"x": 400}},
            {"n": 2, "player": {"x": 400}},
            {"n": 3, "player": {"x": 400}},
        )
        self.assertFalse(changed)
        self.assertEqual(keys, [])

        # Real player.x movement is detected while passive drift n is ignored.
        changed2, keys2 = _detect_input_driven_delta(
            {"n": 1, "player": {"x": 400}},
            {"n": 2, "player": {"x": 400}},
            {"n": 3, "player": {"x": 310}},
        )
        self.assertTrue(changed2)
        self.assertEqual(keys2, ["player.x"])

        # Invalid holdMs or expect schema fails closed immediately.
        bad_hold = verify_web_preview(url="about:blank", hold_ms=10)
        self.assertFalse(bad_hold["ok"])
        self.assertEqual(bad_hold["code"], "INVALID_ARGUMENT")

        bad_expect = verify_web_preview(url="about:blank", expect={"path": "x", "op": "noop"})
        self.assertFalse(bad_expect["ok"])
        self.assertEqual(bad_expect["code"], "INVALID_ARGUMENT")

    def test_p1_02_evidence_registration_and_scope_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            data_dir = Path(tmp) / "data"
            root.mkdir()
            data_dir.mkdir()
            # Minimal valid PNG bytes (1x1)
            png_bytes = (
                b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
                b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
                b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
            )
            rec = evidence.save_screenshot_evidence(
                data_dir, "proj_a", "sess_a", "run_a", png_bytes, source="web.verify", label="art_1"
            )
            ev_id = rec["evidenceId"]

            # Same project & session can list and read.
            ctx_ok = _make_ctx(root, data_dir, project_id="proj_a", session_id="sess_a", run_id="run_a")
            listed = asyncio.run(evidence.invoke(None, "evidence.read", {"kind": "list"}, ctx_ok))
            self.assertTrue(listed["ok"])
            self.assertEqual(len(listed["data"]["evidence"]), 1)
            fetched = asyncio.run(evidence.invoke(None, "evidence.read", {"evidenceId": ev_id}, ctx_ok))
            self.assertTrue(fetched["ok"])
            self.assertEqual(fetched["data"]["evidenceId"], ev_id)

            # Different project is rejected.
            ctx_other_proj = _make_ctx(root, data_dir, project_id="proj_b", session_id="sess_a", run_id="run_a")
            denied_proj = asyncio.run(evidence.invoke(None, "evidence.read", {"evidenceId": ev_id}, ctx_other_proj))
            self.assertFalse(denied_proj["ok"])

            # Different session without rebind/summary is rejected.
            ctx_other_sess = _make_ctx(root, data_dir, project_id="proj_a", session_id="sess_b", run_id="run_b")
            denied_sess = asyncio.run(evidence.invoke(None, "evidence.read", {"evidenceId": ev_id}, ctx_other_sess))
            self.assertFalse(denied_sess["ok"])

    def test_p1_03_range_read_many_summarize_and_stale_cursor(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "web_proj"
            data_dir = Path(tmp) / "data"
            root.mkdir()
            data_dir.mkdir()
            ctx = _make_ctx(root, data_dir)

            # Single huge line with CJK + escaped quotes + end marker.
            payload = ("中文\"转义\\测试" * 1200) + "THE_END"
            (root / "big.js").write_text(payload, encoding="utf-8")

            # Paginate via project.read_range and verify summarize() NEVER double-truncates.
            chunks: list[str] = []
            cursor = None
            pages = 0
            while True:
                args = {"path": "big.js"} if cursor is None else {"path": "big.js", "cursor": cursor}
                res = asyncio.run(project.invoke(None, "project.read_range", args, ctx))
                self.assertTrue(res["ok"])
                summ = loop.summarize(res)
                self.assertNotIn("excerpt", summ, "summarize() must not double-truncate read_range")
                chunks.append(summ["content"])
                pages += 1
                if summ["eof"]:
                    self.assertIsNone(summ["nextCursor"])
                    break
                self.assertTrue(summ["truncated"])
                self.assertTrue(summ["nextCursor"])
                cursor = summ["nextCursor"]
                self.assertLess(pages, 10)
            self.assertGreater(pages, 1)
            self.assertEqual("".join(chunks), payload)

            # Stale cursor after file modification must be rejected.
            first_page = asyncio.run(project.invoke(None, "project.read_range", {"path": "big.js"}, ctx))
            stale_cursor = first_page["nextCursor"]
            self.assertTrue(stale_cursor)
            (root / "big.js").write_text(payload + "\n// edited", encoding="utf-8")
            stale_res = asyncio.run(project.invoke(None, "project.read_range", {"path": "big.js", "cursor": stale_cursor}, ctx))
            self.assertFalse(stale_res["ok"])

            # project.read_many across 3 large files must stay under summarize()'s 12k cap and preserve nextCursor.
            f1 = "a" * 5000 + "_END1"
            f2 = "b" * 5000 + "_END2"
            f3 = "c" * 5000 + "_END3"
            (root / "f1.js").write_text(f1, encoding="utf-8")
            (root / "f2.js").write_text(f2, encoding="utf-8")
            (root / "f3.js").write_text(f3, encoding="utf-8")

            many = asyncio.run(project.invoke(None, "project.read_many", {"paths": ["f1.js", "f2.js", "f3.js"]}, ctx))
            self.assertTrue(many["ok"])
            many_summ = loop.summarize(many)
            self.assertNotIn("excerpt", many_summ, "summarize() must not double-truncate read_many")
            self.assertLessEqual(len(json.dumps(many_summ, ensure_ascii=False)), 12000)

            # Reconstruct f2.js using its nextCursor from read_many.
            item_f2 = next(it for it in many_summ["items"] if it["path"] == "f2.js")
            self.assertTrue(item_f2["ok"])
            if not item_f2["eof"]:
                rest = asyncio.run(
                    project.invoke(None, "project.read_range", {"path": "f2.js", "cursor": item_f2["nextCursor"]}, ctx)
                )
                self.assertTrue(rest["ok"])
                self.assertEqual(item_f2["content"] + rest["content"], f2)

            # _compact_result_entry preserves itemsSummary for real production read_many output (top-level items).
            compacted = loop._compact_result_entry({"tool": "project.read_many", **many_summ})
            self.assertTrue(compacted.get("compacted"))
            self.assertIn("itemsSummary", compacted.get("data", {}))
            self.assertEqual(len(compacted["data"]["itemsSummary"]), 3)

    def test_p1_04_web_static_url_strictness(self) -> None:
        cases = [
            # (files_to_create, main_js, should_pass)
            ({"src/levels.json": "{}"}, 'fetch("./levels.json");\n', False),
            ({"levels.json": "{}"}, 'fetch("./levels.json");\n', True),
            ({"levels.json": "{}"}, 'const u = new URL("./levels.json", import.meta.url);\n', False),
            ({"src/levels.json": "{}"}, 'const u = new URL("./levels.json", import.meta.url);\n', True),
            ({"src/helpers.js": "export const k = 1;\n"}, 'import "./helpers";\n', False),
            ({"src/helpers.js": "export const k = 1;\n"}, 'import "./helpers.js";\n', True),
        ]
        for extra_files, main_js, should_pass in cases:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp) / "site"
                (root / "src").mkdir(parents=True)
                (root / "index.html").write_text(
                    '<!doctype html><html><body><canvas id="c"></canvas><script type="module" src="./src/main.js"></script></body></html>',
                    encoding="utf-8",
                )
                for rel, text in extra_files.items():
                    p = root / rel
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(text, encoding="utf-8")
                (root / "src" / "main.js").write_text(main_js, encoding="utf-8")
                res = build_web_project(root, project_id="p_static")
                self.assertEqual(bool(res.get("ok")), should_pass, f"Case failed for {main_js!r} with {extra_files}: {res}")


if __name__ == "__main__":
    unittest.main()
