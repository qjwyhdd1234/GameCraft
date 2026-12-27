"""v0.10.12 regression tests: Codex editor-only tool hardening & safe retry, spawn timing precision, and scoped undo alias isolation."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gas.agent import models
from gas.agent.runtime import transactions
from gas.agent.runtime.contracts import digest


class _FakeDB:
    def __init__(self, path: Path, sessions: dict[str, str]):
        self.path = path
        self._sessions = dict(sessions)

    def get_session(self, session_id: str):
        pid = self._sessions.get(session_id)
        return {"id": session_id, "project_id": pid} if pid else None


class _FakeConfigStore:
    def __init__(self, projects: dict[str, dict], active_project_id: str):
        self._projects = dict(projects)
        self._active_project_id = active_project_id

    def get_project(self, project_id: str):
        return self._projects.get(project_id)

    def load(self):
        return {"activeProjectId": self._active_project_id}


class _FakeJournal:
    def __init__(self, runs: dict[tuple[str, str, str], dict], ops: dict[str, list[dict]]):
        self._runs = runs
        self._ops = ops
        self.events: list[tuple[str, str, dict]] = []
        self.undone_runs: list[str] = []
        self.partial_undos: list[tuple[str, set[str], list[str]]] = []

    def lookup(self, session: str, project: str, token: str):
        key = (session, project, token)
        if key not in self._runs:
            raise ValueError("未找到当前会话与工程下的运行记录。")
        return self._runs[key]

    def writes(self, token: str):
        return list(self._ops.get(token, []))

    def mark(self, op_id: str, state: str, result=None):
        for ops in self._ops.values():
            for op in ops:
                if op["id"] == op_id:
                    op["state"] = state
                    if result is not None:
                        op["result"] = json.dumps(result, ensure_ascii=False)
                    return

    def event(self, token: str, kind: str, data: dict):
        self.events.append((token, kind, data))

    def record_partial_undo(self, token: str, *, undone_ids, remaining_ids):
        self.partial_undos.append((token, set(undone_ids), list(remaining_ids)))

    def record_undo(self, token: str):
        self.undone_runs.append(token)


class _FakeAgent:
    def __init__(self, db, config_store, journal, active_session: str):
        self.db = db
        self.config_store = config_store
        self.journal = journal
        self.write_lock = asyncio.Lock()
        self._active_session = active_session

    def get_active_session(self):
        return self._active_session


def _build_undo_fixture(tmp_path: Path):
    proj_a = {"id": "proj_a", "root": str(tmp_path / "a"), "engineKind": "web"}
    proj_b = {"id": "proj_b", "root": str(tmp_path / "b"), "engineKind": "web"}
    Path(proj_a["root"]).mkdir(parents=True, exist_ok=True)
    Path(proj_b["root"]).mkdir(parents=True, exist_ok=True)
    scope_a = json.dumps({"projectBinding": digest(proj_a), "studio": {}, "worker": False})
    scope_b = json.dumps({"projectBinding": digest(proj_b), "studio": {}, "worker": False})
    runs = {
        ("sess_a", "proj_a", "run_a1"): {"run": "run_a1", "state": "completed", "scope": scope_a},
        ("sess_b", "proj_b", "run_b1"): {"run": "run_b1", "state": "completed", "scope": scope_b},
        ("sess_other", "proj_a", "run_a_other"): {"run": "run_a_other", "state": "completed", "scope": scope_a},
    }
    ops = {
        "run_a1": [
            {
                "id": "call_primary_001",
                "tool": "project.patch",
                "state": "verified",
                "result": json.dumps({
                    "ok": True,
                    "verified": True,
                    "mutated": True,
                    "target": "src/game.js",
                    "undoToken": "project_tok_001",
                    "callId": "call_alias_unique_001",
                    "operationId": "op_alias_unique_001",
                }),
            },
            {
                "id": "call_already_undone_002",
                "tool": "project.patch",
                "state": "undone",
                "result": json.dumps({
                    "ok": True,
                    "verified": True,
                    "mutated": True,
                    "target": "src/hud.js",
                    "undoToken": "project_tok_002",
                    "callId": "call_alias_undone_002",
                }),
            },
        ],
        "run_b1": [
            {
                "id": "call_proj_b_001",
                "tool": "project.patch",
                "state": "verified",
                "result": json.dumps({
                    "ok": True,
                    "verified": True,
                    "mutated": True,
                    "target": "src/game.js",
                    "undoToken": "project_tok_b1",
                    "callId": "call_alias_proj_b",
                }),
            },
        ],
        "run_a_other": [
            {
                "id": "call_sess_other_001",
                "tool": "project.patch",
                "state": "verified",
                "result": json.dumps({
                    "ok": True,
                    "verified": True,
                    "mutated": True,
                    "target": "src/game.js",
                    "undoToken": "project_tok_s_other",
                    "callId": "call_alias_sess_other",
                }),
            },
        ],
    }
    db = _FakeDB(tmp_path / "data" / "db.sqlite", {"sess_a": "proj_a", "sess_b": "proj_b", "sess_other": "proj_a"})
    cfg = _FakeConfigStore({"proj_a": proj_a, "proj_b": proj_b}, "proj_a")
    journal = _FakeJournal(runs, ops)
    agent = _FakeAgent(db, cfg, journal, "sess_a")
    return agent, journal


class TestCodexExecHardening(unittest.TestCase):
    def test_editor_only_adds_safe_no_tool_flags_when_supported(self) -> None:
        args = models.codex_exec_args(
            "codex",
            "gpt-6.3-astra",
            "high",
            "plan",
            editor_only=True,
            supported_flags={"--ephemeral", "--ignore-user-config", "--ignore-rules", "--no-subagents", "--no-read-memories", "--web-search", "--disable"},
            disabled_features={"shell_tool", "apps"},
        )
        self.assertIn("--ephemeral", args)
        self.assertIn("--no-subagents", args)
        self.assertIn("--no-read-memories", args)
        self.assertEqual(args[args.index("--web-search") + 1], "disabled")
        disable_vals = [args[i + 1] for i, tok in enumerate(args) if tok == "--disable"]
        self.assertEqual(disable_vals, ["apps", "shell_tool"])

    def test_editor_only_omits_optional_flags_for_older_cli(self) -> None:
        args = models.codex_exec_args(
            "codex",
            "gpt-5",
            "medium",
            "ask",
            editor_only=True,
            supported_flags={"--ephemeral", "--sandbox"},
        )
        self.assertIn("--ephemeral", args)
        self.assertNotIn("--no-read-memories", args)
        self.assertNotIn("--web-search", args)
        self.assertNotIn("--disable", args)

    def test_editor_only_probed_features_filters_to_enabled_planner_tools(self) -> None:
        with patch.object(models, "_probe_codex_exec_flags", return_value=frozenset({"--ephemeral", "--disable", "--no-read-memories", "--web-search"})), patch.object(
            models, "_probe_codex_enabled_features", return_value=frozenset({"shell_tool", "unified_exec", "view_image", "unrelated_enabled"})
        ):
            args = models.codex_exec_args("codex", "gpt-6.3-astra", "high", "ask", editor_only=True)
        disable_vals = [args[i + 1] for i, tok in enumerate(args) if tok == "--disable"]
        self.assertEqual(disable_vals, ["shell_tool", "unified_exec"])
        self.assertIn("--no-read-memories", args)
        self.assertEqual(args[args.index("--web-search") + 1], "disabled")


class TestAgyIsolatedRetry(unittest.IsolatedAsyncioTestCase):
    async def test_guard_discards_first_process_and_restarts_in_plan_mode(self) -> None:
        # Exercise the stream reader and process teardown on Windows and macOS.
        spawn = asyncio.create_subprocess_exec
        commands = []

        async def run_stream(*args, **kwargs):
            commands.append(args)
            if len(commands) == 1:
                events = [
                    {"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "discard"}},
                    {"event": "step_update", "step_update": {"step_type": "tool", "tool_name": "read_file"}},
                ]
            else:
                events = [{"event": "result", "result": {"status": "SUCCESS", "response": '{"kind":"finish"}'}}]
            code = "print(" + repr("\n".join(map(json.dumps, events))) + ",flush=True)"
            return await spawn(sys.executable, "-c", code, **kwargs)

        with tempfile.TemporaryDirectory() as tmp, patch.object(models, "find_agy_bin", return_value="agy"), \
                patch.object(asyncio, "create_subprocess_exec", side_effect=run_stream):
            result = await models.run_local_cli_turn(
                "cli_agy", "original", Path(tmp), engine_cfg={}, model="gemini-helium-high",
                effort="high", editor_only=True, timeout=60,
            )
            self.assertEqual(list(Path(tmp).iterdir()), [])
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["text"], '{"kind":"finish"}')
        self.assertEqual(result["outer_cli_calls"], 2)
        first, second = result["cli_attempts"]
        self.assertTrue(first["intercepted"])
        self.assertEqual(first["intercept_event"], "step_update:tool")
        self.assertFalse(second["intercepted"])
        self.assertNotEqual(first["attemptId"], second["attemptId"])
        self.assertEqual(len(commands), 2)
        for cmd in commands:
            self.assertEqual(cmd[cmd.index("--mode") + 1], "plan")
            self.assertIn("--sandbox", cmd)
            self.assertIn("--no-server", cmd)
            self.assertNotIn("--resume", cmd)
            self.assertNotIn("--dangerously-skip-permissions", cmd)
        retry_prompt = commands[1][commands[1].index("-p") + 1]
        self.assertTrue(retry_prompt.startswith("original"))
        self.assertIn("禁止使用任何内置/本地工具", retry_prompt)
        self.assertNotIn("discard", retry_prompt)

    async def test_unknown_step_is_rejected_without_claiming_tool_use_or_retrying(self) -> None:
        spawn = asyncio.create_subprocess_exec
        for step, expected in (
            ({"step_type": "future_step", "state": "ERROR", "error": {"code": 429}}, "额度用尽"),
            ({"step_type": "unknown", "text_delta": "private data"}, "无法识别"),
            ("malformed", "无法识别"),
        ):
            async def run_stream(*args, **kwargs):
                event = json.dumps({"event": "step_update", "step_update": step})
                return await spawn(sys.executable, "-c", f"print({event!r})", **kwargs)

            with self.subTest(step=step), tempfile.TemporaryDirectory() as tmp, \
                    patch.object(models, "find_agy_bin", return_value="agy"), \
                    patch.object(asyncio, "create_subprocess_exec", side_effect=run_stream) as execute:
                result = await models.run_local_cli_turn(
                    "cli_agy", "original", Path(tmp), engine_cfg={}, model="gemini-helium-high",
                    effort="high", editor_only=True, timeout=60,
                )
                self.assertFalse(result["ok"])
                self.assertIn(expected, result["error"])
                self.assertNotIn("内部工具", result["error"])
                self.assertNotIn("private data", str(result))
                self.assertEqual(execute.await_count, 1)
                self.assertTrue(result["cli_attempts"][0]["intercepted"])
                self.assertEqual(result["cli_attempts"][0]["intercept_event"], "step_update:unrecognized")
                self.assertFalse(result.get("planner_tool_attempted"))

    async def test_guard_does_not_retry_indefinitely_or_on_unrelated_failures(self) -> None:
        for reason, expected in (("repeated", 2), ("quota", 1), ("dirty", 1), ("budget", 1)):
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as tmp:
                async def fail(*args):
                    if reason == "dirty":
                        (Path(tmp) / "unexpected").touch()
                    args[-1].update(cli_process_started=True, outer_cli_calls=1,
                                    planner_tool_attempted=reason != "quota")
                    raise RuntimeError(reason)

                with patch.object(models, "_execute_cli", side_effect=fail) as execute:
                    result = await models.run_local_cli_turn(
                        "cli_agy", "original", Path(tmp), engine_cfg={}, model="gemini-helium-high",
                        effort="high", editor_only=True, timeout=10 if reason == "budget" else 60,
                    )
                self.assertFalse(result["ok"])
                self.assertEqual(execute.await_count, expected)
                self.assertEqual(len(result["cli_attempts"]), expected)
                self.assertEqual(result["error"], reason)


class TestCodexRetryAndSpawnPrecision(unittest.IsolatedAsyncioTestCase):
    async def test_codex_editor_only_retries_once_and_recovers(self) -> None:
        seen_prompts: list[str] = []
        seen_resumes: list[str] = []

        async def fake_execute(provider, prompt, project_root, engine_cfg, model, effort, mode, attached_images,
                               cli_conversation_id, micro_fast, emit, timeout, editor_only, attempt):
            seen_prompts.append(prompt)
            seen_resumes.append(cli_conversation_id)
            self.assertTrue(editor_only)
            if len(seen_prompts) == 1:
                attempt.update(
                    cli_process_started=True,
                    outer_cli_calls=1,
                    process_spawn_sec=0.0024,
                    planner_tool_attempted=True,
                    planner_tool_event="item.started:command_execution",
                )
                raise RuntimeError("只读规划期间 CLI 尝试调用内部工具，已停止并丢弃回复。")
            return {
                "ok": True,
                "text": '{"kind":"observe","tool":"project.read","args":{"path":"src/game.js"}}',
                "error": None,
                "cli_process_started": True,
                "outer_cli_calls": 1,
                "process_spawn_sec": 0.0031,
                "tool_events": [],
            }

        with tempfile.TemporaryDirectory() as tmp, patch.object(models, "_execute_cli", side_effect=fake_execute):
            res = await models.run_local_cli_turn(
                "cli_codex",
                "base planner prompt",
                Path(tmp),
                engine_cfg={},
                model="gpt-6.3-astra",
                effort="high",
                mode="ask",
                editor_only=True,
                timeout=60,
            )

        self.assertTrue(res["ok"])
        self.assertEqual(res["outer_cli_calls"], 2)
        self.assertEqual(res["planner_tool_retry_count"], 1)
        self.assertEqual(res["planner_tool_retry_from_event"], "item.started:command_execution")
        self.assertFalse(res["planner_tool_attempted"])
        self.assertEqual(res["process_spawn_sec"], 0.0031)
        self.assertEqual(seen_resumes, ["", ""])
        self.assertIn("禁止使用任何内置/本地工具", seen_prompts[1])
        self.assertIn("合法 JSON 决策", seen_prompts[1])

    async def test_codex_editor_only_stops_after_second_tool_attempt(self) -> None:
        call_count = 0

        async def fake_execute(provider, prompt, project_root, engine_cfg, model, effort, mode, attached_images,
                               cli_conversation_id, micro_fast, emit, timeout, editor_only, attempt):
            nonlocal call_count
            call_count += 1
            attempt.update(
                cli_process_started=True,
                outer_cli_calls=1,
                planner_tool_attempted=True,
                planner_tool_event="item.started:mcp_tool_call",
            )
            raise RuntimeError("只读规划期间 CLI 尝试调用内部工具，已停止并丢弃回复。")

        with tempfile.TemporaryDirectory() as tmp, patch.object(models, "_execute_cli", side_effect=fake_execute):
            res = await models.run_local_cli_turn(
                "cli_codex",
                "base planner prompt",
                Path(tmp),
                engine_cfg={},
                model="gpt-6.3-astra",
                effort="high",
                mode="ask",
                editor_only=True,
                timeout=60,
            )

        self.assertFalse(res["ok"])
        self.assertEqual(call_count, 2)
        self.assertEqual(res["outer_cli_calls"], 2)
        self.assertEqual(res["planner_tool_retry_count"], 1)
        self.assertTrue(res["planner_tool_attempted"])
        self.assertIn("尝试调用内部工具", res["error"])

    async def test_codex_editor_only_does_not_retry_non_tool_error(self) -> None:
        call_count = 0

        async def fake_execute(provider, prompt, project_root, engine_cfg, model, effort, mode, attached_images,
                               cli_conversation_id, micro_fast, emit, timeout, editor_only, attempt):
            nonlocal call_count
            call_count += 1
            attempt.update(cli_process_started=True, outer_cli_calls=1)
            raise RuntimeError("Codex 额度用尽或请求受限，请检查用量后重试。")

        with tempfile.TemporaryDirectory() as tmp, patch.object(models, "_execute_cli", side_effect=fake_execute):
            res = await models.run_local_cli_turn(
                "cli_codex",
                "base planner prompt",
                Path(tmp),
                engine_cfg={},
                model="gpt-6.3-astra",
                effort="high",
                mode="ask",
                editor_only=True,
                timeout=60,
            )

        self.assertFalse(res["ok"])
        self.assertEqual(call_count, 1)
        self.assertNotIn("planner_tool_retry_count", res)

    async def test_real_subprocess_kills_tool_attempt_retries_and_reports_4dp_spawn_sec(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_bin, tempfile.TemporaryDirectory() as tmp_empty:
            state_file = Path(tmp_bin) / "attempt_count.txt"
            fake_codex = Path(tmp_bin) / "fake_codex.py"
            fake_codex.write_text(
                textwrap.dedent(
                    f"""\
                    #!{sys.executable}
                    import json, sys, time
                    from pathlib import Path

                    args = sys.argv[1:]
                    if args[:2] == ["login", "status"]:
                        sys.exit(0)
                    if args[:2] == ["exec", "--help"]:
                        print("--sandbox --json --skip-git-repo-check --ephemeral --ignore-user-config --ignore-rules --no-subagents --no-read-memories --web-search --disable")
                        sys.exit(0)
                    if args[:2] == ["features", "list"]:
                        print("shell_tool stable true")
                        sys.exit(0)

                    prompt = sys.stdin.buffer.read().decode("utf-8")
                    sf = Path({str(state_file)!r})
                    n = int(sf.read_text()) if sf.exists() else 0
                    sf.write_text(str(n + 1))

                    if n == 0:
                        print(json.dumps({{"type": "thread.started", "thread_id": "t1"}}), flush=True)
                        time.sleep(0.12)  # Must be charged even if the stream raises.
                        print(json.dumps({{"type": "item.started", "item": {{"id": "i1", "type": "command_execution", "command": "echo nope"}}}}), flush=True)
                        time.sleep(30)
                        sys.exit(0)

                    assert "禁止使用任何内置/本地工具" in prompt, "missing retry safety reminder"
                    assert "--no-read-memories" in args, "missing --no-read-memories"
                    assert "--web-search" in args and "disabled" in args, "missing --web-search disabled"
                    assert "--disable" in args and "shell_tool" in args, "missing --disable shell_tool"
                    print(json.dumps({{"type": "thread.started", "thread_id": "t2"}}), flush=True)
                    print(json.dumps({{"type": "item.completed", "item": {{"id": "m1", "type": "agent_message", "text": '{{"kind":"finish","reply":"ok"}}'}}}}), flush=True)
                    print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 10, "output_tokens": 5}}}}), flush=True)
                    """
                ),
                encoding="utf-8",
            )
            if os.name == "nt":
                launcher = Path(tmp_bin) / "fake_codex.cmd"
                launcher.write_text(f'@echo off\n"{sys.executable}" "{fake_codex}" %*\n', encoding="utf-8")
            else:
                fake_codex.chmod(fake_codex.stat().st_mode | stat.S_IXUSR)
                launcher = fake_codex

            res = await models.run_local_cli_turn(
                "cli_codex",
                "plan prompt",
                Path(tmp_empty),
                engine_cfg={"codexBin": str(launcher)},
                model="gpt-6.3-astra",
                effort="high",
                mode="ask",
                editor_only=True,
                timeout=30,
            )

        self.assertTrue(res["ok"], res)
        self.assertEqual(res["text"], '{"kind":"finish","reply":"ok"}')
        self.assertEqual(res["outer_cli_calls"], 2)
        (first_start, first_stream), (retry_start, retry_stream) = res["_cli_timing"]
        self.assertLessEqual(first_start, first_stream)
        self.assertGreaterEqual(retry_start - first_stream, 0.10)
        self.assertLessEqual(retry_start, retry_stream)
        self.assertNotIn("_stream_started_at", res)
        self.assertNotIn("_cli_timing", json.dumps(res["cli_attempts"]))
        first, second = res["cli_attempts"]
        self.assertTrue(first["intercepted"])
        self.assertIsNotNone(first["first_transport_sec"])
        self.assertGreaterEqual(first["duration_sec"], 0.10)
        self.assertIsNone(first["usage"])  # Killed before turn.completed.
        self.assertFalse(first["usage_visible"])
        self.assertEqual(second["usage"]["input_tokens"], 10)
        self.assertEqual(res["total_attempts_duration_sec"],
                         round(first["duration_sec"] + second["duration_sec"], 3))
        self.assertEqual(res["planner_tool_retry_count"], 1)
        self.assertEqual(res["planner_tool_retry_from_event"], "item.started:command_execution")
        self.assertFalse(res["planner_tool_attempted"])
        self.assertEqual(res["tool_events"], [])
        self.assertGreater(res["process_spawn_sec"], 0.0)
        self.assertEqual(res["process_spawn_sec"], round(res["process_spawn_sec"], 4))

    async def test_spawn_sec_preserves_sub_5ms_precision(self) -> None:
        class _DummyProc:
            returncode = 0
            pid = 12345
            stdin = None
            stderr = None

            class _Stdout:
                def __init__(self):
                    self._lines = [
                        json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}}).encode() + b"\n",
                        json.dumps({"type": "turn.completed"}).encode() + b"\n",
                    ]

                async def readline(self):
                    return self._lines.pop(0) if self._lines else b""

            def __init__(self):
                self.stdout = self._Stdout()

            async def wait(self):
                return 0

        ticks = iter([100.0000, 100.0000, 100.0023, 100.0024, 100.0100, 100.0120, 100.0150, 100.0200])

        def fake_perf():
            return next(ticks, 100.0300)

        with tempfile.TemporaryDirectory() as tmp_empty, patch.object(
            models, "find_codex_bin", return_value="codex"
        ), patch.object(
            models, "check_codex_login", return_value=None
        ), patch.object(
            models, "codex_exec_args", return_value=["codex", "exec", "-"]
        ), patch.object(
            models.asyncio, "create_subprocess_exec", new=AsyncMock(return_value=_DummyProc())
        ), patch.object(
            models.time, "perf_counter", side_effect=fake_perf
        ):
            res = await models.run_local_cli_turn(
                "cli_codex",
                "hi",
                Path(tmp_empty),
                engine_cfg={},
                model="gpt-6.3-astra",
                effort="high",
                mode="ask",
                editor_only=True,
                timeout=30,
            )

        self.assertTrue(res["ok"], res)
        self.assertEqual(res["process_spawn_sec"], 0.0023)


class TestTransactionsUndoAliasAndIsolation(unittest.IsolatedAsyncioTestCase):
    async def test_unique_call_id_alias_resolves_within_same_session_and_project(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            agent, journal = _build_undo_fixture(Path(tmp))
            with patch(
                "gas.agent.runtime.project.invoke",
                new=AsyncMock(return_value={"ok": True, "verified": True, "summary": "project.undo verified", "path": "src/game.js", "version": "v0"}),
            ):
                res = await transactions.undo_in_lock(
                    agent,
                    "proj_a",
                    "sess_a",
                    "run_a1",
                    operation_id="call_alias_unique_001",
                    scope="operation",
                )
        self.assertTrue(res["ok"])
        self.assertEqual(res["undone"], ["call_primary_001"])
        self.assertIn("run_a1", journal.undone_runs)

    async def test_unique_operation_id_field_alias_resolves(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            agent, _ = _build_undo_fixture(Path(tmp))
            with patch(
                "gas.agent.runtime.project.invoke",
                new=AsyncMock(return_value={"ok": True, "verified": True, "summary": "project.undo verified"}),
            ):
                res = await transactions.undo_in_lock(
                    agent,
                    "proj_a",
                    "sess_a",
                    "run_a1",
                    operation_id="op_alias_unique_001",
                    scope="operation",
                )
        self.assertTrue(res["ok"])
        self.assertEqual(res["undone"], ["call_primary_001"])

    async def test_ambiguous_call_id_alias_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            agent, journal = _build_undo_fixture(Path(tmp))
            journal._ops["run_a1"].append({
                "id": "call_primary_dup",
                "tool": "project.patch",
                "state": "verified",
                "result": json.dumps({
                    "ok": True,
                    "verified": True,
                    "mutated": True,
                    "target": "src/other.js",
                    "undoToken": "project_tok_dup",
                    "callId": "call_alias_unique_001",
                }),
            })
            with self.assertRaisesRegex(ValueError, "匹配到多条可撤销记录"):
                await transactions.undo_in_lock(
                    agent,
                    "proj_a",
                    "sess_a",
                    "run_a1",
                    operation_id="call_alias_unique_001",
                    scope="operation",
                )

    async def test_already_undone_gives_clear_message(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            agent, _ = _build_undo_fixture(Path(tmp))
            with self.assertRaisesRegex(ValueError, "已撤回，无需重复撤回"):
                await transactions.undo_in_lock(
                    agent,
                    "proj_a",
                    "sess_a",
                    "run_a1",
                    operation_id="call_alias_undone_002",
                    scope="operation",
                )

    async def test_cross_project_and_cross_session_undo_strictly_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            agent, _ = _build_undo_fixture(Path(tmp))
            # Cross-project: proj_a/sess_a trying to undo proj_b's run/callId
            with self.assertRaises(ValueError):
                await transactions.undo_in_lock(
                    agent,
                    "proj_a",
                    "sess_a",
                    "run_b1",
                    operation_id="call_alias_proj_b",
                    scope="operation",
                )
            # Cross-session: sess_a trying to undo sess_other's run/callId in same project
            with self.assertRaises(ValueError):
                await transactions.undo_in_lock(
                    agent,
                    "proj_a",
                    "sess_a",
                    "run_a_other",
                    operation_id="call_alias_sess_other",
                    scope="operation",
                )
            # Active run in proj_a cannot undo proj_b's alias even via proj_b credentials when activeProjectId=proj_a
            with self.assertRaises(ValueError):
                await transactions.undo_in_lock(
                    agent,
                    "proj_b",
                    "sess_b",
                    "run_b1",
                    operation_id="call_alias_proj_b",
                    scope="operation",
                )
            # Typo/spliced ID must NOT fuzzy-match call_primary_001
            with self.assertRaisesRegex(ValueError, "未找到指定的可撤销单步操作"):
                await transactions.undo_in_lock(
                    agent,
                    "proj_a",
                    "sess_a",
                    "run_a1",
                    operation_id="call_16faba5b11fa402b890903a4003e9f6b",
                    scope="operation",
                )


if __name__ == "__main__":
    unittest.main()
