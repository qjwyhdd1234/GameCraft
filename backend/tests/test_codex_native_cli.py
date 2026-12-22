"""Opt-in checks against an installed CLI. No model requests or session creation.

GAMECRAFT_NATIVE_CODEX=1 python -m unittest discover -s backend/tests -p test_codex_native_cli.py
"""
import asyncio
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@unittest.skipUnless(os.getenv("GAMECRAFT_NATIVE_CODEX") == "1", "requires local Codex login")
class CodexNative(unittest.TestCase):
    def test_cli_compatibility(self):
        from gas.agent.models import (check_codex_login, codex_default_model, codex_exec_args,
                                      discover_codex_models, find_codex_bin)

        exe = find_codex_bin()
        check_codex_login(exe)
        model = codex_default_model()
        if model:
            self.assertEqual(discover_codex_models()[0]["id"], model)
        for mode, resume, editor in (("agent", "", False), ("agent", "existing", False), ("ask", "", True)):
            with self.subTest(mode=mode, resume=resume):
                args = codex_exec_args(exe, model, "high", mode, resume, editor)
                self.assertEqual(args[-1], "-")
                self.assertEqual(args[args.index("--sandbox") + 1], "read-only" if editor else "workspace-write")
                self.assertEqual("--ephemeral" in args, editor)
                self.assertNotIn("--full-auto", args)
                # No prompt is submitted. Codex validates its real option parser.
                result = subprocess.run([*args[:-1], "--help"], capture_output=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(b"exec resume" if resume else b"exec", result.stdout)

    def test_removed_project_stops_before_launch(self):
        from gas.agent.models import run_local_cli_turn

        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
        with self.assertRaisesRegex(ValueError, "工程目录已失效"):
            asyncio.run(run_local_cli_turn("cli_codex", "", root, engine_cfg={}))
        self.assertFalse(root.exists())
