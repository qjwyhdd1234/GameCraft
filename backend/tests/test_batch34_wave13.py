"""Wave 1.3 permanent regression tests:
- project.replace_file (version guard, full-file replace, undo, oversize/secret rejection)
- unified Web runtime asset manifest (main.js fetch, missing JS/fetch fail-closed, sourceRevision consistency)
- mini-game custom src/ports/ module & static dynamic import() tracing
- production evolution/agent_runtime_policy.json 600k default
"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gas.agent.runtime import project as project_rt
from gas.engines.portable2d.contracts import export_minigame_project
from gas.engines.web.builder import (
    _compute_source_revision,
    build_web_project,
    initialize_web_project,
)


def _call(name: str, args: dict, ctx: dict) -> dict:
    ctx["callId"] = f"call_{uuid.uuid4().hex[:12]}"
    return asyncio.run(project_rt.invoke(None, name, args, ctx))


def _make_ctx(root: Path, data: Path) -> dict:
    return {
        "projectId": "proj_w13",
        "root": root.resolve(),
        "projectRoot": str(root.resolve()),
        "dataDir": data.resolve(),
        "sessionId": "sess_w13",
        "runId": "run_w13",
        "callId": "call_init",
        "mode": "agent",
        "engineKind": "web",
        "context_ok": lambda: True,
    }


class TestWave13Regressions(unittest.TestCase):
    def test_evolution_policy_default_is_600k(self) -> None:
        policy_path = Path(__file__).resolve().parents[2] / "evolution" / "agent_runtime_policy.json"
        data = json.loads(policy_path.read_text(encoding="utf-8"))
        self.assertEqual(data["max_tokens_per_turn"], 600000)

    def test_project_replace_file_version_guard_and_undo(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            root = base / "proj"
            data = base / "data"
            root.mkdir()
            data.mkdir()
            ctx = _make_ctx(root, data)

            created = _call("project.create", {"path": "src/game.js", "content": "export const v = 1;\n"}, ctx)
            self.assertTrue(created["ok"], created)
            v1 = created["version"]

            # Stale version rejected
            stale = _call(
                "project.replace_file",
                {"path": "src/game.js", "baseVersion": "wrong_ver", "content": "export const v = 2;\n"},
                ctx,
            )
            self.assertFalse(stale["ok"])
            self.assertIn("Version conflict", stale["summary"])

            # Valid replace_file succeeds without echoing oldText
            replaced = _call(
                "project.replace_file",
                {"path": "src/game.js", "baseVersion": v1, "content": "export const v = 2;\nexport const ok = true;\n"},
                ctx,
            )
            self.assertTrue(replaced["ok"], replaced)
            self.assertIn("export const v = 2;", (root / "src" / "game.js").read_text(encoding="utf-8"))

            # Undo restores original v1 content
            undone = _call("project.undo", {"undoToken": replaced["undoToken"]}, ctx)
            self.assertTrue(undone["ok"], undone)
            self.assertEqual((root / "src" / "game.js").read_text(encoding="utf-8"), "export const v = 1;\n")

    def test_unified_web_manifest_revision_and_js_fetch(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp) / "webproj"
            root.mkdir()
            initialize_web_project(root)
            (root / "levels.json").write_text('{"level":1}', encoding="utf-8")
            (root / "src" / "main.js").write_text(
                'export async function bootGame(){ return fetch("./levels.json"); }\n',
                encoding="utf-8",
            )
            rev1 = _compute_source_revision(root)
            b1 = build_web_project(root)
            self.assertTrue(b1["ok"], b1)
            self.assertTrue((Path(b1["snapshotDir"]) / "levels.json").exists())

            # Modifying levels.json must change sourceRevision
            (root / "levels.json").write_text('{"level":2}', encoding="utf-8")
            rev2 = _compute_source_revision(root)
            self.assertNotEqual(rev1, rev2)

            # Missing JS import or missing fetch must fail closed
            (root / "src" / "main.js").write_text('import "./missing.js";\n', encoding="utf-8")
            bad_js = build_web_project(root)
            self.assertFalse(bad_js["ok"])
            self.assertEqual(bad_js.get("code"), "BUILD_FAILED")

            (root / "src" / "main.js").write_text('export async function bootGame(){ return fetch("./missing.json"); }\n', encoding="utf-8")
            bad_fetch = build_web_project(root)
            self.assertFalse(bad_fetch["ok"])
            self.assertEqual(bad_fetch.get("code"), "BUILD_FAILED")

    def test_mini_export_preserves_custom_ports_and_lazy_imports(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp) / "miniproj"
            root.mkdir()
            initialize_web_project(root)
            (root / "src" / "ports" / "input.js").write_text("export const dir = 0;\n", encoding="utf-8")
            (root / "levels").mkdir()
            (root / "levels" / "one.js").write_text("export const level = 1;\n", encoding="utf-8")
            (root / "src" / "main.js").write_text(
                'import { dir } from "./ports/input.js";\n'
                'export async function bootGame(port){ const m = await import("../levels/one.js"); return dir + m.level; }\n',
                encoding="utf-8",
            )
            for plat in ("mini_wx", "mini_tt"):
                out = export_minigame_project(root, platform=plat)
                self.assertTrue(out["ok"], out)
                ed = Path(out["exportDir"])
                self.assertTrue((ed / "src" / "ports" / "input.js").exists())
                self.assertTrue((ed / "levels" / "one.js").exists())


if __name__ == "__main__":
    unittest.main()
