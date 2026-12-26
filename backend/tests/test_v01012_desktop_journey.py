"""Track D isolated multi-turn acceptance suite (controlled/scripted model decisions, real SQLite & disk).

Note: This suite uses scripted Provider.ask decisions to deterministically exercise
real AgentOrchestrator, Journal SQLite, ConfigStore, and local disk persistence across
multi-turn engineering journeys. It is NOT a real-model or live-desktop UI run.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from gas.agent.orchestrator import AgentOrchestrator
from gas.agent.runtime import operations
from gas.agent.runtime.providers import Provider
from gas.config import ConfigStore
from gas.db import StudioDB


def _call(tool: str, **args) -> dict:
    return {"kind": "call", "tool": tool, "args": args, "final": False}


def _observe(tool: str, **args) -> dict:
    return {"kind": "observe", "tool": tool, "args": args}


def _finish(message: str, outcome: str = "completed") -> dict:
    return {"kind": "finish", "message": message, "outcome": outcome}


class V01012DesktopJourneyAcceptanceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name).resolve() / "gamecraft_data"
        self.data.mkdir(parents=True, exist_ok=True)
        # Two isolated projects with the exact same directory name ("SharedGame")
        self.root_a = Path(tmp.name).resolve() / "workspace_a" / "SharedGame"
        self.root_b = Path(tmp.name).resolve() / "workspace_b" / "SharedGame"
        self.root_a.mkdir(parents=True, exist_ok=True)
        self.root_b.mkdir(parents=True, exist_ok=True)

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

    async def _turn(self, req_id: str, user_text: str, steps: list, *, agent=None, session_id=None) -> dict:
        self._script(steps)
        target_agent = agent or self.agent
        target_sid = session_id or self.sid_a
        return await target_agent.run_turn(
            session_id=target_sid,
            user_text=user_text,
            mode="agent",
            allow_studio=False,
            request_id=req_id,
        )

    async def test_01_same_file_manual_edit_conflict_preserves_user_changes(self) -> None:
        r1 = await self._turn(
            "j01_create",
            "创建 game.txt",
            [_call("project.create", path="game.txt", content="const hp = 100;\n"), _finish("已创建 game.txt")],
        )
        self.assertEqual(r1["status"], "completed")

        def _patch_step(parsed: dict) -> dict:
            rd = next(r for r in reversed(parsed["results"]) if r.get("tool") == "project.read")
            return _call(
                "project.patch",
                path="game.txt",
                baseVersion=rd["version"],
                oldText="const hp = 100;",
                newText="const hp = 150;",
            )

        r2 = await self._turn(
            "j01_patch",
            "把血量改成 150",
            [_observe("project.read", path="game.txt"), _patch_step, _finish("已更新血量")],
        )
        self.assertEqual(r2["status"], "completed")
        self.assertEqual((self.root_a / "game.txt").read_text(encoding="utf-8"), "const hp = 150;\n")

        # User manually edits game.txt on disk
        manual_text = "const hp = 999; // manual user tuning\n"
        (self.root_a / "game.txt").write_text(manual_text, encoding="utf-8")

        patch_op = next(
            op for op in self.agent.journal.list_recent_operations(self.sid_a, self.pid_a, undoable_only=True)
            if op["tool"] == "project.patch"
        )
        r3 = await self._turn(
            "j01_undo_conflict",
            "撤回刚才的血量修改",
            [
                _call("operation.undo", operationId=patch_op["operationId"], scope="operation"),
                _finish("文件已被手动修改，无法覆盖。", outcome="cannot_complete"),
            ],
        )
        self.assertEqual(r3["status"], "blocked")
        self.assertFalse(r3["ok"])
        self.assertEqual((self.root_a / "game.txt").read_text(encoding="utf-8"), manual_text)

    async def test_02_cross_file_selective_undo_keeps_sibling_file(self) -> None:
        r1 = await self._turn(
            "j02_create",
            "创建 level1.txt 和 level2.txt",
            [
                _call("project.create", path="level1.txt", content="L1\n"),
                _call("project.create", path="level2.txt", content="L2\n"),
                _finish("已创建两个关卡文件"),
            ],
        )
        self.assertEqual(r1["status"], "completed")

        def _undo_level1(parsed: dict) -> dict:
            hist = next(r for r in reversed(parsed["results"]) if r.get("tool") == "operation.history")
            op1 = next(op for op in hist["data"]["operations"] if op["target"] == "level1.txt")
            return _call("operation.undo", operationId=op1["operationId"], scope="operation")

        r2 = await self._turn(
            "j02_undo_one",
            "只撤回 level1.txt",
            [
                _observe("operation.history", undoableOnly=True),
                _undo_level1,
                _finish("已撤回 level1.txt，保留 level2.txt"),
            ],
        )
        self.assertEqual(r2["status"], "completed")
        self.assertFalse((self.root_a / "level1.txt").exists())
        self.assertEqual((self.root_a / "level2.txt").read_text(encoding="utf-8"), "L2\n")

    async def test_03_same_name_project_switch_blocks_stale_undo_and_write(self) -> None:
        r1 = await self._turn(
            "j03_create_a",
            "在项目 A 创建 hero.txt",
            [_call("project.create", path="hero.txt", content="hero_a\n"), _finish("已创建 hero.txt")],
        )
        self.assertEqual(r1["status"], "completed")
        op_a = self.agent.journal.list_recent_operations(self.sid_a, self.pid_a, undoable_only=True)[0]

        # Add and switch active project to identically named SharedGame in workspace_b
        state_b = self.cfg.add_project(str(self.root_b))
        pid_b = state_b["activeProjectId"]
        self.assertNotEqual(pid_b, self.pid_a)
        sid_b = self.db.create_session(pid_b)["id"]

        # Attempt to undo project A's operation from project B's context -> rejected
        res_cross = await operations.invoke(
            self.agent,
            "operation.undo",
            {"operationId": op_a["operationId"], "scope": "operation"},
            {"sessionId": sid_b, "projectId": pid_b, "runId": "run_cross_proj", "root": self.root_b},
        )
        self.assertFalse(res_cross["ok"])
        self.assertEqual((self.root_a / "hero.txt").read_text(encoding="utf-8"), "hero_a\n")

        # Attempt to run a turn on stale project A session while project B is active -> rejected before writing
        with self.assertRaises(ValueError):
            await self._turn(
                "j03_stale_write",
                "继续改项目 A",
                [_call("project.create", path="stale.txt", content="should_not_exist\n"), _finish("done")],
                session_id=self.sid_a,
            )
        self.assertFalse((self.root_a / "stale.txt").exists())
        self.assertEqual((self.root_a / "hero.txt").read_text(encoding="utf-8"), "hero_a\n")
        self.assertEqual(list(self.root_b.iterdir()), [])

    async def test_04_old_operation_replay_and_ambiguous_alias_rejected(self) -> None:
        r1 = await self._turn(
            "j04_seed",
            "创建 alpha.txt 和 beta.txt",
            [
                _call("project.create", path="alpha.txt", content="alpha\n"),
                _call("project.create", path="beta.txt", content="beta\n"),
                _finish("已创建"),
            ],
        )
        ops = {json.loads(op["result"])["target"]: op for op in self.agent.journal.writes(r1["runId"])}
        for op in ops.values():
            self.agent.journal.mark(op["id"], "verified", dict(json.loads(op["result"]), callId="shared_alias"))

        # Undo alpha.txt by canonical ID
        await self.agent.undo_turn(
            self.pid_a, self.sid_a, r1["runId"], operation_id=ops["alpha.txt"]["id"], scope="operation"
        )
        self.assertFalse((self.root_a / "alpha.txt").exists())
        self.assertTrue((self.root_a / "beta.txt").exists())

        # Replaying canonical alpha.txt ID must fail
        ctx = {"sessionId": self.sid_a, "projectId": self.pid_a, "runId": "run_replay_check"}
        res_replay = await operations.invoke(
            self.agent,
            "operation.undo",
            {"operationId": ops["alpha.txt"]["id"], "scope": "operation"},
            ctx,
        )
        self.assertFalse(res_replay["ok"])

        # Replaying shared alias must also fail and leave beta.txt untouched
        res_alias = await operations.invoke(
            self.agent,
            "operation.undo",
            {"operationId": "shared_alias", "turnId": r1["runId"], "scope": "operation"},
            ctx,
        )
        self.assertFalse(res_alias["ok"])
        self.assertEqual((self.root_a / "beta.txt").read_text(encoding="utf-8"), "beta\n")

    async def test_05_mixed_bad_id_and_valid_id_undo_returns_partial(self) -> None:
        r1 = await self._turn(
            "j05_seed",
            "创建 one.txt 和 two.txt",
            [
                _call("project.create", path="one.txt", content="1\n"),
                _call("project.create", path="two.txt", content="2\n"),
                _finish("已创建"),
            ],
        )
        ops = {json.loads(op["result"])["target"]: op for op in self.agent.journal.writes(r1["runId"])}
        r2 = await self._turn(
            "j05_mixed",
            "撤回 one.txt 和 two.txt",
            [
                _call("operation.undo", operationId="nonexistent_op_one", scope="operation"),
                _call("operation.undo", operationId=ops["two.txt"]["id"], scope="operation"),
                _finish("两个文件都撤回了"),
            ],
        )
        self.assertEqual(r2["status"], "partial")
        self.assertFalse(r2["ok"])
        self.assertTrue((self.root_a / "one.txt").exists())
        self.assertFalse((self.root_a / "two.txt").exists())

    async def test_06_reopen_db_same_session_continuation(self) -> None:
        r1 = await self._turn(
            "j06_before_restart",
            "创建 core.txt 和 ui.txt",
            [
                _call("project.create", path="core.txt", content="version = 1\n"),
                _call("project.create", path="ui.txt", content="hud = true\n"),
                _finish("初始文件已创建"),
            ],
        )
        self.assertEqual(r1["status"], "completed")

        # Recreate service objects in this process, then reopen the original session.
        restarted_cfg = ConfigStore(self.data / "config.json")
        restarted_db = StudioDB(self.data / "db.sqlite")
        restarted_agent = AgentOrchestrator(restarted_cfg, restarted_db, MagicMock())

        def _undo_ui(parsed: dict) -> dict:
            hist = next(r for r in reversed(parsed["results"]) if r.get("tool") == "operation.history")
            targets = {op["target"]: op for op in hist["data"]["operations"]}
            self.assertIn("core.txt", targets)
            self.assertIn("ui.txt", targets)
            return _call("operation.undo", operationId=targets["ui.txt"]["operationId"], scope="operation")

        def _patch_core(parsed: dict) -> dict:
            rd = next(r for r in reversed(parsed["results"]) if r.get("tool") == "project.read")
            return _call(
                "project.patch",
                path="core.txt",
                baseVersion=rd["version"],
                oldText="version = 1",
                newText="version = 2",
            )

        r2 = await self._turn(
            "j06_after_restart",
            "重启后撤回 ui.txt 并把 core.txt 升级到版本 2",
            [
                _observe("operation.history", undoableOnly=True),
                _undo_ui,
                _observe("project.read", path="core.txt"),
                _patch_core,
                _finish("已撤回 ui.txt 并将 core.txt 更新到版本 2"),
            ],
            agent=restarted_agent,
            session_id=self.sid_a,
        )
        self.assertEqual(r2["status"], "completed")
        self.assertTrue(r2["ok"])
        self.assertFalse((self.root_a / "ui.txt").exists())
        self.assertEqual((self.root_a / "core.txt").read_text(encoding="utf-8"), "version = 2\n")

    async def test_07_new_session_cannot_read_or_undo_original_operation(self) -> None:
        created = await self._turn("isolation_seed", "创建 hero.txt", [
            _call("project.create", path="hero.txt", content="original"), _finish("已创建"),
        ])
        self.assertEqual(created["status"], "completed")
        op = self.agent.journal.list_recent_operations(self.sid_a, self.pid_a, undoable_only=True)[0]
        sid = self.db.create_session(self.pid_a)["id"]
        self.assertNotEqual(sid, self.sid_a)
        ctx = dict(projectId=self.pid_a, sessionId=sid, runId="other_session", root=self.root_a)
        history = await operations.invoke(self.agent, "operation.history", {}, ctx)
        self.assertTrue(history["ok"])
        self.assertEqual(history["data"]["operations"], [])
        r = await operations.invoke(self.agent, "operation.undo",
            dict(operationId=op["operationId"], scope="operation"), ctx)
        self.assertFalse(r["ok"])
        self.assertEqual((self.root_a / "hero.txt").read_bytes(), b"original")

    async def test_08_switch_project_during_model_request_blocks_returned_write(self) -> None:
        def switch_before_response(_):
            self.assertNotEqual(self.cfg.add_project(str(self.root_b))["activeProjectId"], self.pid_a)
            return _call("project.create", path="stale.txt", content="stale")

        r = await self._turn("switch_inflight", "创建 stale.txt", [switch_before_response, _finish("结束")])
        self.assertNotEqual(self.cfg.load()["activeProjectId"], self.pid_a)
        self.assertEqual(r["status"], "blocked")
        self.assertFalse(r.get("mutated"))
        self.assertEqual(list(self.root_a.iterdir()), [])
        self.assertEqual(list(self.root_b.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
