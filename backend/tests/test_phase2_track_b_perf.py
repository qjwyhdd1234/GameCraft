"""Phase 2 Track B verification tests: C-R1, B-01, B-02, B-03, and B-04."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from os.path import commonprefix
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from gas.agent.orchestrator import AgentOrchestrator
from gas.agent.runtime import contracts, loop as loop_mod, project, read_freshness, telemetry
from gas.agent.runtime.providers import Provider
from gas.config import ConfigStore
from gas.db import StudioDB
from gas.engines.web import initialize_web_project


def _run_async(coro):
    return asyncio.run(coro)


class TestCR1SessionMemoryProjection(unittest.IsolatedAsyncioTestCase):
    async def test_summary_md_reaches_first_model_payload_and_legacy_fallback_works(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data = Path(td).resolve()
            root = data / "proj_web"
            root.mkdir()
            prompts: list[dict] = []

            async def _fake_ask(_system: str, prompt: str, _images=()):
                prompts.append(json.loads(prompt))
                return {"text": json.dumps({"kind": "finish", "message": "ok", "outcome": "answer"}), "reported_model": "gpt-test"}

            with (
                patch.dict(
                    os.environ,
                    {
                        "GAMECRAFT_DATA_DIR": str(data),
                        "GAME_AGENT_STUDIO_DATA_DIR": str(data),
                        "DREAMCRAFT_DATA_DIR": str(data),
                    },
                ),
                patch("gas.config.APP_DATA_DIR", data),
                patch("gas.agent.runtime.delivery.record_turn_diagnostic"),
                patch.object(Provider, "ask", new=AsyncMock(side_effect=_fake_ask)),
            ):
                cfg = ConfigStore(data / "config.json")
                pid = cfg.add_project(str(root), "QA", "web")["activeProjectId"]
                cfg.save(
                    {
                        **cfg.load(),
                        "engine": {
                            "provider": "openai_compat",
                            "model": "gpt-test",
                            "effort": "high",
                            "openaiBaseUrl": "http://127.0.0.1:1/v1",
                            "openaiApiKey": "fictional",
                        },
                    }
                )
                initialize_web_project(root, project_id=pid, title="QA")
                db = StudioDB(data / "db.sqlite")
                sid = db.create_session(pid)["id"]
                agent = AgentOrchestrator(cfg, db, MagicMock())
                marker = "GC_SESSION_VISIBILITY_42"
                db.upsert_session_memory(session_id=sid, project_id=pid, summary_md=marker, facts={}, compacted_count=1)
                await agent.run_turn(
                    session_id=sid,
                    user_text="Inspect QA fixture only.",
                    mode="agent",
                    allow_studio=False,
                    request_id="cr1_primary",
                )
                first_payload = prompts[0]
                self.assertEqual(first_payload.get("memory"), marker)
                self.assertIn(marker, loop_mod.serialize_model_payload(first_payload))

                prompts.clear()
                summary = 'Keep the map. {"access_token": "QA_PRIVATE_MARKER"} Authorization: Bearer QA_BEARER_MARKER'
                db.upsert_session_memory(session_id=sid, project_id=pid, summary_md=summary, facts={}, compacted_count=1)
                from gas.memory.store import build_auto_memory_projection
                with patch("gas.memory.store.build_auto_memory_projection", wraps=build_auto_memory_projection) as projection:
                    await agent.run_turn(session_id=sid, user_text="Inspect QA fixture only.", mode="agent",
                                         allow_studio=False, request_id="cr1_redaction")
                visible = prompts[0].get("memory") or ""
                self.assertIn("Keep the map.", visible)
                self.assertNotIn("QA_PRIVATE_MARKER", visible)
                self.assertNotIn("QA_BEARER_MARKER", visible)
                self.assertGreater(projection.call_args.args[0].get("contextWindowTokens", 0), 0)

                # Backward-compatibility fallback when a mock returns legacy `summary` key.
                prompts.clear()
                with patch.object(db, "get_session_memory", return_value={"summary": "LEGACY_SUMMARY_OK"}):
                    await agent.run_turn(
                        session_id=sid,
                        user_text="Inspect QA fixture only.",
                        mode="agent",
                        allow_studio=False,
                        request_id="cr1_legacy",
                    )
                self.assertEqual(prompts[0].get("memory"), "LEGACY_SUMMARY_OK")


class TestB01ReadFreshness(unittest.TestCase):
    def test_same_length_same_mtime_replacement_invalidates_cache(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            f = root / "app.js"
            f.write_text("const v = 'AAA111';", encoding="utf-8")
            st = f.stat()
            ctx = {
                "projectId": "p1",
                "sessionId": "s1",
                "engineKind": "web",
                "root": root,
                "context_ok": lambda: True,
            }
            cache: dict = {}
            stats: dict[str, int] = {}
            calls = 0

            async def _exec():
                nonlocal calls
                calls += 1
                return {"ok": True, "verified": True, "content": f.read_text(encoding="utf-8"), "summary": "read"}

            # 1st read populates cache
            r1, hit1, _, _ = _run_async(
                read_freshness.lookup_or_execute(
                    cache,
                    tool="project.read",
                    args={"path": "app.js"},
                    ctx=ctx,
                    reads_set={"project.read"},
                    read_only=False,
                    execute_fn=_exec,
                    stats=stats,
                )
            )
            self.assertFalse(hit1)
            self.assertIn("AAA111", r1["content"])

            # 2nd read hits cache when unchanged
            r2, hit2, _, _ = _run_async(
                read_freshness.lookup_or_execute(
                    cache,
                    tool="project.read",
                    args={"path": "app.js"},
                    ctx=ctx,
                    reads_set={"project.read"},
                    read_only=False,
                    execute_fn=_exec,
                    stats=stats,
                )
            )
            self.assertEqual(stats.get("cacheMiss"), 1)
            self.assertEqual(stats.get("cacheHit"), 1)
            self.assertTrue(hit2)
            self.assertTrue(r2.get("reusedObservation"))
            self.assertEqual(calls, 1)

            # Mutating returned copy must not corrupt cached entry
            r2["content"] = "MUTATED_BY_CALLER"

            # Same-length, exact same mtime_ns external replacement
            f.write_text("const v = 'BBB222';", encoding="utf-8")
            os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
            r3, hit3, _, inv3 = _run_async(
                read_freshness.lookup_or_execute(
                    cache,
                    tool="project.read",
                    args={"path": "app.js"},
                    ctx=ctx,
                    reads_set={"project.read"},
                    read_only=False,
                    execute_fn=_exec,
                    stats=stats,
                )
            )
            self.assertFalse(hit3)
            self.assertEqual(inv3, "dependency_changed")
            self.assertIn("BBB222", r3["content"])
            self.assertEqual(calls, 2)

    def test_volatile_tools_never_cached_and_query_key_separate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ctx = {"projectId": "p1", "sessionId": "s1", "root": root, "engineKind": "web", "context_ok": lambda: True}
            for tool in (
                "web.status",
                "web.logs",
                "web.observe_frame",
                "playtest.output",
                "operation.history",
                "memory.query",
                "memory.continuity",
            ):
                self.assertIn(tool, read_freshness.NON_CACHEABLE_READ_TOOLS)
                self.assertIsNone(read_freshness.build_result_key(tool, {}, ctx, reads_set={tool}))
            # Recovery queryKey ignores pagination while resultKey distinguishes exact args.
            qk1 = read_freshness.build_query_key("project.read", {"path": "a.js", "startLine": 1}, ctx)
            qk2 = read_freshness.build_query_key("project.read", {"path": "a.js", "startLine": 5}, ctx)
            self.assertEqual(qk1, qk2)
            (root / "a.js").write_text("line1\nline2\nline3\nline4\nline5\n", encoding="utf-8")
            rk1 = read_freshness.build_result_key("project.read_range", {"path": "a.js", "startLine": 1}, ctx, reads_set={"project.read_range"})
            rk2 = read_freshness.build_result_key("project.read_range", {"path": "a.js", "startLine": 5}, ctx, reads_set={"project.read_range"})
            self.assertIsNotNone(rk1)
            self.assertNotEqual(rk1, rk2)

    def test_read_many_order_and_missing_file_bypass_cache(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.js").write_text("export const a = 1;", encoding="utf-8")
            (root / "b.js").write_text("export const b = 2;", encoding="utf-8")
            ctx = {"projectId": "p1", "sessionId": "s1", "root": root, "engineKind": "web", "context_ok": lambda: True}
            rk_ab = read_freshness.build_result_key("project.read_many", {"paths": ["a.js", "b.js"]}, ctx, reads_set={"project.read_many"})
            rk_ba = read_freshness.build_result_key("project.read_many", {"paths": ["b.js", "a.js"]}, ctx, reads_set={"project.read_many"})
            self.assertNotEqual(rk_ab, rk_ba)
            rk_missing = read_freshness.build_result_key("project.read_many", {"paths": ["a.js", "missing.js"]}, ctx, reads_set={"project.read_many"})
            self.assertIsNone(rk_missing)

    def test_stale_base_version_write_rejected_after_external_edit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "proj"
            data = Path(td) / "data"
            root.mkdir()
            data.mkdir()
            f = root / "game.js"
            f.write_text("export const speed = 10;", encoding="utf-8")
            ctx = {
                "projectId": "p1",
                "sessionId": "s1",
                "runId": "r1",
                "callId": "c1",
                "engineKind": "web",
                "mode": "agent",
                "root": root,
                "dataDir": data,
                "context_ok": lambda: True,
            }
            r1 = _run_async(project.invoke(None, "project.read", {"path": "game.js"}, ctx))
            old_ver = r1["version"]
            f.write_text("export const speed = 99;", encoding="utf-8")
            patch_res = _run_async(
                project.invoke(
                    None,
                    "project.patch",
                    {"path": "game.js", "baseVersion": old_ver, "oldText": "10", "newText": "20"},
                    ctx,
                )
            )
            self.assertFalse(patch_res["ok"])
            self.assertIn("99", f.read_text(encoding="utf-8"))


class TestB02TelemetryUnionsAndUsage(unittest.TestCase):
    def test_interval_unions_no_double_subtraction(self) -> None:
        tel = telemetry.TurnTelemetry(
            turn_id="t1",
            project_id="p1",
            request_id="req1",
            run_id="run1",
            started_at=10.0,
        )
        # Overlapping 100ms + 200ms tool calls => sum=300ms, union=200ms, overlap=100ms.
        tel.record_tool(tool="project.read", effect="read", started_at=10.1, ended_at=10.2, ok=True, batch_id="1")
        tel.record_tool(tool="project.read", effect="read", started_at=10.1, ended_at=10.3, ok=True, batch_id="1")
        # Model overlaps tool tail (10.25..10.45) => external union is [10.1, 10.45] = 350ms.
        tel.record_provider(
            provider="openai_compat",
            model="gpt-5",
            started_at=10.25,
            ended_at=10.45,
            prompt_tokens=100,
            completion_tokens=0,  # explicit zero must be "known", not "unknown"
            cached_tokens=None,
            invisible_tokens=None,
            tool_bytes=256,
            image_bytes=0,
            usage_source="openai",
        )
        tel.mark_completed(at=10.5)
        s = tel.summary()
        self.assertEqual(s["toolTotalMs"], 300.0)
        self.assertEqual(s["toolSumMs"], 300.0)
        self.assertEqual(s["toolUnionMs"], 200.0)
        self.assertEqual(s["concurrencyOverlapMs"], 100.0)
        self.assertEqual(s["modelUnionMs"], 200.0)
        self.assertEqual(s["externalUnionMs"], 350.0)
        self.assertEqual(s["hostRemainderMs"], 150.0)
        # Read/cache hits must NOT set firstUserVisibleMs.
        self.assertIsNone(s["firstUserVisibleMs"])
        self.assertIsNone(s["milestoneKind"])
        # Field-level usage certainty keeps 0 distinct from None.
        self.assertEqual(s["usage"]["completionTokens"], 0)
        self.assertIsNone(s["usage"]["cachedTokens"])
        self.assertEqual(s["usageFieldStatus"]["promptTokens"], "known")
        self.assertEqual(s["usageFieldStatus"]["completionTokens"], "known")
        self.assertEqual(s["usageFieldStatus"]["cachedTokens"], "unknown")
        self.assertEqual(s["usageFieldStatus"]["imageBytes"], "known")

        # Partial status when a second call omits prompt_tokens.
        tel.record_provider(
            provider="openai_compat",
            model="gpt-5",
            started_at=10.45,
            ended_at=10.5,
            prompt_tokens=None,
            completion_tokens=10,
            usage_source="openai",
        )
        s2 = tel.summary()
        self.assertEqual(s2["usageFieldStatus"]["promptTokens"], "partial")
        self.assertEqual(s2["usageFieldStatus"]["completionTokens"], "known")

        # Valid user-visible milestone.
        tel.mark_first_user_visible("diff", at=10.48)
        s3 = tel.summary()
        self.assertEqual(s3["firstUserVisibleMs"], 480.0)
        self.assertEqual(s3["milestoneKind"], "diff")

        # Telemetry never contains undoToken or secrets.
        serialized = json.dumps(s3)
        self.assertNotIn("undoToken", serialized)
        self.assertNotIn("apiKey", serialized)

    def test_channel_timing_separates_spawn_transport_ttft_and_stream_tail(self) -> None:
        tel = telemetry.TurnTelemetry(turn_id="t_ch", project_id="p_ch", started_at=100.0)
        tel.mark_event("sendStart", at=100.05)
        tel.mark_event("firstTransportChunk", at=100.40)
        tel.mark_event("firstModelText", at=102.05)
        tel.record_provider(
            provider="cli_codex",
            model="gpt-6.3-astra",
            started_at=100.05,
            ended_at=103.55,
            spawn_ms=120.0,
            first_transport_ms=350.0,
            ttft_ms=2000.0,
            stream_tail_ms=1500.0,
            usage_source="cli_codex",
        )
        tel.record_provider(
            provider="cli_codex",
            model="gpt-6.3-astra",
            started_at=103.60,
            ended_at=105.60,
            spawn_ms=110.0,
            first_transport_ms=300.0,
            ttft_ms=1200.0,
            stream_tail_ms=800.0,
            usage_source="cli_codex",
        )
        tel.mark_completed(at=105.70)
        s = tel.summary()
        ct = s["channelTiming"]
        self.assertEqual(ct["cliSpawnTotalMs"], 230.0)
        self.assertEqual(ct["firstTransportMs"], 350.0)
        self.assertEqual(ct["firstModelTextMs"], 2000.0)
        self.assertEqual(ct["ttftTotalMs"], 3200.0)
        self.assertEqual(ct["streamTailTotalMs"], 2300.0)
        self.assertEqual(ct["providerLatencyMs"], 5500.0)
        self.assertEqual(s["eventsMs"]["firstTransportChunk"], 400.0)
        self.assertEqual(s["eventsMs"]["firstModelText"], 2050.0)

    def test_extract_provider_usage_fields_zero_vs_unknown(self) -> None:
        gem = loop_mod._extract_provider_usage_fields(
            {"promptTokenCount": 500, "candidatesTokenCount": 0, "cachedContentTokenCount": 120},
            "gemini",
        )
        self.assertEqual(gem["prompt_tokens"], 500)
        self.assertEqual(gem["completion_tokens"], 0)
        self.assertEqual(gem["cached_tokens"], 120)
        self.assertIsNone(gem["invisible_tokens"])

        oai = loop_mod._extract_provider_usage_fields(
            {"prompt_tokens": 200, "prompt_tokens_details": {"cached_tokens": 0}},
            "openai",
        )
        self.assertEqual(oai["prompt_tokens"], 200)
        self.assertIsNone(oai["completion_tokens"])
        self.assertEqual(oai["cached_tokens"], 0)


class TestB03StablePrefixAndCatalog(unittest.TestCase):
    def test_contracts_encode_unchanged_and_prefix_growth(self) -> None:
        sample = {"z": 1, "a": 2, "tools": {"t": "d"}, "mode": "agent"}
        self.assertEqual(contracts.encode(sample), '{"a":2,"mode":"agent","tools":{"t":"d"},"z":1}')

        base_tools = {f"tool.{i}": f"{{arg{i}:string}} description for tool number {i} " + ("x" * 160) for i in range(25)}
        p1 = {
            "budget": {"step": 1},
            "results": [{"tool": "a", "summary": "first"}],
            "user": "Inspect project",
            "mode": "agent",
            "readOnly": False,
            "origin": "chat",
            "tools": base_tools,
        }
        p2 = {
            **p1,
            "budget": {"step": 2},
            "results": [{"tool": "a", "summary": "first"}, {"tool": "b", "summary": "second"}],
        }
        s1 = loop_mod.serialize_model_payload(p1)
        s2 = loop_mod.serialize_model_payload(p2)
        self.assertEqual(json.loads(s1), p1)
        self.assertEqual(json.loads(s2), p2)
        self.assertGreater(len(commonprefix([s1, s2])), 4000)

    def test_safe_compact_prompt_tools_preserves_nested_required_params(self) -> None:
        long_sig = (
            "{op:'create'|'replace'|'patch', items:[{path:string, baseVersion:string, "
            "content:string, meta:{flag:boolean, tag:string, nested:{id:string}}}], "
            "stageId?:string, manifestDigest:string} " + ("Extra prose explanation. " * 20)
        )
        compacted = loop_mod._safe_compact_prompt_tools({"project.stage": (long_sig, None)}, max_desc_chars=120)
        val = compacted["project.stage"]
        self.assertIn("manifestDigest:string}", val)
        self.assertIn("baseVersion:string", val)
        self.assertLess(len(val), len(long_sig))
        self.assertTrue(val.endswith("}"))

        short_sig = "{path:string} " + ("Verbose trailing prose description. " * 6)
        compacted_short = loop_mod._safe_compact_prompt_tools({"project.read": (short_sig, None)}, max_desc_chars=260, max_prose_chars=40)
        val_short = compacted_short["project.read"]
        self.assertTrue(val_short.startswith("{path:string} "))
        self.assertLess(len(val_short), len(short_sig))
        self.assertTrue(val_short.endswith("…"))

    def test_prompt_budget_shadow_estimator(self) -> None:
        payload = {"tools": {"a": "b"}, "memoryFragment": {"state": "fresh", "entries": [{"title": "t"}]}, "results": []}
        est = loop_mod.project_prompt_budget(payload, window_tokens=32768, output_reserve=8192, image_tokens=2048, safety_tokens=2048)
        self.assertEqual(est["allowance"], 20480)
        self.assertEqual(est["overBudgetReason"], "")
        over = loop_mod.project_prompt_budget(payload, window_tokens=12000, output_reserve=8192, image_tokens=2048, safety_tokens=2048)
        self.assertEqual(over["overBudgetReason"], "estimated_input_exceeds_allowance")

    def test_v01012_tool_catalog_lossless_compaction_keeps_all_web_tools(self) -> None:
        from gas.agent.runtime import tools

        ctx = {"engineKind": "web", "mode": "agent", "allowStudio": False, "worker": False, "projectId": "p", "sessionId": "s"}
        reg = tools.registry(ctx)
        compacted = loop_mod._safe_compact_prompt_tools(reg)
        self.assertEqual(set(compacted.keys()), set(reg.keys()))
        raw_chars = len(loop_mod.encode({k: v[0] for k, v in reg.items()}))
        self.assertLess(len(loop_mod.encode(compacted)), raw_chars)
        self.assertLess(len(loop_mod.encode(compacted)), 9600)
        from gas.agent.runtime import turn_context
        core_reg = {k: reg[k] for k in sorted(turn_context.core_names(ctx) & reg.keys())}
        self.assertLess(len(loop_mod.encode(loop_mod._safe_compact_prompt_tools(core_reg))), 3200)
        for name, (raw_desc, _handler) in reg.items():
            val = compacted[name]
            raw_text = " ".join(str(raw_desc or "").split())
            raw_end = loop_mod._find_balanced_brace_end(raw_text)
            if raw_end >= 0:
                val_end = loop_mod._find_balanced_brace_end(val)
                self.assertGreaterEqual(val_end, 0, f"{name} lost balanced parameter block")
                self.assertEqual(val[: val_end + 1], loop_mod._compact_arg_block(raw_text[: raw_end + 1]), name)
                self.assertEqual(val[: val_end + 1].count("{"), val[: val_end + 1].count("}"), name)

    def test_v01012_superseded_and_duplicate_reads_fold_safely(self) -> None:
        big_game = "\n".join(f"const speed_{i} = {i};" for i in range(180))
        big_html = "<!doctype html>\n<html><body><canvas id='game'></canvas></body></html>\n"

        # 1. project.patch on src/game.js folds stale read of src/game.js, preserves unmodified index.html,
        #    and does not mutate the caller's original results list.
        results = [
            {
                "tool": "project.read",
                "ok": True,
                "path": "src/game.js",
                "version": "v1_game",
                "summary": "Read UTF-8 text",
                "content": big_game,
            },
            {
                "tool": "project.read",
                "ok": True,
                "path": "index.html",
                "version": "v1_html",
                "summary": "Read UTF-8 text",
                "content": big_html,
            },
            {
                "tool": "project.patch",
                "ok": True,
                "mutated": True,
                "path": "src/game.js",
                "version": "v2_game",
                "summary": "project.patch verified",
                "undoable": True,
            },
        ]
        compact, _bd = loop_mod._compact_prompt_payload({"results": results, "user": "speed"})
        self.assertIn("content", results[0])
        folded_game = compact["results"][0]
        self.assertTrue(folded_game.get("compacted"))
        self.assertTrue(folded_game.get("supersededByMutation"))
        self.assertNotIn("content", folded_game)
        self.assertEqual(folded_game["path"], "src/game.js")
        self.assertEqual(folded_game["version"], "v1_game")
        self.assertEqual(folded_game["lineCount"], 180)
        self.assertEqual(folded_game["summary"], "Read UTF-8 text")
        # Unmodified sibling read stays full!
        self.assertEqual(compact["results"][1].get("content"), big_html)
        self.assertFalse(compact["results"][1].get("compacted", False))
        # Latest mutation receipt stays full!
        self.assertEqual(compact["results"][2]["version"], "v2_game")

        # 2. Failed / non-mutating patch MUST NOT fold valid read.
        failed_patch = [
            results[0],
            {"tool": "project.patch", "ok": False, "mutated": False, "path": "src/game.js", "errorCode": "STALE_VERSION"},
        ]
        compact_fail, _ = loop_mod._compact_prompt_payload({"results": failed_patch, "user": "speed"})
        self.assertEqual(compact_fail["results"][0].get("content"), big_game)

        # 3. operation.undo folds all earlier reads in the window.
        undo_results = [
            results[0],
            results[1],
            {"tool": "operation.undo", "ok": True, "mutated": True, "target": "src/game.js", "summary": "undo verified"},
        ]
        compact_undo, _ = loop_mod._compact_prompt_payload({"results": undo_results, "user": "undo"})
        self.assertTrue(compact_undo["results"][0].get("supersededByMutation"))
        self.assertTrue(compact_undo["results"][1].get("supersededByMutation"))
        self.assertNotIn("content", compact_undo["results"][0])
        self.assertNotIn("content", compact_undo["results"][1])

        # 4. Scoped project.commit_stage folds only changedPaths.
        staged_results = [
            results[0],
            results[1],
            {
                "tool": "project.commit_stage",
                "ok": True,
                "mutated": True,
                "changedPaths": ["src/game.js"],
                "summary": "committed",
            },
        ]
        compact_staged, _ = loop_mod._compact_prompt_payload({"results": staged_results, "user": "stage"})
        self.assertTrue(compact_staged["results"][0].get("supersededByMutation"))
        self.assertEqual(compact_staged["results"][1].get("content"), big_html)

        # 5. project.read_many partially folds only the mutated item.
        many_results = [
            {
                "tool": "project.read_many",
                "ok": True,
                "summary": "read 2",
                "items": [
                    {"path": "src/game.js", "ok": True, "revision": "v1_g", "content": big_game},
                    {"path": "index.html", "ok": True, "revision": "v1_h", "content": big_html},
                ],
            },
            results[2],
        ]
        compact_many, _ = loop_mod._compact_prompt_payload({"results": many_results, "user": "patch"})
        m_items = compact_many["results"][0]["items"]
        self.assertNotIn("content", m_items[0])
        self.assertTrue(m_items[0].get("supersededByMutation"))
        self.assertEqual(m_items[0]["lineCount"], 180)
        self.assertEqual(m_items[1]["content"], big_html)

        # 6. Duplicate identical read folds the older copy, while distinct ranges stay intact.
        dup_results = [
            {"tool": "project.read_range", "ok": True, "path": "src/game.js", "startLine": 1, "endLine": 100, "version": "v1", "content": "a" * 500},
            {"tool": "project.read_range", "ok": True, "path": "src/game.js", "startLine": 101, "endLine": 200, "version": "v1", "content": "b" * 500},
            {"tool": "project.read_range", "ok": True, "path": "src/game.js", "startLine": 1, "endLine": 100, "version": "v1", "content": "a" * 500},
        ]
        compact_dup, _ = loop_mod._compact_prompt_payload({"results": dup_results, "user": "read"})
        self.assertTrue(compact_dup["results"][0].get("supersededByNewerRead"))
        self.assertNotIn("content", compact_dup["results"][0])
        self.assertEqual(compact_dup["results"][1]["content"], "b" * 500)
        self.assertEqual(compact_dup["results"][2]["content"], "a" * 500)

    def test_v01012_compact_result_entry_preserves_operation_history_ids(self) -> None:
        entry = {
            "tool": "operation.history",
            "ok": True,
            "summary": "已读取当前会话最近 1 条操作记录（其中 1 条可撤回）。",
            "data": {
                "operations": [
                    {
                        "operationId": "op_pub_123",
                        "turnId": "run_abc_456",
                        "tool": "project.patch",
                        "target": "src/game.js",
                        "state": "verified",
                        "undoable": True,
                        "turnOperationCount": 1,
                        "undoToken": "secret_token_should_not_leak",
                        "extraBlob": "x" * 500,
                    }
                ]
            },
        }
        compacted = loop_mod._compact_result_entry(entry)
        self.assertTrue(compacted.get("compacted"))
        ops = compacted.get("data", {}).get("operations") or []
        self.assertEqual(len(ops), 1)
        self.assertEqual(ops[0]["operationId"], "op_pub_123")
        self.assertEqual(ops[0]["turnId"], "run_abc_456")
        self.assertEqual(ops[0]["tool"], "project.patch")
        self.assertEqual(ops[0]["target"], "src/game.js")
        self.assertEqual(ops[0]["state"], "verified")
        self.assertTrue(ops[0]["undoable"])
        self.assertEqual(ops[0]["turnOperationCount"], 1)
        self.assertNotIn("undoToken", ops[0])
        self.assertNotIn("extraBlob", ops[0])

    def test_v01012_reconcile_recovers_same_turn_undo_operation_not_found_only(self) -> None:
        base_fail = {
            "tool": "operation.undo",
            "effect": "undo",
            "target": "call_typo_id",
            "errorCode": "operation_not_found",
            "status": "rejected",
            "mutated": False,
            "projectId": "p1",
            "sessionId": "s1",
            "runId": "run_same",
            "writeIntentDigest": "intent_typo",
            "callId": "call_fail_1",
        }
        # Negative cases that MUST stay unresolved.
        conflict_fail = {**base_fail, "callId": "call_conflict", "errorCode": "undo_conflict", "status": "conflict"}
        not_undoable_fail = {**base_fail, "callId": "call_nu", "errorCode": "not_undoable"}
        mutated_fail = {**base_fail, "callId": "call_mut", "mutated": True}
        cross_turn_fail = {**base_fail, "callId": "call_xturn", "runId": "run_other"}
        cross_proj_fail = {**base_fail, "callId": "call_xproj", "projectId": "p2"}
        cross_sess_fail = {**base_fail, "callId": "call_xsess", "sessionId": "s2"}

        kept, recovered = loop_mod._reconcile_recovered_write_failures(
            [base_fail, conflict_fail, not_undoable_fail, mutated_fail, cross_turn_fail, cross_proj_fail, cross_sess_fail],
            tool_name="operation.undo",
            op_target="src/game.js",
            data={"target": "src/game.js", "undoneOperationIds": ["call_typo_id"]},
            write_intent_digest="intent_real",
            project_id="p1",
            studio_id="",
            call_id="call_ok",
            write_ok=True,
            write_mutated=True,
            write_verified=True,
            session_id="s1",
            run_id="run_same",
        )
        self.assertEqual([f["callId"] for f in recovered], ["call_fail_1"])
        self.assertEqual(
            {f["callId"] for f in kept},
            {"call_conflict", "call_nu", "call_mut", "call_xturn", "call_xproj", "call_xsess"},
        )

        # Cross-turn reconcile call (require_non_empty_studio_id=True) must NOT recover operation_not_found.
        kept_ct, rec_ct = loop_mod._reconcile_recovered_write_failures(
            [base_fail],
            tool_name="operation.undo",
            op_target="src/game.js",
            data={"target": "src/game.js", "undoneOperationIds": ["call_typo_id"]},
            write_intent_digest="intent_real",
            project_id="p1",
            studio_id="st1",
            call_id="call_ok",
            write_ok=True,
            write_mutated=True,
            write_verified=True,
            require_non_empty_studio_id=True,
            session_id="s1",
            run_id="run_same",
        )
        self.assertEqual(len(rec_ct), 0)
        self.assertEqual(len(kept_ct), 1)

    def test_v01012_decide_records_requested_model_in_model_response(self) -> None:
        from dataclasses import dataclass
        from types import SimpleNamespace

        @dataclass
        class _FakeBinding:
            provider: str
            model: str
            effort: str

        recorded: list[tuple[str, str, dict]] = []

        class _FakeJournal:
            def event(self, run_id: str, kind: str, data: dict) -> None:
                recorded.append((run_id, kind, data))

        class _FakeAcc:
            def add_usage(self, *a, **kw) -> None:
                pass
            def add_cli_result(self, *a, **kw) -> None:
                pass

        for provider_name, ret_payload, expected_req in (
            (
                "cli_agy",
                {"text": '{"kind":"finish","message":"ok"}', "requested_model": "gemini-req-explicit", "resolved_model": "gemini-res"},
                "gemini-req-explicit",
            ),
            (
                "openai_compat",
                {"text": '{"kind":"finish","message":"ok"}', "resolved_model": "gpt-resolved"},
                "gpt-binding-fallback",
            ),
        ):
            recorded.clear()
            binding = _FakeBinding(provider=provider_name, model="gpt-binding-fallback", effort="high")
            client = SimpleNamespace(
                binding=binding,
                ask=AsyncMock(return_value=ret_payload),
            )
            fake_agent = SimpleNamespace(journal=_FakeJournal())
            ctx = {"runId": "run_req_model_test", "images": ()}
            _run_async(loop_mod.decide(client, "{}", _FakeAcc(), ctx, fake_agent))
            resp_events = [d for _r, k, d in recorded if k == "model.response"]
            self.assertEqual(len(resp_events), 1)
            self.assertEqual(resp_events[0]["requested_model"], expected_req)
            self.assertEqual(resp_events[0]["resolved_model"], ret_payload["resolved_model"])


class TestB04MultiFileStaging(unittest.TestCase):
    def _make_ctx(self, root: Path, data: Path, *, call_id: str = "c1", mode: str = "agent", worker: bool = False):
        return {
            "projectId": "p1",
            "sessionId": "s1",
            "runId": "r1",
            "callId": call_id,
            "engineKind": "web",
            "mode": mode,
            "worker": worker,
            "root": root,
            "dataDir": data,
            "scopeEpoch": 3,
            "context_ok": lambda: True,
        }

    def test_stage_commit_idempotent_and_batch_undo(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "proj"
            data = Path(td) / "data"
            (root / "src").mkdir(parents=True)
            data.mkdir()
            main_f = root / "src" / "main.js"
            main_f.write_text("import { old } from './old.js';\r\nexport const v = 1;\r\n", encoding="utf-8")
            old_read = _run_async(project.invoke(None, "project.read", {"path": "src/main.js"}, self._make_ctx(root, data)))
            base_ver = old_read["version"]

            items = [
                {"op": "patch", "path": "src/main.js", "baseVersion": base_ver, "oldText": "export const v = 1;", "newText": "export const v = 2;"},
                {"op": "create", "path": "src/中文模块.js", "expectedAbsent": True, "content": "export const label = '你好';\n"},
                *[
                    {"op": "create", "path": f"src/m{i}.js", "expectedAbsent": True, "content": f"export const m{i} = {i};\n"}
                    for i in range(4)
                ],
            ]
            # Read-only / worker must be denied.
            ro_res = _run_async(project.invoke(None, "project.stage", {"items": items}, self._make_ctx(root, data, mode="ask")))
            self.assertFalse(ro_res["ok"])
            wk_res = _run_async(project.invoke(None, "project.stage", {"items": items}, self._make_ctx(root, data, worker=True)))
            self.assertFalse(wk_res["ok"])

            st = _run_async(project.invoke(None, "project.stage", {"items": items}, self._make_ctx(root, data)))
            self.assertTrue(st["ok"], st)
            self.assertFalse(st["mutated"])
            self.assertTrue(st["staged"])
            # Project files must remain untouched while staged.
            self.assertIn("export const v = 1;", main_f.read_text(encoding="utf-8"))
            self.assertFalse((root / "src" / "中文模块.js").exists())

            info = _run_async(project.invoke(None, "project.stage_info", {"stageId": st["stageId"]}, self._make_ctx(root, data)))
            self.assertTrue(info["ok"])
            self.assertEqual(info["totalFiles"], 6)
            self.assertIsNotNone(info["nextCursor"])

            # Commit applies all 6 files atomically per file.
            cm = _run_async(
                project.invoke(
                    None,
                    "project.commit_stage",
                    {"stageId": st["stageId"], "manifestDigest": st["manifestDigest"]},
                    self._make_ctx(root, data, call_id="c2"),
                )
            )
            self.assertTrue(cm["ok"], cm)
            self.assertTrue(cm["mutated"])
            self.assertEqual(cm["status"], "committed")
            self.assertIn("export const v = 2;", main_f.read_text(encoding="utf-8"))
            self.assertTrue((root / "src" / "中文模块.js").is_file())

            # Idempotent retry returns replayed receipt without rewriting.
            replay = _run_async(
                project.invoke(
                    None,
                    "project.commit_stage",
                    {"stageId": st["stageId"], "manifestDigest": st["manifestDigest"]},
                    self._make_ctx(root, data, call_id="c3"),
                )
            )
            self.assertTrue(replay["ok"])
            self.assertTrue(replay.get("replayed"))

            # Batch undo reverses all 6 files cleanly.
            undo = _run_async(
                project.invoke(
                    None,
                    "project.undo",
                    {"undoToken": cm["undoToken"]},
                    self._make_ctx(root, data, call_id="c4"),
                )
            )
            self.assertTrue(undo["ok"], undo)
            self.assertIn("export const v = 1;", main_f.read_text(encoding="utf-8"))
            self.assertFalse((root / "src" / "中文模块.js").exists())

    def test_stage_limits_case_collision_and_discard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "proj"
            data = Path(td) / "data"
            root.mkdir()
            data.mkdir()
            # Case collision rejected
            dup = _run_async(
                project.invoke(
                    None,
                    "project.stage",
                    {
                        "items": [
                            {"op": "create", "path": "src/a.js", "expectedAbsent": True, "content": "1"},
                            {"op": "create", "path": "src/A.js", "expectedAbsent": True, "content": "2"},
                        ]
                    },
                    self._make_ctx(root, data),
                )
            )
            self.assertFalse(dup["ok"])

            # > 8 files rejected
            too_many = _run_async(
                project.invoke(
                    None,
                    "project.stage",
                    {"items": [{"op": "create", "path": f"f{i}.js", "expectedAbsent": True, "content": "x"} for i in range(9)]},
                    self._make_ctx(root, data),
                )
            )
            self.assertFalse(too_many["ok"])

            # > 192 KiB rejected (4 * 50 KiB = 200 KiB > 192 KiB, each under 64 KiB web cap)
            big = "a" * (50 * 1024)
            too_big = _run_async(
                project.invoke(
                    None,
                    "project.stage",
                    {"items": [{"op": "create", "path": f"b{i}.js", "expectedAbsent": True, "content": big} for i in range(4)]},
                    self._make_ctx(root, data),
                )
            )
            self.assertFalse(too_big["ok"])

            # Stage + discard cleans up without touching project
            st = _run_async(
                project.invoke(
                    None,
                    "project.stage",
                    {"items": [{"op": "create", "path": "ok.js", "expectedAbsent": True, "content": "export const ok = 1;"}]},
                    self._make_ctx(root, data),
                )
            )
            self.assertTrue(st["ok"])
            dis = _run_async(project.invoke(None, "project.discard_stage", {"stageId": st["stageId"]}, self._make_ctx(root, data)))
            self.assertTrue(dis["ok"])
            self.assertTrue(dis["discarded"])
            self.assertFalse((root / "ok.js").exists())

    def test_mid_commit_failure_rolls_back_and_preserves_external_edit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "proj"
            data = Path(td) / "data"
            root.mkdir()
            data.mkdir()
            fa = root / "a.js"
            fb = root / "b.js"
            fc = root / "c.js"
            fa.write_text("const a = 1;", encoding="utf-8")
            fb.write_text("const b = 1;", encoding="utf-8")
            fc.write_text("const c = 1;", encoding="utf-8")
            va = _run_async(project.invoke(None, "project.read", {"path": "a.js"}, self._make_ctx(root, data)))["version"]
            vb = _run_async(project.invoke(None, "project.read", {"path": "b.js"}, self._make_ctx(root, data)))["version"]
            vc = _run_async(project.invoke(None, "project.read", {"path": "c.js"}, self._make_ctx(root, data)))["version"]

            st = _run_async(
                project.invoke(
                    None,
                    "project.stage",
                    {
                        "items": [
                            {"op": "replace", "path": "a.js", "baseVersion": va, "content": "const a = 2;"},
                            {"op": "replace", "path": "b.js", "baseVersion": vb, "content": "const b = 2;"},
                            {"op": "replace", "path": "c.js", "baseVersion": vc, "content": "const c = 2;"},
                        ]
                    },
                    self._make_ctx(root, data),
                )
            )
            self.assertTrue(st["ok"])

            real_protected = project._protected_replace

            def _faulty_protected(src, dst, backup_path):
                dst_name = Path(str(dst)).name
                if dst_name == "c.js":
                    # Simulate user hand-editing b.js right before c.js fails!
                    fb.write_text("const b = 999_USER;", encoding="utf-8")
                    raise OSError("simulated disk failure on c.js")
                return real_protected(src, dst, backup_path)

            with patch.object(project, "_protected_replace", side_effect=_faulty_protected):
                cm = _run_async(
                    project.invoke(
                        None,
                        "project.commit_stage",
                        {"stageId": st["stageId"], "manifestDigest": st["manifestDigest"]},
                        self._make_ctx(root, data, call_id="cm_fail"),
                    )
                )
            self.assertFalse(cm["ok"])
            self.assertEqual(cm["status"], "partial")
            # a.js rolled back cleanly, b.js user manual edit preserved as conflict, c.js untouched!
            self.assertEqual(fa.read_text(encoding="utf-8"), "const a = 1;")
            self.assertEqual(fb.read_text(encoding="utf-8"), "const b = 999_USER;")
            self.assertEqual(fc.read_text(encoding="utf-8"), "const c = 1;")
            self.assertTrue(any(c["path"] == "b.js" for c in cm["conflicts"]))


class TestPhase21StageSafetyAndLoopWiring(unittest.IsolatedAsyncioTestCase):
    def _make_ctx(self, root: Path, data: Path, *, call_id: str = "c1", epoch: int = 3, boot_id: str = "boot_a"):
        return {
            "projectId": "p1",
            "sessionId": "s1",
            "runId": "r1",
            "callId": call_id,
            "engineKind": "web",
            "mode": "agent",
            "worker": False,
            "root": root,
            "dataDir": data,
            "scopeEpoch": epoch,
            "scopeBootId": boot_id,
            "context_ok": lambda: True,
        }

    async def test_p001_external_save_after_stage_preserves_manual_edit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "proj"
            data = Path(td) / "data"
            root.mkdir()
            data.mkdir()
            fb = root / "b.js"
            fa = root / "a.js"
            fb.write_text("const before = 0;", encoding="utf-8")
            ctx = self._make_ctx(root, data)
            ver = (await project.invoke(None, "project.read", {"path": "b.js"}, ctx))["version"]
            st = await project.invoke(
                None,
                "project.stage",
                {
                    "items": [
                        {"op": "create", "path": "a.js", "expectedAbsent": True, "content": "const a = 1;"},
                        {"op": "replace", "path": "b.js", "baseVersion": ver, "content": "const ai = 2;"},
                    ]
                },
                ctx,
            )
            self.assertTrue(st["ok"], st)
            orig_stage = project._stage
            seen = []

            def _after_stage(*a, **kw):
                out = orig_stage(*a, **kw)
                if a[1] == "const ai = 2;" and not seen:
                    fb.write_text("const artist = 3;", encoding="utf-8")
                    seen.append("saved")
                return out

            with patch.object(project, "_stage", side_effect=_after_stage):
                cm = await project.invoke(
                    None,
                    "project.commit_stage",
                    {"stageId": st["stageId"], "manifestDigest": st["manifestDigest"]},
                    self._make_ctx(root, data, call_id="c2"),
                )
            self.assertEqual(seen, ["saved"])
            self.assertFalse(cm["ok"])
            self.assertEqual(cm["errorCode"], "STAGING_CONFLICT")
            self.assertEqual(fb.read_text(encoding="utf-8"), "const artist = 3;")
            self.assertFalse(fa.exists())

    async def test_p002_readback_errors_first_mid_last_and_persistent_unknown(self) -> None:
        for fail_name in ("a.js", "b.js", "c.js"):
            with tempfile.TemporaryDirectory() as td:
                root = Path(td) / "proj"
                data = Path(td) / "data"
                root.mkdir()
                data.mkdir()
                fa, fb, fc = root / "a.js", root / "b.js", root / "c.js"
                fa.write_text("const a0 = 0;", encoding="utf-8")
                fb.write_text("const b0 = 0;", encoding="utf-8")
                fc.write_text("const c0 = 0;", encoding="utf-8")
                ctx = self._make_ctx(root, data)
                va = (await project.invoke(None, "project.read", {"path": "a.js"}, ctx))["version"]
                vb = (await project.invoke(None, "project.read", {"path": "b.js"}, ctx))["version"]
                vc = (await project.invoke(None, "project.read", {"path": "c.js"}, ctx))["version"]
                st = await project.invoke(
                    None,
                    "project.stage",
                    {
                        "items": [
                            {"op": "replace", "path": "a.js", "baseVersion": va, "content": "const a1 = 1;"},
                            {"op": "replace", "path": "b.js", "baseVersion": vb, "content": "const b1 = 1;"},
                            {"op": "replace", "path": "c.js", "baseVersion": vc, "content": "const c1 = 1;"},
                        ]
                    },
                    ctx,
                )
                orig_snap = project._snapshot
                seen = []

                def _once_fail(*a, **kw):
                    if a[1] == fail_name and not seen and (root / fail_name).read_text(encoding="utf-8").endswith("= 1;"):
                        seen.append(fail_name)
                        raise OSError(f"transient readback failure on {fail_name}")
                    return orig_snap(*a, **kw)

                with patch.object(project, "_snapshot", side_effect=_once_fail):
                    cm = await project.invoke(
                        None,
                        "project.commit_stage",
                        {"stageId": st["stageId"], "manifestDigest": st["manifestDigest"]},
                        self._make_ctx(root, data, call_id="c2"),
                    )
                self.assertEqual(seen, [fail_name])
                self.assertFalse(cm["ok"])
                self.assertEqual(cm["status"], "rolled_back", (fail_name, cm))
                self.assertFalse(cm["mutated"])
                self.assertEqual(fa.read_text(encoding="utf-8"), "const a0 = 0;")
                self.assertEqual(fb.read_text(encoding="utf-8"), "const b0 = 0;")
                self.assertEqual(fc.read_text(encoding="utf-8"), "const c0 = 0;")

        # Persistent I/O failure on b.js must report `unknown`, `mutated=True`, never `rolled_back`.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "proj"
            data = Path(td) / "data"
            root.mkdir()
            data.mkdir()
            fa, fb = root / "a.js", root / "b.js"
            fa.write_text("const a0 = 0;", encoding="utf-8")
            fb.write_text("const b0 = 0;", encoding="utf-8")
            ctx = self._make_ctx(root, data)
            va = (await project.invoke(None, "project.read", {"path": "a.js"}, ctx))["version"]
            vb = (await project.invoke(None, "project.read", {"path": "b.js"}, ctx))["version"]
            st = await project.invoke(
                None,
                "project.stage",
                {
                    "items": [
                        {"op": "replace", "path": "a.js", "baseVersion": va, "content": "const a1 = 1;"},
                        {"op": "replace", "path": "b.js", "baseVersion": vb, "content": "const b1 = 1;"},
                    ]
                },
                ctx,
            )
            orig_snap = project._snapshot

            def _persistent_fail(*a, **kw):
                if a[1] == "b.js" and fb.read_text(encoding="utf-8") == "const b1 = 1;":
                    raise OSError("persistent readback failure on b.js")
                return orig_snap(*a, **kw)

            with patch.object(project, "_snapshot", side_effect=_persistent_fail):
                cm = await project.invoke(
                    None,
                    "project.commit_stage",
                    {"stageId": st["stageId"], "manifestDigest": st["manifestDigest"]},
                    self._make_ctx(root, data, call_id="c2"),
                )
            self.assertFalse(cm["ok"])
            self.assertEqual(cm["status"], "unknown")
            self.assertTrue(cm["mutated"])
            self.assertIn("b.js", cm.get("affectedFiles", []))

            # Once disk reads recover, startup reconciliation restores b.js cleanly without touching unrelated files.
            reports = project.reconcile_pending_stage_journals(data, root, project_id="p1", session_id="s1")
            self.assertEqual(len(reports), 1)
            self.assertEqual(reports[0]["state"], "rolled_back")
            self.assertEqual(fa.read_text(encoding="utf-8"), "const a0 = 0;")
            self.assertEqual(fb.read_text(encoding="utf-8"), "const b0 = 0;")

    async def test_p002_transactions_preserves_partial_unknown_and_marks_dirty(self) -> None:
        from gas.agent.runtime import transactions
        from gas.agent.runtime.contracts import Decision

        class _FakeJournal:
            def __init__(self):
                self.marks = []
            def reserve(self, rid, tool, fp, step):
                return "call_x"
            def mark(self, key, state, report=None):
                self.marks.append((key, state, report))

        fake_agent = MagicMock()
        fake_agent.write_lock = asyncio.Lock()
        fake_agent.journal = _FakeJournal()
        fake_agent.steer_broker = MagicMock(has_pending=MagicMock(return_value=False))
        fake_agent.viewport_stream = None

        for status_val in ("partial", "unknown"):
            async def _stub_tool(_a, _n, _args, _ctx, _st=status_val):
                return {"ok": False, "verified": False, "mutated": True, "status": _st, "summary": _st}

            ctx = {
                "projectId": "p1",
                "sessionId": "s1",
                "runId": "run_1",
                "mode": "agent",
                "engineKind": "web",
                "root": Path("."),
                "context_ok": lambda: True,
                "_sourceRevisionDirty": False,
            }
            dec = Decision(kind="call", tool="project.commit_stage", args={"stageId": "s", "manifestDigest": "d"}, message="")
            res = await transactions.execute(fake_agent, ctx, dec, {"project.commit_stage": ("commit", _stub_tool)}, 1)
            self.assertEqual(res["status"], status_val)
            self.assertEqual(res["mutationStatus"], status_val)
            self.assertTrue(ctx["_sourceRevisionDirty"])

    async def test_p101_stage_epoch_and_boot_id_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "proj"
            data = Path(td) / "data"
            root.mkdir()
            data.mkdir()
            fa = root / "a.js"
            st = await project.invoke(
                None,
                "project.stage",
                {"items": [{"op": "create", "path": "a.js", "expectedAbsent": True, "content": "const a = 1;"}]},
                self._make_ctx(root, data, epoch=3, boot_id="boot_1"),
            )
            self.assertTrue(st["ok"])
            # Stale epoch on commit_stage rejected with zero disk write
            cm_epoch = await project.invoke(
                None,
                "project.commit_stage",
                {"stageId": st["stageId"], "manifestDigest": st["manifestDigest"]},
                self._make_ctx(root, data, call_id="c2", epoch=5, boot_id="boot_1"),
            )
            self.assertFalse(cm_epoch["ok"])
            self.assertEqual(cm_epoch["errorCode"], "EPOCH_STALE")
            self.assertFalse(fa.exists())
            # Stale boot_id (restart) rejected on both append and commit
            cm_boot = await project.invoke(
                None,
                "project.commit_stage",
                {"stageId": st["stageId"], "manifestDigest": st["manifestDigest"]},
                self._make_ctx(root, data, call_id="c3", epoch=3, boot_id="boot_2"),
            )
            self.assertFalse(cm_boot["ok"])
            self.assertEqual(cm_boot["errorCode"], "SCOPE_CHANGED")
            app_stale = await project.invoke(
                None,
                "project.stage",
                {
                    "stageId": st["stageId"],
                    "manifestDigest": st["manifestDigest"],
                    "items": [{"op": "create", "path": "b.js", "expectedAbsent": True, "content": "const b = 2;"}],
                },
                self._make_ctx(root, data, call_id="c4", epoch=5, boot_id="boot_1"),
            )
            self.assertFalse(app_stale["ok"])
            self.assertEqual(app_stale["errorCode"], "EPOCH_STALE")

    async def test_p103_and_p104_loop_production_wiring(self) -> None:
        from gas.engines.web.builder import _compute_source_revision
        from gas.memory.store import ProjectMemoryStore

        with tempfile.TemporaryDirectory() as td:
            data = Path(td).resolve()
            root = data / "proj_web"
            root.mkdir()
            prompts: list[dict] = []

            async def _fake_ask(_system: str, prompt: str, _images=()):
                prompts.append(json.loads(prompt))
                return {"text": json.dumps({"kind": "finish", "message": "ok", "outcome": "answer"}), "reported_model": "gpt-test"}

            with (
                patch.dict(
                    os.environ,
                    {
                        "GAMECRAFT_DATA_DIR": str(data),
                        "GAME_AGENT_STUDIO_DATA_DIR": str(data),
                        "DREAMCRAFT_DATA_DIR": str(data),
                    },
                ),
                patch("gas.config.APP_DATA_DIR", data),
                patch("gas.agent.runtime.delivery.record_turn_diagnostic"),
                patch.object(Provider, "ask", new=AsyncMock(side_effect=_fake_ask)),
            ):
                cfg = ConfigStore(data / "config.json")
                pid = cfg.add_project(str(root), "QA", "web")["activeProjectId"]
                cfg.save(
                    {
                        **cfg.load(),
                        "memoryEnabled": True,
                        "projectMemorySettings": {pid: {"enabled": True, "mode": "auto"}},
                        "engine": {
                            "provider": "openai_compat",
                            "model": "gpt-test",
                            "effort": "high",
                            "openaiBaseUrl": "http://127.0.0.1:1/v1",
                            "openaiApiKey": "fictional",
                        },
                    }
                )
                initialize_web_project(root, project_id=pid, title="QA")
                mem = ProjectMemoryStore(root / ".gamecraft" / "memory.sqlite3")
                rev = _compute_source_revision(root)
                keep_marker = "GC_AUTO_CONFIRMED_99"
                mem.remember(
                    project_id=pid,
                    authority_source="user_ui",
                    authority="confirmed",
                    category="preference",
                    title=keep_marker,
                    content="Always keep crisp pixel edges.",
                    source_revision=rev,
                )
                gone = mem.remember(
                    project_id=pid,
                    authority_source="user_ui",
                    authority="confirmed",
                    category="decision",
                    title="GC_FORGOTTEN_SECRET_DECISION",
                    content="Old forgotten note.",
                    source_revision=rev,
                )
                mem.forget(project_id=pid, memory_id=gone["memoryId"])

                db = StudioDB(data / "db.sqlite")
                sid = db.create_session(pid)["id"]
                db.upsert_session_memory(
                    session_id=sid,
                    project_id=pid,
                    summary_md=f"Keep working.\n[{gone['memoryId']}] GC_FORGOTTEN_SECRET_DECISION\nNext step ok.",
                    facts={},
                    compacted_count=1,
                )
                agent = AgentOrchestrator(cfg, db, MagicMock())
                await agent.run_turn(
                    session_id=sid,
                    user_text="Continue my game.",
                    mode="agent",
                    allow_studio=False,
                    request_id="p103_auto",
                )
                p_auto = prompts[0]
                self.assertIn("memoryFragment", p_auto)
                self.assertIn(keep_marker, json.dumps(p_auto["memoryFragment"], ensure_ascii=False))
                self.assertNotIn(gone["memoryId"], json.dumps(p_auto))
                # Cold-start capability tracker records outcome without injecting actionable advice on turn 1.
                self.assertNotIn("capabilityAdvice", p_auto)
                self.assertTrue((data / "capability_stats.json").is_file())

    async def test_phase22_late_save_subprocess_and_protected_swap_conflict(self) -> None:
        import subprocess
        import sys

        for mode in ("late_inplace", "late_swap"):
            with tempfile.TemporaryDirectory() as td:
                data = Path(td).resolve()
                root = data / "proj_web"
                root.mkdir()
                prompts: list[dict] = []
                fa = root / "src" / "a.js"
                fb = root / "src" / "b.js"
                fa.parent.mkdir(parents=True)
                fb.write_text("const before=0", encoding="utf-8")

                def _find(node, key):
                    if isinstance(node, dict) and key in node:
                        return node
                    for item in (node if isinstance(node, list) else node.values() if isinstance(node, dict) else ()):
                        found = _find(item, key)
                        if found:
                            return found
                    return None

                script = [
                    {"kind": "observe", "tool": "project.read", "args": {"path": "src/b.js"}},
                    lambda p: {
                        "kind": "call",
                        "tool": "project.stage",
                        "args": {
                            "items": [
                                {"op": "create", "path": "src/a.js", "content": "const a=1", "expectedAbsent": True},
                                {"op": "replace", "path": "src/b.js", "baseVersion": _find(p["results"], "version")["version"], "content": "const ai=2"},
                            ]
                        },
                        "final": False,
                    },
                    lambda p: {
                        "kind": "call",
                        "tool": "project.commit_stage",
                        "args": {k: _find(p["results"], "manifestDigest")[k] for k in ("stageId", "manifestDigest")},
                        "final": False,
                    },
                    {"kind": "finish", "message": "Done", "outcome": "completed"},
                ]
                queue = list(script)

                async def _fake_ask(_system: str, prompt: str, _images=()):
                    parsed = json.loads(prompt)
                    prompts.append(parsed)
                    item = queue.pop(0)
                    if callable(item):
                        item = item(parsed)
                    return {"text": json.dumps(item, ensure_ascii=False), "reported_model": "gpt-test"}

                events = []
                real_protected = project._protected_replace

                def _inject_late_save(src, dst, backup_path):
                    if Path(dst).name == "b.js" and not events:
                        writer = (
                            "import sys, os\n"
                            "from pathlib import Path\n"
                            "p = Path(sys.argv[1])\n"
                            "x = p if sys.argv[2] == 'late_inplace' else p.with_suffix('.editor.tmp')\n"
                            "x.write_text('const artist=3', encoding='utf-8')\n"
                            "if x != p: os.replace(x, p)\n"
                        )
                        subprocess.run([sys.executable, "-c", writer, str(fb), mode], check=True, timeout=5)
                        assert fb.read_text(encoding="utf-8") == "const artist=3"
                        events.append("independent_save_confirmed")
                    return real_protected(src, dst, backup_path)

                with (
                    patch.dict(
                        os.environ,
                        {
                            "GAMECRAFT_DATA_DIR": str(data),
                            "GAME_AGENT_STUDIO_DATA_DIR": str(data),
                            "DREAMCRAFT_DATA_DIR": str(data),
                        },
                    ),
                    patch("gas.config.APP_DATA_DIR", data),
                    patch("gas.agent.runtime.delivery.record_turn_diagnostic"),
                    patch.object(Provider, "ask", new=AsyncMock(side_effect=_fake_ask)),
                    patch.object(project, "_protected_replace", side_effect=_inject_late_save),
                ):
                    cfg = ConfigStore(data / "config.json")
                    pid = cfg.add_project(str(root), "QA", "web")["activeProjectId"]
                    cfg.save(
                        {
                            **cfg.load(),
                            "engine": {
                                "provider": "openai_compat",
                                "model": "gpt-test",
                                "effort": "high",
                                "openaiBaseUrl": "http://127.0.0.1:1/v1",
                                "openaiApiKey": "fictional",
                            },
                        }
                    )
                    initialize_web_project(root, project_id=pid, title="QA")
                    db = StudioDB(data / "db.sqlite")
                    sid = db.create_session(pid)["id"]
                    agent = AgentOrchestrator(cfg, db, MagicMock())
                    out = await agent.run_turn(
                        session_id=sid,
                        user_text="Update both fixture modules.",
                        mode="agent",
                        allow_studio=False,
                        request_id=f"late_{mode}",
                    )
                self.assertEqual(events, ["independent_save_confirmed"])
                self.assertEqual(fb.read_text(encoding="utf-8"), "const artist=3")
                self.assertFalse(fa.exists())
                self.assertFalse(out.get("operationVerified"))

        # Double concurrent save during swap-back must preserve conflict copies and report partial.
        with tempfile.TemporaryDirectory() as td:
            data = Path(td).resolve()
            root = data / "proj_web"
            root.mkdir()
            dst = root / "b.js"
            src = root / ".tmp_ai"
            bak = root / ".tmp_bak"
            dst.write_text("const artist_v1=3", encoding="utf-8")
            src.write_text("const ai=2", encoding="utf-8")
            real_protected = project._protected_replace
            calls = {"n": 0}

            def _double_save(s, d, b):
                calls["n"] += 1
                res = real_protected(s, d, b)
                if calls["n"] == 1:
                    # Second external save lands right before swap-back.
                    dst.write_text("const artist_v2=4", encoding="utf-8")
                return res

            with patch.object(project, "_protected_replace", side_effect=_double_save):
                swap = project._protected_swap_with_verification(
                    src=src,
                    dst=dst,
                    backup_path=bak,
                    expected_before_sha256=project.hashlib.sha256(b"const before=0").hexdigest(),
                    expected_after_sha256=project.hashlib.sha256(b"const ai=2").hexdigest(),
                    data_dir=data,
                    rel_path="b.js",
                )
            self.assertFalse(swap["ok"])
            self.assertTrue(swap["partial"])
            self.assertEqual(len(swap["conflictCopies"]), 2)
            saved_texts = {Path(p).read_text(encoding="utf-8") for p in swap["conflictCopies"]}
            self.assertEqual(saved_texts, {"const artist_v1=3", "const artist_v2=4"})

    async def test_phase22_production_reconcile_and_recreated_file_guard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data = Path(td).resolve()
            root = data / "proj_web"
            root.mkdir()
            fa = root / "src" / "a.js"
            fb = root / "src" / "b.js"
            fa.parent.mkdir(parents=True)
            fb.write_text("const before=0", encoding="utf-8")

            with (
                patch.dict(
                    os.environ,
                    {
                        "GAMECRAFT_DATA_DIR": str(data),
                        "GAME_AGENT_STUDIO_DATA_DIR": str(data),
                        "DREAMCRAFT_DATA_DIR": str(data),
                    },
                ),
                patch("gas.config.APP_DATA_DIR", data),
                patch("gas.agent.runtime.delivery.record_turn_diagnostic"),
            ):
                cfg = ConfigStore(data / "config.json")
                pid = cfg.add_project(str(root), "QA", "web")["activeProjectId"]
                cfg.save(
                    {
                        **cfg.load(),
                        "engine": {
                            "provider": "openai_compat",
                            "model": "gpt-test",
                            "effort": "high",
                            "openaiBaseUrl": "http://127.0.0.1:1/v1",
                            "openaiApiKey": "fictional",
                        },
                    }
                )
                initialize_web_project(root, project_id=pid, title="QA")
                db = StudioDB(data / "db.sqlite")
                sid = db.create_session(pid)["id"]
                agent = AgentOrchestrator(cfg, db, MagicMock())

                def _find(node, key):
                    if isinstance(node, dict) and key in node:
                        return node
                    for item in (node if isinstance(node, list) else node.values() if isinstance(node, dict) else ()):
                        found = _find(item, key)
                        if found:
                            return found
                    return None

                queue = [
                    {"kind": "observe", "tool": "project.read", "args": {"path": "src/b.js"}},
                    lambda p: {
                        "kind": "call",
                        "tool": "project.stage",
                        "args": {
                            "items": [
                                {"op": "create", "path": "src/a.js", "content": "const a=1", "expectedAbsent": True},
                                {"op": "replace", "path": "src/b.js", "baseVersion": _find(p["results"], "version")["version"], "content": "const ai=2"},
                            ]
                        },
                        "final": False,
                    },
                    lambda p: {
                        "kind": "call",
                        "tool": "project.commit_stage",
                        "args": {k: _find(p["results"], "manifestDigest")[k] for k in ("stageId", "manifestDigest")},
                        "final": False,
                    },
                    {"kind": "finish", "message": "Done", "outcome": "completed"},
                ]

                async def _fake_ask(_system: str, prompt: str, _images=()):
                    item = queue.pop(0)
                    if callable(item):
                        item = item(json.loads(prompt))
                    return {"text": json.dumps(item, ensure_ascii=False), "reported_model": "gpt-test"}

                orig_snap = project._snapshot

                def _persist_fail(*a, **kw):
                    if a[1] == "b.js" and fb.read_text(encoding="utf-8") == "const ai=2":
                        raise OSError("persistent read failure")
                    return orig_snap(*a, **kw)

                with (
                    patch.object(Provider, "ask", new=AsyncMock(side_effect=_fake_ask)),
                    patch.object(project, "_snapshot", side_effect=_persist_fail),
                ):
                    out = await agent.run_turn(
                        session_id=sid,
                        user_text="Update both fixture modules.",
                        mode="agent",
                        allow_studio=False,
                        request_id="rec_test",
                    )
                self.assertEqual(out.get("mutationStatus"), "unknown")

                # Because `src/a.js` was cleanly rolled back when `src/b.js` readback failed,
                # simulate an external user creating `src/a.js` with identical bytes after crash!
                # Reconcile MUST preserve the recreated `src/a.js` (different inode) and restore `src/b.js`.
                manifest_path = next((data / ".project-stages").glob("stage_*.json"))
                manifest_data = json.loads(manifest_path.read_text("utf-8"))
                orig_ident = manifest_data["items"][0].get("afterIdentity")
                dummy = root / "src" / "_hold.tmp"
                dummy.write_bytes(b"hold")
                fa.write_text("const a=1", encoding="utf-8")
                cur_ident = project._file_identity(os.lstat(fa))

                from gas.agent.runtime import transactions

                rec = await transactions.reconcile(agent, pid, sid, out["runId"])
                self.assertEqual(fb.read_text(encoding="utf-8"), "const before=0")
                if orig_ident and orig_ident["st_ino"] != cur_ident["st_ino"]:
                    self.assertTrue(fa.exists())
                    self.assertEqual(rec["stageReconcile"][0]["state"], "partial")
                else:
                    self.assertIn(rec["stageReconcile"][0]["state"], ("rolled_back", "partial"))
                dummy.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
