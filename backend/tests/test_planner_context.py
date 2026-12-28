"""Isolated AGY planner context and usage accounting regression."""
import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gas.agent import models
from gas.agent.telemetry import TurnMetricsAccumulator


class PlannerContextTest(unittest.IsolatedAsyncioTestCase):
    async def test_reduced_isolated_profile_keeps_authority_and_selected_effort(self):
        seen = []
        spawn = asyncio.create_subprocess_exec

        async def stub(*args, **kwargs):
            cwd = Path(kwargs["cwd"])
            seen.append(cwd)
            self.assertIn("--agent", args)
            key = args[args.index("--agent")+1]
            data = (cwd/".agents"/"agents"/f"{key}.md").read_text(encoding="utf-8")
            self.assertIn("excludeDefaultComponents: true", data)
            self.assertIn("tools: []", data)
            self.assertIn("model: inherit", data)
            self.assertNotIn("unique user request", data)
            self.assertIn("--sandbox", args)
            self.assertIn("--no-server", args)
            self.assertNotIn("--resume", args)
            self.assertEqual(args[args.index("--mode")+1], "plan")
            self.assertEqual(args[args.index("--model")+1], "gemini-4-neon-high")
            self.assertTrue(args[args.index("-p")+1].startswith("unique user request"))
            event = ({"event":"step_update","step_update":{"step_type":"tool","tool_name":"read_file"}}
                     if len(seen)==1 else {"event":"result","result":{"status":"SUCCESS","response":"OK"}})
            return await spawn(sys.executable,"-c","print("+repr(json.dumps(event))+")",**kwargs)

        with tempfile.TemporaryDirectory() as tmp, patch.object(models, "find_agy_bin", return_value="agy"), \
                patch.object(models,"_agy_profile_supported",return_value=True,create=True), \
                patch.object(asyncio,"create_subprocess_exec",side_effect=stub):
            result = await models.run_local_cli_turn("cli_agy","unique user request",Path(tmp),
                engine_cfg={},model="gemini-4-neon-high",effort="high",editor_only=True)
            self.assertEqual(list(Path(tmp).iterdir()), [])
        self.assertTrue(result["ok"])
        self.assertEqual(len(set(seen)),2)
        self.assertFalse(any(cwd.exists() for cwd in seen))
        self.assertTrue(result["cli_attempts"][0]["intercepted"])
        self.assertTrue(all(a["planner_profile"]=="host_only" for a in result["cli_attempts"]))

    def test_cached_and_thinking_are_not_double_charged(self):
        report = TurnMetricsAccumulator(provider="cli_agy")
        for raw in [
            dict(input_tokens=7831, cache_read_tokens=24444, output_tokens=1301, thinking_tokens=1223, total_tokens=9132),
            dict(input_tokens=9913, cache_read_tokens=24439, output_tokens=1193, thinking_tokens=1106, total_tokens=11106),
        ]:
            report.add_usage(raw,source="cli_agy")
        m = report.finalize()
        self.assertEqual(m["totalTokens"],20238)
        self.assertEqual(m["inputTokens"],66627)
        self.assertEqual(m["uncachedInputTokens"],17744)
        self.assertEqual(m["outputTokens"],2494)
        self.assertEqual(m["thinkingTokens"],2329)

    async def test_success_before_slow_exit_requires_clean_eof_and_zero_exit(self):
        spawn = asyncio.create_subprocess_exec

        async def stub(*args, **kwargs):
            result = json.dumps({"event":"result","result":{"status":"SUCCESS","response":"OK",
                                  "usage":{"input_tokens":20,"output_tokens":3}}})
            return await spawn(sys.executable, "-c",
                "import time;print("+repr(result)+",flush=True);time.sleep(3.45)", **kwargs)

        with tempfile.TemporaryDirectory() as tmp, patch.object(models,"find_agy_bin",return_value="agy"), \
                patch.object(asyncio,"create_subprocess_exec",side_effect=stub):
            r = await models.run_local_cli_turn("cli_agy","hi",Path(tmp),engine_cfg={},model="gemini-4-neon-high",
                    effort="high",editor_only=True,idle_only=True,timeout=20)
        self.assertTrue(r["ok"],r.get("error"))
        self.assertEqual(r["text"],"OK")
        self.assertGreater(r["cli_attempts"][0]["terminal_to_exit_sec"],3)

    async def test_unsupported_client_does_not_receive_workspace_profile(self):
        spawn=asyncio.create_subprocess_exec
        async def stub(*args, **kwargs):
            self.assertNotIn("--agent",args)
            self.assertIn("--sandbox",args)
            self.assertEqual(list(Path(kwargs["cwd"]).iterdir()),[])
            return await spawn(sys.executable,"-c",'print(\'{"event":"result","result":{"status":"SUCCESS","response":"OK"}}\')',**kwargs)

        with tempfile.TemporaryDirectory() as tmp, patch.object(models,"find_agy_bin",return_value="agy"), \
                patch.object(models,"_agy_profile_supported",return_value=False), \
                patch.object(asyncio,"create_subprocess_exec",side_effect=stub):
            r=await models.run_local_cli_turn("cli_agy","hi",Path(tmp),engine_cfg={},model="gemini-4-neon-high",editor_only=True)
        self.assertTrue(r["ok"])
        self.assertEqual(r["cli_attempts"][0]["planner_profile"],"legacy_isolated")
