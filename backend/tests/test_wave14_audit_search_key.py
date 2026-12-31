"""Wave 1.4.1 permanent regression tests covering Groups A, B, and C:
- A1: Normalized keyboard protocol (Space / ' ' / Spacebar / unrelated key) with original + dispatched reporting
- A2: Causal no-input control + shifted probe eliminating slow passive timer false positives (DOM & state hook)
- A3: Delayed response, on-release handler, SVG cx/transform change, mixed hidden canvas + DOM, invalid/missing selector
- A4: Separate verificationAccounting (inputDispatched vs observedChange vs userGoalVerdict)
- B1: Single-file & directory project.search with structured errorCode/hint and strict security boundary
- B2: Evidence-backed exploratory project.search failure superseding (target-scoped, never clearing unrelated targets or required checks) + hostVerification conflict reporting
- B3/B4: Compact web.verify receipt preservation (selector/op/observedTarget/evidenceSource/domChangedKeys) & compact prompt tools + turn ledger
"""
from __future__ import annotations

import os
import time
from unittest.mock import patch
import tempfile
import unittest
from pathlib import Path

from gas.agent.runtime import delivery, loop, tools as rtools
from gas.agent.runtime.project import invoke as project_invoke
from gas.engines.web import preview
from gas.engines.web.preview import (
    WebPreviewManager,
    _normalize_cdp_key,
    start_ephemeral_preview,
    verify_web_preview,
)


class TestWave141SearchScopeAndErrors(unittest.IsolatedAsyncioTestCase):
    async def test_single_file_directory_and_structured_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "qa"
            folder = root / "src"
            folder.mkdir(parents=True)
            ctx = dict(engineKind="web", root=root, dataDir=root.parent / "data", context_ok=lambda: True)
            for f in ("one.js", "two.js"):
                (folder / f).write_text("const points = 1;\n// points\n", encoding="utf8")
            (folder / "image.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            secret_outside = root.parent / "outside.js"
            secret_outside.write_text("const points = 999;\n", encoding="utf8")
            link_path = folder / "linked.js"
            os.symlink(secret_outside, link_path)

            async def search(path: str, **kwargs):
                return await project_invoke(None, "project.search", dict(path=path, query="points", **kwargs), ctx)

            single = await search("src/one.js")
            self.assertTrue(single["ok"], single)
            self.assertEqual({x["path"] for x in single["matches"]}, {"src/one.js"})
            self.assertEqual(single["matches"], (await search("src", glob="one.js"))["matches"])
            self.assertEqual(len((await search("src"))["matches"]), 4)
            self.assertEqual((await search("src/one.js", glob="two.js"))["matches"], [])
            self.assertTrue((await search("src/one.js", maxResults=1))["truncated"])

            # Invalid / missing path returns structured errorCode & hint and NEVER widens to whole project
            missing = await search("src/missing.js")
            self.assertFalse(missing["ok"])
            self.assertEqual(missing.get("errorCode"), "NOT_FOUND")
            self.assertTrue(missing.get("hint"))
            self.assertNotIn("matches", missing)

            # Unsupported extension rejected cleanly
            unsupported = await search("src/image.png")
            self.assertFalse(unsupported["ok"])
            self.assertEqual(unsupported.get("errorCode"), "UNSUPPORTED_FILE")

            # Symlink rejected cleanly
            sym = await search("src/linked.js")
            self.assertFalse(sym["ok"])
            self.assertEqual(sym.get("errorCode"), "ACCESS_DENIED")

            # Context invalidated -> rejected
            ctx["context_ok"] = lambda: False
            self.assertFalse((await search("src/one.js"))["ok"])


class TestWave141LoopCompactionLedgerAndDelivery(unittest.TestCase):
    def test_compact_result_entry_preserves_dom_selector_and_observed_target(self) -> None:
        entry = {
            "tool": "web.verify",
            "ok": True,
            "summary": "ok",
            "artifactId": "build_1",
            "artifactDigest": "sha256:111",
            "sourceRevision": "rev_1",
            "verifiedLevel": "interaction_verified",
            "evidenceSource": "dom",
            "inputKey": " ",
            "requestedInputKey": "Space",
            "holdMs": 120,
            "expect": {"selector": "#counter", "op": "increase"},
            "observedTarget": {
                "kind": "dom",
                "target": "#counter",
                "op": "increase",
                "before": "0",
                "during": "1",
                "after": "1",
                "matched": True,
            },
            "domChangedKeys": ["#counter"],
            "changedKeys": ["dom:#counter"],
            "verificationAccounting": {
                "inputDispatched": True,
                "observedChange": True,
                "observedTargetMatched": True,
                "causalControlRan": False,
                "causalConfirmed": True,
                "userGoalVerdict": "requires_model_judgment",
            },
        }
        out = loop._compact_result_entry(entry)
        self.assertEqual(out["expect"], {"selector": "#counter", "op": "increase"})
        self.assertEqual(out["evidenceSource"], "dom")
        self.assertEqual(out["domChangedKeys"], ["#counter"])
        self.assertEqual(out["observedTarget"]["matched"], True)
        self.assertEqual(out["observedTarget"]["target"], "#counter")
        self.assertEqual(out["observedTarget"]["after"], "1")
        self.assertEqual(out["requestedInputKey"], "Space")
        self.assertEqual(out["verificationAccounting"]["causalConfirmed"], True)

    def test_exploratory_search_superseding_is_target_scoped(self) -> None:
        failures = [
            {"tool": "project.search", "target": "src/game.js", "queryText": "PLAYER_SPEED", "effect": "read", "queryKey": "k1"},
            {"tool": "project.search", "target": "src/other.js", "queryText": "ENEMY_HP", "effect": "read", "queryKey": "k2"},
            {"tool": "playtest.output", "target": "playtest", "effect": "read", "queryKey": "k3"},
        ]
        # Succeeding search matching src/game.js resolves ONLY src/game.js, NOT src/other.js or playtest.output
        remaining = loop._clear_resolved_read_failures(
            failures,
            "project.search",
            "src",
            query_key="k_parent",
            matched_paths={"src/game.js"},
            query_text="PLAYER_SPEED",
        )
        self.assertEqual([f["target"] for f in remaining], ["src/other.js", "playtest"])

        # Reading src/other.js marks ONLY src/other.js superseded, NEVER playtest.output
        loop._mark_superseded_read_failures(
            remaining,
            tool_name="project.read_range",
            op_target="src/other.js",
            is_write=False,
            call_id="obs_123",
        )
        self.assertTrue(remaining[0].get("superseded"))
        self.assertEqual(remaining[0].get("supersededByCallId"), "obs_123")
        self.assertFalse(remaining[1].get("superseded"))

    def test_compact_prompt_tools_excludes_roblox_editors_for_web_projects(self) -> None:
        web_ctx = {"mode": "agent", "engineKind": "web", "webEnabled": True, "allowStudio": False, "worker": False}
        reg = rtools.registry(web_ctx)
        # Phase 3 G09: local generic creation tools are shared across engines,
        # while Roblox Studio target tools remain strictly excluded from Web.
        self.assertIn("model.create", reg)
        self.assertIn("stage.edit", reg)
        self.assertIn("mesh.generate", reg)
        self.assertIn("material.patch", reg)
        self.assertNotIn("scene.patch", reg)
        self.assertNotIn("script.sync", reg)
        self.assertNotIn("playtest.control", reg)
        self.assertNotIn("vfx.attach", reg)
        self.assertIn("web.verify", reg)
        self.assertIn("project.search", reg)
        compact = rtools.compact_prompt_tools(reg)
        self.assertIn("expect?:", compact["web.verify"])
        self.assertIn("batches", compact["model.create"])
        # Keep the original catalog budget and measure deferred domain extensions separately.
        base = {
            k: v
            for k, v in compact.items()
            if not k.startswith(("sprite.", "mcp.", "progress.", "sfx.", "exec.", "archive."))
        }
        sprite_ext = {k: v for k, v in compact.items() if k.startswith("sprite.")}
        stage1_ext = {k: v for k, v in compact.items() if k.startswith(("mcp.", "progress.", "sfx.", "exec."))}
        from gas.agent.runtime.native_tool_schema import build_catalog_tool_definitions
        self.assertLessEqual(len(build_catalog_tool_definitions(web_ctx)), 18)
        archive_ext = {k: v for k, v in compact.items() if k.startswith("archive.")}
        self.assertIn("archive.extract", archive_ext)
        self.assertLess(len(str(archive_ext)), 200)
        self.assertLess(len(str(base)), 6500)
        self.assertLess(len(str(sprite_ext)), 1000)
        self.assertLess(len(str(stage1_ext)), 1100)

    def test_goal_coverage_matches_verified_goal_ids_and_delivery_flags_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            zip_path = Path(tmp) / "game.zip"
            zip_path.write_bytes(b"PK\x05\x06" + b"\x00" * 18)
            goals = [
                {"id": "init", "target": "web.project", "effect": "create"},
                {"id": "verify", "target": "web.browser", "effect": "verify"},
                {"id": "export", "target": "web.zip", "effect": "export"},
            ]
            writes = [
                {"id": "c1", "tool": "web.initialize", "target": "proj", "effect": "create", "goalId": "init"},
                {"id": "c2", "tool": "web.export", "target": "art_1", "effect": "export", "goalId": "export", "exportZipPath": str(zip_path)},
            ]
            full_evidence = [
                {"callId": "c1", "goalId": "init", "projectId": "p1", "tool": "web.initialize", "effect": "create", "target": "web.project", "mutated": True, "verified": True, "stale": False},
                {"callId": "c3", "goalId": "verify", "projectId": "p1", "tool": "web.verify", "effect": "verify", "target": "web.browser", "mutated": False, "verified": True, "verifiedLevel": "interaction_verified", "stale": False},
                {"callId": "c2", "goalId": "export", "projectId": "p1", "tool": "web.export", "effect": "export", "target": "web.zip", "mutated": True, "verified": True, "exportZipPath": str(zip_path), "stale": False},
            ]
            ok_sum = delivery.summarize_turn(
                exit_kind="finish",
                reply="已完成全部交付",
                project_id="p1",
                verified_writes=writes,
                goal_evidence=full_evidence,
                goals=goals,
            )
            self.assertEqual(ok_sum["goalCoverage"], "satisfied")
            self.assertEqual(ok_sum["status"], "completed")
            self.assertTrue(ok_sum["ok"])

            # Missing verify evidence still stays partial/incomplete
            partial_sum = delivery.summarize_turn(
                exit_kind="finish",
                reply="已完成全部交付",
                project_id="p1",
                verified_writes=writes,
                goal_evidence=[full_evidence[0], full_evidence[2]],
                goals=goals,
            )
            self.assertEqual(partial_sum["goalCoverage"], "incomplete")
            self.assertEqual(partial_sum["status"], "partial")
            self.assertFalse(partial_sum["ok"])
            self.assertTrue(any(u.get("goalId") == "verify" for u in partial_sum["unsatisfiedGoals"]))

    def test_key_normalization_helper(self) -> None:
        self.assertEqual(_normalize_cdp_key("Space"), (" ", "Space", 32))
        self.assertEqual(_normalize_cdp_key("Spacebar"), (" ", "Space", 32))
        self.assertEqual(_normalize_cdp_key(" "), (" ", "Space", 32))
        self.assertEqual(_normalize_cdp_key("r"), ("r", "KeyR", ord("R")))
        self.assertEqual(_normalize_cdp_key("ArrowRight"), ("ArrowRight", "ArrowRight", 39))


class _VirtualClockCDP(preview._MinimalCDPClient):
    """Run the original sampling windows on Chromium's virtual clock."""

    def call(self, method, params=None, timeout=10.0):
        start = len(self.events)
        response = super().call(method, params, timeout)
        if method == "Page.navigate":
            # Reloading the passive control starts with virtual time paused.
            # Its next sampling window must run before the load event can fire.
            self._navigation = start
            if not getattr(self, "_clock_active", False):
                self._wait_event("Page.loadEventFired", start)
                self._navigation = None
        return response

    def _wait_event(self, name, start):
        deadline = time.monotonic() + 2
        while not any(e["method"] == name for e in self.events[start:]):
            if time.monotonic() > deadline:
                raise TimeoutError(f"Chromium did not signal {name}: {[e['method'] for e in self.events[start:start+20]]}")
            super().call("Runtime.evaluate", {"expression": "0"}, timeout=2)

    def drain_events(self, duration=0.25):
        self._clock_active = True
        start = len(self.events)
        reply = self.call("Emulation.setVirtualTimePolicy", {
            "policy": "pauseIfNetworkFetchesPending", "budget": duration * 1000,
        })
        if "error" in reply:
            raise RuntimeError(str(reply["error"]))
        self._wait_event("Emulation.virtualTimeBudgetExpired", start)
        if self._navigation is not None:
            self._wait_event("Page.loadEventFired", self._navigation)
            self._navigation = None


class TestWave141RealBrowserCausalVerifier(unittest.TestCase):
    """Real headless Chromium verification covering A1, A2, A3, A4 and C1 bridge metadata."""

    def setUp(self):
        self.enterContext(patch.object(preview, "_MinimalCDPClient", _VirtualClockCDP))
        if not os.environ.get("GAMECRAFT_BROWSER_BIN"):
            # Prefer a local headless build over interactive Chrome's startup UI.
            cache = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or Path.home() / "Library/Caches/ms-playwright")
            shells = sorted(cache.glob("chromium_headless_shell-*/chrome-headless-shell-*/chrome-headless-shell"))
            if shells:
                self.enterContext(patch.dict(os.environ, GAMECRAFT_BROWSER_BIN=str(shells[-1])))

    def test_space_key_protocol_and_accounting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "index.html").write_text(
                '<!doctype html><link rel="icon" href="data:,"><output id="n">0</output>'
                '<script>onkeydown=e=>{if(e.key===" "&&e.code==="Space")'
                'document.querySelector("#n").value++}</script>',
                encoding="utf8",
            )
            url, server = start_ephemeral_preview(root)
            try:
                for key in ("Space", " ", "Spacebar", "ArrowRight"):
                    with self.subTest(key=key):
                        r = verify_web_preview(
                            url=url,
                            input_key=key,
                            hold_ms=120,
                            expect={"selector": "#n", "op": "increase"},
                        )
                        self.assertEqual(r["ok"], key != "ArrowRight", r)
                        self.assertEqual(r["observedTarget"]["matched"], key != "ArrowRight")
                        self.assertEqual(r["requestedInputKey"], key)
                        self.assertTrue(r["verificationAccounting"]["inputDispatched"])
                        self.assertEqual(r["verificationAccounting"]["userGoalVerdict"], "requires_model_judgment")
            finally:
                server.shutdown()
                server.server_close()

    def test_causal_control_rejects_slow_timers_and_accepts_delayed_release_svg_mixed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            url, server = start_ephemeral_preview(root)
            cases = [
                # P0-02: 1.1s passive timer in DOM MUST be rejected
                (
                    "timer-no-input",
                    '<output id="counter">0</output><script>setInterval(()=>counter.value++,1100)</script>',
                    {"selector": "#counter", "op": "increase"},
                    False,
                ),
                # P0-02: 1.1s passive timer in state hook MUST be rejected
                (
                    "passive-state",
                    '<output id="counter">0</output><script>setInterval(()=>counter.value++,1100);window.__GAMECRAFT_WEB_STATE__=()=>({points:+counter.value})</script>',
                    {"path": "points", "op": "increase"},
                    False,
                ),
                # P1-01: SVG attribute cx change MUST pass
                (
                    "svg-cx",
                    '<svg width="400" height="150"><circle id="p" r="15" cx="30" cy="30"/></svg><script>onkeydown=()=>p.setAttribute("cx","250")</script>',
                    {"selector": "#p", "op": "change"},
                    True,
                ),
                # P1-01: Deferred 45ms response MUST pass via causal control + shifted probe
                (
                    "deferred-45ms",
                    '<output id="counter">0</output><script>onkeydown=()=>setTimeout(()=>counter.value++,45)</script>',
                    None,
                    True,
                ),
                # P1-01: Key release (onkeyup) response MUST pass via causal control + shifted probe
                (
                    "on-release",
                    '<output id="counter">0</output><script>onkeyup=()=>counter.value++</script>',
                    None,
                    True,
                ),
                # P1-01: Hidden empty canvas + interactive DOM MUST NOT be vetoed by hidden canvas
                (
                    "mixed-hidden-canvas",
                    '<canvas hidden></canvas><output id="counter">0</output><script>onkeydown=()=>counter.value++</script>',
                    {"selector": "#counter", "op": "increase"},
                    True,
                ),
                # Off-target element change MUST be rejected
                (
                    "off-target",
                    '<output id="counter">0</output><output id="other">0</output><script>onkeydown=()=>other.value++</script>',
                    {"selector": "#counter", "op": "increase"},
                    False,
                ),
                # Missing selector & invalid selector MUST be rejected
                (
                    "missing-selector",
                    '<output id="other">0</output><script>onkeydown=()=>other.value++</script>',
                    {"selector": "#does_not_exist", "op": "change"},
                    False,
                ),
                (
                    "invalid-selector",
                    '<output id="other">0</output><script>onkeydown=()=>other.value++</script>',
                    {"selector": "###[bad", "op": "change"},
                    False,
                ),
                # Static page MUST be rejected
                (
                    "static",
                    '<output id="counter">0</output>',
                    None,
                    False,
                ),
            ]
            try:
                for label, page, expect, want_ok in cases:
                    with self.subTest(case=label):
                        (root / "index.html").write_text(
                            f'<!doctype html><html><head><link rel="icon" href="data:,"></head><body>{page}</body></html>',
                            encoding="utf8",
                        )
                        r = verify_web_preview(url=url, hold_ms=500, expect=expect)
                        self.assertEqual(r["ok"], want_ok, f"{label}: {r}")
                        if label in ("timer-no-input", "passive-state"):
                            self.assertTrue(r["causalControl"]["ran"], r)
                            self.assertTrue(r["causalControl"]["excludedPassiveKeys"], r)
                        if label in ("deferred-45ms", "on-release"):
                            self.assertTrue(r["causalControl"]["ran"], r)
                            self.assertTrue(r["causalControl"]["shiftedProbeConfirmed"], r)
                        if label == "invalid-selector":
                            self.assertEqual(r["observedTarget"].get("error"), "INVALID_SELECTOR")
                        if label == "missing-selector":
                            self.assertEqual(r["observedTarget"].get("error"), "TARGET_NOT_FOUND")
            finally:
                server.shutdown()
                server.server_close()

    def test_preview_bridge_injects_session_bound_metadata(self) -> None:
        import urllib.request

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "index.html").write_text("<!doctype html><html><head></head><body>ok</body></html>", encoding="utf8")
            mgr = WebPreviewManager()
            try:
                st = mgr.start(project_id="proj_meta_1", serve_dir=root, artifact_id="art_99")
                self.assertTrue(st["ok"], st)
                bridge_url = f"http://127.0.0.1:{st['port']}/__gc_preview_bridge.js"
                with urllib.request.urlopen(bridge_url, timeout=3.0) as resp:
                    js = resp.read().decode("utf-8")
                self.assertIn('"projectId": "proj_meta_1"', js)
                self.assertIn('"artifactId": "art_99"', js)
                self.assertIn(f'"lifecycleGen": {st["lifecycleGen"]}', js)
                self.assertIn('post("app_changed"', js)
            finally:
                mgr.stop_all()


if __name__ == "__main__":
    unittest.main()
