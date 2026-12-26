"""Batch 3.4-4.0 Wave 0 Regression & Real Playable Web Game E2E Tests."""

from __future__ import annotations

import asyncio
from pathlib import Path
import shutil
import tempfile
import time
import unittest
import zipfile

from gas.agent.runtime import memory_tools, mini, tools, transactions, web
from gas.agent.runtime.g0_contracts import (
    ERROR_CODES,
    ScopeRef,
    make_error,
    make_receipt,
)
from gas.agent.runtime.telemetry import TurnTelemetry
from gas.engines.portable2d import (
    BROWSER_PORT_JS,
    PORTABLE_PORT_DTS,
    inspect_portable_compatibility,
)
from gas.memory import ProjectMemoryStore, summarize_project_continuity


class TestBatch34To40Wave0(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_path = Path(tempfile.mkdtemp(prefix="gc_wave0_"))

    def tearDown(self) -> None:
        web.get_preview_manager().stop_all()
        shutil.rmtree(self.tmp_path, ignore_errors=True)

    def test_g0_contracts_and_catalog_isolation(self) -> None:
        scope = ScopeRef(projectId="proj_web_1", engineKind="web", target="web", sourceRevision="rev1")
        receipt = make_receipt(
            operation_id="op_1",
            project_id="proj_web_1",
            source_revision="rev1",
            target="web",
            artifact_id="art_1",
            artifact_digest="dig_1",
            source_saved=True,
            build_passed=True,
            verified_level="browser",
        )
        self.assertEqual(receipt["verifiedLevel"], "browser")
        self.assertTrue(receipt["buildPassed"])

        err = make_error("SCOPE_CHANGED", "web.build", "scope mismatch", scope_ref=scope)
        self.assertFalse(err["ok"])
        self.assertEqual(err["code"], "SCOPE_CHANGED")
        self.assertEqual(err["scopeRef"]["projectId"], "proj_web_1")
        self.assertIn("PROBE_FAILED", ERROR_CODES)

        # Legacy Roblox context: web/mini/memory tools remain hidden by default
        legacy_ctx = {"mode": "agent", "allowStudio": True, "studioId": "stu_1"}
        legacy_names = {e["name"] for e in tools.catalog(legacy_ctx)}
        self.assertIn("scene.inspect", legacy_names)
        self.assertNotIn("web.build", legacy_names)
        self.assertNotIn("memory.query", legacy_names)
        self.assertNotIn("mini.check_portable", legacy_names)

        # Web engine context: web tools enabled, Roblox Studio tools excluded
        web_ctx = {
            "mode": "agent",
            "engineKind": "web",
            "allowStudio": True,
            "studioId": "stu_1",
            "memoryEnabled": True,
            "miniEnabled": True,
        }
        web_names = {e["name"] for e in tools.catalog(web_ctx)}
        self.assertIn("web.initialize", web_names)
        self.assertIn("web.build", web_names)
        self.assertIn("web.verify", web_names)
        self.assertIn("web.export", web_names)
        self.assertIn("memory.remember", web_names)
        self.assertIn("mini.check_portable", web_names)
        self.assertNotIn("scene.inspect", web_names)
        self.assertNotIn("playtest.control", web_names)

        # Web ask (read-only) mode: only read tools visible (web.verify is an active verify action)
        web_ask_ctx = {"mode": "ask", "engineKind": "web", "memoryEnabled": True, "miniEnabled": True}
        web_ask_names = {e["name"] for e in tools.catalog(web_ask_ctx)}
        self.assertIn("web.inspect", web_ask_names)
        self.assertIn("web.status", web_ask_names)
        self.assertNotIn("web.verify", web_ask_names)
        self.assertIn("memory.query", web_ask_names)
        self.assertIn("mini.check_portable", web_ask_names)
        self.assertNotIn("web.initialize", web_ask_names)
        self.assertNotIn("web.build", web_ask_names)
        self.assertNotIn("memory.remember", web_ask_names)

    def test_a1_turn_telemetry_overlap_and_invisible_cost(self) -> None:
        tel = TurnTelemetry(turn_id="turn_1", project_id="proj_1", enabled=True)
        t0 = time.perf_counter()
        tel.record_tool(tool="project.read", effect="read", started_at=t0, ended_at=t0 + 0.10, ok=True, batch_id="b1")
        tel.record_tool(tool="project.search", effect="read", started_at=t0 + 0.02, ended_at=t0 + 0.12, ok=True, batch_id="b1")
        tel.mark_first_useful()
        tel.record_provider(
            provider="gemini",
            model="gemini-3-pro",
            started_at=t0,
            ended_at=t0 + 0.25,
            prompt_tokens=1000,
            completion_tokens=200,
            cached_tokens=600,
            invisible_tokens=150,
        )
        tel.mark_completed()
        s = tel.summary()
        self.assertTrue(s["enabled"])
        self.assertEqual(s["toolCount"], 2)
        self.assertGreaterEqual(s["concurrencyOverlapMs"], 70.0)
        self.assertEqual(s["usage"]["promptTokens"], 1000)
        self.assertEqual(s["usage"]["cachedTokens"], 600)
        self.assertEqual(s["usage"]["invisibleTokens"], 150)
        self.assertTrue(s["usageKnown"])
        self.assertIsNotNone(s["firstUsefulMs"])

        # Unknown provider usage must stay None rather than fabricating 0
        tel_unknown = TurnTelemetry(turn_id="turn_u", project_id="proj_1", enabled=True)
        tel_unknown.record_provider(
            provider="gemini",
            model="gemini-3-pro",
            started_at=t0,
            ended_at=t0 + 0.1,
        )
        su = tel_unknown.summary()
        self.assertFalse(su["usageKnown"])
        self.assertEqual(su["usageUnknownCalls"], 1)
        self.assertIsNone(su["usage"]["promptTokens"])

    def test_m1_project_memory_isolation_and_continuity(self) -> None:
        db = self.tmp_path / "memory.sqlite3"
        store = ProjectMemoryStore(db)

        # Empty projectId must fail closed for all operations
        self.assertEqual(store.remember(project_id="", category="decision", title="X", content="Y")["code"], "SCOPE_CHANGED")
        self.assertEqual(store.query(project_id="")["code"], "SCOPE_CHANGED")
        self.assertEqual(store.forget(project_id="", memory_id="mem_x")["code"], "SCOPE_CHANGED")

        ra = store.remember(
            project_id="proj_A",
            engine_kind="web",
            category="decision",
            title="Use Canvas 2D",
            content="Keep zero-dependency PortablePort for mini-game portability.",
            source_revision="rev_1",
            tags=["web", "portable"],
        )
        rb = store.remember(
            project_id="proj_B",
            engine_kind="roblox",
            category="bug_fix",
            title="Fix Lighting Undo",
            content="Fail closed on missing snapshot keys.",
            source_revision="rev_b1",
        )
        self.assertTrue(ra["ok"] and rb["ok"])

        qa = store.query(project_id="proj_A", current_revision="rev_2")
        self.assertTrue(qa["ok"])
        self.assertEqual(qa["count"], 1)
        self.assertEqual(qa["items"][0]["title"], "Use Canvas 2D")
        self.assertTrue(qa["items"][0]["stale"])

        cross_write = store.remember(
            project_id="proj_A",
            category="decision",
            title="Hijack",
            content="Nope",
            memory_id=rb["memoryId"],
        )
        self.assertFalse(cross_write["ok"])
        self.assertEqual(cross_write["code"], "SCOPE_CHANGED")

        cross_forget = store.forget(project_id="proj_A", memory_id=rb["memoryId"])
        self.assertFalse(cross_forget["ok"])
        self.assertEqual(cross_forget["code"], "SCOPE_CHANGED")

        digest = summarize_project_continuity(store, project_id="proj_A", current_revision="rev_1")
        self.assertTrue(digest["ok"])
        self.assertEqual(digest["staleCount"], 0)
        self.assertIn("Use Canvas 2D", digest["keyDecisions"])

        ctx_a = {"projectId": "proj_A", "memoryStore": store, "sourceRevision": "rev_1", "engineKind": "web"}
        tool_res = asyncio.run(memory_tools.invoke(None, "memory.continuity", {}, ctx_a))
        self.assertTrue(tool_res["ok"])
        self.assertEqual(tool_res["data"]["memoryCount"], 1)

        fg = asyncio.run(memory_tools.invoke(None, "memory.forget", {"memoryId": ra["memoryId"]}, ctx_a))
        self.assertTrue(fg["ok"])
        self.assertEqual(store.query(project_id="proj_A")["count"], 0)

    def test_p1_portable2d_contract_and_blocker_scanner(self) -> None:
        self.assertIn("export interface PortablePort", PORTABLE_PORT_DTS)
        self.assertIn("export function createBrowserPort", BROWSER_PORT_JS)

        (self.tmp_path / "src" / "ports").mkdir(parents=True)
        (self.tmp_path / "src" / "ports" / "browserPort.js").write_text(BROWSER_PORT_JS, encoding="utf-8")
        (self.tmp_path / "src" / "game.js").write_text(
            "export function tick(port) { port.log('info', 'ok'); }\n",
            encoding="utf-8",
        )
        clean = inspect_portable_compatibility(self.tmp_path)
        self.assertTrue(clean["ok"])
        self.assertTrue(clean["portableReady"])
        self.assertEqual(clean["blockerCount"], 0)

        (self.tmp_path / "src" / "bad.js").write_text(
            "const el = document.querySelector('#x');\n"
            "window.localStorage.setItem('k', 'v');\n"
            "const u = 'https://unpkg.com/three';\n",
            encoding="utf-8",
        )
        bad = asyncio.run(mini.invoke(None, "mini.check_portable", {}, {"projectId": "p1", "projectRoot": str(self.tmp_path)}))
        self.assertTrue(bad["ok"])
        self.assertFalse(bad["data"]["portableReady"])
        rules = {b["rule"] for b in bad["data"]["blockers"]}
        self.assertIn("dom_query", rules)
        self.assertIn("local_storage_direct", rules)
        self.assertIn("external_cdn", rules)

    def test_w1_to_w6_playable_web_game_real_browser_e2e(self) -> None:
        proj_dir = self.tmp_path / "wave0_arcade"
        ctx = {
            "projectId": "wave0_arcade",
            "projectRoot": str(proj_dir),
            "root": str(proj_dir),
            "engineKind": "web",
            "webEnabled": True,
            "miniEnabled": True,
            "miniExportEnabled": True,
            "memoryEnabled": True,
        }

        init_res = asyncio.run(web.invoke(None, "web.initialize", {"title": "Wave0 Arcade"}, ctx))
        self.assertTrue(init_res["ok"])
        self.assertTrue(init_res["verified"])
        self.assertTrue(init_res["data"]["initialized"])
        self.assertTrue(init_res["data"]["hasPortablePort"])
        self.assertNotIn("state.score += 10", (proj_dir / "src" / "game.js").read_text(encoding="utf-8"))

        insp = asyncio.run(web.invoke(None, "web.inspect", {}, ctx))
        self.assertTrue(insp["ok"])
        self.assertEqual(insp["data"]["entry"], "index.html")

        # Author a real interactive Canvas 2D game via PortablePort (no default preset rules in init)
        playable_game_js = (
            "export function createGame(port) {\n"
            "  const canvas = port.getCanvas();\n"
            "  const ctx = canvas.getContext('2d');\n"
            "  const state = { x: 120, y: 120, score: 0, moves: 0 };\n"
            "  let running = true;\n"
            "  let rafId = 0;\n"
            "  function render() {\n"
            "    if (!ctx) return;\n"
            "    ctx.fillStyle = '#0f172a';\n"
            "    ctx.fillRect(0, 0, canvas.width, canvas.height);\n"
            "    ctx.fillStyle = '#38bdf8';\n"
            "    ctx.fillRect(state.x, state.y, 44, 44);\n"
            "  }\n"
            "  const unsub = port.onInput((ev) => {\n"
            "    if (ev.type === 'pointerdown' || ev.type === 'keydown') {\n"
            "      state.x += 18;\n"
            "      state.score += 10;\n"
            "      state.moves += 1;\n"
            "      render();\n"
            "    }\n"
            "  });\n"
            "  function step() {\n"
            "    if (!running) return;\n"
            "    render();\n"
            "    rafId = port.requestFrame(step);\n"
            "  }\n"
            "  render();\n"
            "  rafId = port.requestFrame(step);\n"
            "  return {\n"
            "    getState: () => ({ ...state, running }),\n"
            "    stop: () => {\n"
            "      running = false;\n"
            "      port.cancelFrame(rafId);\n"
            "      if (typeof unsub === 'function') unsub();\n"
            "    },\n"
            "  };\n"
            "}\n"
        )
        game_js = proj_dir / "src" / "game.js"
        game_js.write_text(playable_game_js, encoding="utf-8")

        # Inject intentional runtime bug -> real headless browser must catch it
        game_js.write_text(
            playable_game_js.replace(
                "export function createGame(port) {",
                "export function createGame(port) {\n  throw new Error('INTENTIONAL_WAVE0_BUG');",
            ),
            encoding="utf-8",
        )

        buggy_build = asyncio.run(web.invoke(None, "web.build", {}, ctx))
        self.assertTrue(buggy_build["ok"])
        buggy_id = buggy_build["data"]["artifactId"]
        buggy_verify = asyncio.run(web.invoke(None, "web.verify", {"artifactId": buggy_id}, ctx))
        self.assertFalse(buggy_verify["ok"])
        self.assertEqual(buggy_verify["data"]["code"], "PROBE_FAILED")
        self.assertEqual(buggy_verify["data"]["verifiedLevel"], "none")
        self.assertTrue(any("INTENTIONAL_WAVE0_BUG" in e for e in (buggy_verify["data"].get("jsErrors") or [])))

        # Fix bug -> rebuild -> preview -> real headless browser verify -> stop -> export ZIP
        game_js.write_text(playable_game_js, encoding="utf-8")
        good_build = asyncio.run(web.invoke(None, "web.build", {}, ctx))
        self.assertTrue(good_build["ok"])
        good_id = good_build["data"]["artifactId"]
        self.assertNotEqual(good_id, buggy_id)
        self.assertNotEqual(good_build["data"]["artifactDigest"], buggy_build["data"]["artifactDigest"])

        prev_start = asyncio.run(web.invoke(None, "web.preview", {"action": "start", "artifactId": good_id}, ctx))
        self.assertTrue(prev_start["ok"] and prev_start["data"]["running"])
        try:
            st = asyncio.run(web.invoke(None, "web.status", {}, ctx))
            self.assertTrue(st["ok"] and st["data"]["running"])

            good_verify = asyncio.run(web.invoke(None, "web.verify", {"artifactId": good_id}, ctx))
            self.assertTrue(good_verify["ok"], f"Real browser verify failed: {good_verify}")
            self.assertEqual(good_verify["data"]["verifiedLevel"], "interaction_verified")
            self.assertTrue(good_verify["data"]["canvasOk"])
            self.assertTrue(good_verify["data"]["canvasNonBlank"])
            self.assertTrue(good_verify["data"]["inputStateChanged"])
            self.assertGreater(
                (good_verify["data"]["afterState"] or {}).get("score", 0),
                (good_verify["data"]["beforeState"] or {}).get("score", 0),
            )
            self.assertTrue(good_verify["data"]["screenshotPath"] and Path(good_verify["data"]["screenshotPath"]).is_file())

            # Ephemeral verify must not disrupt the running user preview
            st_after = asyncio.run(web.invoke(None, "web.status", {}, ctx))
            self.assertTrue(st_after["ok"] and st_after["data"]["running"])
            self.assertEqual(st_after["data"]["url"], prev_start["data"]["url"])

            # Direct user preview request should appear in preview logs
            import urllib.request
            with urllib.request.urlopen(prev_start["data"]["url"], timeout=5) as resp:
                self.assertEqual(resp.status, 200)
            logs = asyncio.run(web.invoke(None, "web.logs", {"limit": 20}, ctx))
            self.assertTrue(logs["ok"])
            self.assertGreaterEqual(len(logs["data"]["logs"]), 1)
        finally:
            prev_stop = asyncio.run(web.invoke(None, "web.preview", {"action": "stop"}, ctx))
            self.assertTrue(prev_stop["ok"] and not prev_stop["data"]["running"])

        exp = asyncio.run(web.invoke(None, "web.export", {"artifactId": good_id}, ctx))
        self.assertTrue(exp["ok"])
        zip_path = Path(exp["data"]["exportZipPath"])
        self.assertTrue(zip_path.is_file() and exp["data"]["sizeBytes"] > 0)
        with zipfile.ZipFile(zip_path, "r") as zf:
            names = set(zf.namelist())
            self.assertIn("index.html", names)
            self.assertIn("src/game.js", names)
            self.assertIn("src/ports/browserPort.js", names)
            self.assertNotIn(".build_manifest.json", names)

        # Independent mini-game exports (WeChat + Douyin) from the same core src/game.js
        for target in ("mini_wx", "mini_tt"):
            mexp = asyncio.run(mini.invoke(None, "mini.export", {"platform": target}, ctx))
            self.assertTrue(mexp["ok"], f"{target} export failed: {mexp}")
            self.assertEqual(mexp["data"]["verifiedLevel"], "static_export")
            self.assertEqual(mexp["data"]["simulator"], "not_run")
            self.assertEqual(mexp["data"]["device"], "not_run")
            exp_dir = Path(mexp["data"]["exportDir"])
            self.assertTrue(exp_dir.is_dir())
            self.assertTrue((exp_dir / "game.json").is_file())
            self.assertTrue((exp_dir / "game.js").is_file())
            self.assertTrue((exp_dir / "src" / "game.js").is_file())


if __name__ == "__main__":
    unittest.main()
