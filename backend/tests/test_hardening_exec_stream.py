"""Tests for live incremental streaming, truncation, timeout, and godot4 allowlist in workspace_exec.runner."""

from __future__ import annotations

import asyncio
import sys
import tempfile
import time
import unittest
from pathlib import Path

from gas.engines.workspace_exec import (
    ALLOWED_EXECUTABLES,
    MAX_OUTPUT_CHARS,
    SandboxPolicyError,
    classify_command_policy,
    run_sandboxed_command,
)


class TestHardeningExecStream(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="gc_exec_stream_")
        self.proj = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write_test_script(self, filename: str, body: str) -> list[str]:
        (self.proj / filename).write_text(body, encoding="utf-8")
        return [sys.executable, "-m", "unittest", filename]

    async def test_live_incremental_stdout_and_stderr_streaming(self) -> None:
        argv = self._write_test_script(
            "test_live_chunks.py",
            "import sys, time, unittest\n"
            "class T(unittest.TestCase):\n"
            "    def test_emit(self):\n"
            "        sys.stdout.write('chunk-1\\n')\n"
            "        sys.stdout.flush()\n"
            "        sys.stderr.write('err-1\\n')\n"
            "        sys.stderr.flush()\n"
            "        time.sleep(0.25)\n"
            "        sys.stdout.write('chunk-2\\n')\n"
            "        sys.stdout.flush()\n",
        )
        events: list[tuple[str, str, float]] = []

        def _on_chunk(stream_name: str, text: str) -> None:
            events.append((stream_name, text, time.monotonic()))

        t_start = time.monotonic()
        res = await run_sandboxed_command(
            project_root=self.proj,
            argv=argv,
            timeout_sec=10.0,
            on_output_chunk=_on_chunk,
        )
        t_done = time.monotonic()

        self.assertEqual(res["exitCode"], 0, res)
        self.assertFalse(res["timedOut"])
        self.assertFalse(res["truncated"])
        self.assertIn("chunk-1", res["stdout"])
        self.assertIn("chunk-2", res["stdout"])
        self.assertIn("err-1", res["stderr"])

        t_chunk1 = next(ts for s, txt, ts in events if s == "stdout" and "chunk-1" in txt)
        t_chunk2 = next(ts for s, txt, ts in events if s == "stdout" and "chunk-2" in txt)
        self.assertTrue(any(s == "stderr" and "err-1" in txt for s, txt, _ in events))
        # chunk-1 must arrive live before chunk-2 / subprocess exit.
        self.assertGreaterEqual(t_chunk2 - t_chunk1, 0.15)
        self.assertLess(t_chunk1 - t_start, (t_done - t_start) - 0.15)

    async def test_backward_compatibility_without_callback(self) -> None:
        argv = self._write_test_script(
            "test_compat.py",
            "import sys, unittest\n"
            "class T(unittest.TestCase):\n"
            "    def test_ok(self):\n"
            "        sys.stdout.write('hello-compat\\n')\n"
            "        sys.stdout.flush()\n",
        )
        expected_keys = {
            "exe",
            "argv",
            "cwd",
            "readOnly",
            "exitCode",
            "timedOut",
            "durationMs",
            "stdout",
            "stderr",
            "truncated",
        }
        for use_none in (False, True):
            with self.subTest(use_none=use_none):
                if use_none:
                    res = await run_sandboxed_command(project_root=self.proj, argv=argv, on_output_chunk=None)
                else:
                    res = await run_sandboxed_command(project_root=self.proj, argv=argv)
                self.assertEqual(set(res.keys()), expected_keys)
                self.assertEqual(res["exitCode"], 0)
                self.assertFalse(res["timedOut"])
                self.assertFalse(res["truncated"])
                self.assertTrue(res["readOnly"])
                self.assertIn("hello-compat", res["stdout"])

    async def test_callback_exception_resilience(self) -> None:
        argv = self._write_test_script(
            "test_cb_error.py",
            "import sys, unittest\n"
            "class T(unittest.TestCase):\n"
            "    def test_ok(self):\n"
            "        sys.stdout.write('stdout-intact\\n')\n"
            "        sys.stdout.flush()\n"
            "        sys.stderr.write('stderr-intact\\n')\n"
            "        sys.stderr.flush()\n",
        )
        calls = 0

        def _boom(stream_name: str, text: str) -> None:
            nonlocal calls
            calls += 1
            raise RuntimeError(f"callback failed on {stream_name}: {text}")

        res = await run_sandboxed_command(
            project_root=self.proj,
            argv=argv,
            on_output_chunk=_boom,
        )
        self.assertGreater(calls, 0)
        self.assertEqual(res["exitCode"], 0)
        self.assertFalse(res["timedOut"])
        self.assertIn("stdout-intact", res["stdout"])
        self.assertIn("stderr-intact", res["stderr"])

    async def test_timeout_kills_process_and_keeps_partial_output(self) -> None:
        argv = self._write_test_script(
            "test_timeout.py",
            "import sys, time, unittest\n"
            "class T(unittest.TestCase):\n"
            "    def test_hang(self):\n"
            "        sys.stdout.write('before-timeout\\n')\n"
            "        sys.stdout.flush()\n"
            "        time.sleep(5.0)\n",
        )
        seen: list[tuple[str, str]] = []
        t0 = time.monotonic()
        res = await run_sandboxed_command(
            project_root=self.proj,
            argv=argv,
            timeout_sec=1.0,
            on_output_chunk=lambda s, txt: seen.append((s, txt)),
        )
        elapsed = time.monotonic() - t0

        self.assertTrue(res["timedOut"])
        self.assertLess(elapsed, 4.0)
        self.assertIn("before-timeout", res["stdout"])
        self.assertIn("before-timeout", "".join(txt for s, txt in seen if s == "stdout"))

    async def test_truncation_bounds_output_and_callback_invocations(self) -> None:
        argv = self._write_test_script(
            "test_truncate.py",
            "import sys, time, unittest\n"
            "class T(unittest.TestCase):\n"
            "    def test_flood(self):\n"
            "        for i in range(40):\n"
            "            sys.stdout.write('X' * 100 + '\\n')\n"
            "            sys.stdout.flush()\n"
            "            time.sleep(0.005)\n",
        )
        stdout_chunks: list[str] = []

        res = await run_sandboxed_command(
            project_root=self.proj,
            argv=argv,
            timeout_sec=10.0,
            max_output_chars=250,
            on_output_chunk=lambda s, txt: stdout_chunks.append(txt) if s == "stdout" else None,
        )
        self.assertEqual(res["exitCode"], 0, res)
        self.assertTrue(res["truncated"])
        self.assertEqual(len(res["stdout"]), 250)
        self.assertEqual("".join(stdout_chunks), res["stdout"])
        # Once truncated at 250 chars (~3 chunks), remaining ~37 writes must not invoke callback.
        self.assertLess(len(stdout_chunks), 10)

        # Verify default MAX_OUTPUT_CHARS cap also triggers accurately.
        argv_big = self._write_test_script(
            "test_truncate_default.py",
            f"import sys, unittest\n"
            f"class T(unittest.TestCase):\n"
            f"    def test_big(self):\n"
            f"        sys.stdout.write('Z' * ({MAX_OUTPUT_CHARS} + 2000))\n"
            f"        sys.stdout.flush()\n",
        )
        big_chunks: list[str] = []
        res_big = await run_sandboxed_command(
            project_root=self.proj,
            argv=argv_big,
            on_output_chunk=lambda s, txt: big_chunks.append(txt) if s == "stdout" else None,
        )
        self.assertEqual(res_big["exitCode"], 0, res_big)
        self.assertTrue(res_big["truncated"])
        self.assertEqual(len(res_big["stdout"]), MAX_OUTPUT_CHARS)
        self.assertEqual("".join(big_chunks), res_big["stdout"])

    async def test_cancellation_cleans_up_subprocess(self) -> None:
        argv = self._write_test_script(
            "test_cancel.py",
            "import time, unittest\n"
            "class T(unittest.TestCase):\n"
            "    def test_sleep(self):\n"
            "        time.sleep(10.0)\n",
        )
        task = asyncio.create_task(run_sandboxed_command(project_root=self.proj, argv=argv, timeout_sec=15.0))
        await asyncio.sleep(0.15)
        t0 = time.monotonic()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertLess(time.monotonic() - t0, 2.0)

    def test_godot4_in_allowlist_and_eval_still_blocked(self) -> None:
        self.assertIn("godot4", ALLOWED_EXECUTABLES)
        policy = classify_command_policy(["godot4", "--headless", "--quit"])
        self.assertEqual(policy["exe"], "godot4")
        self.assertFalse(policy["readOnly"])

        with self.assertRaises(SandboxPolicyError) as ctx:
            classify_command_policy([sys.executable, "-c", "print(1)"])
        self.assertEqual(ctx.exception.code, "EVAL_FORBIDDEN")


if __name__ == "__main__":
    unittest.main()
