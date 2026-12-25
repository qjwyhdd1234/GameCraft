"""Wave 1.2 permanent regression tests (Windows stream-json transport, file lifecycle/32KiB patch,
Web/Mini dependency integrity, same-turn memory invalidation, token budget)."""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gas.agent import models
from gas.agent.runtime import memory_tools, project as project_rt
from gas.agent.runtime_policy import AgentRuntimePolicy
from gas.engines.portable2d.contracts import export_minigame_project
from gas.engines.web.builder import build_web_project, initialize_web_project
from gas.memory import ProjectMemoryStore


def _call(mod, name: str, args: dict, ctx: dict) -> dict:
    ctx["callId"] = f"call_{uuid.uuid4().hex[:12]}"
    return asyncio.run(mod.invoke(None, name, args, ctx))


def _make_ctx(root: Path, data: Path, engine_kind: str = "web") -> dict:
    return {
        "projectId": "proj_w12",
        "root": root.resolve(),
        "projectRoot": str(root.resolve()),
        "dataDir": data.resolve(),
        "sessionId": "sess_w12",
        "runId": "run_w12",
        "callId": "call_init",
        "mode": "agent",
        "engineKind": engine_kind,
        "context_ok": lambda: True,
        "memoryEnabled": True,
        "memoryStore": ProjectMemoryStore(data / "memory.sqlite3"),
        "_sourceRevisionDirty": True,
        "miniEnabled": True,
        "miniExportEnabled": True,
    }


class TestWave12Regressions(unittest.TestCase):
    def test_runtime_policy_default_token_budget(self) -> None:
        pol = AgentRuntimePolicy().clamp()
        self.assertEqual(pol.max_tokens_per_turn, 600_000)

    def test_agy_windows_stream_json_guard_present(self) -> None:
        src = Path(models.__file__).read_text(encoding="utf-8")
        self.assertIn("--input-format", src)
        self.assertIn("stream-json", src)
        self.assertIn("48000", src)
        self.assertLessEqual(len(subprocess.list2cmdline(["hello"]).encode("utf-16-le")), 48000)
        self.assertGreater(len(subprocess.list2cmdline(["x" * 30000]).encode("utf-16-le")), 48000)

    def test_project_patch_32k_and_diagnostics(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            root = base / "proj"
            data = base / "data"
            root.mkdir()
            data.mkdir()
            ctx = _make_ctx(root, data, "web")

            created = _call(project_rt, "project.create", {"path": "src/game.js", "content": "export const v = 1;\n"}, ctx)
            self.assertTrue(created["ok"], created)
            ver = created["version"]

            # 16 KiB patch should now succeed (previously blocked at 8 KiB)
            big_js = "export const v = 2;\n// " + ("a" * 16000) + "\n"
            patched = _call(
                project_rt,
                "project.patch",
                {"path": "src/game.js", "baseVersion": ver, "oldText": "export const v = 1;\n", "newText": big_js},
                ctx,
            )
            self.assertTrue(patched["ok"], patched)
            ver2 = patched["version"]

            # Identical oldText/newText gives explicit diagnostic
            same = _call(
                project_rt,
                "project.patch",
                {"path": "src/game.js", "baseVersion": ver2, "oldText": "export const v = 2;", "newText": "export const v = 2;"},
                ctx,
            )
            self.assertFalse(same["ok"])
            self.assertIn("differ", same["summary"].lower())

            # >32 KiB gives explicit byte-limit diagnostic (not bare 'Invalid project tool arguments')
            too_big = _call(
                project_rt,
                "project.patch",
                {"path": "src/game.js", "baseVersion": ver2, "oldText": "export const v = 2;", "newText": "x" * 32000 + "中" * 400},
                ctx,
            )
            self.assertFalse(too_big["ok"])
            self.assertIn("limit", too_big["summary"].lower())

    def test_web_ext_lifecycle_and_no_orphan_dir(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            root = base / "proj"
            data = base / "data"
            root.mkdir()
            data.mkdir()
            ctx = _make_ctx(root, data, "web")

            # Rejected secret create must not create parent dir or leak secret
            secret_val = "sk-supersecret1234567890abcdef"
            bad = _call(project_rt, "project.create", {"path": "nested/bad.mjs", "content": f"const k = '{secret_val}';\n"}, ctx)
            self.assertFalse(bad["ok"])
            self.assertNotIn(secret_val, json.dumps(bad))
            self.assertFalse((root / "nested").exists())

            # Full lifecycle for .mjs
            c = _call(project_rt, "project.create", {"path": "src/helper.mjs", "content": "export const k = 1;\n"}, ctx)
            self.assertTrue(c["ok"], c)
            r = _call(project_rt, "project.read", {"path": "src/helper.mjs"}, ctx)
            self.assertTrue(r["ok"], r)
            p = _call(
                project_rt,
                "project.patch",
                {"path": "src/helper.mjs", "baseVersion": r["version"], "oldText": "k = 1", "newText": "k = 42"},
                ctx,
            )
            self.assertTrue(p["ok"], p)
            s = _call(project_rt, "project.search", {"query": "k = 42"}, ctx)
            self.assertTrue(s["ok"], s)
            self.assertGreaterEqual(len(s.get("matches") or []), 1)

    def test_web_builder_referenced_assets_and_ts_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp) / "webproj"
            root.mkdir()
            initialize_web_project(root)
            (root / "levels.json").write_text('{"stage":1}', encoding="utf-8")
            (root / "notes.json").write_text('{"internal":true}', encoding="utf-8")
            (root / "index.html").write_text(
                '<!doctype html><html><body><script>fetch("./levels.json")</script><script type="module" src="./src/main.js"></script></body></html>',
                encoding="utf-8",
            )
            res = build_web_project(root)
            self.assertTrue(res["ok"], res)
            dist = Path(res["snapshotDir"])
            self.assertTrue((dist / "levels.json").exists(), list(dist.rglob("*")))
            self.assertFalse((dist / "notes.json").exists())

            # Uncompiled .ts entry in index.html must fail closed
            (root / "index.html").write_text('<script type="module" src="./src/main.ts"></script>', encoding="utf-8")
            bad = build_web_project(root)
            self.assertFalse(bad["ok"])
            self.assertEqual(bad.get("code"), "BUILD_FAILED")

    def test_portable2d_transitive_js_export_and_missing_fail(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp) / "miniproj"
            root.mkdir()
            initialize_web_project(root)
            (root / "assets").mkdir()
            (root / "assets" / "stages.js").write_text("export const STAGES = [1, 2];\n", encoding="utf-8")
            (root / "src" / "game.js").write_text(
                "import { STAGES } from '../assets/stages.js';\nexport const count = STAGES.length;\n",
                encoding="utf-8",
            )
            out = export_minigame_project(root, platform="mini_wx")
            self.assertTrue(out["ok"], out)
            export_dir = Path(out["exportDir"])
            self.assertTrue((export_dir / "assets" / "stages.js").exists())

            # Missing relative import must fail closed
            (root / "src" / "game.js").write_text("import { X } from '../assets/missing.js';\n", encoding="utf-8")
            bad = export_minigame_project(root, platform="mini_wx")
            self.assertFalse(bad["ok"])

    def test_same_turn_memory_revision_invalidation(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            root = base / "proj"
            data = base / "data"
            root.mkdir()
            data.mkdir()
            (root / "src").mkdir()
            (root / "src" / "a.js").write_text("export const a = 1;\n", encoding="utf-8")
            ctx = _make_ctx(root, data, "web")
            _call(memory_tools, "memory.continuity", {}, ctx)
            rev0 = ctx["sourceRevision"]
            ctx["memoryStore"].remember(
                project_id="proj_w12",
                category="decision",
                title="Init",
                content="a=1",
                engine_kind="web",
                source_revision=rev0,
            )

            r = _call(project_rt, "project.read", {"path": "src/a.js"}, ctx)
            res = _call(
                project_rt,
                "project.patch",
                {"path": "src/a.js", "baseVersion": r["version"], "oldText": "a = 1", "newText": "a = 2"},
                ctx,
            )
            self.assertTrue(res["ok"], res)
            # Mark dirty as transactions.execute does after mutating tools
            ctx["_sourceRevisionDirty"] = True
            cont = _call(memory_tools, "memory.continuity", {}, ctx)
            self.assertTrue(cont["ok"], cont)
            self.assertGreater(int(cont.get("staleCount") or 0), 0, cont)


if __name__ == "__main__":
    unittest.main()
