"""Targeted unit & E2E tests for AI-native QuestionCard protocol (dual-mode)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from gas.agent.runtime import native_tool_schema as schema, turn_context
from gas.agent.runtime.contracts import Decision, normalize_question_card
from gas.agent.runtime.delivery import finish as delivery_finish
from test_r5_r7_main_chain_runtime import _ScriptedNativeAdapter, _make_agent


class TestNormalizeQuestionCard(unittest.TestCase):
    def test_json_list_aliases_and_recommended_pinning(self) -> None:
        raw = {
            "id": "card style 01",
            "step": 2,
            "of": 4,
            "recap": "你打算做一个横版冒险游戏。",
            "question": "先选核心美术风格？",
            "details": "第一行说明\n\n\n   第二行说明",
            "multi_select": True,
            "options": [
                {"title": "赛博朋克", "hint": "霓虹与金属质感"},
                {"text": "水墨国风（推荐）", "subtitle": "轻盈留白与笔触", "id": "ink"},
                {"label": "写实奇幻 [Recommended]", "detail": "厚涂光影"},
                {"label": "像素复古", "description": "经典 16-bit 风格"},
            ],
        }
        card, err = normalize_question_card(raw)
        self.assertEqual(err, "")
        assert card is not None
        self.assertEqual(card["id"], "card_style_01")
        self.assertEqual((card["step"], card["of"]), (2, 4))
        self.assertTrue(card["multiSelect"])
        self.assertEqual(card["details"], "第一行说明\n\n第二行说明")
        # Only the first recommended option stays recommended and is pinned to index 0
        self.assertEqual(len(card["options"]), 4)
        self.assertEqual(card["options"][0]["id"], "ink")
        self.assertEqual(card["options"][0]["label"], "水墨国风")
        self.assertEqual(card["options"][0]["description"], "轻盈留白与笔触")
        self.assertTrue(card["options"][0]["recommended"])
        self.assertFalse(card["options"][1]["recommended"])
        self.assertEqual(card["options"][2]["label"], "写实奇幻")
        self.assertFalse(card["options"][2]["recommended"])
        # Missing ids auto-assigned as opt_*
        self.assertEqual(card["options"][1]["id"], "opt_2")

    def test_genex_multiline_string_keeps_chinese_colon_intact(self) -> None:
        raw = {
            "question": "核心玩法节奏偏好？",
            "options": "\n".join([
                "",
                "- 快节奏：每局 30 秒内分胜负 | 适合碎片时间",
                "• 策略回合制 (Recommended) | 强调资源规划：慢热耐玩",
                "  sandbox 自由沙盒：无固定胜利条件  ",
                "",
            ]),
        }
        card, err = normalize_question_card(raw, card_id="genex_01")
        self.assertEqual(err, "")
        assert card is not None
        self.assertEqual(card["id"], "genex_01")
        self.assertEqual((card["step"], card["of"]), (1, 1))
        self.assertFalse(card["multiSelect"])
        self.assertEqual(len(card["options"]), 3)
        self.assertEqual(card["options"][0]["label"], "策略回合制")
        self.assertEqual(card["options"][0]["description"], "强调资源规划：慢热耐玩")
        self.assertTrue(card["options"][0]["recommended"])
        # Chinese colon must NOT split label/description
        self.assertEqual(card["options"][1]["label"], "快节奏：每局 30 秒内分胜负")
        self.assertEqual(card["options"][1]["description"], "适合碎片时间")
        self.assertEqual(card["options"][2]["label"], "sandbox 自由沙盒：无固定胜利条件")
        self.assertEqual(card["options"][2]["description"], "")

    def test_dedup_min_max_and_recommended_survival(self) -> None:
        # < 2 unique options rejected
        bad, err = normalize_question_card({
            "question": "选一个",
            "options": ["Pixel Art | desc 1", "  pixel art  | dup"],
        })
        self.assertIsNone(bad)
        self.assertEqual(err, "至少需要 2 个不重复选项")

        # > 6 options truncated to 6 while preserving 8th recommended option at index 0
        opts = [{"label": f"选项 {i}", "description": f"d{i}"} for i in range(1, 8)]
        opts.append({"label": "压轴方案 【推荐】", "description": "从第8位提至首位"})
        opts.append({"label": "选项 1", "description": "重复项"})
        card, err = normalize_question_card({"question": "选择方案", "options": opts})
        self.assertEqual(err, "")
        assert card is not None
        self.assertEqual(len(card["options"]), 6)
        self.assertEqual(card["options"][0]["label"], "压轴方案")
        self.assertTrue(card["options"][0]["recommended"])
        self.assertEqual([o["label"] for o in card["options"][1:]], ["选项 1", "选项 2", "选项 3", "选项 4", "选项 5"])

    def test_bounds_truncation_think_and_secret_redaction(self) -> None:
        secret = "sk-" + "a1b2c3d4" * 4
        raw = {
            "id": "x" * 100,
            "step": 9,
            "of": 3,
            "recap": "<think>hidden reasoning " + secret + "</think>  这是   摘要  " + "长" * 300,
            "question": "<thought>internal</thought>  ",
            "details": "细节 " + secret,
            "options": [
                {"id": "dup", "label": "甲" * 120, "description": "说" * 220},
                {"id": "dup", "label": "<think>nope</think>选项乙", "description": "正常说明"},
            ],
        }
        card, err = normalize_question_card(raw, fallback_question="回退问题文本")
        self.assertEqual(err, "")
        assert card is not None
        self.assertEqual(len(card["id"]), 64)
        self.assertEqual((card["step"], card["of"]), (3, 3))
        self.assertNotIn("<think>", card["recap"])
        self.assertNotIn(secret, card["recap"])
        self.assertNotIn(secret, card["details"])
        self.assertEqual(card["details"], "[REDACTED]")
        self.assertEqual(card["question"], "回退问题文本")
        self.assertLessEqual(len(card["recap"]), 240)
        self.assertLessEqual(len(card["options"][0]["label"]), 80)
        self.assertLessEqual(len(card["options"][0]["description"]), 180)
        self.assertEqual(card["options"][1]["label"], "选项乙")
        self.assertNotEqual(card["options"][0]["id"], card["options"][1]["id"])


class TestDecisionParseQuestionCard(unittest.TestCase):
    def test_clarify_and_propose_with_message_fallback(self) -> None:
        d = Decision.parse(json.dumps({
            "kind": "propose",
            "message": "",
            "questionCard": {
                "recap": "我们刚确定了游戏主题。",
                "question": "想用哪种视角？",
                "options": "俯视角 | 视野开阔\n横版卷轴 (Recommended) | 动作反馈更直接",
            },
        }))
        self.assertEqual(d.kind, "propose")
        self.assertIsNotNone(d.questionCard)
        self.assertEqual(d.message, "我们刚确定了游戏主题。\n\n想用哪种视角？")
        self.assertEqual(d.questionCard["options"][0]["label"], "横版卷轴")

        d2 = Decision.parse(json.dumps({
            "kind": "clarify",
            "message": "你希望保留什么难度？",
            "questionCard": {
                "options": [
                    {"label": "轻松休闲", "description": "适合新手"},
                    {"label": "硬核挑战", "description": "高风险高回报"},
                ],
            },
        }))
        self.assertEqual(d2.questionCard["question"], "你希望保留什么难度？")

    def test_non_clarify_propose_rejected_and_malformed_error(self) -> None:
        qcard = {"question": "选风格", "options": ["像素", "写实"]}
        for payload in (
            {"kind": "observe", "tool": "project.list", "args": {}, "questionCard": qcard},
            {"kind": "call", "tool": "project.create", "args": {"path": "a.txt", "content": "x"}, "questionCard": qcard},
            {"kind": "finish", "outcome": "answer", "message": "done", "questionCard": qcard},
        ):
            with self.assertRaisesRegex(ValueError, "questionCard 仅可用于 clarify 或 propose 决策。"):
                Decision.parse(json.dumps(payload))

        with self.assertRaisesRegex(ValueError, "questionCard 无效：至少需要 2 个不重复选项"):
            Decision.parse(json.dumps({
                "kind": "propose",
                "message": "请选",
                "questionCard": {"question": "选一个", "options": ["只有一个"]},
            }))


class TestNativeCatalogAndSchemas(unittest.TestCase):
    def test_all_platforms_expose_user_ask_within_budget_and_hidden_for_workers(self) -> None:
        for engine in ("web", "roblox", "mini_wx", "mini_tt"):
            defs = schema.build_catalog_tool_definitions(dict(mode="agent", engineKind=engine, allowStudio=True, studioId="s1"))
            names = [d["name"] for d in defs]
            self.assertIn("user.ask", names, engine)
            self.assertNotIn("tools.describe", names, engine)
            self.assertLessEqual(len(defs), 18, engine)

            # All 4 provider renderers emit valid user__ask schemas
            anth = schema.to_anthropic_tools(defs)
            gem = schema.to_gemini_tools(defs)[0]["functionDeclarations"]
            chat = [t["function"] for t in schema.to_openai_chat_tools(defs)]
            resp = schema.to_openai_responses_tools(defs)
            for rendered in (anth, gem, chat, resp):
                ask_def = next(x for x in rendered if x["name"] == "user__ask")
                params = ask_def.get("input_schema") or ask_def.get("parameters")
                self.assertEqual(params["type"], "object")
                self.assertIn("question", params["properties"])
                self.assertIn("options", params["properties"])
                self.assertEqual(params["required"], ["question", "options"])

            worker_defs = schema.build_catalog_tool_definitions(dict(mode="agent", engineKind=engine, worker=True))
            self.assertNotIn("user.ask", [d["name"] for d in worker_defs])

        # decode_call refuses wrapping user.ask inside tools.call
        with self.assertRaises(ValueError):
            turn_context.decode_call("tools.call", {"tool": "user.ask", "argsJson": "{}"}, {"user.ask"})


class TestQuestionCardEndToEnd(unittest.IsolatedAsyncioTestCase):
    async def test_compat_loop_emits_persists_and_follow_up_does_not_leak(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            agent, _cfg, db, _pid, _pid_b, sid, _sid_b, _root, _root_b = _make_agent(Path(td))
            emitted: list[dict] = []

            async def sink(ev: dict) -> None:
                emitted.append(ev)

            replies = iter([
                json.dumps({
                    "kind": "propose",
                    "message": "先选一下游戏美术方向吧。",
                    "questionCard": {
                        "step": 1,
                        "of": 2,
                        "question": "你偏好哪种画风？",
                        "options": [
                            {"label": "像素复古 (Recommended)", "description": "清晰可爱"},
                            {"label": "低多边形", "description": "清爽现代"},
                        ],
                    },
                }),
                json.dumps({
                    "kind": "finish",
                    "outcome": "answer",
                    "message": "好的，我们就按像素复古继续。",
                }),
            ])

            async def _fake_cli(*_a, **_kw):
                return {"ok": True, "text": next(replies), "cli_conversation_id": "conv_q1", "reported_model": "codex-test"}

            with patch("gas.agent.models.run_local_cli_turn", new=AsyncMock(side_effect=_fake_cli)):
                r1 = await agent.run_turn(
                    session_id=sid,
                    user_text="帮我构思一款新游戏",
                    mode="agent",
                    allow_studio=False,
                    provider_override="cli_codex",
                    model_override="codex-test",
                    emit=sink,
                )
                self.assertEqual(r1["status"], "waiting_user")
                self.assertTrue(r1["ok"])
                self.assertFalse(r1["mutated"])
                self.assertIn("questionCard", r1)
                self.assertTrue(r1["questionCard"]["id"].startswith("qcard_"))
                qc_events = [e for e in emitted if e.get("type") == "question_card"]
                self.assertEqual(len(qc_events), 1)
                self.assertEqual(qc_events[0]["questionCard"], r1["questionCard"])

                msgs = db.list_messages(sid, limit=10)
                assistant_msgs = [m for m in msgs if m["role"] == "assistant"]
                self.assertEqual(assistant_msgs[-1]["meta"]["questionCard"], r1["questionCard"])

                r2 = await agent.run_turn(
                    session_id=sid,
                    user_text="选像素复古",
                    mode="agent",
                    allow_studio=False,
                    provider_override="cli_codex",
                    model_override="codex-test",
                    emit=sink,
                )
                self.assertEqual(r2["status"], "answered")
                self.assertNotIn("questionCard", r2)
                msgs2 = db.list_messages(sid, limit=10)
                assistant_msgs2 = [m for m in msgs2 if m["role"] == "assistant"]
                self.assertNotIn("questionCard", assistant_msgs2[-1]["meta"])

    async def test_native_user_ask_self_correction_and_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            agent, _cfg, db, _pid, _pid_b, sid, _sid_b, _root, _root_b = _make_agent(Path(td))
            emitted: list[dict] = []

            async def sink(ev: dict) -> None:
                emitted.append(ev)

            adapter = _ScriptedNativeAdapter(turns=[
                [
                    {"type": "tool_call", "callId": "ask_bad", "name": "user__ask", "args": {"question": "选风格", "options": "只有一个选项"}},
                    {"type": "completed"},
                ],
                [
                    {"type": "text", "text": "<think>secret thought</think>先确定核心方向："},
                    {"type": "tool_call", "callId": "ask_ok", "name": "user__ask", "args": {
                        "recap": "准备开发 2D 闯关",
                        "question": "先选核心风格？",
                        "options": "像素复古 (Recommended) | 开发快风格鲜明\n水彩手绘 | 温暖治愈",
                    }},
                    {"type": "completed"},
                ],
            ])
            res = await agent.run_turn(
                session_id=sid,
                user_text="我想做个 2D 小游戏",
                mode="agent",
                allow_studio=False,
                tool_mode="native",
                provider_adapter=adapter,
                emit=sink,
            )
            self.assertEqual(res["status"], "waiting_user", res)
            self.assertTrue(res["ok"])
            self.assertFalse(res["mutated"])
            self.assertEqual(res["reply"], "先确定核心方向：")
            self.assertEqual(res["workflow"]["hostVerification"]["blockingFailuresCount"], 0)
            self.assertEqual(res["operationReceipt"]["hostVerification"]["blockingFailuresCount"], 0)
            self.assertEqual(len(adapter.submitted_results), 2)
            self.assertEqual(adapter.submitted_results[0].call_id, "ask_bad")
            self.assertEqual(adapter.submitted_results[0].error_code, "INVALID_QUESTION_CARD")
            self.assertEqual(adapter.submitted_results[1].call_id, "ask_ok")
            self.assertTrue(adapter.submitted_results[1].ok)
            self.assertEqual(adapter.submitted_results[1].status, "waiting_user")
            self.assertIn("questionCard", res)
            self.assertEqual(res["questionCard"]["options"][0]["label"], "像素复古")
            qc_events = [e for e in emitted if e.get("type") == "question_card"]
            self.assertEqual(len(qc_events), 1)
            msgs = [m for m in db.list_messages(sid, limit=10) if m["role"] == "assistant"]
            self.assertEqual(msgs[-1]["meta"]["questionCard"], res["questionCard"])

    async def test_native_user_ask_mixed_with_write_blocked_zero_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            agent, _cfg, _db, _pid, _pid_b, sid, _sid_b, root, _root_b = _make_agent(Path(td))
            adapter = _ScriptedNativeAdapter(turns=[
                [
                    {"type": "tool_call", "callId": "w1", "name": "project__create", "args": {"path": "should_not_exist.txt", "content": "nope"}},
                    {"type": "tool_call", "callId": "a1", "name": "user__ask", "args": {"question": "确认吗？", "options": "是 | 继续\n否 | 取消"}},
                    {"type": "completed"},
                ],
                [
                    {"type": "tool_call", "callId": "a2", "name": "user__ask", "args": {"question": "要先确定风格吗？", "options": "像素 | 经典\n卡通 | 鲜艳"}},
                    {"type": "completed"},
                ],
            ])
            res = await agent.run_turn(
                session_id=sid,
                user_text="做个游戏",
                mode="agent",
                allow_studio=False,
                tool_mode="native",
                provider_adapter=adapter,
            )
            self.assertFalse((root / "should_not_exist.txt").exists())
            self.assertEqual(res["status"], "waiting_user")
            self.assertFalse(res["mutated"])
            self.assertEqual(len(adapter.submitted_results), 3)
            self.assertEqual(adapter.submitted_results[0].error_code, "ASK_CANNOT_MIX_WITH_WRITES")
            self.assertEqual(adapter.submitted_results[1].error_code, "ASK_CANNOT_MIX_WITH_WRITES")
            self.assertTrue(adapter.submitted_results[2].ok)
            self.assertEqual(adapter.submitted_results[2].call_id, "a2")

    async def test_native_user_ask_mixed_with_reads_runs_reads_then_asks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            agent, _cfg, _db, _pid, _pid_b, sid, _sid_b, _root, _root_b = _make_agent(Path(td))
            adapter = _ScriptedNativeAdapter(turns=[
                [
                    {"type": "tool_call", "callId": "r1", "name": "project__read", "args": {"path": "notes.txt"}},
                    {"type": "tool_call", "callId": "a1", "name": "user__ask", "args": {"question": "选风格？", "options": "像素 | A\n写实 | B"}},
                    {"type": "completed"},
                ],
                [
                    {"type": "tool_call", "callId": "a2", "name": "user__ask", "args": {"question": "已读 notes，选哪个方向？", "options": "像素 | A\n写实 | B"}},
                    {"type": "completed"},
                ],
            ])
            res = await agent.run_turn(
                session_id=sid,
                user_text="先看看工程再给我选项",
                mode="agent",
                allow_studio=False,
                tool_mode="native",
                provider_adapter=adapter,
            )
            self.assertEqual(res["status"], "waiting_user")
            self.assertFalse(res["mutated"])
            self.assertEqual([r.call_id for r in adapter.submitted_results], ["r1", "a1", "a2"])
            self.assertTrue(adapter.submitted_results[0].ok)
            self.assertEqual(adapter.submitted_results[1].error_code, "ASK_MUST_BE_ALONE")
            self.assertTrue(adapter.submitted_results[2].ok)
            self.assertEqual(res["questionCard"]["question"], "已读 notes，选哪个方向？")

    async def test_delivery_never_persists_question_card_on_failure_or_cancel(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            agent, _cfg, db, pid, _pid_b, sid, _sid_b, _root, _root_b = _make_agent(Path(td))
            qcard = {"id": "qc_drop", "step": 1, "of": 1, "recap": "", "question": "Q?", "details": "", "multiSelect": False, "options": []}
            for ek, st, authored in (("error", "blocked", False), ("cancelled", "cancelled", False)):
                ctx = {"runId": f"run_{ek}", "sessionId": sid, "projectId": pid, "operationId": f"op_{ek}", "questionCard": qcard}
                agent.journal.accept(sid, pid, f"req_{ek}", f"fp_{ek}", {})
                res = delivery_finish(
                    agent, ctx, st, "msg", [], {"modelRequests": 1, "modelResponses": 0}, {"content": "hi"},
                    exit_kind=ek, model_authored=authored, error_reason="boom",
                )
                self.assertNotIn("questionCard", res)
                msgs = db.list_messages(sid, limit=10)
                self.assertNotIn("questionCard", msgs[-1]["meta"])


if __name__ == "__main__":
    unittest.main()
