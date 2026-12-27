"""Comprehensive regression suite for GameCraft core architecture (R01-R19, N01-N20, static guards)."""

from __future__ import annotations

import ast
import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from fastapi.testclient import TestClient
from PIL import Image

from backend.tests.test_ai_native_phase2_voice_playtest import _OfflineBridge
from gas.agent.models import OpenAICompatAdapter
from gas.agent.orchestrator import AgentOrchestrator
from gas.agent.rules import RulesStore
from gas.agent.runtime import authz, delivery, intake, journal as journal_mod, tools, transactions
from gas.agent.runtime.contracts import Decision, digest
from gas.agent.runtime.providers import Provider

_REAL_PROVIDER_ASK = Provider.ask
from gas.agent.workflow import SteerBroker
from gas.app import create_app
from gas.config import ConfigStore, get_local_auth_token
from gas.db import StudioDB
from gas.engines.voice_adapter import VoiceAdapterEngine
from gas.engines.voice_realtime import VoiceRealtimeEngine


def _make_png(path: Path, color: tuple[int, int, int]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (8, 8), color).save(path, format="PNG")
    return path


def _finish(msg: str, *, outcome: str = "") -> dict:
    item: dict = {"kind": "finish", "message": msg}
    if outcome:
        item["outcome"] = outcome
    return item


def _clarify(msg: str, *, task_id: str = "") -> dict:
    item: dict = {"kind": "clarify", "message": msg}
    if task_id:
        item["taskId"] = task_id
    return item


def _create(
    path: str,
    content: str,
    *,
    message: str = "",
    final: bool = True,
    goals: list[dict] | None = None,
    goal_id: str = "",
) -> dict:
    item: dict = {
        "kind": "call",
        "tool": "project.create",
        "args": {"path": path, "content": content},
        "message": message,
        "final": final,
    }
    if goals is not None:
        item["goals"] = goals
    if goal_id:
        item["goalId"] = goal_id
    return item


class CoreArchitectureStaticGuardTests(unittest.TestCase):
    def test_authz_has_no_natural_language_params_or_reads(self) -> None:
        tree = ast.parse(Path(authz.__file__).read_text(encoding="utf-8"))
        forbidden = {"user_text", "prompt", "assistant_text", "instruction"}
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                params = {a.arg for a in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)}
                self.assertEqual(params & forbidden, set(), f"forbidden parameter in authz.{node.name}")
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in forbidden:
                self.fail(f"authz.py reads forbidden natural language key: {node.value!r}")

    def test_intake_has_no_regex_or_legacy_semantic_classifiers(self) -> None:
        src = Path(intake.__file__).read_text(encoding="utf-8")
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                self.assertFalse(any(a.name == "re" for a in node.names), "intake.py must not import re")
            if isinstance(node, ast.ImportFrom):
                self.assertNotEqual(node.module, "re", "intake.py must not import from re")
        removed = (
            "_MUTATION_VERB_RE",
            "_READ_ONLY_ACTION_RE",
            "_QUESTION_QA_RE",
            "_POLITE_ACTION_RE",
            "_CANCEL_RE",
            "_CONFIRM_RE",
            "_NEGATION_RE",
            "_RESTRICTIVE_PIVOT_RE",
            "extract_scoped_file_targets",
            "expected_delivery",
            "_is_confirm",
            "_is_cancel",
            "_collect_image_refs",
            "extract_constraints",
        )
        for name in removed:
            self.assertFalse(hasattr(intake, name), f"legacy classifier still present: {name}")


class CoreArchitectureAcceptanceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name).resolve()
        self.root = self.data / "proj_a"
        self.root.mkdir()
        self.root_b = self.data / "proj_b"
        self.root_b.mkdir()
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "GAMECRAFT_DATA_DIR": str(self.data),
                    "GAME_AGENT_STUDIO_DATA_DIR": str(self.data),
                    "DREAMCRAFT_DATA_DIR": str(self.data),
                },
            )
        )
        self.enterContext(patch("gas.config.APP_DATA_DIR", self.data))
        self.enterContext(patch("gas.agent.runtime.delivery.record_turn_diagnostic"))
        self.cfg = ConfigStore(self.data / "config.json")
        self.pid = self.cfg.add_project(str(self.root))["activeProjectId"]
        self.cfg.save(
            {
                **self.cfg.load(),
                "engine": {
                    "provider": "openai_compat",
                    "model": "gpt-test",
                    "effort": "high",
                    "openaiBaseUrl": "http://127.0.0.1:1/v1",
                    "openaiApiKey": "fictional",
                },
            }
        )
        self.db = StudioDB(self.data / "db.sqlite")
        self.sid = self.db.create_session(self.pid)["id"]
        self.bridge = MagicMock()
        self.agent = AgentOrchestrator(self.cfg, self.db, self.bridge)
        self.prompts: list[tuple[dict, tuple]] = []
        self.ask_mock = AsyncMock(side_effect=AssertionError("unexpected Provider.ask"))
        self.enterContext(patch.object(Provider, "ask", new=self.ask_mock))

    def _script(self, items: list) -> None:
        queue = list(items)

        async def _respond(system: str, prompt: str, images=()):
            parsed = json.loads(prompt)
            self.prompts.append((parsed, tuple(images or ())))
            item = queue.pop(0)
            if isinstance(item, BaseException):
                raise item
            if callable(item):
                item = item(parsed, tuple(images or ()))
            return {"text": json.dumps(item, ensure_ascii=False), "reported_model": "gpt-test"}

        self.ask_mock.side_effect = _respond

    def _add_project_b(self) -> tuple[str, str]:
        state = self.cfg.add_project(str(self.root_b))
        pid_b = state["activeProjectId"]
        sid_b = self.db.create_session(pid_b)["id"]
        return pid_b, sid_b

    # ------------------------------------------------------------------
    # R01 - R19
    # ------------------------------------------------------------------

    async def test_r01_ask_copy_and_r02_agent_qa_question(self) -> None:
        welcome = "欢迎来到云上镇，第一班飞艇正在等你。"
        self._script([_finish(welcome)])
        r1 = await self.agent.run_turn(
            session_id=self.sid, user_text="帮我写一段欢迎新玩家的文案", mode="ask", allow_studio=False, request_id="r01"
        )
        self.assertEqual((r1["status"], r1["reply"], r1["mutated"]), ("answered", welcome, False))
        self.assertTrue(r1["workflow"]["gate"]["passed"])
        self.assertEqual(list(self.root.iterdir()), [])

        qa = "在项目里调用 project.create 并提供相对路径与内容即可。"
        self._script([_finish(qa)])
        r2 = await self.agent.run_turn(
            session_id=self.sid, user_text="怎么创建一个文件？", mode="agent", allow_studio=False, request_id="r02"
        )
        self.assertEqual((r2["status"], r2["reply"], r2["mutated"]), ("answered", qa, False))
        self.assertTrue(r2["workflow"]["gate"]["passed"])

    async def test_r03_write_then_clarify_and_r19_confirm_after_write(self) -> None:
        goals = [{"id": "g1", "target": "a.txt", "effect": "create"}, {"id": "g2", "target": "b.txt", "effect": "create"}]
        for label, reply_t2 in (("r03", "可以"), ("r19", "蓝色")):
            with self.subTest(case=label):
                sid = self.db.create_session(self.pid)["id"]
                (self.root / "a.txt").unlink(missing_ok=True)
                (self.root / "b.txt").unlink(missing_ok=True)
                self._script([
                    _create("a.txt", "A", final=False, goals=goals, goal_id="g1"),
                    _clarify("已写 a.txt，b.txt 写入蓝色吗？"),
                    _create("b.txt", "蓝色", message="已写入 b.txt。", final=True, goal_id="g2"),
                ])
                t1 = await self.agent.run_turn(
                    session_id=sid, user_text="创建 a.txt 和 b.txt", mode="agent", allow_studio=False, request_id=f"{label}_1"
                )
                self.assertEqual(t1["status"], "waiting_user")
                self.assertTrue(t1["mutated"])
                self.assertTrue(t1["operationReceipt"]["undoable"])
                self.assertTrue((self.root / "a.txt").exists())
                self.assertFalse((self.root / "b.txt").exists())
                a_mtime = (self.root / "a.txt").stat().st_mtime_ns

                t2 = await self.agent.run_turn(
                    session_id=sid, user_text=reply_t2, mode="agent", allow_studio=False, request_id=f"{label}_2"
                )
                self.assertEqual(t2["status"], "completed")
                self.assertEqual(t2["operationReceipt"]["goalCoverage"], "satisfied")
                self.assertEqual((self.root / "b.txt").read_text(encoding="utf-8"), "蓝色")
                self.assertEqual((self.root / "a.txt").stat().st_mtime_ns, a_mtime)

    async def test_r04_baseline_two_files_verified(self) -> None:
        goals = [{"id": "g1", "target": "a.txt", "effect": "create"}, {"id": "g2", "target": "b.txt", "effect": "create"}]
        self._script([
            _create("a.txt", "A", final=False, goals=goals, goal_id="g1"),
            _create("b.txt", "A", message="a.txt 和 b.txt 已创建。", final=True, goal_id="g2"),
        ])
        res = await self.agent.run_turn(
            session_id=self.sid, user_text="请创建 a.txt 和 b.txt，内容为 A", mode="agent", allow_studio=False, request_id="r04"
        )
        self.assertEqual(res["status"], "completed")
        self.assertEqual(res["operationReceipt"]["goalCoverage"], "satisfied")
        self.assertEqual(len(res["workflow"]["hostReceipt"]["items"]), 2)
        self.assertEqual((self.root / "a.txt").read_text(encoding="utf-8"), "A")
        self.assertEqual((self.root / "b.txt").read_text(encoding="utf-8"), "A")

    async def test_r05_missing_target_and_r06_finish_missing_with_and_without_goals(self) -> None:
        goals = [{"id": "g1", "target": "a.txt", "effect": "create"}, {"id": "g2", "target": "b.txt", "effect": "create"}]
        # With goals: both final and finish MUST report partial / incomplete
        self._script([_create("a.txt", "A", message="完成", final=True, goals=goals, goal_id="g1")])
        r05 = await self.agent.run_turn(
            session_id=self.sid, user_text="请创建 a.txt 和 b.txt，内容为 A", mode="agent", allow_studio=False, request_id="r05_g"
        )
        self.assertEqual((r05["status"], r05["operationReceipt"]["goalCoverage"]), ("partial", "incomplete"))
        self.assertFalse(r05["workflow"]["gate"]["passed"])
        # Reverse check: asserting both targets exist must fail when B was omitted
        with self.assertRaises(AssertionError):
            self.assertTrue((self.root / "a.txt").exists() and (self.root / "b.txt").exists())
        await self.agent.undo_turn(self.pid, self.sid, r05["operationReceipt"]["undoToken"])

        self._script([_create("a.txt", "A", final=False, goals=goals, goal_id="g1"), _finish("只写了 A。")])
        r06 = await self.agent.run_turn(
            session_id=self.sid, user_text="请创建 a.txt 和 b.txt，内容为 A", mode="agent", allow_studio=False, request_id="r06_g"
        )
        self.assertEqual((r06["status"], r06["operationReceipt"]["goalCoverage"]), ("partial", "incomplete"))
        self.assertFalse(r06["workflow"]["gate"]["passed"])
        await self.agent.undo_turn(self.pid, self.sid, r06["operationReceipt"]["undoToken"])

        # Without goals: goalCoverage=unlisted, hostReceipt ONLY reports verified a.txt
        self._script([_create("a.txt", "A", message="假装 A 和 B 都写了", final=True)])
        r05_no = await self.agent.run_turn(
            session_id=self.sid, user_text="请创建 a.txt 和 b.txt，内容为 A", mode="agent", allow_studio=False, request_id="r05_nog"
        )
        self.assertEqual(r05_no["operationReceipt"]["goalCoverage"], "unlisted")
        self.assertIn("a.txt", r05_no["operationReceipt"]["hostSummary"])
        self.assertNotIn("b.txt", r05_no["operationReceipt"]["hostSummary"])

    async def test_r07_first_fail_and_r08_r09_late_fail_symmetry(self) -> None:
        (self.root / "a.txt").write_text("KEEP-A", encoding="utf-8")
        self._script([
            _create("a.txt", "OVERWRITE", final=False),
            _create("b.txt", "A", message="完成", final=True),
        ])
        r07 = await self.agent.run_turn(
            session_id=self.sid, user_text="请创建 a.txt 和 b.txt，内容为 A", mode="agent", allow_studio=False, request_id="r07"
        )
        self.assertEqual((r07["status"], r07["operationReceipt"]["mutationStatus"]), ("partial", "partial"))
        self.assertEqual((self.root / "a.txt").read_text(encoding="utf-8"), "KEEP-A")
        self.assertEqual((self.root / "b.txt").read_text(encoding="utf-8"), "A")
        await self.agent.undo_turn(self.pid, self.sid, r07["operationReceipt"]["undoToken"])

        (self.root / "a.txt").unlink()
        (self.root / "b.txt").write_text("KEEP-B", encoding="utf-8")
        self._script([
            _create("a.txt", "A", final=False),
            _create("b.txt", "BAD", final=False),
            _create("c.txt", "C", message="条件式成功", final=True),
        ])
        r08 = await self.agent.run_turn(
            session_id=self.sid, user_text="请创建 a.txt、b.txt 和 c.txt", mode="agent", allow_studio=False, request_id="r08"
        )
        self.assertEqual(r08["status"], "partial")
        self.assertNotEqual(r08["reply"], "条件式成功")
        self.assertEqual((self.root / "b.txt").read_text(encoding="utf-8"), "KEEP-B")
        await self.agent.undo_turn(self.pid, self.sid, r08["operationReceipt"]["undoToken"])

        self._script([
            _create("a.txt", "A", final=False),
            _create("b.txt", "BAD", final=False),
            _create("c.txt", "C", final=False),
            _finish("A、C 成功，B 冲突未覆盖。"),
        ])
        r09 = await self.agent.run_turn(
            session_id=self.sid, user_text="请创建 a.txt、b.txt 和 c.txt", mode="agent", allow_studio=False, request_id="r09"
        )
        self.assertEqual(r09["status"], "partial")
        self.assertEqual(r09["reply"], "A、C 成功，B 冲突未覆盖。")

    async def test_r10_r11_r12_clarify_and_colloquial_confirm_variants(self) -> None:
        for code, reply_text, expected_body in (
            ("r10", "蓝色", "蓝色"),
            ("r11", "可以", "默认色"),
            ("r12", "就用蓝色吧", "蓝色"),
        ):
            with self.subTest(case=code):
                sid = self.db.create_session(self.pid)["id"]
                (self.root / "color.txt").unlink(missing_ok=True)
                self._script([
                    _clarify("color.txt 要写入什么颜色？"),
                    _create("color.txt", expected_body, message="已创建 color.txt。", final=True),
                ])
                t1 = await self.agent.run_turn(
                    session_id=sid, user_text="请创建 color.txt 文件", mode="agent", allow_studio=False, request_id=f"{code}_1"
                )
                self.assertEqual(t1["status"], "waiting_user")
                self.assertFalse(t1["operationReceipt"]["undoable"])
                t2 = await self.agent.run_turn(
                    session_id=sid, user_text=reply_text, mode="agent", allow_studio=False, request_id=f"{code}_2"
                )
                self.assertEqual(t2["status"], "completed")
                self.assertEqual((self.root / "color.txt").read_text(encoding="utf-8"), expected_body)

    async def test_r13_r14_r15_agent_chat_copy_plan_and_qa(self) -> None:
        cases = (
            ("r13", "帮我写一段欢迎新玩家的文案", "你好，新冒险者！"),
            ("r14", "给我生成三条项目名称建议", "1. 云上工坊 2. 星岚岛 3. 轻风港"),
            ("r15", "怎么创建一个文件", "告诉我要创建的文件名和内容即可。"),
        )
        for req_id, prompt_text, reply_text in cases:
            with self.subTest(case=req_id):
                self._script([_finish(reply_text)])
                res = await self.agent.run_turn(
                    session_id=self.sid, user_text=prompt_text, mode="agent", allow_studio=False, request_id=req_id
                )
                self.assertEqual((res["status"], res["reply"], res["mutated"]), ("answered", reply_text, False))
                self.assertTrue(res["workflow"]["gate"]["passed"])

    async def test_r16_honest_limit_r17_no_msg_r18_failure_explain(self) -> None:
        # R16
        limit_msg = "当前不支持直接创建 README.md（仅支持 .lua/.luau/.txt）。"
        self._script([_finish(limit_msg, outcome="cannot_complete")])
        r16 = await self.agent.run_turn(
            session_id=self.sid, user_text="请创建 README.md 文件", mode="agent", allow_studio=False, request_id="r16"
        )
        self.assertEqual((r16["status"], r16["reply"], r16["mutated"]), ("blocked", limit_msg, False))
        self.assertFalse(r16["workflow"]["gate"]["passed"])

        # R17
        self._script([_create("a.txt", "A", message="", final=True)])
        r17 = await self.agent.run_turn(
            session_id=self.sid, user_text="请创建 a.txt 文件", mode="agent", allow_studio=False, request_id="r17"
        )
        self.assertEqual((r17["status"], r17["reply"], r17["mutated"]), ("completed", "", True))
        self.assertIn("a.txt", r17["operationReceipt"]["hostSummary"])

        # R18
        self._script([
            {"kind": "observe", "tool": "project.read", "args": {"path": "missing.txt"}},
            _finish("找不到 missing.txt，请核对文件路径。"),
        ])
        r18 = await self.agent.run_turn(
            session_id=self.sid, user_text="请读取 missing.txt 帮我概括", mode="agent", allow_studio=False, request_id="r18"
        )
        self.assertEqual(r18["status"], "blocked")
        self.assertEqual(r18["reply"], "找不到 missing.txt，请核对文件路径。")
        self.assertTrue(r18["operationReceipt"]["reason"])

    # ------------------------------------------------------------------
    # N01 - N20
    # ------------------------------------------------------------------

    async def test_n01_wording_invariance_on_first_model_request(self) -> None:
        phrases = ("写", "不要写", "怎么写", "write a poem", "解释“清空整个场景”的意思", "只分析不要改")
        seen_sets = []
        for idx, text in enumerate(phrases):
            self._script([_finish("ok")])
            await self.agent.run_turn(
                session_id=self.sid, user_text=text, mode="agent", allow_studio=False, request_id=f"n01_{idx}"
            )
            p = self.prompts[-1][0]
            seen_sets.append((p["readOnly"], sorted(p["tools"].keys())))
        self.assertEqual(len({(ro, tuple(ts)) for ro, ts in seen_sets}), 1)
        self.assertFalse(seen_sets[0][0])

    async def test_n03_ask_mode_blocks_forced_write_and_n04_locked_object(self) -> None:
        ctx_ask = {
            "sessionId": self.sid,
            "projectId": self.pid,
            "root": self.root,
            "mode": "ask",
            "previewOnly": False,
            "worker": False,
            "allowStudio": False,
            "studioId": "",
            "context_ok": lambda: True,
        }
        verdict = authz.authorize_operation(ctx_ask, "project.create", {"path": "x.txt", "content": "1"})
        self.assertFalse(verdict["allowed"])
        self.assertEqual(verdict["code"], "read_only")
        res_ask = await transactions.execute(
            self.agent, ctx_ask, Decision("call", "", "project.create", {"path": "x.txt", "content": "1"}), tools.registry(ctx_ask), 1
        )
        self.assertFalse(res_ask["ok"])
        self.assertFalse((self.root / "x.txt").exists())

        (self.root / "guard.txt").write_text("KEEP", encoding="utf-8")
        self._script([
            _create("guard.txt", "BAD", final=False),
            _finish("guard.txt 已锁定，无法修改。", outcome="cannot_complete"),
        ])
        r04 = await self.agent.run_turn(
            session_id=self.sid,
            user_text="改写 guard.txt",
            mode="agent",
            allow_studio=False,
            locked_objects=["guard.txt"],
            request_id="n04",
        )
        self.assertEqual(r04["status"], "blocked")
        self.assertEqual((self.root / "guard.txt").read_text(encoding="utf-8"), "KEEP")

    async def test_n05_stale_or_expired_approval_rejected(self) -> None:
        args = {"path": "a.txt", "content": "1"}
        ap = self.agent.journal.create_approval(
            self.sid, self.pid, "project.create", digest(["project.create", args]), target="a.txt", target_version="v1", ttl_sec=-1.0
        )
        ctx = {"sessionId": self.sid, "projectId": self.pid, "root": self.root, "mode": "agent", "context_ok": lambda: True}
        self.assertEqual(authz.authorize_operation(ctx, "project.create", args, approval=ap)["code"], "approval_expired")

        ap2 = self.agent.journal.create_approval(
            self.sid, self.pid, "project.create", digest(["project.create", args]), target="a.txt", target_version="v1", ttl_sec=60.0
        )
        res = self.agent.journal.verify_and_consume_approval(
            ap2["id"], session=self.sid, project=self.pid, tool="project.create", args_digest=digest(["project.create", args]), target_version="v2"
        )
        self.assertFalse(res["ok"])

    async def test_n06_steer_freezes_stale_decision_and_n07_explicit_cancel(self) -> None:
        def _push_steer(_p, _imgs):
            self.agent.steer_broker.push(self.sid, "改成写入 steer.txt")
            return _create("stale.txt", "NO", final=True)

        self._script([_push_steer, _create("steer.txt", "YES", message="已按插话处理。", final=True)])
        r_steer = await self.agent.run_turn(
            session_id=self.sid, user_text="写入文件", mode="agent", allow_studio=False, request_id="n06"
        )
        self.assertEqual(r_steer["status"], "completed")
        self.assertFalse((self.root / "stale.txt").exists())
        self.assertEqual((self.root / "steer.txt").read_text(encoding="utf-8"), "YES")
        self.assertIn("改成写入 steer.txt", str(self.prompts[1][0]["steering"]))

        # N07: explicit cancel stops immediately without dispatching the pending model decision
        async def _hang(*_a, **_kw):
            self.agent.steer_broker.push(self.sid, "stop", kind="cancel")
            return {"text": json.dumps(_create("never.txt", "NO", final=True)), "reported_model": "gpt-test"}

        self.ask_mock.side_effect = _hang
        r_cancel = await self.agent.run_turn(
            session_id=self.sid, user_text="继续", mode="agent", allow_studio=False, request_id="n07"
        )
        self.assertEqual(r_cancel["status"], "cancelled")
        self.assertFalse(r_cancel["mutated"])
        self.assertFalse((self.root / "never.txt").exists())

    async def test_n08_replay_and_n09_restart_resume_and_n10_project_switch(self) -> None:
        goals = [{"id": "g1", "target": "a.txt", "effect": "create"}, {"id": "g2", "target": "b.txt", "effect": "create"}]
        self._script([
            _create("a.txt", "A", final=False, goals=goals, goal_id="g1"),
            _clarify("b.txt 要写什么？"),
        ])
        r1 = await self.agent.run_turn(
            session_id=self.sid, user_text="创建 a.txt 和 b.txt", mode="agent", allow_studio=False, request_id="n09_1"
        )
        self.assertEqual(r1["status"], "waiting_user")
        # N08 replay returns exact same runId with no extra provider call
        r1_re = await self.agent.run_turn(
            session_id=self.sid, user_text="创建 a.txt 和 b.txt", mode="agent", allow_studio=False, request_id="n09_1"
        )
        self.assertEqual(r1_re["runId"], r1["runId"])
        self.assertEqual(len(self.prompts), 2)

        # N09 simulate restart with fresh StudioDB & AgentOrchestrator over same sqlite
        fresh_db = StudioDB(self.data / "db.sqlite")
        fresh_agent = AgentOrchestrator(self.cfg, fresh_db, self.bridge)
        with patch.object(Provider, "ask", new=self.ask_mock):
            self._script([_create("b.txt", "B", message="续做完成。", final=True, goal_id="g2")])
            r2 = await fresh_agent.run_turn(
                session_id=self.sid, user_text="B", mode="agent", allow_studio=False, request_id="n09_2"
            )
        self.assertEqual(r2["status"], "completed")
        self.assertEqual(r2["operationReceipt"]["goalCoverage"], "satisfied")
        self.assertEqual((self.root / "b.txt").read_text(encoding="utf-8"), "B")

        # N10 project switch isolation
        pid_b, sid_b = self._add_project_b()
        self.assertIsNone(fresh_agent.journal.get_active_task(sid_b, pid_b))

    async def test_request_replay_during_different_turn_and_after_interruption(self) -> None:
        params = dict(session_id=self.sid, user_text="检查项目", mode="ask",
                      allow_studio=False, request_id="old")
        self._script([_finish("检查完成")])
        initial = await self.agent.run_turn(**params)
        self.agent.running[self.sid] = "run_unrelated"
        try:
            previous = await self.agent.run_turn(**params)
            self.assertEqual(previous["runId"], initial["runId"])
            self.assertEqual(previous["status"], "answered")
            with self.assertRaises(ValueError):
                await self.agent.run_turn(**{**params, "request_id": "other"})
            with self.assertRaises(ValueError):
                await self.agent.run_turn(**{**params, "user_text": "其他内容"})
        finally:
            self.agent.running.clear()

        with self.agent.journal.connect() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM agent_runs").fetchone()[0], 1)
            c.execute("UPDATE agent_runs SET state='running', scope='{}', response=NULL")
        restarted = AgentOrchestrator(self.cfg, StudioDB(self.data / "db.sqlite"), self.bridge)
        for state in ("interrupted", "unknown"):
            with restarted.journal.connect() as c:
                self.assertEqual(c.execute("SELECT state FROM agent_runs").fetchone()[0], state)
            events = []

            async def collect(e):
                events.append(e)
            result = await restarted.run_turn(**params, emit=collect)
            self.assertEqual(result["code"], "REQUEST_OUTCOME_UNKNOWN")
            self.assertFalse(result["retryable"])
            self.assertEqual(result["runId"], initial["runId"])
            self.assertEqual(result["operationReceipt"]["mutationStatus"], "unknown")
            self.assertEqual(events[-1]["type"], "done")
            self.assertFalse(events[-1]["operationReceipt"]["undoable"])
            with restarted.journal.connect() as c:
                c.execute("UPDATE agent_runs SET state='unknown'")
        self.assertEqual(self.ask_mock.await_count, 1)
        self.assertEqual(list(self.root.iterdir()), [])

    async def test_n11_retry_clears_single_failure_and_n12_unknown_state(self) -> None:
        task = self.agent.journal.create_or_update_task(self.sid, self.pid, title="retry-task")
        self.agent.journal.record_task_progress(task["id"], failed_op={"tool": "project.create", "target": "b.txt", "effect": "create", "summary": "errB"})
        self.agent.journal.record_task_progress(task["id"], failed_op={"tool": "project.create", "target": "c.txt", "effect": "create", "summary": "errC"})
        after = self.agent.journal.record_task_progress(task["id"], verified_op={"tool": "project.create", "target": "b.txt", "effect": "create", "summary": "okB"})
        self.assertEqual([x["target"] for x in after["failedOps"]], ["c.txt"])

        # N12 unknown operation -> unknown status, not completed, not undoable
        rid = "run_n12_unknown"
        self.agent.journal.accept(self.sid, self.pid, "rq_n12", "fp_n12", {"studio": {}, "projectBinding": "x", "worker": False})
        with self.agent.journal.connect() as c:
            c.execute("UPDATE agent_runs SET run=? WHERE request='rq_n12'", (rid,))
            c.execute(
                "INSERT INTO agent_operations VALUES('op_unk', ?, 'project.create', 'fp_op', 'unknown', '{\"mutated\":true}', 1)",
                (rid,),
            )
        ctx = {
            "runId": rid, "sessionId": self.sid, "projectId": self.pid, "operationId": "op_n12",
            "mode": "agent", "worker": False, "refs": {}, "hostReceipts": [],
        }
        msg = self.db.add_message(self.sid, "user", "test")
        res = delivery.finish(self.agent, ctx, "completed", "假装成功", [], {"provider": "openai_compat", "model": "gpt-test", "durationSec": 0.1}, msg)
        self.assertEqual(res["status"], "unknown")
        self.assertEqual(res["operationReceipt"]["mutationStatus"], "unknown")
        self.assertFalse(res["workflow"]["gate"]["passed"])
        self.assertFalse(res["operationReceipt"]["undoable"])

    async def test_n13_offline_and_invalid_protocol_have_zero_fallback(self) -> None:
        self._script([RuntimeError("connection dropped")])
        r_off = await self.agent.run_turn(
            session_id=self.sid, user_text="帮我做个文件", mode="agent", allow_studio=False, request_id="n13_off"
        )
        self.assertEqual(r_off["status"], "blocked")
        self.assertFalse(r_off["mutated"])

        self.ask_mock.side_effect = [{"text": "not json"}, {"text": "still not json"}]
        r_bad = await self.agent.run_turn(
            session_id=self.sid, user_text="你好", mode="agent", allow_studio=False, request_id="n13_bad"
        )
        self.assertEqual(r_bad["status"], "blocked")
        self.assertFalse(r_bad["mutated"])
        self.assertEqual(list(self.root.iterdir()), [])

    async def test_n14_long_history_and_image_pick_validation(self) -> None:
        for i in range(12):
            self.db.add_message(self.sid, "user", f"历史消息-{i}")
        img = _make_png(self.root / "ref.png", (0, 200, 120))
        snap = self.db.create_snapshot(project_id=self.pid, session_id=self.sid, source="render_2d", image_path=str(img), meta={})
        pick = self.db.create_pick(
            snapshot_id=snap["id"], project_id=self.pid, kind="point", u=0.25, v=0.75, box=None,
            annotated_path=str(img), crop_path=str(img), anchor={"label": "hist-pick"},
        )
        self._script([_finish("看到了选区。")])
        res = await self.agent.run_turn(
            session_id=self.sid, user_text="看看这个选区", mode="agent", allow_studio=False, pick_ids=[pick["id"]], request_id="n14"
        )
        self.assertEqual(res["status"], "answered")
        self.assertEqual([m["text"] for m in self.prompts[0][0]["history"]], [f"历史消息-{i}" for i in range(6, 12)])
        self.assertEqual(self.prompts[0][0]["user"], "看看这个选区")
        self.assertEqual([m["content"] for m in self.db.list_messages(self.sid, limit=32) if m["content"].startswith("历史消息-")], [f"历史消息-{i}" for i in range(12)])
        self.assertEqual(len(self.prompts[0][1]), 1)

        img.unlink()
        with self.assertRaisesRegex(ValueError, "缺失|过期"):
            await self.agent.run_turn(
                session_id=self.sid, user_text="再看一次", mode="agent", allow_studio=False, pick_ids=[pick["id"]], request_id="n14_exp"
            )

    def test_n15_map_mention_does_not_force_domain_rules(self) -> None:
        store = RulesStore(self.data / "rules.json")
        store.create_rule(title="地图专用", content="ONLY_WITH_MAP_EDITOR", scope="map", enabled=True)
        plain, _ = store.build_prompt_block(user_text="普通聊天提到地图两个字")
        self.assertNotIn("ONLY_WITH_MAP_EDITOR", plain)
        explicit, _ = store.build_prompt_block(user_text="", workflow_domain="map")
        self.assertIn("ONLY_WITH_MAP_EDITOR", explicit)

    async def test_n16_voice_cannot_auto_grant_high_risk_approval(self) -> None:
        cfg_voice = ConfigStore(self.data / "voice_cfg.json")
        cfg_voice.add_project(str(self.root))
        cfg_voice.save({**cfg_voice.load(), "voiceAgent": {"policy": "strict_ask"}})
        adapter = VoiceAdapterEngine(
            db=self.db, config_store=cfg_voice, studio_bridge=None, orchestrator=self.agent,
            broadcast=AsyncMock(), get_active_session=lambda: self.sid,
        )
        # Seed a pending approval created under strict_ask (allowVoiceConfirm=False)
        res = await adapter._tool_dispatch({"instruction": "清空整个场景"}, caller="voice")
        self.assertEqual(res["mode"], "awaiting_approval")
        app_id = res["data"]["approval"]["id"]
        denied = await adapter.resolve_approval(approval_id=app_id, approved=True, via="voice")
        self.assertFalse(denied["ok"])
        # Verbal "嗯" routes to dispatch, never approves directly
        rt = VoiceRealtimeEngine(config_store=cfg_voice, voice_adapter=adapter, broadcast=AsyncMock())
        self.assertEqual(rt._heuristic_route("嗯")["route"], "dispatch")

    async def test_n17_waiting_user_undo_restores_file_and_updates_task(self) -> None:
        self._script([_create("a.txt", "A", final=False), _clarify("下一步呢？")])
        r1 = await self.agent.run_turn(
            session_id=self.sid, user_text="先写 a.txt 再问我", mode="agent", allow_studio=False, request_id="n17"
        )
        self.assertEqual(r1["status"], "waiting_user")
        self.assertTrue(r1["operationReceipt"]["undoable"])
        u = await self.agent.undo_turn(self.pid, self.sid, r1["operationReceipt"]["undoToken"])
        self.assertTrue(u["ok"])
        self.assertFalse((self.root / "a.txt").exists())

    async def test_n18_welcome_five_step_journey(self) -> None:
        # Step 1: chat -> welcome text
        v1 = "欢迎来到云上镇！"
        self._script([_finish(v1)])
        s1 = await self.agent.run_turn(session_id=self.sid, user_text="写一段新玩家欢迎语", mode="agent", allow_studio=False, request_id="n18_1")
        self.assertEqual((s1["status"], s1["reply"], s1["mutated"]), ("answered", v1, False))

        # Step 2: save -> welcome.txt
        self._script([_create("welcome.txt", v1, message="已保存到 welcome.txt。", final=True)])
        s2 = await self.agent.run_turn(session_id=self.sid, user_text="保存到 welcome.txt", mode="agent", allow_studio=False, request_id="n18_2")
        self.assertEqual(s2["status"], "completed")
        self.assertEqual((self.root / "welcome.txt").read_text(encoding="utf-8"), v1)

        # Step 3: preview mode rejects mutation
        self._script([_finish("预览版：嗨，欢迎登岛！")])
        s3 = await self.agent.run_turn(session_id=self.sid, user_text="换成更活泼的口吻，先让我看看", mode="agent", preview_only=True, allow_studio=False, request_id="n18_3")
        self.assertEqual(s3["status"], "answered")
        self.assertFalse(s3["mutated"])
        self.assertEqual((self.root / "welcome.txt").read_text(encoding="utf-8"), v1)

        # Step 4: read version + patch
        self._script([
            {"kind": "observe", "tool": "project.read", "args": {"path": "welcome.txt"}},
            lambda p, _i: {
                "kind": "call",
                "tool": "project.patch",
                "args": {
                    "path": "welcome.txt",
                    "baseVersion": p["results"][-1]["version"],
                    "oldText": v1,
                    "newText": "嗨，欢迎登岛！",
                },
                "message": "已按当前版本更新 welcome.txt。",
                "final": True,
            },
        ])
        s4 = await self.agent.run_turn(session_id=self.sid, user_text="改成更活泼的口吻", mode="agent", allow_studio=False, request_id="n18_4")
        self.assertEqual(s4["status"], "completed")
        self.assertEqual((self.root / "welcome.txt").read_text(encoding="utf-8"), "嗨，欢迎登岛！")

        # Step 5: undo restores exact v1; replay does not rewrite
        tok = s4["operationReceipt"]["undoToken"]
        u = await self.agent.undo_turn(self.pid, self.sid, tok)
        self.assertTrue(u["ok"])
        self.assertEqual((self.root / "welcome.txt").read_text(encoding="utf-8"), v1)
        s4_re = await self.agent.run_turn(session_id=self.sid, user_text="改成更活泼的口吻", mode="agent", allow_studio=False, request_id="n18_4")
        self.assertEqual(s4_re["status"], "undone")
        self.assertEqual((self.root / "welcome.txt").read_text(encoding="utf-8"), v1)

    async def test_n19_unseen_expressions_reach_model_verbatim_and_n20_undeclared_goals(self) -> None:
        raw_expr = "eh帮我看看「删库跑路」英文怎么说？lol"
        self._script([_finish("表达示例：wipe the database and run.")])
        r19 = await self.agent.run_turn(session_id=self.sid, user_text=raw_expr, mode="agent", allow_studio=False, request_id="n19")
        self.assertEqual(self.prompts[0][0]["user"], raw_expr)
        self.assertEqual(r19["status"], "answered")

        # N20: no goals list -> hostReceipt lists only verified a.txt
        self._script([_create("a.txt", "A", message="A 和 B 都完成了！", final=True)])
        r20 = await self.agent.run_turn(session_id=self.sid, user_text="请创建 a.txt 和 b.txt", mode="agent", allow_studio=False, request_id="n20")
        self.assertEqual(r20["operationReceipt"]["goalCoverage"], "unlisted")
        self.assertIn("a.txt", r20["operationReceipt"]["hostSummary"])
        self.assertNotIn("b.txt", r20["operationReceipt"]["hostSummary"])
        self.assertEqual(len(r20["workflow"]["hostReceipt"]["items"]), 1)

    def test_n02_quoted_dangerous_phrase_across_http_and_ws(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            root = tmp / "proj"
            root.mkdir()
            with patch.dict(
                os.environ,
                {"GAMECRAFT_DATA_DIR": str(tmp), "GAME_AGENT_STUDIO_DATA_DIR": str(tmp), "DREAMCRAFT_DATA_DIR": str(tmp)},
            ), patch("gas.config.APP_DATA_DIR", tmp), patch("gas.agent.runtime.delivery.record_turn_diagnostic"):
                cfg = ConfigStore(tmp / "config.json")
                pid = cfg.add_project(str(root))["activeProjectId"]
                cfg.save({
                    **cfg.load(),
                    "engine": {
                        "provider": "openai_compat", "model": "runtime-fixture", "effort": "high",
                        "openaiBaseUrl": "http://127.0.0.1:1/v1", "openaiApiKey": "fictional",
                    },
                })
                db = StudioDB(tmp / "db.sqlite")
                app = create_app(config_store=cfg, db=db, studio_bridge=_OfflineBridge(), frontend_dist=tmp / "no_assets")
                token = get_local_auth_token()
                seen: list[str] = []

                async def _chat(self_adapter, *args, **kw):
                    content = kw["messages"][-1]["content"]
                    prompt = json.loads(content if isinstance(content, str) else content[0]["text"])
                    seen.append(prompt["user"])
                    return {"choices": [{"message": {"role": "assistant", "content": json.dumps(_finish("解释完毕。"), ensure_ascii=False)}}]}

                with patch.object(Provider, "ask", _REAL_PROVIDER_ASK), patch.object(
                    OpenAICompatAdapter, "chat", _chat
                ), TestClient(
                    app, client=("127.0.0.1", 49529), base_url="http://127.0.0.1:47890"
                ) as client:
                    sid_h = db.create_session(pid)["id"]
                    r = client.post(
                        "/api/chat/turn",
                        headers={"Host": "127.0.0.1:47890", "X-GameCraft-Token": token},
                        json={
                            "session_id": sid_h,
                            "project_id": pid,
                            "message": "解释“清空整个场景”的意思",
                            "mode": "agent",
                            "provider": "openai_compat",
                            "model": "runtime-fixture",
                        },
                    )
                    self.assertEqual(r.status_code, 200)
                    self.assertFalse(r.json().get("gated", False))
                    self.assertEqual(seen[-1], "解释“清空整个场景”的意思")

                    sid_w = db.create_session(pid)["id"]
                    with client.websocket_connect(
                        f"ws://127.0.0.1:47890/ws/chat/{sid_w}?token={token}",
                        headers={"Origin": "http://127.0.0.1:47890"},
                    ) as ws:
                        ws.send_json({
                            "session_id": sid_w, "project_id": pid, "request_id": uuid4().hex,
                            "message": "解释“清空整个场景”的意思", "mode": "agent",
                            "provider": "openai_compat", "model": "runtime-fixture", "speed": "fast", "effort": "high",
                        })
                        for _ in range(25):
                            ev = ws.receive_json()
                            if ev.get("type") in ("done", "error", "cancelled"):
                                self.assertEqual(ev["status"], "answered")
                                self.assertFalse(ev.get("gated", False))
                                break
                    self.assertEqual(seen[-1], "解释“清空整个场景”的意思")

    async def test_p1_01_limit_after_change_and_unlisted_all_goals_verified_false(self) -> None:
        # outcome=cannot_complete after a verified write -> partial + undoable + reply preserved
        msg = "已创建 a.txt，但当前不支持创建 .md。"
        self._script([
            _create("a.txt", "A", final=False),
            _finish(msg, outcome="cannot_complete"),
        ])
        res = await self.agent.run_turn(
            session_id=self.sid, user_text="创建 a.txt 和 README.md", mode="agent", allow_studio=False, request_id="p101_lac"
        )
        self.assertEqual(res["status"], "partial")
        self.assertEqual(res["operationReceipt"]["mutationStatus"], "partial")
        self.assertFalse(res["workflow"]["gate"]["passed"])
        self.assertTrue(res["operationReceipt"]["undoable"])
        self.assertEqual(res["reply"], msg)
        await self.agent.undo_turn(self.pid, self.sid, res["operationReceipt"]["undoToken"])

        # Unlisted goals: operationVerified=True, allGoalsVerified=False, verifiedCount=1
        self._script([_create("single.txt", "S", message="已写。", final=True)])
        res2 = await self.agent.run_turn(
            session_id=self.sid, user_text="写 single.txt", mode="agent", allow_studio=False, request_id="p101_unlisted"
        )
        self.assertEqual(res2["operationReceipt"]["goalCoverage"], "unlisted")
        self.assertFalse(res2["allGoalsVerified"])
        self.assertFalse(res2["operationReceipt"]["allGoalsVerified"])
        self.assertEqual(res2["verifiedCount"], 1)
        self.assertEqual(res2["verifiedTargets"], ["single.txt"])

    async def test_p1_02_disjoint_goals_switch_task_and_offline_preserves_active_task(self) -> None:
        dog_goals = [{"id": "g1", "target": "dog.txt", "effect": "create"}]
        fish_goals = [{"id": "g2", "target": "fish.txt", "effect": "create"}]
        # Turn 1: create pending dog.txt task
        self._script([_clarify("要写 dog.txt 什么内容？")])
        t1 = await self.agent.run_turn(
            session_id=self.sid, user_text="做狗清单", mode="agent", allow_studio=False, request_id="p102_1"
        )
        self.assertEqual(t1["status"], "waiting_user")
        old_task = self.agent.journal.get_active_task(self.sid, self.pid)
        self.assertIsNotNone(old_task)
        self.agent.journal.revise_task_goals(old_task["id"], dog_goals, replace=True)

        # Offline error MUST NOT clear or close active task, and system error must stay role="system"
        self._script([RuntimeError("offline-test")])
        t_off = await self.agent.run_turn(
            session_id=self.sid, user_text="继续", mode="agent", allow_studio=False, request_id="p102_off"
        )
        self.assertEqual(t_off["status"], "blocked")
        self.assertIsNone(t_off["assistantMessage"])
        self.assertEqual(t_off["reply"], "")
        self.assertEqual(t_off["systemMessage"]["role"], "system")
        kept = self.agent.journal.get_active_task(self.sid, self.pid)
        self.assertIsNotNone(kept)
        self.assertEqual(kept["id"], old_task["id"])

        # Disjoint new goals auto-pause dog.txt task; fish.txt completes cleanly without dog.txt pollution
        self._script([_create("fish.txt", "F", message="已创建 fish.txt。", final=True, goals=fish_goals, goal_id="g2")])
        t2 = await self.agent.run_turn(
            session_id=self.sid, user_text="改做 fish.txt", mode="agent", allow_studio=False, request_id="p102_fish"
        )
        self.assertEqual(t2["status"], "completed")
        self.assertEqual(t2["operationReceipt"]["goalCoverage"], "satisfied")
        self.assertTrue(t2["allGoalsVerified"])
        # System error message MUST be filtered from model history
        self.assertFalse(any(m.get("role") == "system" for m in self.prompts[-1][0]["history"]))

        # Later turn starts clean with no leftover active task
        self._script([_create("new.txt", "N", message="已创建 new.txt。", final=True)])
        t3 = await self.agent.run_turn(
            session_id=self.sid, user_text="再创建 new.txt", mode="agent", allow_studio=False, request_id="p102_later"
        )
        self.assertNotIn("task", self.prompts[-1][0])
        self.assertEqual(t3["operationReceipt"]["goalCoverage"], "unlisted")

    async def test_p1_05_undo_updates_all_fields_and_preserves_assistant_text(self) -> None:
        orig_text = "模型原话：已创建 undo_me.txt。"
        self._script([_create("undo_me.txt", "U", message=orig_text, final=True)])
        res = await self.agent.run_turn(
            session_id=self.sid, user_text="创建 undo_me.txt", mode="agent", allow_studio=False, request_id="p105_u"
        )
        tok = res["operationReceipt"]["undoToken"]
        self.assertTrue(tok)
        u = await self.agent.undo_turn(self.pid, self.sid, tok)
        self.assertTrue(u["ok"])
        self.assertFalse((self.root / "undo_me.txt").exists())

        replay = await self.agent.run_turn(
            session_id=self.sid, user_text="创建 undo_me.txt", mode="agent", allow_studio=False, request_id="p105_u"
        )
        rec = replay["operationReceipt"]
        wf = replay["workflow"]
        self.assertEqual(replay["status"], "undone")
        self.assertEqual(rec["status"], "undone")
        self.assertEqual(rec["conversationStatus"], "undone")
        self.assertEqual(rec["mutationStatus"], "undone")
        self.assertEqual(rec["goalCoverage"], "undone")
        self.assertFalse(rec["mutated"])
        self.assertFalse(rec["undoable"])
        self.assertFalse(rec["allGoalsVerified"])
        self.assertIsNone(rec["undoToken"])
        self.assertEqual(rec["undoKind"], "none")
        self.assertFalse(wf["gate"]["passed"])
        self.assertEqual(wf["gate"]["required"], "undone")
        self.assertEqual(rec["hostSummary"], "已核对撤回本轮改动。")
        # Assistant message content preserved verbatim (never replaced by host undo text)
        self.assertEqual(replay["assistantMessage"]["content"], orig_text)

    def test_p1_03_http_ws_and_rest_approval_resolve_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            root = tmp / "proj"
            root.mkdir()
            with patch.dict(
                os.environ,
                {"GAMECRAFT_DATA_DIR": str(tmp), "GAME_AGENT_STUDIO_DATA_DIR": str(tmp), "DREAMCRAFT_DATA_DIR": str(tmp)},
            ), patch("gas.config.APP_DATA_DIR", tmp), patch("gas.agent.runtime.delivery.record_turn_diagnostic"):
                cfg = ConfigStore(tmp / "config.json")
                pid = cfg.add_project(str(root))["activeProjectId"]
                cfg.save({
                    **cfg.load(),
                    "engine": {
                        "provider": "openai_compat", "model": "runtime-fixture", "effort": "high",
                        "openaiBaseUrl": "http://127.0.0.1:1/v1", "openaiApiKey": "fictional",
                    },
                })
                db = StudioDB(tmp / "db.sqlite")
                app = create_app(config_store=cfg, db=db, studio_bridge=_OfflineBridge(), frontend_dist=tmp / "no_assets")
                token = get_local_auth_token()
                hdr = {"Host": "127.0.0.1:47890", "X-GameCraft-Token": token}

                async def _chat(self_adapter, *args, **kw):
                    return {"choices": [{"message": {"role": "assistant", "content": json.dumps(_create("approved.txt", "OK", message="已获批创建。", final=True), ensure_ascii=False)}}]}

                with patch.object(Provider, "ask", _REAL_PROVIDER_ASK), patch.object(
                    OpenAICompatAdapter, "chat", _chat
                ), TestClient(app, client=("127.0.0.1", 49529), base_url="http://127.0.0.1:47890") as client:
                    sid = db.create_session(pid)["id"]
                    # 1) requireApprovalTools creates appr_* without writing
                    r1 = client.post(
                        "/api/chat/turn",
                        headers=hdr,
                        json={
                            "session_id": sid, "project_id": pid, "message": "创建 approved.txt",
                            "mode": "agent", "provider": "openai_compat", "model": "runtime-fixture",
                            "requireApprovalTools": ["project.create"],
                        },
                    )
                    self.assertEqual(r1.status_code, 200)
                    b1 = r1.json()
                    self.assertEqual(b1["status"], "awaiting_approval")
                    appr_id = b1["operationReceipt"]["pendingApproval"]["id"]
                    self.assertTrue(appr_id.startswith("appr_"))
                    self.assertFalse((root / "approved.txt").exists())

                    # 2) Confirm via REST -> executes once
                    r_ok = client.post(
                        f"/api/agent/approvals/{appr_id}/resolve",
                        headers=hdr,
                        json={
                            "sessionId": sid, "projectId": pid, "decision": "confirm",
                            "message": "创建 approved.txt", "provider": "openai_compat", "model": "runtime-fixture",
                        },
                    )
                    self.assertEqual(r_ok.status_code, 200)
                    self.assertEqual(r_ok.json()["status"], "completed")
                    self.assertEqual((root / "approved.txt").read_text(encoding="utf-8"), "OK")

                    # 3) Replay confirm -> 409 rejected
                    r_dup = client.post(
                        f"/api/agent/approvals/{appr_id}/resolve",
                        headers=hdr,
                        json={"sessionId": sid, "projectId": pid, "decision": "confirm", "message": "创建 approved.txt"},
                    )
                    self.assertEqual(r_dup.status_code, 409)

                    # 4) previewOnly blocks write even if model asks to create
                    r_prev = client.post(
                        "/api/chat/turn",
                        headers=hdr,
                        json={
                            "session_id": sid, "project_id": pid, "message": "预览模式写文件",
                            "mode": "agent", "previewOnly": True,
                            "provider": "openai_compat", "model": "runtime-fixture",
                        },
                    )
                    self.assertEqual(r_prev.status_code, 200)
                    self.assertFalse(r_prev.json()["mutated"])

                    # 5) WS appr_* cancel returns cancelled receipt and subsequent confirm returns error
                    r_ap2 = client.post(
                        "/api/chat/turn",
                        headers=hdr,
                        json={
                            "session_id": sid, "project_id": pid, "message": "再创建",
                            "mode": "agent", "provider": "openai_compat", "model": "runtime-fixture",
                            "requireApprovalTools": ["project.create"],
                        },
                    )
                    appr2 = r_ap2.json()["operationReceipt"]["pendingApproval"]["id"]
                    with client.websocket_connect(
                        f"ws://127.0.0.1:47890/ws/chat/{sid}?token={token}",
                        headers={"Origin": "http://127.0.0.1:47890"},
                    ) as ws:
                        ws.send_json({
                            "session_id": sid, "project_id": pid, "request_id": uuid4().hex,
                            "message": "", "approval_id": appr2, "confirmation_decision": "cancel",
                        })
                        for _ in range(20):
                            ev = ws.receive_json()
                            if ev.get("type") in ("done", "error", "cancelled"):
                                self.assertTrue(ev.get("cancelled") or ev.get("status") == "cancelled")
                                self.assertEqual(ev["operationReceipt"]["status"], "cancelled")
                                self.assertFalse(ev.get("mutated", False))
                                break
                    r_after_cancel = client.post(
                        f"/api/agent/approvals/{appr2}/resolve",
                        headers=hdr,
                        json={"sessionId": sid, "projectId": pid, "decision": "confirm", "message": "再创建"},
                    )
                    self.assertEqual(r_after_cancel.status_code, 409)

    async def test_p1_02_task_tools_full_lifecycle(self) -> None:
        goals = [{"id": "g1", "target": "t1.txt", "effect": "create"}]
        self._script([
            {"kind": "call", "tool": "task.create", "args": {"title": "任务一", "goals": goals}, "final": False},
            {"kind": "observe", "tool": "task.inspect", "args": {}},
            {"kind": "call", "tool": "task.revise", "args": {"goals": [{"id": "g2", "target": "t2.txt", "effect": "create"}], "replace": True}, "final": False},
            {"kind": "call", "tool": "task.pause", "args": {}, "final": False},
            _finish("已暂停。"),
        ])
        res = await self.agent.run_turn(
            session_id=self.sid, user_text="建任务再改目标并暂停", mode="agent", allow_studio=False, request_id="p102_tools_1"
        )
        self.assertEqual(res["status"], "answered")
        self.assertIsNone(self.agent.journal.get_active_task(self.sid, self.pid))
        tasks = self.agent.journal.list_tasks(self.sid, self.pid)
        self.assertEqual(len(tasks), 1)
        tid = tasks[0]["id"]
        self.assertEqual(tasks[0]["status"], "paused")

        self._script([
            {"kind": "call", "tool": "task.resume", "args": {"taskId": tid}, "final": False},
            {"kind": "call", "tool": "task.cancel", "args": {"taskId": tid}, "final": False},
            _finish("已取消。"),
        ])
        res2 = await self.agent.run_turn(
            session_id=self.sid, user_text="恢复再取消", mode="agent", allow_studio=False, request_id="p102_tools_2"
        )
        self.assertEqual(res2["status"], "answered")
        self.assertEqual(self.agent.journal.get_task(tid)["status"], "cancelled")

        self._script([
            {"kind": "call", "tool": "task.create", "args": {"title": "任务二"}, "final": False},
            {"kind": "call", "tool": "task.complete", "args": {}, "final": False},
            _finish("已结单。"),
        ])
        res3 = await self.agent.run_turn(
            session_id=self.sid, user_text="新建并结单", mode="agent", allow_studio=False, request_id="p102_tools_3"
        )
        self.assertEqual(res3["status"], "answered")
        self.assertIsNone(self.agent.journal.get_active_task(self.sid, self.pid))


if __name__ == "__main__":
    unittest.main()
