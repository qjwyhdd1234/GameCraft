"""P0 security & functional tests for the shell-free workspace command sandbox."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

from gas.agent.runtime import workspace_exec
from gas.engines.workspace_exec import scrub_secret_env


class TestWorkspaceExecRuntime(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="gc_wexec_")
        self.root = Path(self._tmp.name)
        self.proj = self.root / "proj"
        self.proj.mkdir()
        (self.proj / "sample.py").write_text("VALUE = 42\n", encoding="utf-8")
        (self.proj / "test_ok.py").write_text(
            "import os, unittest\n"
            "class T(unittest.TestCase):\n"
            "    def test_pass_and_no_secret(self):\n"
            "        self.assertIsNone(os.environ.get('OPENAI_API_KEY'))\n"
            "        self.assertIsNone(os.environ.get('GAMECRAFT_SECRET_TOKEN'))\n",
            encoding="utf-8",
        )
        self.ctx = {"projectId": "proj_a", "projectRoot": str(self.proj), "mode": "agent", "context_ok": lambda: True}

    def tearDown(self) -> None:
        self._tmp.cleanup()

    async def test_allowlisted_unittest_passes_and_scrubs_secret_env(self) -> None:
        caps = await workspace_exec.invoke(None, "exec.capabilities", {}, self.ctx)
        self.assertTrue(caps["ok"])
        self.assertFalse(caps["data"]["shellExecutionAllowed"])

        cleaned = scrub_secret_env({"PATH": "/bin", "OPENAI_API_KEY": "sk-123", "ANTHROPIC_API_KEY": "ant-1", "SAFE_FLAG": "1"})
        self.assertNotIn("OPENAI_API_KEY", cleaned)
        self.assertNotIn("ANTHROPIC_API_KEY", cleaned)
        self.assertEqual(cleaned["SAFE_FLAG"], "1")

        old_oai = os.environ.get("OPENAI_API_KEY")
        old_sec = os.environ.get("GAMECRAFT_SECRET_TOKEN")
        os.environ["OPENAI_API_KEY"] = "sk-must-not-leak"
        os.environ["GAMECRAFT_SECRET_TOKEN"] = "tok-must-not-leak"
        try:
            # Read-only mode STILL allows read-only python -m unittest!
            res = await workspace_exec.invoke(
                None,
                "exec.run",
                {"argv": [sys.executable, "-m", "unittest", "test_ok.py"]},
                {**self.ctx, "mode": "ask"},
            )
            self.assertTrue(res["ok"], res)
            self.assertFalse(res["mutated"])
            self.assertEqual(res["data"]["exitCode"], 0)
        finally:
            if old_oai is None:
                os.environ.pop("OPENAI_API_KEY", None)
            else:
                os.environ["OPENAI_API_KEY"] = old_oai
            if old_sec is None:
                os.environ.pop("GAMECRAFT_SECRET_TOKEN", None)
            else:
                os.environ["GAMECRAFT_SECRET_TOKEN"] = old_sec

    async def test_security_redlines_shell_eval_cwd_readonly_and_steer(self) -> None:
        # 1) Shell & destructive commands blocked
        for bad_argv in (
            ["powershell", "-Command", "echo hi"],
            ["cmd", "/c", "dir"],
            ["bash", "-c", "ls"],
            ["rm", "-rf", "."],
            ["curl", "https://example.com"],
        ):
            r = await workspace_exec.invoke(None, "exec.run", {"argv": bad_argv}, self.ctx)
            self.assertFalse(r["ok"], bad_argv)
            self.assertEqual(r["code"], "COMMAND_FORBIDDEN")

        # 2) Inline eval blocked on python & node
        for eval_argv in (
            [sys.executable, "-c", "print(1)"],
            ["node", "-e", "console.log(1)"],
        ):
            r = await workspace_exec.invoke(None, "exec.run", {"argv": eval_argv}, self.ctx)
            self.assertFalse(r["ok"], eval_argv)
            self.assertEqual(r["code"], "EVAL_FORBIDDEN")

        # 3) cwd escape blocked
        esc = await workspace_exec.invoke(
            None,
            "exec.run",
            {"argv": [sys.executable, "-m", "unittest", "test_ok.py"], "cwd": ".."},
            self.ctx,
        )
        self.assertFalse(esc["ok"])
        self.assertEqual(esc["code"], "PATH_OUT_OF_SCOPE")

        # 4) Non-readonly build command blocked in ask/preview/worker mode
        ro_block = await workspace_exec.invoke(
            None,
            "exec.run",
            {"argv": ["npm", "run", "build"]},
            {**self.ctx, "mode": "ask"},
        )
        self.assertFalse(ro_block["ok"])
        self.assertEqual(ro_block["code"], "READ_ONLY_DENIED")

        # 5) git -C escape blocked
        git_esc = await workspace_exec.invoke(None, "exec.run", {"argv": ["git", "-C", "..", "status"]}, self.ctx)
        self.assertFalse(git_esc["ok"])
        self.assertEqual(git_esc["code"], "COMMAND_FORBIDDEN")

        # 6) Steer abort before exec
        steered = await workspace_exec.invoke(
            None,
            "exec.run",
            {"argv": [sys.executable, "-m", "unittest", "test_ok.py"]},
            {**self.ctx, "_initialSteeringSeq": 0, "getSteeringSeq": lambda: 1},
        )
        self.assertFalse(steered["ok"])
        self.assertEqual(steered["code"], "USER_STEER_PENDING")

        # 7) Uniform runtime contract
        self.assertEqual({n for n, _ in workspace_exec.TOOLS}, {"exec.capabilities", "exec.run"})
        self.assertEqual(workspace_exec.READS, frozenset({"exec.capabilities"}))


if __name__ == "__main__":
    unittest.main()
