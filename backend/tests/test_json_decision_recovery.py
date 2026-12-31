"""Regression tests for JSON decision extraction, actionable syntax hints, and large-payload retry recovery."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from gas.agent.orchestrator import AgentOrchestrator  # noqa: E402
from gas.agent.runtime import context_budget as cb  # noqa: E402
from gas.agent.runtime.contracts import Decision, extract_single_json_decision  # noqa: E402
from gas.agent.runtime.providers import Provider  # noqa: E402
from gas.config import ConfigStore  # noqa: E402
from gas.db import StudioDB  # noqa: E402


class TestJsonDecisionExtractionAndDiagnostics(unittest.TestCase):
    def test_extracts_single_json_wrapped_in_prose_or_fence_losslessly(self) -> None:
        inner = '{"kind":"call","tool":"project.create","args":{"path":"index.html","content":"<h1>Hi</h1>"}}'
        variants = [
            f"好的，我先创建入口文件：\n```json\n{inner}\n```",
            f"{inner}\n已完成创建。",
            f"准备执行：\n{inner}\n请稍候",
        ]
        for raw in variants:
            with self.subTest(raw=raw[:32]):
                extracted = extract_single_json_decision(raw)
                self.assertEqual(extracted, inner)
                integrity = cb.validate_model_output_integrity(raw)
                self.assertTrue(integrity["ok"], integrity)
                dec = Decision.parse(raw)
                self.assertEqual(dec.kind, "call")
                self.assertEqual(dec.tool, "project.create")

    def test_rejects_multiple_json_objects_and_duplicate_keys_strictly(self) -> None:
        two_objs = (
            '{"kind":"call","tool":"project.create","args":{"path":"a.js","content":"1"}}\n'
            '{"kind":"call","tool":"project.create","args":{"path":"b.js","content":"2"}}'
        )
        res = cb.validate_model_output_integrity(two_objs)
        self.assertFalse(res["ok"])
        self.assertEqual(res["errorCode"], "JSON_SYNTAX_ERROR")
        self.assertEqual(res.get("syntaxReason"), "extra_data")

        dup_wrapped = '说明：{"kind":"finish","kind":"call","message":"hi"}'
        with self.assertRaises(ValueError) as ctx:
            Decision.parse(dup_wrapped)
        self.assertIn("重复字段", str(ctx.exception))

    def test_standalone_json_with_triple_backtick_in_string_is_not_unclosed_fence(self) -> None:
        raw = json.dumps({"kind": "finish", "message": "示例片段：```js\nconst a = 1;"}, ensure_ascii=False)
        res = cb.validate_model_output_integrity(raw)
        self.assertTrue(res["ok"], res)
        dec = Decision.parse(raw)
        self.assertEqual(dec.kind, "finish")

    def test_invalid_escape_reports_actionable_hint_without_leaking_raw_secret(self) -> None:
        secret_marker = "SECRET_CODE_TOKEN_987654"
        bad = (
            '{"kind":"call","tool":"project.create","args":{"path":"app.js","content":"const s=\''
            + secret_marker
            + r'\'; const r=/\d+/;"}}'
        )
        res = cb.validate_model_output_integrity(bad)
        self.assertFalse(res["ok"])
        self.assertEqual(res["errorCode"], "JSON_SYNTAX_ERROR")
        self.assertEqual(res.get("syntaxReason"), "invalid_escape")
        self.assertIn("非法转义符", res["message"])
        self.assertNotIn(secret_marker, res["message"])


class TestLoopLargeJsonRetryBudget(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name).resolve()
        self.root = self.data / "project"
        self.root.mkdir()
        self.enterContext(patch("gas.config.APP_DATA_DIR", self.data))
        self.enterContext(patch("gas.agent.runtime.delivery.record_turn_diagnostic"))
        cfg = ConfigStore(self.data / "config.json")
        self.pid = cfg.add_project(str(self.root))["activeProjectId"]
        cfg.save({
            **cfg.load(),
            "engine": {"provider": "openai_compat", "model": "gpt-test", "effort": "high"},
        })
        db = StudioDB(self.data / "db.sqlite")
        self.sid = db.create_session(self.pid)["id"]
        self.bridge = MagicMock()
        self.agent = AgentOrchestrator(cfg, db, self.bridge)
        self.seen_prompts: list[str] = []

    async def test_large_json_syntax_error_gets_two_guided_retries_and_recovers(self) -> None:
        pad = "a" * 4500
        bad1 = '{"kind":"call","tool":"project.create","args":{"path":"game.js","content":"' + pad + r'/\d+/"}}'
        bad2 = '{"kind":"call","tool":"project.create","args":{"path":"game.js","content":"' + ("b" * 1500) + r'/\s+/"}}'
        good3 = json.dumps({"kind": "finish", "message": "已改为分步精简写入并完成。"}, ensure_ascii=False)
        replies = [bad1, bad2, good3]

        async def fake_ask(_self, _system, prompt, *_args, **_kwargs):
            self.seen_prompts.append(prompt)
            return {"text": replies.pop(0), "reported_model": "gpt-test"}

        with patch.object(Provider, "ask", new=fake_ask):
            out = await self.agent.run_turn(
                session_id=self.sid,
                user_text="先确认一下当前方案并直接回复我",
                allow_studio=False,
                provider_override="openai_compat",
                model_override="gpt-test",
            )
        self.assertTrue(out.get("ok"), out)
        self.assertEqual(len(self.seen_prompts), 3)
        self.assertIn("非法转义符", self.seen_prompts[1])
        self.assertIn("拆分成较小的单文件", self.seen_prompts[1])

    async def test_short_garbage_still_stops_after_two_attempts(self) -> None:
        replies = ["not json", "still not json", '{"kind":"finish","message":"unreachable"}']

        async def fake_ask(_self, _system, prompt, *_args, **_kwargs):
            self.seen_prompts.append(prompt)
            return {"text": replies.pop(0), "reported_model": "gpt-test"}

        with patch.object(Provider, "ask", new=fake_ask):
            out = await self.agent.run_turn(
                session_id=self.sid,
                user_text="hello",
                allow_studio=False,
                provider_override="openai_compat",
                model_override="gpt-test",
            )
        self.assertFalse(out.get("ok"))
        self.assertEqual(out.get("status"), "blocked")
        self.assertEqual(len(self.seen_prompts), 2)


if __name__ == "__main__":
    unittest.main()
