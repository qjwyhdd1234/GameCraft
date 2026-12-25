"""Batch 3.0 Round 2.2 regression tests: P1-02 controlled model undo via operation.history / operation.undo."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from gas.agent.orchestrator import AgentOrchestrator
from gas.agent.runtime import authz, loop as loop_mod, operations, scene, tools as rtools, transactions
from gas.agent.runtime.contracts import Decision
from gas.agent.runtime.providers import Provider
from gas.config import ConfigStore
from gas.db import StudioDB
from tests.test_batch24_25_target_closure import _FakeStudio as _BaseFakeStudio


def _assert_no_undo_token(test: unittest.TestCase, obj: object, path: str = "root") -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            test.assertNotEqual(str(k), "undoToken", f"undoToken leaked at {path}.{k}")
            _assert_no_undo_token(test, v, f"{path}.{k}")
    elif isinstance(obj, (list, tuple)):
        for idx, item in enumerate(obj):
            _assert_no_undo_token(test, item, f"{path}[{idx}]")
    elif isinstance(obj, str):
        test.assertNotIn('"undoToken"', obj, f"undoToken JSON leaked in string at {path}")
        test.assertNotIn("'undoToken'", obj, f"undoToken leaked in string at {path}")


class _UndoConflictFakeStudio(_BaseFakeStudio):
    """Fake Studio supporting selection switches and simulated manual user edits."""

    def __init__(self) -> None:
        super().__init__()
        self.parts["gc_left"]["position"] = [-10.0, 2.0, 0.0]
        self.parts["gc_left"]["color"] = "#228B22"
        self.parts["gc_left"]["revision"] = "rev_init"


class Batch30R22ControlledUndoTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name).resolve()
        self.root_a = self.data / "proj_a"
        self.root_b = self.data / "proj_b"
        self.root_a.mkdir()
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
        self.pid_a = self.cfg.add_project(str(self.root_a))["activeProjectId"]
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
        self.sid_a = self.db.create_session(self.pid_a)["id"]
        self.bridge = MagicMock()
        self.agent = AgentOrchestrator(self.cfg, self.db, self.bridge)
        self.prompts: list[dict] = []
        self.ask_mock = AsyncMock(side_effect=AssertionError("unexpected Provider.ask"))
        self.enterContext(patch.object(Provider, "ask", new=self.ask_mock))

    def _script(self, items: list) -> None:
        queue = list(items)

        async def _respond(system: str, prompt: str, images=()):
            parsed = json.loads(prompt)
            self.prompts.append(parsed)
            if not queue:
                raise AssertionError(f"unexpected extra Provider.ask #{len(self.prompts)}")
            item = queue.pop(0)
            if callable(item):
                item = item(parsed)
            return {"text": json.dumps(item, ensure_ascii=False), "reported_model": "gpt-test"}

        self.ask_mock.side_effect = _respond

    def _add_project_b(self) -> tuple[str, str]:
        state = self.cfg.add_project(str(self.root_b))
        pid_b = state["activeProjectId"]
        sid_b = self.db.create_session(pid_b)["id"]
        return pid_b, sid_b

    async def test_cross_turn_history_and_single_op_undo_no_token_leak(self) -> None:
        # Turn 1: create a.txt and b.txt
        self._script(
            [
                {"kind": "call", "tool": "project.create", "args": {"path": "a.txt", "content": "alpha"}, "final": False},
                {"kind": "call", "tool": "project.create", "args": {"path": "b.txt", "content": "beta"}, "final": False},
                {"kind": "finish", "message": "已创建 a.txt 和 b.txt。", "outcome": "completed"},
            ]
        )
        r1 = await self.agent.run_turn(
            session_id=self.sid_a,
            user_text="创建 a.txt 和 b.txt",
            mode="agent",
            allow_studio=False,
            request_id="r22_create_ab",
        )
        self.assertEqual(r1["status"], "completed")
        self.assertTrue((self.root_a / "a.txt").is_file())
        self.assertTrue((self.root_a / "b.txt").is_file())

        # Verify raw internal undoToken exists in DB, never leaked via journal public query
        raw_ops = self.agent.journal.writes(r1["runId"])
        self.assertTrue(any(json.loads(op["result"] or "{}").get("undoToken") for op in raw_ops))
        pub_ops = self.agent.journal.list_recent_operations(self.sid_a, self.pid_a, undoable_only=True)
        self.assertEqual(len(pub_ops), 2)
        _assert_no_undo_token(self, pub_ops, "list_recent_operations")

        # Turn 2: model queries operation.history, then undoes ONLY a.txt via operation.undo
        def _undo_a(parsed: dict) -> dict:
            hist_res = next(r for r in reversed(parsed["results"]) if r.get("tool") == "operation.history")
            _assert_no_undo_token(self, hist_res, "history_result")
            op_a = next(op for op in hist_res["data"]["operations"] if op["target"] == "a.txt")
            return {
                "kind": "call",
                "tool": "operation.undo",
                "args": {"operationId": op_a["operationId"], "scope": "operation"},
                "final": False,
            }

        self._script(
            [
                {"kind": "observe", "tool": "operation.history", "args": {"undoableOnly": True}},
                _undo_a,
                {"kind": "finish", "message": "已撤回 a.txt，保留 b.txt。", "outcome": "completed"},
            ]
        )
        r2 = await self.agent.run_turn(
            session_id=self.sid_a,
            user_text="只撤回 a.txt",
            mode="agent",
            allow_studio=False,
            request_id="r22_undo_a",
        )
        self.assertEqual(r2["status"], "completed")
        self.assertFalse((self.root_a / "a.txt").exists())
        self.assertEqual((self.root_a / "b.txt").read_text(encoding="utf-8"), "beta")

        # No prompt sent to the model and no tool_events may contain undoToken
        _assert_no_undo_token(self, self.prompts, "model_prompts")
        _assert_no_undo_token(self, r2["assistantMessage"]["tool_events"], "tool_events")

        # operation.undo itself must not emit a chained undoToken
        r2_ops = self.agent.journal.writes(r2["runId"])
        for op in r2_ops:
            if op["tool"] == "operation.undo":
                self.assertNotIn("undoToken", json.loads(op["result"] or "{}"))

    async def test_turn_scope_undo_and_missing_args_rejected(self) -> None:
        self._script(
            [
                {"kind": "call", "tool": "project.create", "args": {"path": "x.txt", "content": "X"}, "final": False},
                {"kind": "call", "tool": "project.create", "args": {"path": "y.txt", "content": "Y"}, "final": False},
                {"kind": "finish", "message": "created", "outcome": "completed"},
            ]
        )
        r1 = await self.agent.run_turn(
            session_id=self.sid_a,
            user_text="创建 x.txt 和 y.txt",
            mode="agent",
            allow_studio=False,
            request_id="r22_turn_create",
        )
        rid = r1["runId"]

        # Missing operationId / turnId in a fresh session must reject without blind undo
        sid_missing = self.db.create_session(self.pid_a)["id"]
        self._script(
            [
                {"kind": "call", "tool": "operation.undo", "args": {}, "final": False},
                {"kind": "call", "tool": "operation.undo", "args": {"scope": "operation"}, "final": False},
                {"kind": "call", "tool": "operation.undo", "args": {"scope": "turn"}, "final": False},
                {"kind": "finish", "message": "缺少目标未撤回。", "outcome": "cannot_complete"},
            ]
        )
        r_missing = await self.agent.run_turn(
            session_id=sid_missing,
            user_text="撤回",
            mode="agent",
            allow_studio=False,
            request_id="r22_missing_args",
        )
        self.assertEqual(r_missing["status"], "blocked")
        self.assertTrue((self.root_a / "x.txt").is_file())
        self.assertTrue((self.root_a / "y.txt").is_file())

        # Whole-turn undo via scope="turn" + turnId removes both files
        self._script(
            [
                {"kind": "call", "tool": "operation.undo", "args": {"turnId": rid, "scope": "turn"}, "final": False},
                {"kind": "finish", "message": "整轮已撤回。", "outcome": "completed"},
            ]
        )
        r_turn = await self.agent.run_turn(
            session_id=self.sid_a,
            user_text="撤回上一轮",
            mode="agent",
            allow_studio=False,
            request_id="r22_turn_undo",
        )
        self.assertEqual(r_turn["status"], "completed")
        self.assertFalse((self.root_a / "x.txt").exists())
        self.assertFalse((self.root_a / "y.txt").exists())

    async def test_same_turn_single_op_undo_no_deadlock_invalidates_cache_and_rejects_turn_scope(self) -> None:
        def _same_turn_undo(parsed: dict) -> dict:
            hist = next(r for r in reversed(parsed["results"]) if r.get("tool") == "operation.history")
            op_c = next(op for op in hist["data"]["operations"] if op["target"] == "c.txt")
            return {
                "kind": "call",
                "tool": "operation.undo",
                "args": {"operationId": op_c["operationId"], "scope": "operation"},
                "final": False,
            }

        def _reject_same_turn_full(parsed: dict) -> dict:
            hist = next(r for r in reversed(parsed["results"]) if r.get("tool") == "operation.history")
            op_c = next(op for op in hist["data"]["operations"] if op["target"] == "c.txt")
            return {
                "kind": "call",
                "tool": "operation.undo",
                "args": {"turnId": op_c["turnId"], "scope": "turn"},
                "final": False,
            }

        self._script(
            [
                {"kind": "call", "tool": "project.create", "args": {"path": "c.txt", "content": "cache-me"}, "final": False},
                {"kind": "observe", "tool": "project.read", "args": {"path": "c.txt"}},
                {"kind": "observe", "tool": "operation.history", "args": {}},
                _reject_same_turn_full,
                _same_turn_undo,
                {"kind": "observe", "tool": "project.read", "args": {"path": "c.txt"}},
                {"kind": "finish", "message": "同轮已撤回并复核。", "outcome": "answer"},
            ]
        )
        res = await asyncio.wait_for(
            self.agent.run_turn(
                session_id=self.sid_a,
                user_text="创建 c.txt 并撤回",
                mode="agent",
                allow_studio=False,
                request_id="r22_same_turn",
            ),
            timeout=5.0,
        )
        self.assertFalse((self.root_a / "c.txt").exists())
        # Same-turn scope="turn" must be rejected
        tool_events = res["assistantMessage"]["tool_events"]
        undo_events = [e for e in tool_events if e["tool"] == "operation.undo"]
        self.assertFalse(undo_events[0]["ok"])
        self.assertTrue(undo_events[1]["ok"])
        # Read after undo must miss cache and observe file missing (ok=False)
        last_read_results = [r for r in self.prompts[-1]["results"] if r.get("tool") == "project.read"]
        self.assertFalse(last_read_results[-1]["ok"])
        # No stale undoable=True or undoToken left behind
        self.assertFalse(res["operationReceipt"]["undoable"])
        self.assertIsNone(res["operationReceipt"]["undoToken"])

    async def test_studio_scene_undo_after_selection_switch_and_manual_edit_conflict(self) -> None:
        studio = _UndoConflictFakeStudio()
        self.agent.studio_bridge = studio

        # 1) Patch gc_left position, switch selection to gc_right, then undo via operation.undo
        def _patch_left(parsed: dict) -> dict:
            ins = next(r for r in reversed(parsed["results"]) if r.get("tool") == "scene.inspect")
            p0 = ins["data"]["parts"][0]
            return {
                "kind": "call",
                "tool": "scene.patch",
                "args": {
                    "changes": [
                        {"id": p0["id"], "fingerprint": p0["fingerprint"], "set": {"position": [5.0, 2.0, 0.0]}}
                    ]
                },
                "final": False,
            }

        self._script(
            [
                {"kind": "observe", "tool": "scene.inspect", "args": {}},
                _patch_left,
                {"kind": "finish", "message": "已移动 gc_left。", "outcome": "completed"},
            ]
        )
        r_move = await self.agent.run_turn(
            session_id=self.sid_a,
            user_text="移动当前选中的部件",
            mode="agent",
            allow_studio=True,
            request_id="r22_scene_move",
        )
        self.assertEqual(r_move["status"], "completed")
        self.assertEqual(studio.parts["gc_left"]["position"], [5.0, 2.0, 0.0])

        # User switches Studio selection to gc_right before asking to undo
        studio.selection = ["gc_right"]
        move_op = next(
            op for op in self.agent.journal.list_recent_operations(self.sid_a, self.pid_a, undoable_only=True)
            if op["tool"] == "scene.patch"
        )
        self._script(
            [
                {"kind": "call", "tool": "operation.undo", "args": {"operationId": move_op["operationId"]}, "final": False},
                {"kind": "finish", "message": "已恢复 gc_left 原位置。", "outcome": "completed"},
            ]
        )
        r_undo = await self.agent.run_turn(
            session_id=self.sid_a,
            user_text="撤回刚才移动",
            mode="agent",
            allow_studio=True,
            request_id="r22_scene_undo",
        )
        self.assertEqual(r_undo["status"], "completed")
        self.assertEqual(studio.parts["gc_left"]["position"], [-10.0, 2.0, 0.0])
        self.assertEqual(studio.parts["gc_right"]["position"], [10.0, 2.0, 0.0])

        # 2) Patch again, then user manually edits gc_left -> undo MUST refuse & preserve manual edit
        studio.selection = ["gc_left"]
        self._script(
            [
                {"kind": "observe", "tool": "scene.inspect", "args": {}},
                _patch_left,
                {"kind": "finish", "message": "再次移动 gc_left。", "outcome": "completed"},
            ]
        )
        r_move2 = await self.agent.run_turn(
            session_id=self.sid_a,
            user_text="再次移动",
            mode="agent",
            allow_studio=True,
            request_id="r22_scene_move2",
        )
        self.assertEqual(r_move2["status"], "completed")
        move2_op = next(
            op for op in self.agent.journal.list_recent_operations(self.sid_a, self.pid_a, undoable_only=True)
            if op["tool"] == "scene.patch"
        )
        # Simulate manual user edit in Studio
        studio.parts["gc_left"]["position"] = [99.0, 4.0, 3.0]
        studio.parts["gc_left"]["revision"] = "manual_user_rev"

        self._script(
            [
                {"kind": "call", "tool": "operation.undo", "args": {"operationId": move2_op["operationId"]}, "final": False},
                {"kind": "finish", "message": "检测到手改冲突，未覆盖你的修改。", "outcome": "cannot_complete"},
            ]
        )
        r_conflict = await self.agent.run_turn(
            session_id=self.sid_a,
            user_text="撤回第二次移动",
            mode="agent",
            allow_studio=True,
            request_id="r22_scene_conflict",
        )
        self.assertEqual(r_conflict["status"], "blocked")
        self.assertEqual(studio.parts["gc_left"]["position"], [99.0, 4.0, 3.0])
        undo_res_to_model = next(r for r in self.prompts[-1]["results"] if r.get("tool") == "operation.undo")
        self.assertFalse(undo_res_to_model["ok"])
        self.assertTrue(bool(undo_res_to_model.get("error") or undo_res_to_model.get("summary")))

    async def test_cross_session_and_cross_project_undo_rejected(self) -> None:
        self._script(
            [{"kind": "call", "tool": "project.create", "args": {"path": "iso.txt", "content": "keep"}, "final": True}]
        )
        r1 = await self.agent.run_turn(
            session_id=self.sid_a,
            user_text="创建 iso.txt",
            mode="agent",
            allow_studio=False,
            request_id="r22_iso_create",
        )
        op_iso = self.agent.journal.list_recent_operations(self.sid_a, self.pid_a, undoable_only=True)[0]

        # Cross-session (same project) rejected
        sid_other = self.db.create_session(self.pid_a)["id"]
        self.assertIsNone(
            self.agent.journal.find_operation_for_undo(sid_other, self.pid_a, operation_id=op_iso["operationId"])
        )
        res_xs = await operations.invoke(
            self.agent,
            "operation.undo",
            {"operationId": op_iso["operationId"]},
            {"sessionId": sid_other, "projectId": self.pid_a, "runId": "run_xs", "root": self.root_a},
        )
        self.assertFalse(res_xs["ok"])
        self.assertTrue((self.root_a / "iso.txt").is_file())

        # Cross-project rejected
        pid_b, sid_b = self._add_project_b()
        self.assertIsNone(
            self.agent.journal.find_operation_for_undo(sid_b, pid_b, operation_id=op_iso["operationId"])
        )
        res_xp = await operations.invoke(
            self.agent,
            "operation.undo",
            {"operationId": op_iso["operationId"]},
            {"sessionId": sid_b, "projectId": pid_b, "runId": "run_xp", "root": self.root_b},
        )
        self.assertFalse(res_xp["ok"])
        self.assertTrue((self.root_a / "iso.txt").is_file())

    async def test_catalog_visibility_authz_modes_and_n01_wording_invariance(self) -> None:
        # 1) catalog() exposes script.undo + operation.undo, hides raw *.undo tokens
        ctx_full = {"mode": "agent", "previewOnly": False, "worker": False, "allowStudio": True, "studioId": "st1"}
        full_names = set(rtools.registry(ctx_full).keys())
        self.assertIn("operation.history", full_names)
        self.assertIn("operation.undo", full_names)
        for forbidden in ("scene.undo", "project.undo", "stage.undo", "model.undo"):
            self.assertNotIn(forbidden, full_names)

        # 2) ask, previewOnly, worker hide operation.undo AND lock-level authz rejects it
        for label, extra_ctx in (
            ("ask", {"mode": "ask", "previewOnly": False, "worker": False}),
            ("preview", {"mode": "agent", "previewOnly": True, "worker": False}),
            ("worker", {"mode": "agent", "previewOnly": False, "worker": True}),
        ):
            with self.subTest(mode=label):
                ctx = {
                    "sessionId": self.sid_a,
                    "projectId": self.pid_a,
                    "root": self.root_a,
                    "allowStudio": False,
                    "studioId": "",
                    "context_ok": lambda: True,
                    **extra_ctx,
                }
                self.assertNotIn("operation.undo", rtools.registry(ctx))
                verdict = authz.authorize_operation(ctx, "operation.undo", {"operationId": "op_1"})
                self.assertFalse(verdict["allowed"])

        # 3) N01 wording invariance across 6 phrasings (no undo keyword routing)
        phrasings = (
            "撤回刚刚的修改",
            "你好",
            "不要撤回",
            "帮我解释什么是 undo",
            "undo the last change",
            "请列出项目文件",
        )
        seen_catalogs = []
        for idx, text in enumerate(phrasings):
            self._script([{"kind": "finish", "message": "ok", "outcome": "answer"}])
            await self.agent.run_turn(
                session_id=self.sid_a,
                user_text=text,
                mode="agent",
                allow_studio=False,
                request_id=f"r22_n01_{idx}",
            )
            seen_catalogs.append(sorted(self.prompts[-1]["tools"].keys()))
        self.assertEqual(len({tuple(c) for c in seen_catalogs}), 1)
        self.assertIn("operation.undo", seen_catalogs[0])
        self.assertIn("operation.history", seen_catalogs[0])


if __name__ == "__main__":
    unittest.main()
