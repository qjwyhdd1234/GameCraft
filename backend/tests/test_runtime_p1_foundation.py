"""Permanent regression tests for the six GameCraft runtime P1 fixes and NEXT.md acceptance cases."""

from __future__ import annotations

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
from gas.agent.runtime import intake, tools
from gas.agent.runtime.providers import Provider
from gas.app import create_app
from gas.config import ConfigStore, get_local_auth_token
from gas.db import StudioDB


_REAL_PROVIDER_ASK = Provider.ask


def _make_png(path: Path, color: tuple[int, int, int]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (8, 8), color).save(path, format="PNG")
    return path


def _decision_finish(text: str) -> dict:
    return {"kind": "finish", "message": text}


def _decision_clarify(text: str) -> dict:
    return {"kind": "clarify", "message": text}


def _decision_create(
    path: str = "notes.txt",
    content: str = "model-710",
    *,
    message: str = "模型原话：记录已写入，下一步可校对。",
    final: bool = True,
) -> dict:
    return {
        "kind": "call",
        "tool": "project.create",
        "args": {"path": path, "content": content},
        "message": message,
        "final": final,
    }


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
    # P1-1: Reply preservation, host receipt separation, partial, replay/undo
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
        self.assertIn("notes.txt", receipt["hostSummary"])
        self.assertIsNotNone(host_receipt)
        self.assertIn("notes.txt", host_receipt["summary"])
        self.assertEqual(host_receipt["items"][0]["tool"], "project.create")
        self.assertEqual((self.root / "notes.txt").read_text(encoding="utf-8"), "model-710")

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
        self.assertTrue((self.root / "first.txt").exists())
        self.assertEqual((self.root / "taken.txt").read_text(encoding="utf-8"), "existing")
        self.assertIn("first.txt", res["reply"])
        self.assertIn("first.txt", res["operationReceipt"]["hostSummary"])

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
    # P1-3: Cross-turn confirmation, bare confirm rejection, cancel, project switch, retry
    # ------------------------------------------------------------------

    async def test_p1_3_cross_turn_confirm_consumes_once_and_blocks_bare_confirm(self) -> None:
        self._script_provider(
            [
                _decision_clarify("我将创建 test.txt，确认执行吗？"),
                _decision_create("test.txt", "confirmed-710", message="模型原话：已创建 test.txt。", final=True),
                _decision_create("second.txt", "should-not-write", message="不应该写入", final=True),
            ]
        )
        r1 = await self.agent.run_turn(
            session_id=self.sid,
            user_text="创建 test.txt 文件",
            mode="agent",
            allow_studio=False,
            request_id="rq_p1_3_t1",
        )
        self.assertEqual(r1["status"], "waiting_user")
        self.assertTrue(r1["ok"])
        self.assertFalse(r1["workflow"]["gate"]["passed"])
        self.assertEqual(r1["workflow"]["gate"]["required"], "user_confirmation")
        self.assertEqual(r1["operationReceipt"]["status"], "awaiting_confirmation")
        self.assertFalse((self.root / "test.txt").exists())
        pending = self.agent.journal.get_active_pending_plan(self.sid, self.pid)
        self.assertIsNotNone(pending)
        self.assertEqual(pending["originalText"], "创建 test.txt 文件")

        r2_opts = dict(
            session_id=self.sid,
            user_text="确认，就按你说的做",
            mode="agent",
            allow_studio=False,
            request_id="rq_p1_3_t2",
        )
        r2 = await self.agent.run_turn(**r2_opts)
        self.assertEqual(r2["status"], "completed")
        self.assertTrue(r2["workflow"]["gate"]["passed"])
        self.assertEqual(r2["reply"], "模型原话：已创建 test.txt。")
        self.assertEqual((self.root / "test.txt").read_text(encoding="utf-8"), "confirmed-710")
        self.assertIsNone(self.agent.journal.get_active_pending_plan(self.sid, self.pid))
        self.assertIn("pendingPlan", self.prompts[1][0])

        # Replaying confirmation with same request_id returns same receipt without rewriting
        r2_replay = await self.agent.run_turn(**r2_opts)
        self.assertEqual(r2_replay["runId"], r2["runId"])
        self.assertEqual(r2_replay["operationReceipt"], r2["operationReceipt"])
        self.assertEqual(len(self.prompts), 2)

        # Bare confirmation after consumption must be rejected with zero new writes
        r3 = await self.agent.run_turn(
            session_id=self.sid,
            user_text="确认",
            mode="agent",
            allow_studio=False,
            request_id="rq_p1_3_t3",
        )
        self.assertEqual(r3["status"], "blocked")
        self.assertFalse(r3["mutated"])
        self.assertFalse(r3["workflow"]["gate"]["passed"])
        self.assertFalse((self.root / "second.txt").exists())

    async def test_p1_3_cross_turn_confirm_blocks_out_of_scope_file(self) -> None:
        self._script_provider(
            [
                _decision_clarify("确认创建 scoped.txt 吗？"),
                _decision_create("other.txt", "out-of-scope", message="越界写入", final=True),
            ]
        )
        r1 = await self.agent.run_turn(
            session_id=self.sid,
            user_text="创建 scoped.txt 文件",
            mode="agent",
            allow_studio=False,
            request_id="rq_p1_3_scope1",
        )
        self.assertEqual(r1["status"], "waiting_user")
        r2 = await self.agent.run_turn(
            session_id=self.sid,
            user_text="确认，就按你说的做",
            mode="agent",
            allow_studio=False,
            request_id="rq_p1_3_scope2",
        )
        self.assertEqual(r2["status"], "blocked")
        self.assertFalse(r2["mutated"])
        self.assertFalse((self.root / "other.txt").exists())
        self.assertFalse((self.root / "scoped.txt").exists())

    async def test_p1_3_bare_confirm_without_pending_plan_rejected(self) -> None:
        self._script_provider([_decision_create("rogue.txt", "nope", final=True)])
        res = await self.agent.run_turn(
            session_id=self.sid,
            user_text="确认",
            mode="agent",
            allow_studio=False,
            request_id="rq_p1_3_bare_none",
        )
        self.assertEqual(res["status"], "blocked")
        self.assertFalse(res["mutated"])
        self.assertFalse(res["workflow"]["gate"]["passed"])
        self.assertFalse((self.root / "rogue.txt").exists())

    async def test_p1_3_cancel_clears_pending_plan_and_blocks_later_confirm(self) -> None:
        self._script_provider(
            [
                _decision_clarify("确认创建 cancel_me.txt 吗？"),
                _decision_finish("好的，已取消，不创建任何文件。"),
                _decision_create("cancel_me.txt", "nope", final=True),
            ]
        )
        r1 = await self.agent.run_turn(
            session_id=self.sid,
            user_text="创建 cancel_me.txt 文件",
            mode="agent",
            allow_studio=False,
            request_id="rq_p1_3_c1",
        )
        self.assertEqual(r1["status"], "waiting_user")
        self.assertIsNotNone(self.agent.journal.get_active_pending_plan(self.sid, self.pid))

        r2 = await self.agent.run_turn(
            session_id=self.sid,
            user_text="算了取消",
            mode="agent",
            allow_studio=False,
            request_id="rq_p1_3_c2",
        )
        self.assertFalse(r2["mutated"])
        self.assertIsNone(self.agent.journal.get_active_pending_plan(self.sid, self.pid))
        self.assertFalse((self.root / "cancel_me.txt").exists())

        r3 = await self.agent.run_turn(
            session_id=self.sid,
            user_text="确认",
            mode="agent",
            allow_studio=False,
            request_id="rq_p1_3_c3",
        )
        self.assertEqual(r3["status"], "blocked")
        self.assertFalse(r3["mutated"])
        self.assertFalse((self.root / "cancel_me.txt").exists())

    async def test_p1_3_switch_project_rejects_confirm_zero_writes(self) -> None:
        self._script_provider(
            [
                _decision_clarify("确认在项目 A 创建 switch.txt 吗？"),
                _decision_create("switch.txt", "nope", final=True),
            ]
        )
        r1 = await self.agent.run_turn(
            session_id=self.sid,
            user_text="创建 switch.txt 文件",
            mode="agent",
            allow_studio=False,
            request_id="rq_p1_3_sw1",
        )
        self.assertEqual(r1["status"], "waiting_user")
        self.assertIsNotNone(self.agent.journal.get_active_pending_plan(self.sid, self.pid))

        pid_b, sid_b = self._add_project_b()
        self.assertIsNone(self.agent.journal.get_active_pending_plan(sid_b, pid_b))

        r2 = await self.agent.run_turn(
            session_id=sid_b,
            user_text="确认",
            mode="agent",
            allow_studio=False,
            request_id="rq_p1_3_sw2",
        )
        self.assertEqual(r2["status"], "blocked")
        self.assertFalse(r2["mutated"])
        self.assertFalse((self.root / "switch.txt").exists())
        self.assertFalse((self.root_b / "switch.txt").exists())

    # ------------------------------------------------------------------
    # P1-4: Scoped negation, polite requests, and strict read-only preservation
    # ------------------------------------------------------------------

    async def test_p1_4_scoped_negation_allows_only_target_file(self) -> None:
        self._script_provider(
            [
                _decision_create("other.txt", "forbidden", message="尝试越界", final=True),
            ]
        )
        res_blocked = await self.agent.run_turn(
            session_id=self.sid,
            user_text="不要改其他文件，只创建 extra.txt 文件",
            mode="agent",
            allow_studio=False,
            request_id="rq_p1_4_neg_block",
        )
        prompt0 = self.prompts[0][0]
        self.assertFalse(prompt0["readOnly"])
        self.assertIn("project.create", prompt0["tools"])
        self.assertEqual(res_blocked["status"], "blocked")
        self.assertFalse(res_blocked["mutated"])
        self.assertFalse((self.root / "other.txt").exists())

        self.prompts.clear()
        self._script_provider(
            [
                _decision_create("extra.txt", "allowed-only", message="已按范围创建 extra.txt。", final=True),
            ]
        )
        res_ok = await self.agent.run_turn(
            session_id=self.sid,
            user_text="不要改其他文件，只创建 extra.txt 文件",
            mode="agent",
            allow_studio=False,
            request_id="rq_p1_4_neg_ok",
        )
        self.assertEqual(res_ok["status"], "completed")
        self.assertTrue(res_ok["workflow"]["gate"]["passed"])
        self.assertEqual((self.root / "extra.txt").read_text(encoding="utf-8"), "allowed-only")
        self.assertFalse((self.root / "other.txt").exists())

    async def test_p1_4_polite_action_question_enables_project_create(self) -> None:
        self._script_provider(
            [
                _decision_create("notes.txt", "polite-ok", message="已为你创建 notes.txt。", final=True),
            ]
        )
        res = await self.agent.run_turn(
            session_id=self.sid,
            user_text="可以帮我创建 notes.txt 文件吗？",
            mode="agent",
            allow_studio=False,
            request_id="rq_p1_4_polite",
        )
        self.assertFalse(self.prompts[0][0]["readOnly"])
        self.assertIn("project.create", self.prompts[0][0]["tools"])
        self.assertEqual(res["status"], "completed")
        self.assertEqual((self.root / "notes.txt").read_text(encoding="utf-8"), "polite-ok")

    def test_p1_4_true_read_only_stays_read_only(self) -> None:
        for mode, text in (
            ("agent", "不要改任何文件，只分析结构"),
            ("ask", "创建 notes.txt 文件"),
        ):
            with self.subTest(mode=mode, text=text):
                ctx = {
                    "mode": mode,
                    "instruction": text,
                    "worker": False,
                    "allowStudio": False,
                    "studioId": "",
                }
                self.assertTrue(intake.read_only(ctx))
                self.assertNotIn("project.create", tools.registry(ctx))

    # ------------------------------------------------------------------
    # P1-5: Honest status & gate
    # ------------------------------------------------------------------

    async def test_p1_5_false_success_without_tool_call_is_blocked(self) -> None:
        self._script_provider([_decision_finish("搞定，preview.txt 就在项目根目录。")])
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

    async def test_p1_5_agent_plain_text_qa_is_answered_and_gate_passed(self) -> None:
        cases = (
            ("rq_p1_5_qa1", "请把首行原样返回：Hello-809", "Hello-809"),
            ("rq_p1_5_qa2", "什么是项目？", "模型原话：项目是你正在编辑的文件集合。"),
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
        self.assertIn("offline", res["reply"])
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
        self.assertEqual(
            {s["label"] for s in selections},
            {"pick-note-391", "pick-note-992"},
        )
        self.assertEqual(
            {s["anchor"]["objectId"] for s in selections},
            {"obj_door", "obj_window"},
        )

    async def test_p1_6_missing_image_and_cross_project_pick_rejected(self) -> None:
        # 1) Missing/expired image file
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

        # 2) Cross-project pick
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

        # Model marker check + explicit supportsVision=False channel check
        p_reasoner = Provider({"provider": "openai_compat", "openaiModel": "deepseek-reasoner"}, "openai_compat", "deepseek-reasoner", "high")
        self.assertFalse(p_reasoner.supports_images())
        with self.assertRaisesRegex(ValueError, "不支持图片"):
            await _REAL_PROVIDER_ASK(p_reasoner, "sys", "prompt", images=(img,))

        self.cfg.save(
            {
                **self.cfg.load(),
                "engine": {
                    **self.cfg.load()["engine"],
                    "supportsVision": False,
                },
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

    def test_ws_chat_e2e_covers_p1_critical_paths(self) -> None:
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
                    def _open_ws():
                        sid = db.create_session(pid)["id"]
                        url = f"ws://127.0.0.1:47890/ws/chat/{sid}?token={token}"
                        return sid, client.websocket_connect(url, headers={"Origin": "http://127.0.0.1:47890"})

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

                    # 3. cross-turn confirm then bare confirm rejected
                    sid, ctx_ws = _open_ws()
                    with ctx_ws as ws:
                        outputs[:] = [_decision_clarify("确认创建 test.txt 吗？")]
                        ev1, _ = self._send_turn(ws, sid, pid, "agent", "创建 test.txt 文件")
                        self.assertEqual(ev1["status"], "waiting_user")
                        self.assertFalse(ev1["workflow"]["gate"]["passed"])
                        self.assertFalse((root / "test.txt").exists())

                        outputs[:] = [_decision_create("test.txt", "fixture-817", message="已按确认创建。", final=True)]
                        ev2, _ = self._send_turn(ws, sid, pid, "agent", "确认，就按你说的做")
                        self.assertEqual(ev2["status"], "completed")
                        self.assertTrue(ev2["workflow"]["gate"]["passed"])
                        self.assertEqual((root / "test.txt").read_text(encoding="utf-8"), "fixture-817")

                        outputs[:] = [_decision_create("extra_bad.txt", "nope", message="不应写入", final=True)]
                        ev3, _ = self._send_turn(ws, sid, pid, "agent", "确认")
                        self.assertEqual(ev3["status"], "blocked")
                        self.assertFalse(ev3["workflow"]["gate"]["passed"])
                        self.assertFalse((root / "extra_bad.txt").exists())

                    # 4. false success blocked
                    sid, ctx_ws = _open_ws()
                    with ctx_ws as ws:
                        outputs[:] = [_decision_finish("搞定，preview.txt 就在项目根目录。")]
                        ev, _ = self._send_turn(ws, sid, pid, "agent", "请新建 preview.txt 文件")
                        self.assertEqual(ev["status"], "blocked")
                        self.assertFalse(ev["workflow"]["gate"]["passed"])
                        self.assertFalse((root / "preview.txt").exists())

                    # 5. scoped negation exposes project.create
                    sid, ctx_ws = _open_ws()
                    with ctx_ws as ws:
                        outputs[:] = [_decision_clarify("等待确认")]
                        seen.clear()
                        ev, _ = self._send_turn(ws, sid, pid, "agent", "不要改其他文件，只创建 extra.txt 文件")
                        self.assertFalse(seen[0][1])
                        self.assertIn("project.create", seen[0][2])
                        self.assertEqual(ev["status"], "waiting_user")
                        self.assertFalse(ev["workflow"]["gate"]["passed"])

                    # 6. agent plain text echo answered + gate passed
                    sid, ctx_ws = _open_ws()
                    with ctx_ws as ws:
                        outputs[:] = [_decision_finish("Hello-809")]
                        ev, _ = self._send_turn(ws, sid, pid, "agent", "请把首行原样返回：Hello-809")
                        self.assertEqual(ev["status"], "answered")
                        self.assertTrue(ev["workflow"]["gate"]["passed"])
                        self.assertEqual(ev["reply"], "Hello-809")

                    # 7. provider disconnect blocked zero writes
                    sid, ctx_ws = _open_ws()
                    with ctx_ws as ws:
                        outputs[:] = [RuntimeError("offline")]
                        ev, _ = self._send_turn(ws, sid, pid, "agent", "请新建 ws_offline.txt 文件")
                        self.assertEqual(ev["status"], "blocked")
                        self.assertFalse(ev["workflow"]["gate"]["passed"])
                        self.assertFalse((root / "ws_offline.txt").exists())


if __name__ == "__main__":
    unittest.main()
