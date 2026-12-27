"""Permanent regression tests for GameCraft runtime P1 fixes, PLAN.md core contracts, R01-R19 and N01-N20."""

from __future__ import annotations

import ast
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
from gas.agent.runtime import authz, intake, tools, transactions
from gas.agent.runtime.contracts import Decision, digest
from gas.agent.runtime.providers import Provider
from gas.agent.workflow import SteerBroker
from gas.app import create_app
from gas.config import ConfigStore, get_local_auth_token
from gas.db import StudioDB


_REAL_PROVIDER_ASK = Provider.ask


def _make_png(path: Path, color: tuple[int, int, int]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (8, 8), color).save(path, format="PNG")
    return path


def _decision_finish(text: str, *, outcome: str = "") -> dict:
    d: dict = {"kind": "finish", "message": text}
    if outcome:
        d["outcome"] = outcome
    return d


def _decision_clarify(text: str, *, task_id: str = "") -> dict:
    d: dict = {"kind": "clarify", "message": text}
    if task_id:
        d["taskId"] = task_id
    return d


def _decision_create(
    path: str = "notes.txt",
    content: str = "model-710",
    *,
    message: str = "模型原话：记录已写入，下一步可校对。",
    final: bool = True,
    goals: list[dict] | None = None,
    goal_id: str = "",
) -> dict:
    d: dict = {
        "kind": "call",
        "tool": "project.create",
        "args": {"path": path, "content": content},
        "message": message,
        "final": final,
    }
    if goals is not None:
        d["goals"] = goals
    if goal_id:
        d["goalId"] = goal_id
    return d


class RuntimeP1FoundationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name).resolve()
        self.root = self.data / "project_a"
        self.root.mkdir()
        self.root_b = self.data / "project_b"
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

    def _script_provider(self, items: list) -> None:
        queue = list(items)

        async def _respond(system: str, prompt: str, images=()):
            parsed = json.loads(prompt)
            self.prompts.append((parsed, tuple(images or ())))
            if not queue:
                raise AssertionError(f"unexpected extra Provider.ask call #{len(self.prompts)}")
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
    # Architectural guard: authz.py never accepts natural language text
    # ------------------------------------------------------------------

    def test_authz_module_does_not_accept_natural_language_parameters(self) -> None:
        authz_path = Path(authz.__file__).resolve()
        tree = ast.parse(authz_path.read_text(encoding="utf-8"))
        forbidden = {"user_text", "prompt", "assistant_text", "instruction"}
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                arg_names = {a.arg for a in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)}
                self.assertEqual(arg_names & forbidden, set(), f"forbidden param in {node.name}")

    # ------------------------------------------------------------------
    # P1-1 / R17 / N08: Reply preservation, empty reply, receipt separation, partial, replay/undo
    # ------------------------------------------------------------------

    async def test_p1_1_final_preserves_model_message_and_separates_host_receipt(self) -> None:
        model_text = "模型原话：notes.txt 已保存，可以继续校对。"
        self._script_provider([_decision_create("notes.txt", "model-710", message=model_text, final=True)])
        res = await self.agent.run_turn(
            session_id=self.sid,
            user_text="请创建 notes.txt 文件，内容为 model-710",
            mode="agent",
            allow_studio=False,
            request_id="rq_p1_1_final",
        )
        self.assertEqual(res["status"], "completed")
        self.assertTrue(res["ok"])
        self.assertTrue(res["workflow"]["gate"]["passed"])
        self.assertTrue(res["mutated"])
        self.assertEqual(res["reply"], model_text)
        self.assertEqual(res["assistantMessage"]["content"], model_text)
        receipt = res["operationReceipt"]
        host_receipt = res["workflow"]["hostReceipt"]
        self.assertEqual(receipt["status"], "committed")
        self.assertEqual(receipt["mutationStatus"], "verified")
        self.assertEqual(receipt["goalCoverage"], "unlisted")
        self.assertTrue(receipt["undoable"])
        self.assertIn("notes.txt", receipt["hostSummary"])
        self.assertIsNotNone(host_receipt)
        self.assertIn("notes.txt", host_receipt["summary"])
        self.assertEqual(host_receipt["items"][0]["tool"], "project.create")
        self.assertEqual((self.root / "notes.txt").read_text(encoding="utf-8"), "model-710")

    async def test_r17_no_msg_keeps_reply_empty_and_reports_host_receipt(self) -> None:
        self._script_provider([_decision_create("a.txt", "A", message="", final=True)])
        res = await self.agent.run_turn(
            session_id=self.sid,
            user_text="请创建 a.txt 文件",
            mode="agent",
            allow_studio=False,
            request_id="rq_r17_no_msg",
        )
        self.assertEqual(res["status"], "completed")
        self.assertTrue(res["mutated"])
        self.assertEqual(res["reply"], "")
        self.assertEqual(res["assistantMessage"]["content"], "")
        self.assertIn("a.txt", res["operationReceipt"]["hostSummary"])
        self.assertTrue(res["operationReceipt"]["undoable"])
        self.assertEqual((self.root / "a.txt").read_text(encoding="utf-8"), "A")

    async def test_p1_1_partial_write_sets_partial_and_gate_false(self) -> None:
        (self.root / "taken.txt").write_text("existing", encoding="utf-8")
        self._script_provider(
            [
                _decision_create("first.txt", "ok-1", message="第一步完成", final=False),
                _decision_create("taken.txt", "should-fail", message="第二步尝试", final=False),
                _decision_finish("模型总结：first.txt 已写入，taken.txt 因已存在失败。"),
            ]
        )
        res = await self.agent.run_turn(
            session_id=self.sid,
            user_text="请创建 first.txt 和 taken.txt 文件",
            mode="agent",
            allow_studio=False,
            request_id="rq_p1_1_partial",
        )
        self.assertEqual(res["status"], "partial")
        self.assertFalse(res["ok"])
        self.assertFalse(res["workflow"]["gate"]["passed"])
        self.assertTrue(res["mutated"])
        self.assertEqual(res["operationReceipt"]["mutationStatus"], "partial")
        self.assertTrue(res["operationReceipt"]["undoable"])
        self.assertTrue(res["operationReceipt"]["undoToken"])
        self.assertTrue((self.root / "first.txt").exists())
        self.assertEqual((self.root / "taken.txt").read_text(encoding="utf-8"), "existing")
        self.assertIn("first.txt", res["reply"])
        self.assertIn("first.txt", res["operationReceipt"]["hostSummary"])

    async def test_r05_r06_missing_goal_final_and_finish_are_symmetric(self) -> None:
        goals = [
            {"id": "g1", "target": "a.txt", "effect": "create"},
            {"id": "g2", "target": "b.txt", "effect": "create"},
        ]
        # R05: final=True missing b.txt
        self._script_provider(
            [_decision_create("a.txt", "A", message="应该不能报完成", final=True, goals=goals, goal_id="g1")]
        )
        res_final = await self.agent.run_turn(
            session_id=self.sid,
            user_text="请创建 a.txt 和 b.txt，内容为 A",
            mode="agent",
            allow_studio=False,
            request_id="rq_r05_final",
        )
        self.assertEqual(res_final["status"], "partial")
        self.assertEqual(res_final["operationReceipt"]["goalCoverage"], "incomplete")
        self.assertFalse(res_final["workflow"]["gate"]["passed"])
        self.assertTrue(res_final["operationReceipt"]["undoable"])
        self.assertTrue((self.root / "a.txt").exists())
        self.assertFalse((self.root / "b.txt").exists())

        # Undo so clean slate, then R06: finish missing b.txt
        await self.agent.undo_turn(self.pid, self.sid, res_final["operationReceipt"]["undoToken"])
        self._script_provider(
            [
                _decision_create("a.txt", "A", message="写 A", final=False, goals=goals, goal_id="g1"),
                _decision_finish("已完成 A，但还没写 B。"),
            ]
        )
        res_finish = await self.agent.run_turn(
            session_id=self.sid,
            user_text="请创建 a.txt 和 b.txt，内容为 A",
            mode="agent",
            allow_studio=False,
            request_id="rq_r06_finish",
        )
        self.assertEqual(res_finish["status"], res_final["status"])
        self.assertEqual(res_finish["operationReceipt"]["goalCoverage"], res_final["operationReceipt"]["goalCoverage"])
        self.assertEqual(res_finish["workflow"]["gate"]["passed"], res_final["workflow"]["gate"]["passed"])
        self.assertTrue(res_finish["operationReceipt"]["undoable"])

    async def test_r08_r09_late_fail_final_and_finish_are_symmetric(self) -> None:
        (self.root / "b.txt").write_text("existing-b", encoding="utf-8")
        # R08: a.txt ok, b.txt fail, c.txt ok with final=True -> partial
        self._script_provider(
            [
                _decision_create("a.txt", "A", final=False),
                _decision_create("b.txt", "B", final=False),
                _decision_create("c.txt", "C", message="条件式成功文案", final=True),
            ]
        )
        res_final = await self.agent.run_turn(
            session_id=self.sid,
            user_text="请创建 a.txt、b.txt 和 c.txt",
            mode="agent",
            allow_studio=False,
            request_id="rq_r08_final",
        )
        self.assertEqual(res_final["status"], "partial")
        self.assertEqual(res_final["operationReceipt"]["mutationStatus"], "partial")
        self.assertFalse(res_final["workflow"]["gate"]["passed"])
        self.assertTrue(res_final["operationReceipt"]["undoable"])
        self.assertNotEqual(res_final["reply"], "条件式成功文案")
        self.assertEqual((self.root / "b.txt").read_text(encoding="utf-8"), "existing-b")

        # Undo A and C, then R09: finish preserves model explanation
        await self.agent.undo_turn(self.pid, self.sid, res_final["operationReceipt"]["undoToken"])
        self._script_provider(
            [
                _decision_create("a.txt", "A", final=False),
                _decision_create("b.txt", "B", final=False),
                _decision_create("c.txt", "C", final=False),
                _decision_finish("A 和 C 已创建，B 因文件已存在未覆盖。"),
            ]
        )
        res_finish = await self.agent.run_turn(
            session_id=self.sid,
            user_text="请创建 a.txt、b.txt 和 c.txt",
            mode="agent",
            allow_studio=False,
            request_id="rq_r09_finish",
        )
        self.assertEqual(res_finish["status"], "partial")
        self.assertEqual(res_finish["reply"], "A 和 C 已创建，B 因文件已存在未覆盖。")
        self.assertFalse(res_finish["workflow"]["gate"]["passed"])

    async def test_p1_1_replay_idempotent_and_undo_does_not_revive(self) -> None:
        self._script_provider(
            [
                _decision_create("notes.txt", "model-710", final=False),
                {"kind": "observe", "tool": "project.read", "args": {"path": "notes.txt"}},
                _decision_finish("模型原话：已核对文件内容为 model-710。"),
            ]
        )
        opts = dict(
            session_id=self.sid,
            user_text="请创建 notes.txt 文件并读回，内容为 model-710",
            mode="agent",
            allow_studio=False,
            request_id="rq_p1_1_multi",
        )
        res = await self.agent.run_turn(**opts)
        self.assertEqual(res["status"], "completed")
        self.assertEqual(res["reply"], "模型原话：已核对文件内容为 model-710。")
        self.assertIn("model-710", str(self.prompts[2][0]["results"]))
        self.assertEqual(len(self.prompts), 3)

        replay = await self.agent.run_turn(**opts)
        self.assertEqual(replay["runId"], res["runId"])
        self.assertEqual(replay["status"], "completed")
        self.assertEqual(len(self.prompts), 3)

        undo_token = res["operationReceipt"]["undoToken"]
        self.assertTrue(undo_token)
        undone = await self.agent.undo_turn(self.pid, self.sid, undo_token)
        self.assertTrue(undone["ok"])
        self.assertFalse((self.root / "notes.txt").exists())

        after_undo = await self.agent.run_turn(**opts)
        self.assertEqual(after_undo["runId"], res["runId"])
        self.assertEqual(after_undo["status"], "undone")
        self.assertFalse(after_undo["mutated"])
        self.assertIsNone(after_undo["operationReceipt"]["undoToken"])
        self.assertNotIn("deliverable", after_undo)
        self.assertFalse((self.root / "notes.txt").exists())
        self.assertEqual(len(self.prompts), 3)

    # ------------------------------------------------------------------
    # P1-2: Read-only Q&A preserves exact wording
    # ------------------------------------------------------------------

    async def test_p1_2_read_only_qa_preserves_wording(self) -> None:
        cases = (
            (
                "rq_p1_2_a",
                "请解释「已保存」是什么意思",
                "已保存意味着内容已写入并持久化到磁盘。",
            ),
            (
                "rq_p1_2_b",
                "解释“已保存”的含义",
                "“已保存”表示已创建的文件变更已记录到持久存储，而非仅停留在内存。",
            ),
        )
        for req_id, prompt_text, expected_reply in cases:
            with self.subTest(prompt=prompt_text):
                self._script_provider([_decision_finish(expected_reply)])
                res = await self.agent.run_turn(
                    session_id=self.sid,
                    user_text=prompt_text,
                    mode="ask",
                    allow_studio=False,
                    request_id=req_id,
                )
                self.assertEqual(res["status"], "answered")
                self.assertTrue(res["ok"])
                self.assertTrue(res["workflow"]["gate"]["passed"])
                self.assertFalse(res["mutated"])
                self.assertEqual(res["reply"], expected_reply)
                self.assertTrue(self.prompts[-1][0]["readOnly"])

    # ------------------------------------------------------------------
    # P1-3 / R03 / R10 / R12 / R19 / N05 / N09 / N10 / N11 / N17: Durable tasks & approvals
    # ------------------------------------------------------------------

    async def test_r03_r19_write_then_clarify_undoable_and_colloquial_resume(self) -> None:
        goals = [
            {"id": "g1", "target": "a.txt", "effect": "create"},
            {"id": "g2", "target": "b.txt", "effect": "create"},
        ]
        self._script_provider(
            [
                _decision_create("a.txt", "A", final=False, goals=goals, goal_id="g1"),
                _decision_clarify("已创建 a.txt，b.txt 要写入什么内容？"),
                _decision_create("b.txt", "蓝色", message="已按你的补充创建 b.txt。", final=True, goal_id="g2"),
            ]
        )
        r1 = await self.agent.run_turn(
            session_id=self.sid,
            user_text="创建 a.txt 和 b.txt",
            mode="agent",
            allow_studio=False,
            request_id="rq_r19_t1",
        )
        self.assertEqual(r1["status"], "waiting_user")
        self.assertTrue(r1["ok"])
        self.assertFalse(r1["workflow"]["gate"]["passed"])
        self.assertTrue(r1["mutated"])
        self.assertTrue(r1["operationReceipt"]["undoable"])
        self.assertTrue(r1["operationReceipt"]["undoToken"])
        self.assertEqual(r1["operationReceipt"]["status"], "awaiting_confirmation")
        self.assertTrue((self.root / "a.txt").exists())
        self.assertFalse((self.root / "b.txt").exists())

        task = self.agent.journal.get_active_task(self.sid, self.pid)
        self.assertIsNotNone(task)
        self.assertIn("b.txt", task["openQuestion"])

        # Turn 2 uses colloquial parameter reply "蓝色" (no magic keyword "确认")
        r2_opts = dict(
            session_id=self.sid,
            user_text="蓝色",
            mode="agent",
            allow_studio=False,
            request_id="rq_r19_t2",
        )
        r2 = await self.agent.run_turn(**r2_opts)
        self.assertEqual(r2["status"], "completed")
        self.assertEqual(r2["operationReceipt"]["goalCoverage"], "satisfied")
        self.assertTrue(r2["workflow"]["gate"]["passed"])
        self.assertEqual((self.root / "a.txt").read_text(encoding="utf-8"), "A")
        self.assertEqual((self.root / "b.txt").read_text(encoding="utf-8"), "蓝色")
        self.assertIn("task", self.prompts[2][0])

        # Replay keeps same receipt without rewriting
        r2_replay = await self.agent.run_turn(**r2_opts)
        self.assertEqual(r2_replay["runId"], r2["runId"])
        self.assertEqual(r2_replay["operationReceipt"], r2["operationReceipt"])
        self.assertEqual(len(self.prompts), 3)

    async def test_n17_undo_works_during_waiting_user_with_committed_write(self) -> None:
        self._script_provider(
            [
                _decision_create("a.txt", "A", final=False),
                _decision_clarify("接下来 b.txt 要写什么？"),
            ]
        )
        r1 = await self.agent.run_turn(
            session_id=self.sid,
            user_text="创建 a.txt 和 b.txt",
            mode="agent",
            allow_studio=False,
            request_id="rq_n17_wait",
        )
        self.assertEqual(r1["status"], "waiting_user")
        self.assertTrue(r1["operationReceipt"]["undoable"])
        tok = r1["operationReceipt"]["undoToken"]
        self.assertTrue((self.root / "a.txt").exists())

        undone = await self.agent.undo_turn(self.pid, self.sid, tok)
        self.assertTrue(undone["ok"])
        self.assertFalse((self.root / "a.txt").exists())

    async def test_n10_project_switch_isolates_active_task(self) -> None:
        self._script_provider(
            [
                _decision_clarify("确认在项目 A 创建 switch.txt 吗？"),
                _decision_finish("项目 B 中没有待继续任务，请问你要做什么？"),
            ]
        )
        r1 = await self.agent.run_turn(
            session_id=self.sid,
            user_text="创建 switch.txt 文件",
            mode="agent",
            allow_studio=False,
            request_id="rq_n10_a",
        )
        self.assertEqual(r1["status"], "waiting_user")
        self.assertIsNotNone(self.agent.journal.get_active_task(self.sid, self.pid))

        pid_b, sid_b = self._add_project_b()
        self.assertIsNone(self.agent.journal.get_active_task(sid_b, pid_b))
        r2 = await self.agent.run_turn(
            session_id=sid_b,
            user_text="好",
            mode="agent",
            allow_studio=False,
            request_id="rq_n10_b",
        )
        self.assertNotIn("task", self.prompts[1][0])
        self.assertFalse(r2["mutated"])
        self.assertFalse((self.root / "switch.txt").exists())
        self.assertFalse((self.root_b / "switch.txt").exists())

    async def test_n05_approval_record_binding_version_and_single_use(self) -> None:
        # 1) Create approval bound to specific argsDigest & targetVersion
        args_ok = {"path": "x.txt", "content": "ok"}
        ap = self.agent.journal.create_approval(
            self.sid,
            self.pid,
            "project.create",
            digest(["project.create", args_ok]),
            target="x.txt",
            target_version="v1",
            ttl_sec=60.0,
        )
        ctx = {
            "sessionId": self.sid,
            "projectId": self.pid,
            "root": self.root,
            "mode": "agent",
            "context_ok": lambda: True,
        }
        # Args changed -> denied
        v_args = authz.authorize_operation(ctx, "project.create", {"path": "x.txt", "content": "tampered"}, approval=ap)
        self.assertFalse(v_args["allowed"])
        self.assertEqual(v_args["code"], "approval_args_changed")
        # Stale target version -> denied
        ap_stale = {**ap, "currentVersion": "v2"}
        v_ver = authz.authorize_operation(ctx, "project.create", args_ok, approval=ap_stale)
        self.assertFalse(v_ver["allowed"])
        self.assertEqual(v_ver["code"], "approval_stale")
        # Atomic single-use consume
        c1 = self.agent.journal.verify_and_consume_approval(
            ap["id"],
            session=self.sid,
            project=self.pid,
            tool="project.create",
            args_digest=digest(["project.create", args_ok]),
            target_version="v1",
            run_id="run_1",
        )
        self.assertTrue(c1["ok"])
        c2 = self.agent.journal.verify_and_consume_approval(
            ap["id"],
            session=self.sid,
            project=self.pid,
            tool="project.create",
            args_digest=digest(["project.create", args_ok]),
            target_version="v1",
            run_id="run_2",
        )
        self.assertFalse(c2["ok"])

        # 2) requireApprovalTools returns structured awaiting_approval without writing
        self._script_provider([_decision_create("gated.txt", "hello", final=True)])
        res = await self.agent.run_turn(
            session_id=self.sid,
            user_text="创建 gated.txt",
            mode="agent",
            allow_studio=False,
            require_approval_tools=["project.create"],
            request_id="rq_n05_gate",
        )
        self.assertEqual(res["status"], "awaiting_approval")
        self.assertFalse(res["mutated"])
        self.assertFalse(res["workflow"]["gate"]["passed"])
        self.assertIsNotNone(res["operationReceipt"]["pendingApproval"])
        self.assertFalse((self.root / "gated.txt").exists())

    async def test_n11_retry_clears_only_matching_failed_target(self) -> None:
        task = self.agent.journal.create_or_update_task(self.sid, self.pid, title="multi-file")
        self.agent.journal.record_task_progress(
            task["id"],
            failed_op={"tool": "project.create", "target": "b.txt", "effect": "create", "summary": "conflict"},
        )
        self.agent.journal.record_task_progress(
            task["id"],
            failed_op={"tool": "project.create", "target": "c.txt", "effect": "create", "summary": "still-bad"},
        )
        updated = self.agent.journal.record_task_progress(
            task["id"],
            verified_op={"tool": "project.create", "target": "b.txt", "effect": "create", "summary": "ok"},
        )
        self.assertEqual([op["target"] for op in updated["failedOps"]], ["c.txt"])
        self.assertEqual([op["target"] for op in updated["completedOps"]], ["b.txt"])

    # ------------------------------------------------------------------
    # N01 / N03 / N04 / N06 / N15: Wording-invariant tools, explicit read-only, locks, steer, rules
    # ------------------------------------------------------------------

    def test_n01_wording_does_not_change_tool_catalog_or_read_only(self) -> None:
        phrasings = (
            "写",
            "不要写",
            "怎么写",
            "write a poem",
            "不要改其他文件，只创建 extra.txt 文件",
            "不要改任何文件，只分析结构",
            "可以帮我创建 notes.txt 文件吗？",
        )
        baseline_tools = None
        for text in phrasings:
            ctx = {
                "mode": "agent",
                "previewOnly": False,
                "instruction": text,
                "worker": False,
                "allowStudio": False,
                "studioId": "",
            }
            self.assertFalse(intake.read_only(ctx))
            catalog = set(tools.registry(ctx).keys())
            self.assertIn("project.create", catalog)
            if baseline_tools is None:
                baseline_tools = catalog
            else:
                self.assertEqual(catalog, baseline_tools, f"tool catalog differed for phrasing: {text}")

    async def test_n03_explicit_ask_and_preview_block_writes(self) -> None:
        for mode, preview_only in (("ask", False), ("agent", True)):
            with self.subTest(mode=mode, preview_only=preview_only):
                self._script_provider([_decision_create("blocked.txt", "nope", final=True)])
                ctx = {
                    "sessionId": self.sid,
                    "projectId": self.pid,
                    "root": self.root,
                    "mode": mode,
                    "previewOnly": preview_only,
                    "worker": False,
                    "allowStudio": False,
                    "studioId": "",
                    "context_ok": lambda: True,
                }
                self.assertTrue(intake.read_only(ctx))
                self.assertNotIn("project.create", tools.registry(ctx))
                res = await transactions.execute(
                    self.agent,
                    ctx,
                    Decision("call", "", "project.create", {"path": "blocked.txt", "content": "nope"}),
                    tools.registry(ctx),
                    1,
                )
                self.assertFalse(res["ok"])
                self.assertFalse((self.root / "blocked.txt").exists())

    async def test_n04_locked_object_rejected_without_mutating(self) -> None:
        (self.root / "locked.txt").write_text("keep", encoding="utf-8")
        self._script_provider(
            [
                _decision_create("locked.txt", "bad", final=False),
                _decision_finish("目标 locked.txt 已锁定，未执行写入。", outcome="cannot_complete"),
            ]
        )
        res = await self.agent.run_turn(
            session_id=self.sid,
            user_text="请修改 locked.txt",
            mode="agent",
            allow_studio=False,
            locked_objects=["locked.txt"],
            request_id="rq_n04_lock",
        )
        self.assertEqual(res["status"], "blocked")
        self.assertFalse(res["mutated"])
        self.assertEqual((self.root / "locked.txt").read_text(encoding="utf-8"), "keep")

    def test_n06_steer_text_is_not_misclassified_as_stop(self) -> None:
        broker = SteerBroker()
        broker.push("s1", "先停")
        notes = broker.drain("s1")
        self.assertFalse(broker.is_stop_request(notes))
        broker.push("s1", "停止", kind="cancel")
        cancel_notes = broker.drain("s1")
        self.assertTrue(broker.is_stop_request(cancel_notes))

    def test_n15_rules_do_not_inject_domain_by_user_keywords(self) -> None:
        store = RulesStore(self.data / "rules.json")
        store.create_rule(title="地图规则", content="MAP_RULE_TOKEN_99", scope="map", enabled=True)
        block_plain, _ = store.build_prompt_block(user_text="普通聊天提及地图草地")
        self.assertNotIn("MAP_RULE_TOKEN_99", block_plain)
        block_explicit, _ = store.build_prompt_block(user_text="", workflow_domain="map")
        self.assertIn("MAP_RULE_TOKEN_99", block_explicit)

    # ------------------------------------------------------------------
    # P1-5 / R16 / R18 / N13: Honest status, outcome, failure explain, waiting_user
    # ------------------------------------------------------------------

    async def test_p1_5_outcome_completed_without_write_is_blocked(self) -> None:
        self._script_provider([_decision_finish("搞定，preview.txt 就在项目根目录。", outcome="completed")])
        res = await self.agent.run_turn(
            session_id=self.sid,
            user_text="请新建 preview.txt 文件",
            mode="agent",
            allow_studio=False,
            request_id="rq_p1_5_false",
        )
        self.assertEqual(res["status"], "blocked")
        self.assertFalse(res["ok"])
        self.assertFalse(res["workflow"]["gate"]["passed"])
        self.assertFalse(res["mutated"])
        self.assertFalse((self.root / "preview.txt").exists())

    async def test_r16_honest_limit_preserves_explanation(self) -> None:
        msg = "当前工具只支持 .lua/.luau/.txt，无法直接创建 README.md。"
        self._script_provider([_decision_finish(msg, outcome="cannot_complete")])
        res = await self.agent.run_turn(
            session_id=self.sid,
            user_text="请创建 README.md 文件",
            mode="agent",
            allow_studio=False,
            request_id="rq_r16_limit",
        )
        self.assertEqual(res["status"], "blocked")
        self.assertFalse(res["workflow"]["gate"]["passed"])
        self.assertFalse(res["mutated"])
        self.assertEqual(res["reply"], msg)

    async def test_r18_failure_explain_preserves_model_reply_and_separates_tool_reason(self) -> None:
        self._script_provider(
            [
                {"kind": "observe", "tool": "project.read", "args": {"path": "missing.txt"}},
                _decision_finish("读取 missing.txt 失败，文件不存在，请确认路径。"),
            ]
        )
        res = await self.agent.run_turn(
            session_id=self.sid,
            user_text="请读取 missing.txt 帮我概括",
            mode="agent",
            allow_studio=False,
            request_id="rq_r18_fail",
        )
        self.assertEqual(res["status"], "blocked")
        self.assertFalse(res["workflow"]["gate"]["passed"])
        self.assertFalse(res["mutated"])
        self.assertEqual(res["reply"], "读取 missing.txt 失败，文件不存在，请确认路径。")
        self.assertTrue(res["operationReceipt"]["reason"])

    async def test_p1_5_waiting_user_gate_is_false(self) -> None:
        self._script_provider([_decision_clarify("需要你确认路径。")])
        res = await self.agent.run_turn(
            session_id=self.sid,
            user_text="请新建 preview.txt 文件",
            mode="agent",
            allow_studio=False,
            request_id="rq_p1_5_wait",
        )
        self.assertEqual(res["status"], "waiting_user")
        self.assertTrue(res["ok"])
        self.assertFalse(res["workflow"]["gate"]["passed"])
        self.assertEqual(res["operationReceipt"]["status"], "awaiting_confirmation")
        self.assertFalse(res["operationReceipt"]["undoable"])

    async def test_p1_5_agent_plain_text_qa_is_answered_and_gate_passed(self) -> None:
        cases = (
            ("rq_p1_5_qa1", "请把首行原样返回：Hello-809", "Hello-809"),
            ("rq_p1_5_qa2", "什么是项目？", "模型原话：项目是你正在编辑的文件集合。"),
            ("rq_r15_no_qmark", "怎么创建一个文件", "告诉我要创建的文件名和内容即可。"),
        )
        for req_id, user_text, reply_text in cases:
            with self.subTest(user_text=user_text):
                self._script_provider([_decision_finish(reply_text)])
                res = await self.agent.run_turn(
                    session_id=self.sid,
                    user_text=user_text,
                    mode="agent",
                    allow_studio=False,
                    request_id=req_id,
                )
                self.assertEqual(res["status"], "answered")
                self.assertTrue(res["ok"])
                self.assertTrue(res["workflow"]["gate"]["passed"])
                self.assertFalse(res["mutated"])
                self.assertEqual(res["reply"], reply_text)

    async def test_p1_5_provider_disconnect_is_blocked_zero_writes(self) -> None:
        self._script_provider([RuntimeError("offline")])
        res = await self.agent.run_turn(
            session_id=self.sid,
            user_text="请新建 offline.txt 文件",
            mode="agent",
            allow_studio=False,
            request_id="rq_p1_5_offline",
        )
        self.assertEqual(res["status"], "blocked")
        self.assertFalse(res["ok"])
        self.assertFalse(res["workflow"]["gate"]["passed"])
        self.assertFalse(res["mutated"])
        # P1-04: system errors never masquerade as assistant reply; stored as role="system"
        self.assertEqual(res["reply"], "")
        self.assertIsNone(res["assistantMessage"])
        self.assertEqual(res["systemMessage"]["role"], "system")
        self.assertIn("offline", res["error"])
        self.assertIn("offline", res["systemMessage"]["content"])
        self.assertFalse((self.root / "offline.txt").exists())

    # ------------------------------------------------------------------
    # P1-6: Multimodal & selection context (4 groups)
    # ------------------------------------------------------------------

    async def test_p1_6_two_different_color_images_forwarded_distinctly(self) -> None:
        red = _make_png(self.root / "red.png", (255, 0, 0))
        blue = _make_png(self.root / "blue.png", (0, 0, 255))
        self.assertNotEqual(red.read_bytes(), blue.read_bytes())

        snap_r = self.db.create_snapshot(
            project_id=self.pid, session_id=self.sid, source="render_2d", image_path=str(red), meta={}
        )
        pick_r = self.db.create_pick(
            snapshot_id=snap_r["id"],
            project_id=self.pid,
            kind="point",
            u=0.5,
            v=0.5,
            box=None,
            annotated_path=str(red),
            crop_path=str(red),
            anchor={"label": "red-swatch"},
        )
        snap_b = self.db.create_snapshot(
            project_id=self.pid, session_id=self.sid, source="render_2d", image_path=str(blue), meta={}
        )
        pick_b = self.db.create_pick(
            snapshot_id=snap_b["id"],
            project_id=self.pid,
            kind="point",
            u=0.5,
            v=0.5,
            box=None,
            annotated_path=str(blue),
            crop_path=str(blue),
            anchor={"label": "blue-swatch"},
        )

        self._script_provider([_decision_finish("第一张为红色。"), _decision_finish("第二张为蓝色。")])
        r_red = await self.agent.run_turn(
            session_id=self.sid,
            user_text="请描述参考图选区里的颜色",
            mode="agent",
            allow_studio=False,
            pick_ids=[pick_r["id"]],
            request_id="rq_p1_6_red",
        )
        r_blue = await self.agent.run_turn(
            session_id=self.sid,
            user_text="请描述参考图选区里的颜色",
            mode="agent",
            allow_studio=False,
            pick_ids=[pick_b["id"]],
            request_id="rq_p1_6_blue",
        )
        self.assertEqual(r_red["status"], "answered")
        self.assertEqual(r_blue["status"], "answered")
        imgs_r = self.prompts[0][1]
        imgs_b = self.prompts[1][1]
        self.assertEqual(len(imgs_r), 1)
        self.assertEqual(len(imgs_b), 1)
        self.assertEqual(Path(imgs_r[0]).resolve(), red.resolve())
        self.assertEqual(Path(imgs_b[0]).resolve(), blue.resolve())
        self.assertNotEqual(Path(imgs_r[0]).read_bytes(), Path(imgs_b[0]).read_bytes())

    async def test_p1_6_same_coords_different_targets_distinguished(self) -> None:
        img = _make_png(self.root / "scene.png", (40, 180, 90))
        snap = self.db.create_snapshot(
            project_id=self.pid, session_id=self.sid, source="render_2d", image_path=str(img), meta={}
        )
        pick_a = self.db.create_pick(
            snapshot_id=snap["id"],
            project_id=self.pid,
            kind="point",
            u=0.5,
            v=0.5,
            box=None,
            annotated_path=str(img),
            crop_path=str(img),
            anchor={"label": "pick-note-391", "objectId": "obj_door"},
        )
        pick_b = self.db.create_pick(
            snapshot_id=snap["id"],
            project_id=self.pid,
            kind="point",
            u=0.5,
            v=0.5,
            box=None,
            annotated_path=str(img),
            crop_path=str(img),
            anchor={"label": "pick-note-992", "objectId": "obj_window"},
        )
        self._script_provider([_decision_finish("已区分两个目标。")])
        res = await self.agent.run_turn(
            session_id=self.sid,
            user_text="请描述选区里的两个对象",
            mode="agent",
            allow_studio=False,
            pick_ids=[pick_a["id"], pick_b["id"]],
            request_id="rq_p1_6_same_uv",
        )
        self.assertEqual(res["status"], "answered")
        selections = self.prompts[0][0]["selections"]
        self.assertEqual(len(selections), 2)
        self.assertEqual((selections[0]["u"], selections[0]["v"]), (0.5, 0.5))
        self.assertEqual((selections[1]["u"], selections[1]["v"]), (0.5, 0.5))
        self.assertEqual({s["label"] for s in selections}, {"pick-note-391", "pick-note-992"})
        self.assertEqual({s["anchor"]["objectId"] for s in selections}, {"obj_door", "obj_window"})

    async def test_p1_6_missing_image_and_cross_project_pick_rejected(self) -> None:
        ghost = self.root / "deleted.png"
        snap_missing = self.db.create_snapshot(
            project_id=self.pid, session_id=self.sid, source="render_2d", image_path=str(ghost), meta={}
        )
        pick_missing = self.db.create_pick(
            snapshot_id=snap_missing["id"],
            project_id=self.pid,
            kind="point",
            u=0.5,
            v=0.5,
            box=None,
            annotated_path=str(ghost),
            crop_path=str(ghost),
            anchor={"label": "expired"},
        )
        with self.assertRaisesRegex(ValueError, "缺失|过期"):
            await self.agent.run_turn(
                session_id=self.sid,
                user_text="请描述选区",
                mode="agent",
                allow_studio=False,
                pick_ids=[pick_missing["id"]],
                request_id="rq_p1_6_missing",
            )

        pid_b, sid_b = self._add_project_b()
        img_b = _make_png(self.root_b / "b.png", (10, 200, 10))
        snap_b = self.db.create_snapshot(
            project_id=pid_b, session_id=sid_b, source="render_2d", image_path=str(img_b), meta={}
        )
        pick_b = self.db.create_pick(
            snapshot_id=snap_b["id"],
            project_id=pid_b,
            kind="point",
            u=0.5,
            v=0.5,
            box=None,
            annotated_path=str(img_b),
            crop_path=str(img_b),
            anchor={"label": "other-project"},
        )
        self.cfg.save({**self.cfg.load(), "activeProjectId": self.pid})
        with self.assertRaisesRegex(ValueError, "选区不属于当前工程"):
            await self.agent.run_turn(
                session_id=self.sid,
                user_text="请描述选区",
                mode="agent",
                allow_studio=False,
                pick_ids=[pick_b["id"]],
                request_id="rq_p1_6_cross",
            )

    async def test_p1_6_non_vision_provider_rejects_images_explicitly(self) -> None:
        img = _make_png(self.root / "swatch.png", (255, 128, 0))
        snap = self.db.create_snapshot(
            project_id=self.pid, session_id=self.sid, source="render_2d", image_path=str(img), meta={}
        )
        pick = self.db.create_pick(
            snapshot_id=snap["id"],
            project_id=self.pid,
            kind="point",
            u=0.5,
            v=0.5,
            box=None,
            annotated_path=str(img),
            crop_path=str(img),
            anchor={"label": "orange-swatch"},
        )
        p_reasoner = Provider(
            {"provider": "openai_compat", "openaiModel": "deepseek-reasoner"},
            "openai_compat",
            "deepseek-reasoner",
            "high",
        )
        self.assertFalse(p_reasoner.supports_images())
        with self.assertRaisesRegex(ValueError, "不支持图片"):
            await _REAL_PROVIDER_ASK(p_reasoner, "sys", "prompt", images=(img,))

        self.cfg.save(
            {
                **self.cfg.load(),
                "engine": {**self.cfg.load()["engine"], "supportsVision": False},
            }
        )
        with self.assertRaisesRegex(ValueError, "不支持图片"):
            await self.agent.run_turn(
                session_id=self.sid,
                user_text="请描述参考图选区里的颜色",
                mode="agent",
                allow_studio=False,
                pick_ids=[pick["id"]],
                request_id="rq_p1_6_novision",
            )
        self.ask_mock.assert_not_awaited()


class RuntimeP1WebSocketE2ETest(unittest.TestCase):
    def _send_turn(
        self,
        ws,
        sid: str,
        pid: str,
        mode: str,
        text: str,
        *,
        request_id: str | None = None,
    ) -> tuple[dict, list[str]]:
        ws.send_json(
            {
                "session_id": sid,
                "project_id": pid,
                "request_id": request_id or uuid4().hex,
                "message": text,
                "mode": mode,
                "model_frames": True,
                "provider": "openai_compat",
                "model": "runtime-fixture",
                "speed": "fast",
                "effort": "high",
            }
        )
        types: list[str] = []
        for _ in range(30):
            ev = ws.receive_json()
            types.append(ev.get("type", ""))
            if ev.get("type") in ("error", "done", "cancelled", "unknown"):
                return ev, types
        raise AssertionError(f"WebSocket turn did not terminate: {types}")

    def test_ws_and_http_e2e_covers_core_contracts(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            root = tmp / "project"
            root.mkdir()
            with patch.dict(
                os.environ,
                {
                    "GAMECRAFT_DATA_DIR": str(tmp),
                    "GAME_AGENT_STUDIO_DATA_DIR": str(tmp),
                    "DREAMCRAFT_DATA_DIR": str(tmp),
                },
            ), patch("gas.config.APP_DATA_DIR", tmp), patch(
                "gas.agent.runtime.delivery.record_turn_diagnostic"
            ):
                cfg = ConfigStore(tmp / "config.json")
                pid = cfg.add_project(str(root))["activeProjectId"]
                cfg.save(
                    {
                        **cfg.load(),
                        "engine": {
                            "provider": "openai_compat",
                            "model": "runtime-fixture",
                            "effort": "high",
                            "openaiBaseUrl": "http://127.0.0.1:1/v1",
                            "openaiApiKey": "fictional",
                        },
                    }
                )
                db = StudioDB(tmp / "db.sqlite")
                app = create_app(
                    config_store=cfg,
                    db=db,
                    studio_bridge=_OfflineBridge(),
                    frontend_dist=tmp / "no_assets",
                )
                token = get_local_auth_token()
                outputs: list = []
                seen: list[tuple[str, bool, list[str]]] = []

                async def _chat(self_adapter, *args, **kw):
                    content = kw["messages"][-1]["content"]
                    prompt = json.loads(content if isinstance(content, str) else content[0]["text"])
                    seen.append((prompt["user"], prompt["readOnly"], list(prompt["tools"].keys())))
                    item = outputs.pop(0)
                    if isinstance(item, BaseException):
                        raise item
                    return {
                        "choices": [
                            {"message": {"role": "assistant", "content": json.dumps(item, ensure_ascii=False)}}
                        ]
                    }

                with patch.object(OpenAICompatAdapter, "chat", _chat), TestClient(
                    app, client=("127.0.0.1", 49529), base_url="http://127.0.0.1:47890"
                ) as client:
                    hdr = {"Host": "127.0.0.1:47890", "X-GameCraft-Token": token}

                    def _open_ws():
                        sid = db.create_session(pid)["id"]
                        url = f"ws://127.0.0.1:47890/ws/chat/{sid}?token={token}"
                        return sid, client.websocket_connect(url, headers={"Origin": "http://127.0.0.1:47890"})

                    # N02 HTTP: quoted dangerous phrase reaches model without pre-block
                    sid_http = db.create_session(pid)["id"]
                    outputs[:] = [_decision_finish("“清空整个场景”是指移除场景里的所有对象。")]
                    seen.clear()
                    resp = client.post(
                        "/api/chat/turn",
                        headers=hdr,
                        json={
                            "session_id": sid_http,
                            "project_id": pid,
                            "message": "解释“清空整个场景”的意思",
                            "mode": "agent",
                            "provider": "openai_compat",
                            "model": "runtime-fixture",
                        },
                    )
                    self.assertEqual(resp.status_code, 200)
                    body = resp.json()
                    self.assertFalse(body.get("gated", False))
                    self.assertEqual(body["status"], "answered")
                    self.assertEqual(seen[0][0], "解释“清空整个场景”的意思")

                    # Duplicate sends on the same socket must not cancel or finish the real run.
                    import asyncio
                    import threading

                    sid, ctx_ws = _open_ws()
                    waiting, release = threading.Event(), threading.Event()

                    async def delayed_answer(*args, **kwargs):
                        waiting.set()
                        async with asyncio.timeout(5):
                            while not release.is_set():
                                await asyncio.sleep(0.01)
                        return {"text": json.dumps(_decision_finish("原请求完成。"))}

                    raw = {"session_id": sid, "project_id": pid, "request_id": "ws-dup",
                           "message": "检查项目", "mode": "ask"}
                    with patch.object(Provider, "ask", new=AsyncMock(side_effect=delayed_answer)) as ask, ctx_ws as ws:
                        ws.send_json(raw)
                        self.assertTrue(waiting.wait(4))
                        try:
                            ws.send_json(raw)
                            ws.send_json({**raw, "message": "另一条指令"})
                            for expected in ("REQUEST_IN_FLIGHT", "REQUEST_ID_CONFLICT"):
                                for _ in range(30):
                                    ev = ws.receive_json()
                                    self.assertNotIn(ev["type"], ("done", "error", "cancelled"))
                                    if ev["type"] == "request_ack":
                                        if ev.get("code") == "REQUEST_ACCEPTED" or ev.get("status") == "accepted":
                                            continue
                                        break
                                self.assertEqual(ev["code"], expected)
                            dup = client.post("/api/chat/turn", headers=hdr, json=raw).json()
                            self.assertEqual(dup["status"], "already_running", dup)
                            self.assertEqual(dup["operationReceipt"]["status"], "already_running")
                            self.assertFalse(dup["operationReceipt"]["undoable"])
                        finally:
                            release.set()
                        for _ in range(30):
                            ev = ws.receive_json()
                            if ev["type"] in ("done", "error", "cancelled"):
                                break
                        self.assertEqual(ev["type"], "done")
                        self.assertEqual(ev["runId"], dup["runId"])
                        self.assertEqual(ev["reply"], "原请求完成。")
                        self.assertEqual(ask.await_count, 1)

                    # 1. ask mode quote preserved
                    sid, ctx_ws = _open_ws()
                    with ctx_ws as ws:
                        outputs[:] = [_decision_finish("已保存表示内容已记录到持久存储。")]
                        seen.clear()
                        ev, types = self._send_turn(ws, sid, pid, "ask", "解释“已保存”的含义")
                        self.assertEqual(ev["type"], "done")
                        self.assertEqual(ev["status"], "answered")
                        self.assertTrue(ev["workflow"]["gate"]["passed"])
                        self.assertEqual(ev["reply"], "已保存表示内容已记录到持久存储。")
                        self.assertTrue(seen[0][1])
                        self.assertIn("done", types)

                    # 2. final=True keeps model reply + separate host receipt
                    sid, ctx_ws = _open_ws()
                    with ctx_ws as ws:
                        outputs[:] = [_decision_create("notes.txt", "fixture-817", message="模型的成功说明", final=True)]
                        seen.clear()
                        ev, types = self._send_turn(ws, sid, pid, "agent", "创建 notes.txt 文件")
                        self.assertEqual(ev["status"], "completed")
                        self.assertTrue(ev["workflow"]["gate"]["passed"])
                        self.assertEqual(ev["reply"], "模型的成功说明")
                        self.assertIn("notes.txt", ev["operationReceipt"]["hostSummary"])
                        self.assertIn("notes.txt", ev["workflow"]["hostReceipt"]["summary"])
                        self.assertIn("tool_start", types)
                        self.assertIn("tool_end", types)
                        self.assertEqual((root / "notes.txt").read_text(encoding="utf-8"), "fixture-817")

                    # 3. R17 no_msg keeps reply empty while reporting receipt
                    sid, ctx_ws = _open_ws()
                    with ctx_ws as ws:
                        outputs[:] = [_decision_create("quiet.txt", "q", message="", final=True)]
                        ev, _ = self._send_turn(ws, sid, pid, "agent", "创建 quiet.txt 文件")
                        self.assertEqual(ev["status"], "completed")
                        self.assertEqual(ev["reply"], "")
                        self.assertIn("quiet.txt", ev["operationReceipt"]["hostSummary"])

                    # 4. R19 cross-turn write -> clarify (undoable) -> colloquial resume
                    sid, ctx_ws = _open_ws()
                    with ctx_ws as ws:
                        goals = [
                            {"id": "g1", "target": "r19_a.txt", "effect": "create"},
                            {"id": "g2", "target": "r19_b.txt", "effect": "create"},
                        ]
                        outputs[:] = [
                            _decision_create("r19_a.txt", "A", final=False, goals=goals, goal_id="g1"),
                            _decision_clarify("r19_b.txt 要写什么颜色？"),
                        ]
                        ev1, _ = self._send_turn(ws, sid, pid, "agent", "创建 r19_a.txt 和 r19_b.txt")
                        self.assertEqual(ev1["status"], "waiting_user")
                        self.assertTrue(ev1["operationReceipt"]["undoable"])
                        self.assertFalse(ev1["workflow"]["gate"]["passed"])
                        self.assertTrue((root / "r19_a.txt").exists())

                        outputs[:] = [_decision_create("r19_b.txt", "蓝色", message="已写 r19_b.txt。", final=True, goal_id="g2")]
                        ev2, _ = self._send_turn(ws, sid, pid, "agent", "蓝色")
                        self.assertEqual(ev2["status"], "completed")
                        self.assertEqual(ev2["operationReceipt"]["goalCoverage"], "satisfied")
                        self.assertEqual((root / "r19_b.txt").read_text(encoding="utf-8"), "蓝色")

                    # 5. outcome="completed" with zero writes blocked
                    sid, ctx_ws = _open_ws()
                    with ctx_ws as ws:
                        outputs[:] = [_decision_finish("搞定，preview.txt 就在项目根目录。", outcome="completed")]
                        ev, _ = self._send_turn(ws, sid, pid, "agent", "请新建 preview.txt 文件")
                        self.assertEqual(ev["status"], "blocked")
                        self.assertFalse(ev["workflow"]["gate"]["passed"])
                        self.assertFalse((root / "preview.txt").exists())

                    # 6. N01 wording invariance + N02 quoted phrase in WS
                    sid, ctx_ws = _open_ws()
                    with ctx_ws as ws:
                        outputs[:] = [_decision_finish("解释完毕。")]
                        seen.clear()
                        ev, _ = self._send_turn(ws, sid, pid, "agent", "解释“清空整个场景”的意思")
                        self.assertEqual(ev["status"], "answered")
                        self.assertFalse(seen[0][1])
                        self.assertIn("project.create", seen[0][2])

                    # 7. agent plain text echo answered + gate passed
                    sid, ctx_ws = _open_ws()
                    with ctx_ws as ws:
                        outputs[:] = [_decision_finish("Hello-809")]
                        ev, _ = self._send_turn(ws, sid, pid, "agent", "请把首行原样返回：Hello-809")
                        self.assertEqual(ev["status"], "answered")
                        self.assertTrue(ev["workflow"]["gate"]["passed"])
                        self.assertEqual(ev["reply"], "Hello-809")

                    # 8. provider disconnect blocked zero writes
                    sid, ctx_ws = _open_ws()
                    with ctx_ws as ws:
                        outputs[:] = [RuntimeError("offline")]
                        ev, _ = self._send_turn(ws, sid, pid, "agent", "请新建 ws_offline.txt 文件")
                        self.assertEqual(ev["status"], "blocked")
                        self.assertFalse(ev["workflow"]["gate"]["passed"])
                        self.assertFalse((root / "ws_offline.txt").exists())


if __name__ == "__main__":
    unittest.main()
