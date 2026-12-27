"""B-Group permanent regression tests: B07, B08, B09, B10, B12 + rollback switch."""

from __future__ import annotations

import asyncio
import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gas.agent import models
from gas.agent.runtime import context_budget as cb, loop as loop_mod, providers, tools
from gas.agent.telemetry import TurnMetricsAccumulator


def _minimal_png_bytes() -> bytes:
    """Return a valid 1x1 PNG header+IHDR+IDAT+IEND payload."""
    import struct
    import zlib

    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    sig = b"\x89PNG\r\n\x1a\n"
    ihdr = _chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
    raw_scanline = b"\x00\xff\x00\x00"
    idat = _chunk(b"IDAT", zlib.compress(raw_scanline))
    iend = _chunk(b"IEND", b"")
    return sig + ihdr + idat + iend


class TestB07ToolCatalogCompaction(unittest.TestCase):
    def test_web_catalog_compacts_losslessly_with_zero_fallbacks(self) -> None:
        ctx = {
            "projectId": "p1",
            "sessionId": "s1",
            "engineKind": "web",
            "mode": "agent",
            "root": "/tmp",
            "allowStudio": False,
        }
        reg = tools.registry(ctx)
        safe_baseline = loop_mod._safe_compact_prompt_tools(reg)
        safe_len = len(json.dumps(safe_baseline, ensure_ascii=False, separators=(",", ":")))

        result = cb.compact_tools_equivalent(reg)
        self.assertTrue(result["enabled"])
        self.assertTrue(result["equivalent"], result["verification"]["mismatches"])
        self.assertEqual(result["fallbackTools"], [])
        self.assertEqual(result["toolCount"], len(reg))
        self.assertEqual(set(result["tools"].keys()), set(reg.keys()))
        # Must stay stably sorted
        self.assertEqual(list(result["tools"].keys()), sorted(reg.keys()))
        # Real measured savings vs raw while preserving full mode-scoped semantics
        self.assertLess(result["compactedChars"], result["rawChars"])
        self.assertTrue(result["semanticVerification"]["ok"], result["semanticVerification"]["violations"])
        # Critical contracts preserved (whereas _safe_compact_prompt_tools truncated/dropped them)
        self.assertIn("->", result["tools"]["project.read"])
        self.assertIn("64 KiB", result["tools"]["project.read"])
        self.assertIn("->", result["tools"]["project.search"])
        self.assertIn("Part=", result["tools"]["model.create"])
        self.assertIn("local draft", result["tools"]["model.create"].lower())
        self.assertIn("batches for frames", result["tools"]["model.create"].lower())
        self.assertIn("Edit=", result["tools"]["model.patch"])
        self.assertIn("Goal=", result["tools"]["task.create"])
        self.assertIn("Alternatively", result["tools"]["operation.history"])
        self.assertIn("unchanged", result["tools"]["operation.history"].lower())
        self.assertIn("project.commit_stage", result["tools"]["operation.history"])
        self.assertIn("read-only", result["tools"]["cloud.capabilities"].lower())
        self.assertIn("isolated_verify", result["tools"]["web.verify"])
        self.assertIn("rollback", result["tools"]["project.commit_stage"].lower())
        self.assertIn("atomic", result["tools"]["project.commit_stage"].lower())
        self.assertIn("idempotent", result["tools"]["project.commit_stage"].lower())
        # operation.recover must clearly separate preview (no file mutation) from apply (writes compensation op)
        rec_desc = result["tools"]["operation.recover"].lower()
        p_idx = rec_desc.index("mode='preview'")
        a_idx = rec_desc.index("mode='apply'")
        self.assertIn("no file mutation", rec_desc[p_idx:a_idx])
        self.assertNotIn("no file mutation", rec_desc[a_idx:])
        self.assertIn("writes an independent undoable compensation", rec_desc[a_idx:])
        # Programmatic comparison against safe_baseline confirms baseline lost contracts
        safe_ver = cb.verify_tool_catalog_equivalence(reg, safe_baseline)
        self.assertFalse(safe_ver["ok"])
        self.assertGreater(len(safe_ver["mismatches"]), 0)
        safe_sem = cb.verify_tool_semantic_contracts(reg, safe_baseline)
        self.assertFalse(safe_sem["ok"])
        self.assertGreater(len(safe_sem["violations"]), 0)

    def test_readonly_and_roblox_catalogs_equivalent_zero_fallbacks(self) -> None:
        for ctx in (
            {"projectId": "p1", "sessionId": "s1", "engineKind": "web", "mode": "ask", "root": "/tmp", "allowStudio": False},
            {"projectId": "p1", "sessionId": "s1", "engineKind": "roblox", "mode": "agent", "root": "/tmp", "allowStudio": True, "studioId": "st1"},
        ):
            with self.subTest(engine=ctx["engineKind"], mode=ctx["mode"]):
                reg = tools.registry(ctx)
                res = cb.compact_tools_equivalent(reg)
                self.assertTrue(res["equivalent"], res["verification"]["mismatches"])
                self.assertTrue(res["semanticVerification"]["ok"], res["semanticVerification"]["violations"])
                self.assertEqual(res["fallbackTools"], [])
                self.assertLess(res["compactedChars"], res["rawChars"])

    def test_independent_semantic_verifier_catches_57068b8_distortions(self) -> None:
        ctx = {"projectId": "p1", "sessionId": "s1", "engineKind": "web", "mode": "agent", "root": "/tmp", "allowStudio": False}
        reg = tools.registry(ctx)
        baseline = cb.compact_tools_equivalent(reg)["tools"]
        # Inject exact buggy outputs observed in 57068b8 review (05-生产入口探针.json).
        buggy_cases = [
            (
                "operation.recover",
                '{mode:"preview"|"apply",operationId?:str,recoveryPlanId?:str} no file mutation; session; obtain confirmation',
                "unscoped_no_file_mutation",
            ),
            (
                "operation.history",
                "{limit?:num,undoableOnly?:bool} Alternatively {operationId,path}; session; never exposes internal undo tokens",
                "missing_contract:member_diff_mode_unchanged_member",
            ),
            (
                "project.commit_stage",
                "{stageId,manifestDigest}",
                "missing_contract:rollback_on_failure",
            ),
            (
                "model.create",
                "{title:str,parts?:Part[],batches?:Part[][]} Part={name:unique,shape:block|ball|cylinder|cone|wedge,pos:[x,y,z],size:[w,h,d],color:'#RRGGBB',rot?:[rx,ry,rz],transparency?:0..1}; 1..256",
                "missing_contract:batch_frame_semantics",
            ),
        ]
        for tool_name, bad_desc, expected_issue in buggy_cases:
            with self.subTest(tool=tool_name):
                mutated = dict(baseline)
                mutated[tool_name] = bad_desc
                sem = cb.verify_tool_semantic_contracts(reg, mutated)
                self.assertFalse(sem["ok"])
                viol_map = {v["tool"]: v["issues"] for v in sem["violations"]}
                self.assertIn(tool_name, viol_map)
                self.assertIn(expected_issue, viol_map[tool_name])

    def test_semantic_verifier_failure_triggers_raw_fallback(self) -> None:
        reg = tools.registry(
            {"projectId": "p1", "sessionId": "s1", "engineKind": "web", "mode": "agent", "root": "/tmp", "allowStudio": False}
        )
        sub_reg = {"operation.recover": reg["operation.recover"]}
        bad_override = {
            **cb._SEMANTIC_PROSE_OVERRIDES,
            "operation.recover": "no file mutation; session; obtain confirmation",
        }
        with patch.dict(cb._SEMANTIC_PROSE_OVERRIDES, bad_override, clear=False):
            res = cb.compact_tools_equivalent(sub_reg, enabled=True)
        self.assertTrue(res["equivalent"])
        self.assertEqual(len(res["fallbackTools"]), 1)
        self.assertEqual(res["fallbackTools"][0]["tool"], "operation.recover")
        self.assertEqual(res["tools"]["operation.recover"], " ".join(reg["operation.recover"][0].split()))

    def test_expand_tool_description_reverses_type_aliases_safely(self) -> None:
        comp = "{name:str,enabled?:bool,count?:int,mode:'str'|'bool',meta?:obj}"
        exp = cb.expand_tool_description(comp)
        self.assertEqual(exp, "{name:string,enabled?:boolean,count?:integer,mode:'str'|'bool',meta?:object}")

    def test_verifier_catches_all_equivalence_violations(self) -> None:
        raw = {
            "demo.edit": (
                "{path:string,mode:'fast'|'safe',limit?:number} "
                "preview only; max 64 KiB; cannot specify both -> ok, version",
                None,
            ),
            "demo.other": ("{id:string} read-only", None),
        }
        cases = [
            ("missing_tool", {"demo.edit": raw["demo.edit"][0]}),
            ("dropped_param", {**{k: v[0] for k, v in raw.items()}, "demo.edit": "{path:str,mode:'fast'|'safe'} preview only; max 64 KiB; cannot specify both -> ok, version"}),
            ("optionality_flip", {**{k: v[0] for k, v in raw.items()}, "demo.edit": "{path?:str,mode:'fast'|'safe',limit?:num} preview only; max 64 KiB; cannot specify both -> ok, version"}),
            ("type_change", {**{k: v[0] for k, v in raw.items()}, "demo.edit": "{path:int,mode:'fast'|'safe',limit?:num} preview only; max 64 KiB; cannot specify both -> ok, version"}),
            ("dropped_enum", {**{k: v[0] for k, v in raw.items()}, "demo.edit": "{path:str,mode:'fast',limit?:num} preview only; max 64 KiB; cannot specify both -> ok, version"}),
            ("dropped_permission", {**{k: v[0] for k, v in raw.items()}, "demo.edit": "{path:str,mode:'fast'|'safe',limit?:num} max 64 KiB; cannot specify both -> ok, version"}),
            ("dropped_limit", {**{k: v[0] for k, v in raw.items()}, "demo.edit": "{path:str,mode:'fast'|'safe',limit?:num} preview only; cannot specify both -> ok, version"}),
            ("dropped_mutex", {**{k: v[0] for k, v in raw.items()}, "demo.edit": "{path:str,mode:'fast'|'safe',limit?:num} preview only; max 64 KiB -> ok, version"}),
            ("dropped_arrow", {**{k: v[0] for k, v in raw.items()}, "demo.edit": "{path:str,mode:'fast'|'safe',limit?:num} preview only; max 64 KiB; cannot specify both"}),
        ]
        for label, bad_comp in cases:
            with self.subTest(case=label):
                ver = cb.verify_tool_catalog_equivalence(raw, bad_comp)
                self.assertFalse(ver["ok"], f"{label} should fail equivalence verification")

    def test_disable_switch_rolls_back_tool_compaction(self) -> None:
        reg = {"demo.a": ("{path:string} read-only probe for testing", None)}
        with patch.dict(os.environ, {cb.OPT_CONTEXT_BUDGET_ENV: "0"}):
            self.assertFalse(cb.is_context_budget_enabled())
            res = cb.compact_tools_equivalent(reg)
        self.assertFalse(res["enabled"])
        self.assertEqual(res["savedChars"], 0)
        self.assertEqual(res["tools"]["demo.a"], reg["demo.a"][0])

    def test_unprovable_entry_falls_back_to_original_description(self) -> None:
        reg = {"demo.bad": ("{path:string} custom prose", None)}
        with patch.object(cb, "_compact_arg_block_reversible", return_value="{}"):
            res = cb.compact_tools_equivalent(reg, enabled=True)
        self.assertTrue(res["equivalent"])
        self.assertEqual(len(res["fallbackTools"]), 1)
        self.assertEqual(res["fallbackTools"][0]["tool"], "demo.bad")
        self.assertEqual(res["tools"]["demo.bad"], reg["demo.bad"][0])


class TestSegmentMeasurement(unittest.TestCase):
    def test_all_11_segments_conserved_sanitized_and_prefix_tracked(self) -> None:
        secret = "SUPER_SECRET_RAW_SOURCE_MARKER_98765"
        p1 = {
            "tools": {"project.read": "{path} -> content", "project.patch": "{path,oldText,newText}"},
            "mode": "agent",
            "user": f"Modify player speed {secret}",
            "history": [{"id": "h1", "role": "user", "text": secret}],
            "memory": f"pref={secret}",
            "editor": "web",
            "results": [{"tool": "project.read", "content": secret}],
            "ledger": {"checked": 1},
            "steering": [{"text": f"keep jump {secret}"}],
            "attachments": [{"evidenceId": "ev_1"}],
            "budget": {"step": 1},
        }
        p2 = copy.deepcopy(p1)
        p2["results"].append({"tool": "project.list", "entries": ["a.js"]})
        p2["budget"] = {"step": 2}

        s1_raw = cb.serialize_payload_stable(p1)
        m1 = cb.measure_payload_segments("SYSTEM_HDR", p1)
        m2 = cb.measure_payload_segments("SYSTEM_HDR", p2, prev_serialized=s1_raw)

        self.assertEqual(set(m1["segments"].keys()), set(cb.SEGMENT_NAMES))
        self.assertFalse(m1["isEstimated"])
        self.assertTrue(m1["sanitized"])
        self.assertEqual(sum(v["chars"] for v in m1["segments"].values()), m1["totalChars"])
        self.assertEqual(sum(v["utf8Bytes"] for v in m1["segments"].values()), m1["totalUtf8Bytes"])
        self.assertNotIn(secret, json.dumps(m1))
        self.assertNotIn("SYSTEM_HDR", json.dumps(m1))
        # Prefix overlap must be substantial because tools/mode/user/memory stayed identical
        self.assertGreater(m2["stablePrefixChars"], 0)
        self.assertGreater(m2["stablePrefixRatio"], 0.4)


class TestB08OutputIntegrity(unittest.TestCase):
    def test_valid_decision_is_executable(self) -> None:
        raw = '{"kind":"call","tool":"project.patch","args":{"path":"a.js","baseVersion":"v1","oldText":"1","newText":"2"}}'
        res = cb.validate_model_output_integrity(raw, expected_version="v1", base_version="v1")
        self.assertTrue(res["ok"])
        self.assertTrue(res["executable"])
        self.assertEqual(res["errorCode"], "OK")

    def test_truncation_fence_partial_args_and_version_drift(self) -> None:
        cases = [
            ("", None, None, None, "empty_output"),
            ('{"kind":"call","tool":"project.create","args":{"path":"a.js","content":"const x = 1', None, None, None, "truncated_json"),
            ('```json\n{"kind":"finish","message":"hi"}', None, None, None, "missing_closing_block"),
            ('{"kind":"call","tool":"project.patch","args":,}', None, None, None, "json_syntax_error"),
            ('{"kind":"call","tool":"project.patch","args":{"_arg_parse_error":"bad"}}', None, None, None, "partial_tool_args"),
            ('{"kind":"call","tool":"project.patch","args":"{half"}', None, None, None, "partial_tool_args"),
            ('{"kind":"call","tool":"project.patch","args":{"path":"a.js","baseVersion":"v1"}}', None, "v2", "v1", "version_drift"),
            ('{"kind":"call","tool":"project.patch","args":{"path":"a.js","baseVersion":"v1"}}', None, "v2", None, "version_drift"),
        ]
        for raw, parsed, exp_v, base_v, expected_kind in cases:
            with self.subTest(expected=expected_kind):
                res = cb.validate_model_output_integrity(raw, parsed, expected_version=exp_v, base_version=base_v)
                self.assertFalse(res["ok"])
                self.assertFalse(res["executable"])
                self.assertEqual(res["errorKind"], expected_kind)

    def test_truncated_batches_exposes_only_complete_validated_blocks(self) -> None:
        raw = (
            '{"kind":"call","tool":"model.create","args":{"title":"tower","batches":['
            '[{"name":"base","shape":"block"}],'
            '[{"name":"mid","shape":"block"}],'
            '[{"name":"top","shape":"co'
        )
        res = cb.validate_model_output_integrity(raw, expected_version="v7")
        self.assertFalse(res["ok"])
        self.assertFalse(res["executable"])
        self.assertTrue(res["truncated"])
        self.assertEqual(res["errorKind"], "truncated_json")
        cont = res["continuation"]
        self.assertIsNotNone(cont)
        self.assertTrue(cont["safeToContinue"])
        self.assertEqual(cont["validatedCount"], 2)
        self.assertEqual(cont["truncatedAtIndex"], 2)
        self.assertEqual(cont["expectedVersion"], "v7")
        self.assertEqual(cont["validatedCompleteBlocks"][0][0]["name"], "base")


class TestB09UsageAccounting(unittest.IsolatedAsyncioTestCase):
    def test_codex_vs_agy_cache_and_zero_vs_none_semantics(self) -> None:
        # Codex: input_tokens already includes cached_input_tokens
        codex_norm = models.normalize_provider_usage(
            {"input_tokens": 1000, "cached_input_tokens": 400, "output_tokens": 0, "reasoning_output_tokens": 25},
            "cli_codex",
        )
        self.assertEqual(codex_norm["prompt_tokens"], 1000)
        self.assertEqual(codex_norm["uncached_input_tokens"], 600)
        self.assertEqual(codex_norm["cached_tokens"], 400)
        self.assertEqual(codex_norm["completion_tokens"], 0)
        self.assertEqual(codex_norm["invisible_tokens"], 25)
        self.assertIsNone(codex_norm["cache_write_tokens"])
        self.assertEqual(codex_norm["usage_source"], "cli_codex")

        # AGY: input_tokens is uncached; add cache_read + cache_write
        agy_norm = models.normalize_provider_usage(
            {"input_tokens": 200, "cache_read_tokens": 800, "cache_write_tokens": 50, "output_tokens": 120, "thinking_tokens": 0},
            "cli_agy",
        )
        self.assertEqual(agy_norm["prompt_tokens"], 1050)
        self.assertEqual(agy_norm["uncached_input_tokens"], 200)
        self.assertEqual(agy_norm["cached_tokens"], 800)
        self.assertEqual(agy_norm["cache_write_tokens"], 50)
        self.assertEqual(agy_norm["completion_tokens"], 120)
        self.assertEqual(agy_norm["invisible_tokens"], 0)
        self.assertEqual(agy_norm["usage_source"], "cli_agy")

        # AGY missing input_tokens with cache_read present -> prompt_tokens MUST be None
        agy_partial = models.normalize_provider_usage({"cache_read_tokens": 5}, "cli_agy")
        self.assertIsNone(agy_partial["prompt_tokens"])
        self.assertEqual(agy_partial["cached_tokens"], 5)

        # Missing / empty usage -> all None, never fabricated 0
        empty_norm = models.normalize_provider_usage(None, "cli_codex")
        self.assertIsNone(empty_norm["prompt_tokens"])
        self.assertIsNone(empty_norm["completion_tokens"])
        self.assertIsNone(empty_norm["cached_tokens"])
        self.assertFalse(empty_norm["usage_known"])

    async def test_multi_attempt_matrix_all_recorded_with_usage_source(self) -> None:
        # Scenario 1: first attempt NO usage (tool guard), second succeeds with explicit 0 output & positive cache
        calls = 0

        async def fake_exec(provider, prompt, project_root, engine_cfg, model, effort, mode, attached_images,
                            cli_conversation_id, micro_fast, emit, timeout, editor_only, attempt):
            nonlocal calls
            calls += 1
            if calls == 1:
                attempt.update(cli_process_started=True, outer_cli_calls=1, planner_tool_attempted=True, planner_tool_event="item.started:command_execution")
                raise RuntimeError("只读规划期间 CLI 尝试调用内部工具，已停止并丢弃回复。")
            return {
                "ok": True,
                "text": '{"kind":"finish","message":"ok"}',
                "cli_process_started": True,
                "outer_cli_calls": 1,
                "usage": {"input_tokens": 500, "cached_input_tokens": 200, "output_tokens": 0},
                "usage_source": "cli_codex",
                "duration_sec": 0.5,
            }

        with tempfile.TemporaryDirectory() as tmp, patch.object(models, "_execute_cli", side_effect=fake_exec):
            res = await models.run_local_cli_turn(
                "cli_codex", "p", Path(tmp), engine_cfg={}, model="gpt-6.3-astra", effort="high", editor_only=True, timeout=60
            )
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["cli_attempts"]), 2)
        a1, a2 = res["cli_attempts"]
        self.assertEqual(a1["usage_source"], "cli_codex")
        self.assertIsNone(a1["usage"])
        self.assertIsNone(a1["usage_normalized"]["prompt_tokens"])
        self.assertEqual(a2["usage_source"], "cli_codex")
        self.assertEqual(a2["usage_normalized"]["prompt_tokens"], 500)
        self.assertEqual(a2["usage_normalized"]["cached_tokens"], 200)
        self.assertEqual(a2["usage_normalized"]["completion_tokens"], 0)

        acc = TurnMetricsAccumulator(provider="cli_codex", model="gpt-6.3-astra", effort="high")
        acc.add_cli_result(res)
        fin = acc.finalize()
        self.assertEqual(fin["inputTokens"], 500)
        self.assertEqual(fin["cacheReadTokens"], 200)
        self.assertEqual(fin["outputTokens"], 0)
        self.assertEqual(fin["usageFieldStatus"]["promptTokens"], "partial")
        self.assertEqual(fin["usageFieldStatus"]["completionTokens"], "partial")

        # Scenario 2: both attempts fail -> both retained in cli_attempts with usage_source
        calls = 0

        async def fake_both_fail(provider, prompt, project_root, engine_cfg, model, effort, mode, attached_images,
                                 cli_conversation_id, micro_fast, emit, timeout, editor_only, attempt):
            nonlocal calls
            calls += 1
            attempt.update(cli_process_started=True, outer_cli_calls=1, planner_tool_attempted=True, planner_tool_event="step_update:tool")
            raise RuntimeError("只读规划期间 CLI 尝试调用内部工具，已停止并丢弃回复。")

        with tempfile.TemporaryDirectory() as tmp, patch.object(models, "_execute_cli", side_effect=fake_both_fail):
            res2 = await models.run_local_cli_turn(
                "cli_agy", "p", Path(tmp), engine_cfg={}, model="gemini-helium-high", effort="high", editor_only=True, timeout=60
            )
        self.assertFalse(res2["ok"])
        self.assertEqual(len(res2["cli_attempts"]), 2)
        self.assertEqual(res2["cli_attempts"][0]["usage_source"], "cli_agy")
        self.assertEqual(res2["cli_attempts"][1]["usage_source"], "cli_agy")
        self.assertIsNone(res2["cli_attempts"][0]["usage_normalized"]["prompt_tokens"])


class TestB10ContextBudgetEnforcement(unittest.TestCase):
    def test_conservative_estimator_higher_for_cjk_and_always_marked_estimated(self) -> None:
        cjk = "游戏开发引擎测试" * 20  # 160 chars, naive len/4 would be 40
        est_cjk = cb.estimate_tokens_conservative(cjk)
        self.assertGreater(est_cjk, len(cjk) // 4)
        res = cb.enforce_context_budget({"user": cjk}, window_tokens=50000, output_reserve=4096)
        self.assertTrue(res["budget"]["isEstimated"])

    def test_compacts_tier3_first_and_preserves_all_must_keep_items(self) -> None:
        latest_batch = [
            {"tool": "project.read", "ok": True, "path": f"src/f{i}.js", "version": f"v{i}", "content": f"latest_{i}_data"}
            for i in range(4)
        ]
        payload = {
            "tools": {"project.read": "{path} -> content"},
            "mode": "agent",
            "user": "只改速度，不要碰跳跃。",
            "steering": [{"text": "补充约束：保持中文注释。"}],
            "pendingPlan": {"id": "plan_1", "action": "await_confirm"},
            "attachments": [{"evidenceId": "ev_img_1"}],
            "task": {"id": "t1", "goals": [{"id": "g1", "target": "src/game.js", "effect": "modify"}]},
            "history": [{"id": f"h{i}", "role": "assistant", "text": "旧对话内容 " * 120} for i in range(6)],
            "memory": "旧记忆 " * 200,
            "capabilityAdvice": {"verbose": "x" * 600},
            "results": [
                {"tool": "project.read", "ok": True, "path": "src/old.js", "version": "v0", "content": "OLD_" * 400},
                *latest_batch,
            ],
        }
        snapshot = copy.deepcopy(payload)
        res = cb.enforce_context_budget(
            payload,
            window_tokens=16000,
            output_reserve=8192,
            safety_tokens=2048,
            image_tokens=4500,  # allowance = 16000 - 8192 - 2048 - 4500 = 1260
            latest_batch_size=4,
        )
        # Never mutates input
        self.assertEqual(payload, snapshot)
        out = res["payload"]
        # Tier 1 MUST_KEEP preserved verbatim
        self.assertEqual(out["user"], snapshot["user"])
        self.assertEqual(out["steering"], snapshot["steering"])
        self.assertEqual(out["pendingPlan"], snapshot["pendingPlan"])
        self.assertEqual(out["attachments"], snapshot["attachments"])
        self.assertEqual(out["tools"], snapshot["tools"])
        self.assertEqual(out["task"], snapshot["task"])
        # Entire latest 4-read batch preserved intact
        self.assertEqual(out["results"][-4:], latest_batch)
        # Older result folded, compaction actions recorded
        self.assertTrue(out["results"][0].get("compacted"))
        self.assertTrue(res["budget"]["isEstimated"])
        self.assertGreater(len(res["budget"]["compactionActions"]), 0)

    def test_single_line_read_with_new_chars_never_swallowed_as_duplicate(self) -> None:
        short_read = {
            "tool": "project.read_range",
            "ok": True,
            "path": "src/min.js",
            "version": "v1",
            "startLine": 1,
            "endLine": 1,
            "charOffset": 0,
            "content": "var a=1;var b=2;" * 4,
            "nextCursor": "c64",
            "eof": False,
        }
        longer_read = {
            "tool": "project.read_range",
            "ok": True,
            "path": "src/min.js",
            "version": "v1",
            "startLine": 1,
            "endLine": 1,
            "charOffset": 0,
            "content": "var a=1;var b=2;" * 4 + "NEW_TAIL_CHARS_12345",
            "nextCursor": "",
            "eof": True,
        }
        payload = {
            "user": "check single line",
            "tools": {"project.read_range": "{path,startLine?,endLine?}"},
            "results": [short_read, {"tool": "project.list", "ok": True, "entries": []}, longer_read],
        }
        # Give tight budget where dedup step runs first
        res = cb.enforce_context_budget(
            payload,
            window_tokens=10600,
            output_reserve=8192,
            safety_tokens=2048,
            latest_batch_size=1,
        )
        # Dedup MUST NOT mark short_read as duplicate_read since content differs!
        dedup_actions = [a for a in res["budget"]["compactionActions"] if a["action"] == "dedup_older_reads"]
        self.assertEqual(dedup_actions, [])
        self.assertEqual(res["payload"]["results"][-1]["content"], longer_read["content"])

    def test_must_keep_exceeding_window_returns_honest_budget_deficit(self) -> None:
        payload = {
            "user": "请保留全部约束。" * 300,
            "tools": {"project.read": "{path} -> content"},
            "attachments": [{"evidenceId": "ev_keep_me"}],
        }
        res = cb.enforce_context_budget(
            payload,
            window_tokens=10500,
            output_reserve=8192,
            safety_tokens=2048,  # allowance = 260
        )
        self.assertEqual(res["payload"]["user"], payload["user"])
        self.assertEqual(res["payload"]["attachments"], payload["attachments"])
        deficit = res["budget"]["budgetDeficit"]
        self.assertIsNotNone(deficit)
        self.assertTrue(deficit["overBudget"])
        self.assertTrue(deficit["isEstimated"])
        self.assertGreater(deficit["deficitTokens"], 0)
        self.assertEqual(deficit["reason"], "must_keep_exceeds_window")

    def test_disable_switch_skips_budget_compaction(self) -> None:
        payload = {
            "user": "u",
            "history": [{"id": "h1", "role": "user", "text": "x" * 4000}],
        }
        with patch.dict(os.environ, {cb.OPT_CONTEXT_BUDGET_ENV: "0"}):
            res = cb.enforce_context_budget(payload, window_tokens=10500, output_reserve=8192, safety_tokens=2048)
        self.assertFalse(res["enabled"])
        self.assertEqual(res["budget"]["compactionActions"], [])
        self.assertEqual(res["payload"]["history"], payload["history"])


class TestB12IsolatedPlanningDiagnostics(unittest.IsolatedAsyncioTestCase):
    async def test_codex_unknown_protocol_event_not_misattributed_as_tool_and_no_retry(self) -> None:
        spawn = asyncio.create_subprocess_exec

        async def run_stream(*args, **kwargs):
            ev = json.dumps({"type": "future.notice", "message": "quota limit reached"})
            return await spawn(sys.executable, "-c", f"print({ev!r})", **kwargs)

        with tempfile.TemporaryDirectory() as tmp, patch.object(
            models, "find_codex_bin", return_value="codex"
        ), patch.object(
            models, "check_codex_login", return_value=None
        ), patch.object(
            models, "codex_exec_args", return_value=["codex", "exec", "-"]
        ), patch.object(
            asyncio, "create_subprocess_exec", side_effect=run_stream
        ) as exec_mock:
            res = await models.run_local_cli_turn(
                "cli_codex", "plan", Path(tmp), engine_cfg={}, model="gpt-6.3-astra", effort="high", editor_only=True, timeout=30
            )
        self.assertFalse(res["ok"])
        self.assertEqual(exec_mock.await_count, 1)
        self.assertTrue(res.get("planner_protocol_rejected"))
        self.assertFalse(res.get("planner_tool_attempted"))
        diag = providers.classify_planning_failure(res)
        self.assertEqual(diag["kind"], "protocol_unknown")
        self.assertFalse(diag["retryable"])
        self.assertFalse(diag["sandboxViolated"])

    def test_classify_planning_failure_distinguishes_all_kinds(self) -> None:
        self.assertEqual(
            providers.classify_planning_failure({"planner_protocol_rejected": True, "error": "x"})["kind"],
            "protocol_unknown",
        )
        self.assertEqual(
            providers.classify_planning_failure({"planner_tool_attempted": True, "error": "tool"})["kind"],
            "tool_attempt",
        )
        self.assertEqual(
            providers.classify_planning_failure({"error": "Codex 额度用尽或请求受限 (429)"})["kind"],
            "budget_insufficient",
        )
        self.assertEqual(
            providers.classify_planning_failure({"error": "当前模型通道不支持图片输入"})["kind"],
            "vision_unavailable",
        )
        self.assertEqual(
            providers.classify_planning_failure({"error": "视觉附件不可用（#0:missing_file）"})["kind"],
            "attachment_missing",
        )

    async def test_cli_agy_rejects_image_honestly_without_spawning_cli(self) -> None:
        prov = providers.Provider({}, "cli_agy", "gemini-helium-high", "high")
        self.assertFalse(prov.supports_images())
        with tempfile.TemporaryDirectory() as tmp:
            img = Path(tmp) / "shot.png"
            img.write_bytes(_minimal_png_bytes())
            with patch.object(models, "run_local_cli_turn", new=AsyncMock()) as cli_mock:
                with self.assertRaises(ValueError) as ctx:
                    await prov.ask("SYS", "see this", images=(img,))
            cli_mock.assert_not_awaited()
        receipt = getattr(ctx.exception, "visual_receipt", {})
        self.assertEqual(receipt.get("visualState"), "image_unavailable")
        self.assertEqual(receipt.get("reasonCode"), "vision_unavailable")

    async def test_missing_attachment_never_degrades_silently_to_text_only(self) -> None:
        prov = providers.Provider({"openaiApiKey": "k", "openaiBaseUrl": "http://127.0.0.1:1/v1"}, "openai_compat", "gpt-4.1", "medium")
        with patch.object(prov, "_api", new=AsyncMock()) as api_mock:
            with self.assertRaises(ValueError) as ctx:
                await prov.ask("SYS", "see missing", images=(Path("/nonexistent/does_not_exist.png"),))
            api_mock.assert_not_awaited()
        receipt = getattr(ctx.exception, "visual_receipt", {})
        self.assertEqual(receipt.get("visualState"), "image_unavailable")
        self.assertEqual(receipt.get("reasonCode"), "missing_file")

    async def test_cli_planner_runs_in_isolated_empty_temp_dir(self) -> None:
        prov = providers.Provider({}, "cli_codex", "gpt-6.3-astra", "high")
        captured: dict = {}

        async def fake_cli(provider, prompt, folder, **kwargs):
            captured["folder"] = Path(folder)
            captured["is_empty"] = list(Path(folder).iterdir()) == []
            captured["editor_only"] = kwargs.get("editor_only")
            captured["mode"] = kwargs.get("mode")
            return {
                "ok": True,
                "text": '{"kind":"finish","message":"ok"}',
                "usage": {"input_tokens": 100, "cached_input_tokens": 40, "output_tokens": 10},
                "usage_source": "cli_codex",
            }

        with patch.object(models, "run_local_cli_turn", side_effect=fake_cli):
            out = await prov.ask("SYS", "PROMPT")
        self.assertTrue(captured["is_empty"])
        self.assertTrue(captured["editor_only"])
        self.assertEqual(captured["mode"], "ask")
        self.assertNotIn("GameCraft", str(captured["folder"]))
        self.assertEqual(out["usage_normalized"]["prompt_tokens"], 100)
        self.assertEqual(out["usage_normalized"]["cached_tokens"], 40)
        self.assertEqual(out["requestMeasurement"]["wireChars"], len("SYS\nPROMPT"))
        self.assertEqual(out["requestMeasurement"]["adapterKind"], "cli")
        self.assertTrue(out["requestMeasurement"]["isEstimated"])
        self.assertTrue(out["requestMeasurement"]["sanitized"])
        self.assertNotIn("PROMPT", json.dumps(out["requestMeasurement"]))
        self.assertNotIn("SYS", json.dumps(out["requestMeasurement"]))


class TestGroupCPolicyAndTurnBounds(unittest.TestCase):
    def test_runtime_policy_provides_positive_default_and_known_model_windows(self) -> None:
        from gas.agent.runtime_policy import AgentRuntimePolicy

        pol = AgentRuntimePolicy()
        self.assertIsInstance(pol.model_window_tokens, int)
        self.assertGreater(pol.model_window_tokens, 0)
        self.assertEqual(pol.output_reserve_tokens, 8_192)
        self.assertEqual(pol.safety_margin_tokens, 2_048)
        self.assertGreaterEqual(pol.turn_soft_token_budget, pol.model_window_tokens)

        for model_name, prov, expected_min in (
            ("gemini-4-pro", "cli_agy", 1_000_000),
            ("gemini-helium-high", "cli_agy", 1_000_000),
            ("gemini-neon-fast", "gemini_api", 1_000_000),
            ("gemini-2.5-flash", "gemini_api", 1_000_000),
            ("gpt-6.3-astra", "cli_codex", 200_000),
            ("gpt-5-mini", "openai_compat", 200_000),
            ("claude-sonnet-4", "custom:1", 200_000),
        ):
            with self.subTest(model=model_name):
                tokens, src = pol.resolve_model_window(model_name, prov)
                self.assertGreaterEqual(tokens, expected_min)
                self.assertEqual(src, "known_model_capability")
                self.assertEqual(pol.resolve_model_window_tokens(model_name, prov), tokens)

        unk_tokens, unk_src = pol.resolve_model_window("totally-unknown-model-xyz", "openai_compat")
        self.assertEqual(unk_tokens, pol.model_window_tokens)
        self.assertEqual(unk_src, "conservative_default")

    def test_enforce_context_budget_defaults_never_none_and_compacts_279k(self) -> None:
        payload = {
            "user": "keep exact",
            "history": [{"id": f"m{i}", "role": "user", "content": "中" * 4500} for i in range(48)],
            "results": [{"tool": "project.read", "data": "z" * 6000} for _ in range(6)],
        }
        res = cb.enforce_context_budget(payload, latest_batch_size=1, enabled=True)
        b = res["budget"]
        self.assertIsNotNone(b["windowTokens"])
        self.assertIsNotNone(b["remainingTokens"])
        self.assertIsNotNone(b["allowanceTokens"])
        self.assertEqual(b["windowSource"], "policy_default")
        self.assertEqual(b["remainingSource"], "policy_default")
        self.assertTrue(b["isEstimated"])
        self.assertGreater(b["estimatedBeforeTokens"], 200_000)
        self.assertLessEqual(b["estimatedInputTokens"], b["allowanceTokens"])
        self.assertGreater(len(b["compactionActions"]), 0)
        self.assertIsNone(b["budgetDeficit"])
        self.assertEqual(res["payload"]["user"], "keep exact")

        # Known model passed with window_tokens=None resolves known_model_capability
        res_known = cb.enforce_context_budget(
            {"user": "hi"},
            model_name="gemini-helium-high",
            provider="cli_agy",
        )
        self.assertEqual(res_known["budget"]["windowTokens"], 1_000_000)
        self.assertEqual(res_known["budget"]["windowSource"], "known_model_capability")
        self.assertIsNotNone(res_known["budget"]["remainingTokens"])

    def test_preserve_history_turn_bounds_keeps_head_and_tail_structurally(self) -> None:
        sample = "QA_HISTORY_START" + "示意说明" * 430 + "。DO_NOT_TOUCH_FAR_TOWER"
        for lim in (2000, 1600, 800, 200):
            with self.subTest(limit=lim):
                out = cb.preserve_history_turn_bounds(sample, lim, ref="message:m1")
                self.assertLessEqual(len(out), lim)
                self.assertIn("QA_HISTORY_START", out)
                self.assertIn("DO_NOT_TOUCH_FAR_TOWER", out)
                if len(sample) > lim:
                    self.assertIn("omitted", out)
                    self.assertIn("ref=message:m1", out)
        # Single-line Chinese text with tail exception & cross-turn negation
        cjk_line = "开场目标说明" * 200 + "，但请绝对不要修改东侧塔楼的灯光配置。"
        bounded = cb.preserve_history_turn_bounds(cjk_line, 300)
        self.assertLessEqual(len(bounded), 300)
        self.assertTrue(bounded.startswith("开场目标说明"))
        self.assertTrue(bounded.endswith("不要修改东侧塔楼的灯光配置。"))

        # Short message stays verbatim
        self.assertEqual(cb.preserve_history_turn_bounds("short msg", 200), "short msg")

        # enforce_context_budget applies head+tail preservation when compacting `content` history
        hist_payload = {
            "user": "next turn",
            "history": [
                {"id": "h1", "role": "user", "content": sample},
                {"id": "h2", "role": "assistant", "content": "收到。"},
            ],
        }
        res = cb.enforce_context_budget(
            hist_payload,
            window_tokens=11_400,
            output_reserve=8_192,
            safety_tokens=2_048,  # allowance = 1160
        )
        h0 = res["payload"]["history"][0]
        self.assertTrue(h0.get("trimmed"))
        self.assertEqual(h0.get("rawRef"), "message:h1")
        self.assertIn("QA_HISTORY_START", h0["content"])
        self.assertIn("DO_NOT_TOUCH_FAR_TOWER", h0["content"])

    def test_provider_window_info_helper(self) -> None:
        prov = providers.Provider({}, "cli_codex", "gpt-6.3-astra", "high")
        info = prov.model_window_info()
        self.assertEqual(info["windowTokens"], 200_000)
        self.assertEqual(info["windowSource"], "known_model_capability")
        self.assertEqual(prov.model_window_tokens(), 200_000)

        unk = providers.Provider({"openaiApiKey": "k", "openaiBaseUrl": "http://127.0.0.1:1/v1"}, "openai_compat", "custom-local-x", "medium")
        self.assertEqual(unk.model_window_info()["windowSource"], "conservative_default")
        self.assertGreater(unk.model_window_tokens(), 0)


if __name__ == "__main__":
    unittest.main()
