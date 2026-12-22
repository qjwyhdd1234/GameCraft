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
    def test_gate_rework_429_preserves_applied_reply_and_tool_events(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = ConfigStore(Path(td) / "config.json")
            cfg.save(
                {
                    "activeProjectId": "p1",
                    "projects": [{"id": "p1", "name": "P1", "root": td, "kind": "roblox"}],
                    "engine": {"provider": "gemini", "geminiApiKeys": ["k"], "geminiModel": "gemini-3-flash-preview"},
                    "ui": {"theme": "dark", "splitRatio": 0.34},
                }
            )
            db = StudioDB(Path(td) / "studio.db")
            orch = AgentOrchestrator(cfg, db, MagicMock())
            ex = LocalToolExecutor(project_id="p1", project_root=Path(td), studio_bridge=MagicMock(), allow_studio=True)
            ex.studio_touched = True
            ex.studio_mutated = True
            tool_events = [{"tool": "studio_execute_luau", "ok": True, "summary": "changed window to warm"}]
            emitted: list[dict[str, Any]] = []

            async def _emit(ev: dict[str, Any]) -> None:
                emitted.append(ev)

            # Force rework gate to trigger, then have fix_reply raise HTTP 429 RuntimeError
            fake_verdict = {
                "passed": False,
                "detail": "missing post-edit screenshot",
                "defects": ["need capture"],
                "reworkPrompt": "capture screenshot",
            }
            with patch("gas.agent.orchestrator.evaluate_hard_finish_gate", return_value=fake_verdict), patch.object(
                orch,
                "_invoke_provider",
                new=AsyncMock(side_effect=RuntimeError("HTTP 429: generate_content_free_tier_requests")),
            ):
                reply, gate, _critic = asyncio.run(
                    orch._run_gate_and_critic(
                        wf={"hardFinishGate": True, "maxGateRetries": 2, "visualCritic": "off"},
                        speed="fast",
                        mode="agent",
                        provider="gemini",
                        model_name="gemini-3-flash-preview",
                        effort="high",
                        session_id="sess_1",
                        project_id="p1",
                        project_root=Path(td),
                        engine_cfg={},
                        history=[],
                        user_text="改窗户颜色",
                        reply_text="已将左侧房屋窗户改为暖黄色，屋顶保持蓝色。",
                        picks=[],
                        ref_file=None,
                        ref_cam=None,
                        ref_pal=None,
                        executor=ex,
                        tool_events=tool_events,
                        system_prompt="sys",
                        stage_gate_kind="visual",
                        should_critic=False,
                        emit=_emit,
                        stage_ev_start=0,
                    )
                )

            # Must NOT throw; original reply & tool_events preserved; degraded flags attached
            self.assertIn("已将左侧房屋窗户改为暖黄色", reply)
            self.assertTrue(gate["gateDegraded"])
            self.assertEqual(gate["criticStatus"], "rate_limited")
            self.assertIn("429", gate["gateError"])
            self.assertTrue(any(e.get("tool") == "studio_execute_luau" and e.get("ok") for e in tool_events))
            self.assertTrue(any(e.get("type") == "workflow_gate" and e.get("status") == "degraded" for e in emitted))

    def test_gate_normal_success_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = ConfigStore(Path(td) / "config.json")
            cfg.save(
                {
                    "activeProjectId": "p1",
                    "projects": [{"id": "p1", "name": "P1", "root": td, "kind": "roblox"}],
                    "engine": {"provider": "gemini"},
                    "ui": {"theme": "dark", "splitRatio": 0.34},
                }
            )
            db = StudioDB(Path(td) / "studio.db")
            orch = AgentOrchestrator(cfg, db, MagicMock())
            ex = LocalToolExecutor(project_id="p1", project_root=Path(td), studio_bridge=MagicMock(), allow_studio=True)
            ex.studio_mutated = True
            ex.visual_verified = True

            async def _emit(_ev: dict[str, Any]) -> None:
                return None

            with patch("gas.agent.orchestrator.evaluate_hard_finish_gate", return_value={"passed": True, "detail": "ok", "defects": []}):
                reply, gate, _critic = asyncio.run(
                    orch._run_gate_and_critic(
                        wf={"hardFinishGate": True, "maxGateRetries": 1, "visualCritic": "off"},
                        speed="fast",
                        mode="agent",
                        provider="gemini",
                        model_name="gemini-3-flash-preview",
                        effort="high",
                        session_id="sess_1",
                        project_id="p1",
                        project_root=Path(td),
                        engine_cfg={},
                        history=[],
                        user_text="改窗户",
                        reply_text="done",
                        picks=[],
                        ref_file=None,
                        ref_cam=None,
                        ref_pal=None,
                        executor=ex,
                        tool_events=[],
                        system_prompt="sys",
                        stage_gate_kind="visual",
                        should_critic=False,
                        emit=_emit,
                        stage_ev_start=0,
                    )
                )
            self.assertEqual(reply, "done")
            self.assertTrue(gate["passed"])
            self.assertFalse(gate.get("gateDegraded", False))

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
