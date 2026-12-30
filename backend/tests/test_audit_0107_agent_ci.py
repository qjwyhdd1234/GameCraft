"""Regression tests for GameCraft 0.10.7 P1-19 (Agent fault safety) & P1-21 (CI workflows)."""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import yaml

from gas.agent import models as mdl
from gas.agent import orchestrator as orch
from gas.agent.runtime_policy import ReadOnlyToolCache, RuntimePolicyStore
from gas.agent.tools import LocalToolExecutor

REPO_ROOT = Path(__file__).resolve().parents[2]


class _RecordingExecutor:
    allow_studio = False

    def __init__(self, project_root: str, ret: Any = None) -> None:
        self.project_root = project_root
        self.ret = ret
        self.calls: list[tuple[str, Any]] = []
        self.studio_disconnected = False
        self.studio_disconnect_error = ""
        self.pending_decision = None
        self.loop_exhausted = False

    async def execute(self, name: str, args: Any) -> Any:
        self.calls.append((name, args))
        if isinstance(self.ret, Exception):
            raise self.ret
        if callable(self.ret):
            return self.ret(name, args)
        return self.ret

    def pop_pending_vision_images(self) -> list[tuple[Path, str]]:
        return []


def _make_orchestrator(tmp_dir: Path) -> orch.AgentOrchestrator:
    agent = orch.AgentOrchestrator.__new__(orch.AgentOrchestrator)
    agent.policy_store = RuntimePolicyStore(tmp_dir / "policy.json")
    agent._ro_cache = ReadOnlyToolCache()
    agent.steer_broker = type(
        "_NoSteer",
        (),
        {"has_pending": staticmethod(lambda _sid: False)},
    )()
    return agent


class _FakeSSEResponse:
    def __init__(self, lines: list[str], status_code: int = 200) -> None:
        self.status_code = status_code
        self.headers = {"content-type": "text/event-stream"}
        self._lines = lines

    async def __aenter__(self) -> "_FakeSSEResponse":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None

    async def aiter_lines(self):
        for ln in self._lines:
            yield ln

    async def aread(self) -> bytes:
        return b""


class _FakeHTTPClient:
    def __init__(self, lines: list[str]) -> None:
        self._lines = lines

    async def __aenter__(self) -> "_FakeHTTPClient":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None

    def stream(self, *_args, **_kwargs) -> _FakeSSEResponse:
        return _FakeSSEResponse(self._lines)


class TestP119ToolArgumentValidation(unittest.TestCase):
    def test_file_tools_reject_non_string_and_blank_args(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "proj"
            proj.mkdir()
            (proj / "existing.lua").write_text("print(1)\n", encoding="utf-8")
            lex = LocalToolExecutor(project_id="p_test", project_root=proj, studio_bridge=None)

            bad_cases = [
                ("write_file", {}),
                ("write_file", {"path": 123, "content": ["bad"]}),
                ("write_file", {"path": "   ", "content": "ok"}),
                ("write_file", {"path": "a.lua", "content": None}),
                ("write_file", {"path": "a.lua", "content": 42}),
                ("read_file", {"path": None}),
                ("read_file", {"path": 123}),
                ("read_file", {"path": ["existing.lua"]}),
                ("read_file", {"path": ""}),
                ("read_image", {"path": 123}),
                ("read_image", {"path": "a.png", "label": ["bad"]}),
                ("edit_file", {"path": 123, "target": "1", "replacement": "2"}),
                ("edit_file", {"path": "existing.lua", "target": None, "replacement": "2"}),
                ("edit_file", {"path": "existing.lua", "target": "1", "replacement": ["2"]}),
                ("list_files", {"path": 123}),
                ("studio_sync_script", {"local_path": 1, "target_container": "SSS", "instance_type": "Script"}),
                ("read_file", ["existing.lua"]),
                ("write_file", None),
            ]
            for tool_name, bad_args in bad_cases:
                with self.subTest(tool=tool_name, args=bad_args):
                    res = asyncio.run(lex.execute(tool_name, bad_args))  # type: ignore[arg-type]
                    self.assertFalse(res.get("ok"))
                    self.assertIn("invalid_argument_type:", str(res.get("error") or ""))

            # Ensure no bogus file named "123" or "a.lua" was created
            self.assertFalse((proj / "123").exists())
            self.assertFalse((proj / "a.lua").exists())

            # Valid empty content write_file still succeeds
            ok_write = asyncio.run(lex.execute("write_file", {"path": "empty.lua", "content": ""}))
            self.assertTrue(ok_write.get("ok"))
            self.assertEqual((proj / "empty.lua").read_text(encoding="utf-8"), "")


class TestP119MalformedJsonAndGemini(unittest.TestCase):
    def test_parse_tool_arguments_json_marks_invalid_and_non_dict(self) -> None:
        for bad_raw in (
            '{"path": "src/a.lua", "content": "print(1',
            '["not","a","dict"]',
            '"hello"',
            "123",
            "null",
            "true",
            ["already_list"],
        ):
            with self.subTest(raw=bad_raw):
                parsed = mdl.parse_tool_arguments_json(bad_raw)
                self.assertIn(mdl.TOOL_ARG_PARSE_ERROR_KEY, parsed)
                self.assertTrue(str(parsed[mdl.TOOL_ARG_PARSE_ERROR_KEY]))

        self.assertEqual(mdl.parse_tool_arguments_json(""), {})
        self.assertEqual(mdl.parse_tool_arguments_json(None), {})
        self.assertEqual(mdl.parse_tool_arguments_json('{"path": "a.lua"}'), {"path": "a.lua"})

    def test_parse_gemini_response_guards_non_dict_parts_and_bad_args(self) -> None:
        txt, calls, _ = mdl.parse_gemini_response(
            {
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [
                                "bad_string",
                                None,
                                42,
                                {"text": "hello"},
                                {"functionCall": {"args": {"x": 1}}},
                                {"functionCall": {"name": "   ", "args": {"x": 1}}},
                                {"functionCall": {"name": "write_file", "args": "not_dict"}},
                                {"functionCall": {"name": "read_file", "args": ["a.lua"]}},
                                {"functionCall": {"name": "list_files", "args": None}},
                                {"functionCall": {"name": "read_file", "args": {"path": "ok.lua"}}},
                            ],
                        }
                    }
                ]
            }
        )
        self.assertEqual(txt, "hello")
        self.assertEqual([c["name"] for c in calls], ["write_file", "read_file", "list_files", "read_file"])
        self.assertIn(mdl.TOOL_ARG_PARSE_ERROR_KEY, calls[0]["args"])
        self.assertIn(mdl.TOOL_ARG_PARSE_ERROR_KEY, calls[1]["args"])
        self.assertEqual(calls[2]["args"], {})
        self.assertEqual(calls[3]["args"], {"path": "ok.lua"})

        # Completely malformed top-level values never crash
        self.assertEqual(mdl.parse_gemini_response({})[:2], ("", []))
        self.assertEqual(mdl.parse_gemini_response({"candidates": ["oops"]})[:2], ("", []))

    def test_anthropic_sse_marks_truncated_and_non_dict_tool_json(self) -> None:
        # Part A: Complete SSE stream WITH content_block_stop & message_stop still marks
        # truncated/non-dict tool argument JSON with TOOL_ARG_PARSE_ERROR_KEY (never {}).
        complete_sse_lines = [
            'data: {"type":"message_start","message":{"model":"claude-test","usage":{"input_tokens":10}}}',
            'data: {"type":"content_block_start","index":0,"content_block":{"type":"tool_use","id":"tu_1","name":"write_file","input":{}}}',
            'data: {"type":"content_block_delta","index":0,"delta":{"type":"input_json_delta","partial_json":"{\\"path\\": \\"a.lua\\", \\"content\\": \\"print(1"}}',
            'data: {"type":"content_block_stop","index":0}',
            'data: {"type":"content_block_start","index":1,"content_block":{"type":"tool_use","id":"tu_2","name":"read_file","input":{}}}',
            'data: {"type":"content_block_delta","index":1,"delta":{"type":"input_json_delta","partial_json":"[\\"not_a_dict\\"]"}}',
            'data: {"type":"content_block_stop","index":1}',
            'data: {"type":"message_delta","delta":{"stop_reason":"tool_use"},"usage":{"output_tokens":12}}',
            'data: {"type":"message_stop"}',
        ]
        adapter = mdl.AnthropicAPIAdapter(api_key="k-test", base_url="https://api.anthropic.com", model="claude-test")
        with patch.object(mdl, "create_async_http_client", return_value=_FakeHTTPClient(complete_sse_lines)):
            resp = asyncio.run(adapter.messages(system_prompt="sys", messages=[{"role": "user", "content": "hi"}], stream=True))
        blocks = resp["content"]
        self.assertEqual(len(blocks), 2)
        for blk in blocks:
            self.assertIn(mdl.TOOL_ARG_PARSE_ERROR_KEY, blk["input"])

        # Part B: Truncated stream (missing content_block_stop for tu_3 and missing message_stop) MUST fail.
        truncated_sse_lines = [
            'data: {"type":"message_start","message":{"model":"claude-test","usage":{"input_tokens":10}}}',
            'data: {"type":"content_block_start","index":2,"content_block":{"type":"tool_use","id":"tu_3","name":"write_file","input":{}}}',
            'data: {"type":"content_block_delta","index":2,"delta":{"type":"input_json_delta","partial_json":"{\\"path\\": \\"cut.lua"}}',
        ]
        with patch.object(mdl, "create_async_http_client", return_value=_FakeHTTPClient(truncated_sse_lines)):
            with self.assertRaises(RuntimeError) as ctx_trunc:
                asyncio.run(adapter.messages(system_prompt="sys", messages=[{"role": "user", "content": "hi"}], stream=True))
        self.assertIn("未完成", str(ctx_trunc.exception))

        # Part C: Closed blocks but missing message_stop, SSE error event, and HTTP-200 error body MUST fail.
        no_stop_lines = [
            'data: {"type":"message_start","message":{"model":"claude-test","usage":{"input_tokens":5}}}',
            'data: {"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}',
            'data: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"partial"}}',
            'data: {"type":"content_block_stop","index":0}',
        ]
        with patch.object(mdl, "create_async_http_client", return_value=_FakeHTTPClient(no_stop_lines)):
            with self.assertRaises(RuntimeError):
                asyncio.run(adapter.messages(system_prompt="sys", messages=[{"role": "user", "content": "hi"}], stream=True))

        err_sse_lines = [
            'data: {"type":"message_start","message":{"model":"claude-test"}}',
            'data: {"type":"error","error":{"type":"overloaded_error","message":"overloaded"}}',
        ]
        with patch.object(mdl, "create_async_http_client", return_value=_FakeHTTPClient(err_sse_lines)):
            with self.assertRaises(RuntimeError):
                asyncio.run(adapter.messages(system_prompt="sys", messages=[{"role": "user", "content": "hi"}], stream=True))

        for bad_http200 in (
            {},
            {"error": {"message": "quota exceeded"}},
            {"type": "error", "error": "boom"},
            {"status": "incomplete"},
            {"stop_reason": "max_tokens"},
            {"choices": [{"finish_reason": "length", "message": {"content": "cut"}}]},
            {"candidates": [{"finishReason": "SAFETY"}]},
        ):
            with self.subTest(body=bad_http200):
                with self.assertRaises(RuntimeError):
                    mdl._checked_response(bad_http200)

    def test_execute_tool_batch_and_loops_never_execute_on_parse_error(self) -> None:
        from unittest.mock import AsyncMock
        from gas.agent.runtime.contracts import Decision
        from gas.agent.runtime.journal import Journal
        from gas.agent.runtime.providers import Provider
        from gas.agent.runtime import transactions
        from gas.config import ConfigStore
        from gas.db import StudioDB

        # Legacy direct batch/loop methods must stay removed on AgentOrchestrator.
        for removed in (
            "_execute_tool_batch",
            "_run_openai_loop",
            "_run_openai_responses_loop",
            "_run_anthropic_loop",
            "_run_gemini_loop",
        ):
            self.assertFalse(hasattr(orch.AgentOrchestrator, removed), f"legacy method {removed} must stay removed")

        # Decision.parse strictly rejects truncated, non-dict, duplicate-key, unknown-field & invalid payloads.
        for bad_decision in (
            '{"kind":"call","tool":"project.create","args":{"path":"a.lua"',
            '["not","a","dict"]',
            '{"kind":"call","kind":"finish","message":"dup"}',
            '{"kind":"call","tool":"project.create","args":{},"extra":1}',
            '{"kind":"call","tool":"project.create","args":["bad_list"]}',
            '{"kind":"call","tool":"","args":{}}',
            '{"kind":"observe","tool":"project.read","args":{},"final":true}',
            '{"kind":"finish","message":"   "}',
        ):
            with self.subTest(decision=bad_decision):
                with self.assertRaises((ValueError, TypeError)):
                    Decision.parse(bad_decision)

        # Responses output parser keeps raw truncated arguments flagged via parse_tool_arguments_json.
        _, resp_calls, _ = mdl.extract_responses_output(
            {"output": [{"type": "function_call", "call_id": "rc1", "name": "write_file", "arguments": '{"path":"x'}]}
        )
        self.assertEqual(len(resp_calls), 1)
        self.assertIn(mdl.TOOL_ARG_PARSE_ERROR_KEY, mdl.parse_tool_arguments_json(resp_calls[0]["arguments"]))

        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_p = Path(tmp)
                cfg = ConfigStore(tmp_p / "config.json")
                cfg.save(
                    {
                        "activeProjectId": "p1",
                        "projects": [{"id": "p1", "name": "P1", "root": str(tmp_p), "kind": "roblox"}],
                        "engine": {
                            "provider": "openai_compat",
                            "openaiApiKey": "k",
                            "openaiBaseUrl": "http://127.0.0.1:9999/v1",
                            "openaiModel": "gpt-test",
                            "geminiApiKeys": ["gk"],
                            "customProviders": [
                                {"id": "resp1", "protocol": "openai_responses", "apiKey": "rk", "baseUrl": "http://127.0.0.1:9999/v1", "models": ["gpt-resp"]},
                                {"id": "ant1", "protocol": "anthropic", "apiKey": "ak", "baseUrl": "https://api.anthropic.com", "models": ["claude-test"]},
                            ],
                        },
                        "ui": {"theme": "dark", "splitRatio": 0.34},
                    }
                )
                engine = cfg.load()["engine"]
                db = StudioDB(tmp_p / "studio.db")
                sess = db.create_session("p1", "parse-error-test")
                agent = orch.AgentOrchestrator(cfg, db, None)  # type: ignore[arg-type]

                # Provider._api rejects unexpected tool calls on ALL 4 protocols (no silent drop or execution).
                with patch.object(
                    mdl.OpenAICompatAdapter,
                    "chat",
                    new=AsyncMock(return_value={"choices": [{"message": {"content": "", "tool_calls": [{"id": "tc1", "function": {"name": "write_file", "arguments": '{"path":"a.lua"'}}]}}]}),
                ):
                    with self.assertRaises(ValueError):
                        await Provider(engine, "openai_compat", "gpt-test", "high").ask("sys", "go")

                with patch.object(
                    mdl.OpenAIResponsesAdapter,
                    "respond",
                    new=AsyncMock(return_value={"output": [{"type": "function_call", "call_id": "rc1", "name": "write_file", "arguments": '{"path":"x'}]}),
                ):
                    with self.assertRaises(ValueError):
                        await Provider(engine, "custom:resp1", "gpt-resp", "high").ask("sys", "go")

                with patch.object(
                    mdl.AnthropicAPIAdapter,
                    "messages",
                    new=AsyncMock(return_value={"model": "claude-test", "content": [{"type": "tool_use", "id": "ac1", "name": "write_file", "input": ["bad"]}]}),
                ):
                    with self.assertRaises(ValueError):
                        await Provider(engine, "custom:ant1", "claude-test", "high").ask("sys", "go")

                with patch.object(
                    mdl.GeminiAPIAdapter,
                    "generate",
                    new=AsyncMock(return_value={"candidates": [{"content": {"parts": [{"functionCall": {"name": "write_file", "args": "not_dict"}}]}}]}),
                ):
                    with self.assertRaises(ValueError):
                        await Provider(engine, "gemini_api", "gemini-2.5-pro", "high").ask("sys", "go")

                # transactions.execute refuses unknown tools and observe requests targeting write tools.
                called: list[str] = []

                async def _spy(_agent, name, _args, _ctx):
                    called.append(name)
                    return {"ok": True, "verified": True, "mutated": True}

                fake_reg = {"project.create": ("desc", _spy)}
                j = Journal(db)
                rid, _ = j.accept(sess["id"], "p1", "req_tx", "h1", {"studio": {}, "projectBinding": "b", "worker": False})
                tx_ctx = {"runId": rid, "callId": "", "context_ok": lambda: True, "mode": "agent", "instruction": "创建 file a.lua", "allowStudio": False, "worker": False}
                r_unknown = await transactions.execute(agent, tx_ctx, Decision("call", "", "nonexistent.tool", {}), fake_reg, 1)
                self.assertFalse(r_unknown["ok"])
                r_obs_write = await transactions.execute(agent, tx_ctx, Decision("observe", "", "project.create", {}), fake_reg, 1)
                self.assertFalse(r_obs_write["ok"])
                self.assertEqual(called, [])

                # runtime.loop.run with repeated malformed JSON stops cleanly as blocked with 0 tool calls.
                bad_stream = [
                    {"choices": [{"message": {"content": '{"kind":"call","tool":"project.create","args":{"path":"bad'}}]},
                    {"choices": [{"message": {"content": '["not_a_dict"]'}}]},
                ]
                idx = {"i": 0}

                async def _bad_chat(**_k):
                    r = bad_stream[idx["i"]]
                    idx["i"] += 1
                    return r

                with patch.object(mdl.OpenAICompatAdapter, "chat", new=AsyncMock(side_effect=_bad_chat)):
                    out = await agent.run_turn(
                        session_id=sess["id"],
                        user_text="创建 file bad.lua",
                        request_id="req_bad_json",
                        allow_studio=False,
                    )
                self.assertFalse(out["ok"])
                self.assertEqual(out["status"], "blocked")
                self.assertFalse(out["mutated"])
                # P1-04: malformed JSON error is stored as role="system" with assistantMessage=None.
                self.assertIsNone(out["assistantMessage"])
                self.assertEqual(out["systemMessage"]["role"], "system")
                self.assertEqual(out["systemMessage"]["tool_events"], [])
                self.assertFalse((tmp_p / "bad.lua").exists())

        asyncio.run(_run())


class TestP119DefaultOkAndCacheGating(unittest.TestCase):
    def test_missing_ok_with_error_fails_and_only_explicit_ok_true_is_cached(self) -> None:
        from gas.agent.runtime.contracts import Decision
        from gas.agent.runtime.journal import Journal
        from gas.agent.runtime import transactions
        from gas.config import ConfigStore
        from gas.db import StudioDB

        self.assertFalse(hasattr(orch.AgentOrchestrator, "_execute_tool_batch"))

        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_p = Path(tmp)
                cfg = ConfigStore(tmp_p / "config.json")
                cfg.save(
                    {
                        "activeProjectId": "p1",
                        "projects": [{"id": "p1", "name": "P1", "root": str(tmp_p), "kind": "roblox"}],
                        "engine": {"provider": "openai_compat", "openaiModel": "gpt-test"},
                        "ui": {"theme": "dark", "splitRatio": 0.34},
                    }
                )
                db = StudioDB(tmp_p / "studio.db")
                sess = db.create_session("p1", "gate-test")
                agent = orch.AgentOrchestrator(cfg, db, None)  # type: ignore[arg-type]
                journal = Journal(db)

                # Verify transactions.execute only records "verified" on explicit ok=True and verified=True.
                tx_cases = [
                    ("err_no_ok", {"error": "permission denied"}, "rejected"),
                    ("empty_dict", {}, "rejected"),
                    ("ok_int_one", {"ok": 1, "verified": True, "mutated": True}, "unknown"),
                    ("ok_false", {"ok": False, "error": "boom"}, "rejected"),
                    ("unverified_ok", {"ok": True, "mutated": True}, "unknown"),
                    ("non_dict_str", "ERROR: invalid", "unknown"),
                    ("none_ret", None, "unknown"),
                    ("ok_true_verified", {"ok": True, "verified": True, "mutated": True}, "verified"),
                ]
                for idx, (label, ret_val, expected_state) in enumerate(tx_cases, start=1):
                    rid, _ = journal.accept(sess["id"], "p1", f"req_tx_{idx}", f"h_{idx}", {"studio": {}, "projectBinding": "b", "worker": False})
                    # An unknown receipt freezes its target. Keep these independent
                    # handler-return cases on distinct, fully scoped resources.
                    path = f"{label}.txt"

                    async def _handler(_a, _n, _args, _ctx, _ret=ret_val):
                        return _ret

                    ctx = {
                        "root": tmp_p,
                        "projectId": "p1",
                        "sessionId": sess["id"],
                        "runId": rid,
                        "callId": "",
                        "context_ok": lambda: True,
                        "mode": "agent",
                        "instruction": "创建 file note.lua",
                        "allowStudio": False,
                        "worker": False,
                    }
                    out = await transactions.execute(
                        agent,
                        ctx,
                        Decision("call", "", "project.create", {"path": path, "content": label}),
                        {"project.create": ("desc", _handler)},
                        1,
                    )
                    self.assertEqual(out["status"], expected_state, f"{label}: expected {expected_state}, got {out}")

                # Verify ReadOnlyToolCache strict explicit ok=True gating across the 7 legacy return shapes.
                cache_cases = [
                    ("err_no_ok", {"error": "permission denied"}, False, False),
                    ("empty_dict", {}, True, False),
                    ("ok_int_one", {"ok": 1, "items": []}, True, False),
                    ("ok_false", {"ok": False, "error": "boom"}, False, False),
                    ("non_dict_str", "ERROR: invalid", False, False),
                    ("none_ret", None, False, False),
                    ("ok_true", {"ok": True, "items": ["a.lua"]}, True, True),
                ]
                for label, ret_val, expected_ok, should_cache in cache_cases:
                    agent._ro_cache.invalidate_all()
                    ex = _RecordingExecutor(str(tmp_p), ret=ret_val)
                    args = {"path": f"dir_{label}"}
                    for _ in range(2):
                        cached = agent._ro_cache.get("list_files", args, ttl_sec=30.0, scope=str(tmp_p))
                        if cached is not None:
                            res = cached
                        else:
                            res = await ex.execute("list_files", args)
                            if isinstance(res, dict) and res.get("ok") is True:
                                agent._ro_cache.put("list_files", args, res, scope=str(tmp_p))
                        eff_ok = (res.get("ok") is not False and not res.get("error")) if isinstance(res, dict) else False
                        if _ == 0:
                            self.assertIs(bool(eff_ok), expected_ok, f"{label}: expected ok={expected_ok}, got {res}")
                    self.assertEqual(len(ex.calls), 1 if should_cache else 2, f"{label}: cache gating mismatch")

        asyncio.run(_run())


class TestP121CIWorkflows(unittest.TestCase):
    def test_workflows_valid_no_missing_requirements_and_single_release_job(self) -> None:
        wf_dir = REPO_ROOT / ".github" / "workflows"
        mac_path = wf_dir / "build-macos.yml"
        rel_path = wf_dir / "release.yml"

        for p in (mac_path, rel_path):
            raw = p.read_text(encoding="utf-8")
            self.assertNotIn("backend/requirements.txt", raw, f"{p.name} must not reference missing backend/requirements.txt")
            self.assertNotIn("requirements.txt", raw, f"{p.name} must not reference non-existent requirements.txt")
            parsed = yaml.safe_load(raw)
            self.assertIsInstance(parsed, dict)
            self.assertIn("jobs", parsed)

        rel_raw = rel_path.read_text(encoding="utf-8")
        rel_data = yaml.safe_load(rel_raw)
        self.assertEqual(rel_raw.count("softprops/action-gh-release@v2"), 1)
        jobs = rel_data["jobs"]
        self.assertIn("publish-release", jobs)
        self.assertEqual(set(jobs["publish-release"]["needs"]), {"build-macos-arm64", "build-windows-x64"})
        self.assertNotEqual(jobs["build-macos-arm64"].get("runs-on"), "macos-15")
        # Security guard: self-hosted workflows must never trigger on untrusted PR events
        for wf_name, wf_data in (("release.yml", rel_data), ("build-macos.yml", yaml.safe_load(mac_path.read_text(encoding="utf-8")))):
            wf_on = wf_data.get("on") or wf_data.get(True) or {}
            if isinstance(wf_on, dict):
                self.assertNotIn("pull_request", wf_on, f"{wf_name} must not trigger on pull_request")
                self.assertNotIn("pull_request_target", wf_on, f"{wf_name} must not trigger on pull_request_target")
        pub_if = str(jobs["publish-release"].get("if") or "")
        self.assertIn("always()", pub_if)
        self.assertIn("needs.build-macos-arm64.result == 'success'", pub_if)
        self.assertIn("needs.build-windows-x64.result == 'success'", pub_if)
        pub_text = json.dumps(jobs["publish-release"], ensure_ascii=False)
        self.assertIn("release-macos-arm64", pub_text)
        self.assertIn("release-windows-x64", pub_text)
        self.assertIn("RELEASE_NOTES.md", pub_text)
        self.assertIn("softprops/action-gh-release@v2", pub_text)
        self.assertNotIn("softprops/action-gh-release@v2", json.dumps(jobs["build-macos-arm64"]))
        self.assertNotIn("softprops/action-gh-release@v2", json.dumps(jobs["build-windows-x64"]))
        self.assertIn("python3 -m pip install -e ./backend", json.dumps(jobs["build-macos-arm64"]))
        self.assertIn("python -m pip install -e ./backend", json.dumps(jobs["build-windows-x64"]))

        win_test_steps = [
            s for s in jobs["build-windows-x64"]["steps"] if s.get("name") == "Verify backend regression suite"
        ]
        self.assertEqual(len(win_test_steps), 1)
        self.assertEqual(win_test_steps[0].get("shell"), "pwsh")

        # W1-G2: Windows live 3D viewport capture dependencies must be declared and bundled in release builds,
        # and dead hidden imports must not linger.
        pyproject_raw = (REPO_ROOT / "backend" / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn("pywin32", pyproject_raw)
        self.assertIn("windows-capture", pyproject_raw)
        win_job_text = json.dumps(jobs["build-windows-x64"], ensure_ascii=False)
        self.assertIn("windows_capture", win_job_text)
        self.assertIn("win32gui", win_job_text)
        self.assertIn("win32ui", win_job_text)
        self.assertNotIn("gas.engines.procedural_tree", win_job_text)

        mac_raw = mac_path.read_text(encoding="utf-8")
        mac_data = yaml.safe_load(mac_raw)
        self.assertNotEqual(mac_data["jobs"]["build-macos-arm64"].get("runs-on"), "macos-15")
        mac_job_text = json.dumps(mac_data["jobs"]["build-macos-arm64"], ensure_ascii=False)
        self.assertIn("python3 -m pip install -e ./backend", mac_job_text)
        self.assertIn("ditto -c -k", mac_job_text)
        self.assertIn("GameCraft-${VER}-macOS-${ARCH}.zip", mac_job_text)
        self.assertIn("RELEASE_NOTES.md", mac_job_text)
        self.assertIn("body_path", mac_job_text)


if __name__ == "__main__":
    unittest.main()
