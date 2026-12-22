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
        sse_lines = [
            'data: {"type":"message_start","message":{"model":"claude-test","usage":{"input_tokens":10}}}',
            'data: {"type":"content_block_start","index":0,"content_block":{"type":"tool_use","id":"tu_1","name":"write_file","input":{}}}',
            'data: {"type":"content_block_delta","index":0,"delta":{"type":"input_json_delta","partial_json":"{\\"path\\": \\"a.lua\\", \\"content\\": \\"print(1"}}',
            'data: {"type":"content_block_stop","index":0}',
            'data: {"type":"content_block_start","index":1,"content_block":{"type":"tool_use","id":"tu_2","name":"read_file","input":{}}}',
            'data: {"type":"content_block_delta","index":1,"delta":{"type":"input_json_delta","partial_json":"[\\"not_a_dict\\"]"}}',
            'data: {"type":"content_block_stop","index":1}',
            'data: {"type":"content_block_start","index":2,"content_block":{"type":"tool_use","id":"tu_3","name":"write_file","input":{}}}',
            'data: {"type":"content_block_delta","index":2,"delta":{"type":"input_json_delta","partial_json":"{\\"path\\": \\"cut.lua"}}',
            # Intentionally omit content_block_stop for index 2 to simulate mid-stream EOF
        ]
        adapter = mdl.AnthropicAPIAdapter(api_key="k-test", base_url="https://api.anthropic.com", model="claude-test")
        with patch.object(mdl, "create_async_http_client", return_value=_FakeHTTPClient(sse_lines)):
            resp = asyncio.run(adapter.messages(system_prompt="sys", messages=[{"role": "user", "content": "hi"}], stream=True))
        blocks = resp["content"]
        self.assertEqual(len(blocks), 3)
        for blk in blocks:
            self.assertIn(mdl.TOOL_ARG_PARSE_ERROR_KEY, blk["input"])

    def test_execute_tool_batch_and_loops_never_execute_on_parse_error(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_p = Path(tmp)
                agent = _make_orchestrator(tmp_p)
                ex = _RecordingExecutor(str(tmp_p), ret={"ok": True})
                events: list[dict[str, Any]] = []

                async def emit(ev: dict[str, Any]) -> None:
                    events.append(ev)

                # Direct _execute_tool_batch with _arg_parse_error and list args
                te: list[dict[str, Any]] = []
                res = await agent._execute_tool_batch(
                    [
                        ("c1", "write_file", {mdl.TOOL_ARG_PARSE_ERROR_KEY: "JSON parse error: bad"}),
                        ("c2", "read_file", ["bad_list"]),  # type: ignore[list-item]
                    ],
                    executor=ex,  # type: ignore[arg-type]
                    emit=emit,
                    tool_events=te,
                )
                self.assertEqual(len(ex.calls), 0)
                for item, ev in zip(res, te):
                    self.assertFalse(item["ok"])
                    self.assertEqual(item["error"], "invalid_tool_arguments_json")
                    self.assertFalse(ev["ok"])

                # OpenAI Chat loop with truncated JSON & non-dict JSON
                oai_calls = [
                    {
                        "choices": [
                            {
                                "message": {
                                    "content": "",
                                    "tool_calls": [
                                        {"id": "tc1", "type": "function", "function": {"name": "write_file", "arguments": '{"path":"a.lua"'}},
                                        {"id": "tc2", "type": "function", "function": {"name": "read_file", "arguments": '["nope"]'}},
                                    ],
                                }
                            }
                        ]
                    },
                    {"choices": [{"message": {"content": "done"}}]},
                ]

                class _FakeOAI:
                    def __init__(self, **_k):
                        self.i = 0

                    async def chat(self, **_k):
                        r = oai_calls[self.i]
                        self.i += 1
                        return r

                te_o: list[dict[str, Any]] = []
                with patch.object(orch, "OpenAICompatAdapter", _FakeOAI):
                    await agent._run_openai_loop(
                        api_key="k",
                        base_url="http://127.0.0.1:9999/v1",
                        model="gpt-test",
                        history=[],
                        enriched_prompt="go",
                        attached_images=[],
                        executor=ex,  # type: ignore[arg-type]
                        tool_events=te_o,
                        emit=emit,
                    )
                self.assertEqual(len(ex.calls), 0)
                self.assertEqual(len(te_o), 2)
                self.assertTrue(all(not e["ok"] and "invalid_tool_arguments_json" in e["error"] for e in te_o))

                # OpenAI Responses loop with truncated JSON
                resp_calls = [
                    {"output": [{"type": "function_call", "call_id": "rc1", "name": "write_file", "arguments": '{"path":"x'}]},
                    {"output": [{"type": "message", "content": [{"type": "output_text", "text": "done"}]}]},
                ]

                class _FakeResp:
                    def __init__(self, **_k):
                        self.i = 0

                    async def respond(self, **_k):
                        r = resp_calls[self.i]
                        self.i += 1
                        return r

                te_r: list[dict[str, Any]] = []
                with patch.object(orch, "OpenAIResponsesAdapter", _FakeResp):
                    await agent._run_openai_responses_loop(
                        api_key="k",
                        base_url="http://127.0.0.1:9999/v1",
                        model="gpt-test",
                        history=[],
                        enriched_prompt="go",
                        attached_images=[],
                        executor=ex,  # type: ignore[arg-type]
                        tool_events=te_r,
                        emit=emit,
                    )
                self.assertEqual(len(ex.calls), 0)
                self.assertEqual(len(te_r), 1)
                self.assertFalse(te_r[0]["ok"])
                self.assertIn("invalid_tool_arguments_json", te_r[0]["error"])

                # Anthropic loop with non-dict input
                ant_calls = [
                    {"model": "claude-test", "content": [{"type": "tool_use", "id": "ac1", "name": "write_file", "input": ["bad"]}]},
                    {"model": "claude-test", "content": [{"type": "text", "text": "done"}]},
                ]

                class _FakeAnt:
                    def __init__(self, **_k):
                        self.i = 0

                    async def messages(self, **_k):
                        r = ant_calls[self.i]
                        self.i += 1
                        return r

                te_a: list[dict[str, Any]] = []
                with patch.object(orch, "AnthropicAPIAdapter", _FakeAnt):
                    await agent._run_anthropic_loop(
                        api_key="k",
                        base_url="https://api.anthropic.com",
                        model="claude-test",
                        history=[],
                        enriched_prompt="go",
                        attached_images=[],
                        executor=ex,  # type: ignore[arg-type]
                        tool_events=te_a,
                        emit=emit,
                    )
                self.assertEqual(len(ex.calls), 0)
                self.assertEqual(len(te_a), 1)
                self.assertFalse(te_a[0]["ok"])
                self.assertIn("invalid_tool_arguments_json", te_a[0]["error"])

        asyncio.run(_run())


class TestP119DefaultOkAndCacheGating(unittest.TestCase):
    def test_missing_ok_with_error_fails_and_only_explicit_ok_true_is_cached(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_p = Path(tmp)
                agent = _make_orchestrator(tmp_p)

                async def emit(_ev: dict[str, Any]) -> None:
                    return None

                cases = [
                    ("err_no_ok", {"error": "permission denied"}, False, False),
                    ("empty_dict", {}, True, False),
                    ("ok_int_one", {"ok": 1, "items": []}, True, False),
                    ("ok_false", {"ok": False, "error": "boom"}, False, False),
                    ("non_dict_str", "ERROR: invalid", False, False),
                    ("none_ret", None, False, False),
                    ("ok_true", {"ok": True, "items": ["a.lua"]}, True, True),
                ]
                for label, ret_val, expected_ok, should_cache in cases:
                    agent._ro_cache.invalidate_all()
                    ex = _RecordingExecutor(str(tmp_p), ret=ret_val)
                    te1: list[dict[str, Any]] = []
                    te2: list[dict[str, Any]] = []
                    args = {"path": f"dir_{label}"}
                    await agent._execute_tool_batch([("c1", "list_files", args)], executor=ex, emit=emit, tool_events=te1)  # type: ignore[arg-type]
                    self.assertIs(te1[0]["ok"], expected_ok, f"{label}: expected ok={expected_ok}, got {te1[0]}")
                    await agent._execute_tool_batch([("c2", "list_files", args)], executor=ex, emit=emit, tool_events=te2)  # type: ignore[arg-type]
                    expected_calls = 1 if should_cache else 2
                    self.assertEqual(len(ex.calls), expected_calls, f"{label}: cache gating mismatch")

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
