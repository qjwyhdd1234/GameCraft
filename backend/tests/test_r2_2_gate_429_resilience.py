"""R2.2 tests: HTTP 429 gate/critic resilience & honest /api/studio/status + execute-luau propagation."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from gas.agent.orchestrator import AgentOrchestrator
from gas.agent.tools import LocalToolExecutor
from gas.app import create_app
from gas.config import ConfigStore, get_local_auth_token
from gas.db import StudioDB
from gas.engines.studio_bridge import StudioBridge


class _FakeDeadStudioBridge(StudioBridge):
    async def list_studios(self, *args, **kwargs):
        return [{"id": "cec753c3-506f-4b15-944a-397544c8ef89", "name": None, "responsive": False, "mode": "Edit"}]

    async def execute_luau(self, script: str, **kwargs):
        return {
            "ok": False,
            "error": "Target is not reachable",
            "errorCode": "studio_unreachable",
            "result": "Network action ExecuteLuau.loadCode sent to DMN_ID_EDIT failed - Target is not reachable",
        }


class TestR22Gate429ResilienceAndStudioStatus(unittest.TestCase):
    def test_same_request_in_flight_returns_structured_status_without_second_run(self) -> None:
        import json
        from gas.agent.runtime.providers import Provider

        async def exercise() -> None:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td) / "proj"
                root.mkdir()
                data = Path(td) / "data"
                data.mkdir()
                cfg = ConfigStore(data / "config.json")
                cfg.save({
                    "activeProjectId": "p1",
                    "projects": [{"id": "p1", "name": "P1", "root": str(root), "kind": "web"}],
                    "engine": {"provider": "openai_compat", "model": "gpt-test", "openaiBaseUrl": "http://127.0.0.1:1/v1", "openaiApiKey": "test"},
                })
                db = StudioDB(data / "studio.db")
                session = db.create_session("p1")
                agent = AgentOrchestrator(cfg, db, MagicMock())
                entered = asyncio.Event()
                release = asyncio.Event()

                async def ask(_system: str, _prompt: str, images=()):
                    entered.set()
                    await release.wait()
                    return {"text": json.dumps({"kind": "finish", "message": "完成", "outcome": "completed"}), "reported_model": "gpt-test"}

                with patch.object(Provider, "ask", new=AsyncMock(side_effect=ask)):
                    first = asyncio.create_task(agent.run_turn(session_id=session["id"], user_text="检查工程", mode="ask", request_id="same-request", allow_studio=False))
                    await asyncio.wait_for(entered.wait(), timeout=2)
                    second = await agent.run_turn(session_id=session["id"], user_text="检查工程", mode="ask", request_id="same-request", allow_studio=False)
                    release.set()
                    first_result = await asyncio.wait_for(first, timeout=3)

                self.assertFalse(second["ok"])
                self.assertEqual(second["status"], "already_running")
                self.assertEqual(second["code"], "REQUEST_IN_FLIGHT")
                self.assertTrue(second["retryable"])
                self.assertEqual(second["runId"], first_result["runId"])
                self.assertEqual(second["requestId"], "same-request")
                self.assertIn(first_result["status"], {"completed", "answered", "blocked"})
                with agent.journal.connect() as conn:
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM agent_runs WHERE session=?", (session["id"],)).fetchone()[0], 1)

        asyncio.run(exercise())

    def test_gate_rework_429_preserves_applied_reply_and_tool_events(self) -> None:
        import json
        from gas.agent import models as mdl
        from gas.agent import orchestrator as orch_mod

        # Legacy _run_gate_and_critic & orchestrator.evaluate_hard_finish_gate must stay removed.
        self.assertFalse(hasattr(orch_mod, "evaluate_hard_finish_gate"))
        self.assertFalse(hasattr(AgentOrchestrator, "_run_gate_and_critic"))

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            proj = td_p / "proj"
            (proj / "src").mkdir(parents=True)
            data_dir = td_p / "data"
            data_dir.mkdir()
            cfg = ConfigStore(data_dir / "config.json")
            cfg.save(
                {
                    "activeProjectId": "p1",
                    "projects": [{"id": "p1", "name": "P1", "root": str(proj), "kind": "roblox"}],
                    "engine": {"provider": "gemini_api", "geminiApiKeys": ["k"], "model": "gemini-3-flash-preview", "geminiModel": "gemini-3-flash-preview"},
                    "ui": {"theme": "dark", "splitRatio": 0.34},
                }
            )
            db = StudioDB(data_dir / "studio.db")
            sess = db.create_session("p1", "429-after-write")
            orch = AgentOrchestrator(cfg, db, MagicMock())
            emitted: list[dict[str, Any]] = []
            calls = {"n": 0}

            async def _emit(ev: dict[str, Any]) -> None:
                emitted.append(ev)

            async def _gen(**_kw):
                calls["n"] += 1
                if calls["n"] == 1:
                    decision = {"kind": "call", "tool": "project.create", "args": {"path": "src/note.lua", "content": "-- applied\n"}}
                    return {"candidates": [{"content": {"role": "model", "parts": [{"text": json.dumps(decision)}]}}]}
                raise RuntimeError("HTTP 429: generate_content_free_tier_requests")

            with patch.object(mdl.GeminiAPIAdapter, "generate", new=AsyncMock(side_effect=_gen)):
                res = asyncio.run(
                    orch.run_turn(
                        session_id=sess["id"],
                        user_text="在项目里创建文件 src/note.lua",
                        request_id="req_429_after_write",
                        allow_studio=False,
                        emit=_emit,
                    )
                )

            # Must NOT throw; already-landed verified write & tool_events preserved as partial with undoToken.
            self.assertEqual(res["status"], "partial")
            self.assertTrue(res["mutated"])
            self.assertIn("429", res["error"])
            self.assertEqual(res["operationReceipt"]["undoToken"], res["runId"])
            self.assertTrue((proj / "src/note.lua").is_file())
            # P1-04: 429 termination error is stored as role="system" with assistantMessage=None.
            self.assertIsNone(res["assistantMessage"])
            self.assertEqual(res["systemMessage"]["role"], "system")
            tool_events = res["systemMessage"]["tool_events"]
            self.assertTrue(any(e.get("tool") == "project.create" and e.get("ok") and e.get("verified") and e.get("mutated") for e in tool_events))
            self.assertTrue(any(e.get("type") == "tool_end" and e.get("tool") == "project.create" and e.get("ok") for e in emitted))

            # Replaying the same request_id returns the stored receipt without invoking the model or writing again.
            replay = asyncio.run(
                orch.run_turn(
                    session_id=sess["id"],
                    user_text="在项目里创建文件 src/note.lua",
                    request_id="req_429_after_write",
                    allow_studio=False,
                )
            )
            self.assertEqual(replay["runId"], res["runId"])
            self.assertEqual(calls["n"], 2)

    def test_gate_normal_success_unchanged(self) -> None:
        import json
        from gas.agent import models as mdl

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            proj = td_p / "proj"
            (proj / "src").mkdir(parents=True)
            data_dir = td_p / "data"
            data_dir.mkdir()
            cfg = ConfigStore(data_dir / "config.json")
            cfg.save(
                {
                    "activeProjectId": "p1",
                    "projects": [{"id": "p1", "name": "P1", "root": str(proj), "kind": "roblox"}],
                    "engine": {"provider": "gemini_api", "geminiApiKeys": ["k"], "model": "gemini-3-flash-preview", "geminiModel": "gemini-3-flash-preview"},
                    "ui": {"theme": "dark", "splitRatio": 0.34},
                }
            )
            db = StudioDB(data_dir / "studio.db")
            sess = db.create_session("p1", "normal-success")
            orch = AgentOrchestrator(cfg, db, MagicMock())
            decision = {"kind": "call", "tool": "project.create", "args": {"path": "src/ok.lua", "content": "return true\n"}, "final": True}

            with patch.object(
                mdl.GeminiAPIAdapter,
                "generate",
                new=AsyncMock(return_value={"candidates": [{"content": {"role": "model", "parts": [{"text": json.dumps(decision)}]}}]}),
            ):
                res = asyncio.run(
                    orch.run_turn(
                        session_id=sess["id"],
                        user_text="在项目里创建文件 src/ok.lua",
                        request_id="req_normal_ok",
                        allow_studio=False,
                    )
                )
            self.assertTrue(res["ok"])
            self.assertEqual(res["status"], "completed")
            self.assertTrue(res["mutated"])
            self.assertTrue(res["workflow"]["gate"]["passed"])
            self.assertEqual(res["operationReceipt"]["status"], "committed")
            self.assertEqual(res["operationReceipt"]["undoToken"], res["runId"])
            self.assertEqual(len(res["workflow"]["gate"]["verifiedOperations"]), 1)
            self.assertTrue((proj / "src/ok.lua").is_file())

            # Undo removes created file and replay does NOT recreate it.
            undone = asyncio.run(orch.undo_turn("p1", sess["id"], res["runId"]))
            self.assertTrue(undone["ok"])
            self.assertFalse((proj / "src/ok.lua").exists())
            replayed = asyncio.run(
                orch.run_turn(
                    session_id=sess["id"],
                    user_text="在项目里创建文件 src/ok.lua",
                    request_id="req_normal_ok",
                    allow_studio=False,
                )
            )
            self.assertEqual(replayed["status"], "undone")
            self.assertFalse((proj / "src/ok.lua").exists())

    def test_studio_status_and_execute_luau_propagate_unreachable(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = ConfigStore(Path(td) / "config.json")
            cfg.save(
                {
                    "activeProjectId": "p1",
                    "projects": [{"id": "p1", "name": "P1", "root": td, "kind": "roblox"}],
                    "engine": {"provider": "cli_agy"},
                    "ui": {"theme": "dark", "splitRatio": 0.34},
                }
            )
            db = StudioDB(Path(td) / "studio.db")
            app = create_app(config_store=cfg, db=db, studio_bridge=_FakeDeadStudioBridge())
            client = TestClient(app, client=("127.0.0.1", 50000))
            hdr_auth = {"Host": "127.0.0.1:47890", "X-GameCraft-Token": get_local_auth_token()}

            r_st = client.get("/api/studio/status", headers=hdr_auth)
            self.assertEqual(r_st.status_code, 200)
            self.assertFalse(r_st.json()["connected"])

            r_ex = client.post(
                "/api/studio/execute-luau",
                headers=hdr_auth,
                json={"script": "return 1"},
            )
            self.assertEqual(r_ex.status_code, 200)
            self.assertFalse(r_ex.json()["ok"])
            self.assertEqual(r_ex.json()["errorCode"], "studio_unreachable")


if __name__ == "__main__":
    unittest.main()
