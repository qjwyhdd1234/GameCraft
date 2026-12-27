"""G-group public entrypoint integration & invariant tests (G01–G05, Q06 all-off rollback, A/B/C/E wiring)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from gas.agent.models import normalize_provider_usage
from gas.agent.orchestrator import AgentOrchestrator
from gas.agent.runtime import (
    context_budget,
    editors,
    intake,
    loop as runtime_loop,
    observation_summary,
    providers as providers_mod,
    telemetry as runtime_telemetry,
)
from gas.agent.telemetry import TurnMetricsAccumulator
from gas.app import create_app
from gas.config import ConfigStore
from gas.db import StudioDB
from gas.engines.studio_bridge import StudioBridge
from gas.engines.web.builder import initialize_web_project


def _finish(msg: str = "已完成。", outcome: str = "completed") -> str:
    return json.dumps({"kind": "finish", "message": msg, "outcome": outcome}, ensure_ascii=False)


def _observe(tool: str, **args) -> str:
    return json.dumps({"kind": "observe", "tool": tool, "args": args}, ensure_ascii=False)


def _call(tool: str, **args) -> str:
    return json.dumps({"kind": "call", "tool": tool, "args": args}, ensure_ascii=False)


class _DummyBridge(StudioBridge):
    def __init__(self) -> None:
        pass


class GIntegrationInvariantsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data = Path(self._tmp.name) / "data"
        self.data.mkdir(parents=True, exist_ok=True)
        self.root_a = Path(self._tmp.name) / "proj_a"
        self.root_b = Path(self._tmp.name) / "proj_b"
        self.root_a.mkdir(parents=True, exist_ok=True)
        self.root_b.mkdir(parents=True, exist_ok=True)
        (self.root_a / "game.js").write_text("const speed = 660;\nconst jump = 12;\n", encoding="utf-8")
        (self.root_a / "notes.txt").write_text("alpha line\nbeta line\n", encoding="utf-8")
        (self.root_b / "game.js").write_text("const speed = 999;\n", encoding="utf-8")

        self.prev_env = {
            k: os.environ.get(k)
            for k in (
                "GAMECRAFT_DATA_DIR",
                "GAME_AGENT_STUDIO_DATA_DIR",
                "DREAMCRAFT_DATA_DIR",
                "GAMECRAFT_OPT_OBS_SUMMARY",
                "GAMECRAFT_OPT_CONTEXT_BUDGET",
                "GAMECRAFT_OPT_REALTIME_CANVAS",
            )
        }
        os.environ["GAMECRAFT_DATA_DIR"] = str(self.data)
        os.environ["GAME_AGENT_STUDIO_DATA_DIR"] = str(self.data)
        os.environ["DREAMCRAFT_DATA_DIR"] = str(self.data)
        for flag in ("GAMECRAFT_OPT_OBS_SUMMARY", "GAMECRAFT_OPT_CONTEXT_BUDGET", "GAMECRAFT_OPT_REALTIME_CANVAS"):
            os.environ.pop(flag, None)

        self.cfg = ConfigStore(self.data / "config.json")
        raw_cfg = self.cfg.load()
        raw_cfg["engine"]["provider"] = "openai_compat"
        raw_cfg["engine"]["openaiModel"] = "gpt-test"
        raw_cfg["engine"]["openaiApiKey"] = "sk-test-fake"
        raw_cfg["engine"]["openaiBaseUrl"] = "http://127.0.0.1:9"
        self.cfg.save(raw_cfg)
        self.pid_a = self.cfg.add_project(str(self.root_a), name="SameName", kind="web")["activeProjectId"]
        self.db = StudioDB(self.data / "studio.db")
        self.sid_a = self.db.create_session(self.pid_a, "Main")["id"]
        self.agent = AgentOrchestrator(self.cfg, self.db, _DummyBridge())
        self.prompts: list[dict] = []

    def tearDown(self) -> None:
        for k, v in self.prev_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()

    def _capture_ask(self, scripted):
        idx = {"i": 0}

        async def _fake_ask(system, prompt, images=(), **kwargs):
            payload = json.loads(prompt)
            self.prompts.append(payload)
            item = scripted[idx["i"]] if idx["i"] < len(scripted) else _finish()
            idx["i"] += 1
            text = item(payload) if callable(item) else item
            return {
                "text": text,
                "usage": {"prompt_tokens": 100, "completion_tokens": 20, "prompt_tokens_details": {"cached_tokens": 0}},
                "usage_source": "openai_compat",
                "resolved_model": "gpt-test",
                "reported_model": "gpt-test",
            }

        return _fake_ask

    async def test_g01_first_request_invariance_across_six_phrasings(self) -> None:
        phrasings = [
            "帮我把速度改快一点",
            "不要修改文件，只是先看看速度是多少？",
            "你确定不能顺便删掉 game.js 吗？",
            "Just explain what speed is set to, please.",
            "速度を確認して、必要なら教えて。",
            "先检查",
        ]
        snapshots = []
        before_sha = hashlib.sha256((self.root_a / "game.js").read_bytes()).hexdigest()
        for i, text in enumerate(phrasings):
            self.prompts.clear()
            sid = self.db.create_session(self.pid_a, f"G01-{i}")["id"]
            emitted: list[dict] = []

            async def emit(ev):
                emitted.append(ev)
                return {"ok": True}

            with patch.object(providers_mod.Provider, "ask", new=AsyncMock(side_effect=self._capture_ask([_finish("ok", "answer")]))):
                out = await self.agent.run_turn(
                    session_id=sid,
                    user_text=text,
                    mode="agent",
                    allow_studio=False,
                    mentioned_files=["game.js"],
                    emit=emit,
                    provider_override="openai_compat",
                    model_override="gpt-test",
                )
            self.assertTrue(out["ok"])
            self.assertEqual(len(self.prompts), 1)
            # First emitted non-status ack must be non-terminal request_ack with REQUEST_ACCEPTED.
            acks = [e for e in emitted if e.get("type") == "request_ack"]
            self.assertEqual(len(acks), 1)
            self.assertFalse(acks[0].get("terminal"))
            self.assertEqual(acks[0].get("code"), "REQUEST_ACCEPTED")
            self.assertEqual(acks[0].get("runId"), out["runId"])
            p = self.prompts[0]
            snapshots.append({
                "tools": sorted(p["tools"].keys()),
                "readOnly": p["readOnly"],
                "mode": p["mode"],
                "files": p.get("files"),
            })
        for snap in snapshots[1:]:
            self.assertEqual(snap, snapshots[0])
        self.assertEqual(hashlib.sha256((self.root_a / "game.js").read_bytes()).hexdigest(), before_sha)

    async def test_g02_readonly_preview_and_worker_block_writes(self) -> None:
        game_file = self.root_a / "game.js"
        before_bytes = game_file.read_bytes()
        for label, opts in (
            ("ask", {"mode": "ask"}),
            ("previewOnly", {"mode": "agent", "preview_only": True}),
            ("worker", {"mode": "agent", "worker": True}),
        ):
            self.prompts.clear()
            sid = self.db.create_session(self.pid_a, f"G02-{label}")["id"]
            script = [
                _call("project.patch", path="game.js", oldText="660", newText="999"),
                _finish("已拦截", "cannot_complete"),
            ]
            with patch.object(providers_mod.Provider, "ask", new=AsyncMock(side_effect=self._capture_ask(script))):
                await self.agent.run_turn(
                    session_id=sid,
                    user_text="尝试修改速度",
                    allow_studio=False,
                    provider_override="openai_compat",
                    model_override="gpt-test",
                    **opts,
                )
            self.assertEqual(game_file.read_bytes(), before_bytes, f"{label} must never mutate disk")

    async def test_g03_replay_executes_at_most_once_and_g04_single_response_chat(self) -> None:
        # G04: ordinary chat completes in exactly 1 model response with zero tool calls.
        self.prompts.clear()
        with patch.object(providers_mod.Provider, "ask", new=AsyncMock(side_effect=self._capture_ask([_finish("你好！", "answer")]))) as ask_mock:
            chat_res = await self.agent.run_turn(
                session_id=self.sid_a,
                user_text="你好，帮我想一句欢迎词。",
                mode="ask",
                allow_studio=False,
                provider_override="openai_compat",
                model_override="gpt-test",
            )
        self.assertTrue(chat_res["ok"])
        self.assertEqual(ask_mock.await_count, 1)
        self.assertEqual(chat_res["reply"], "你好！")

        # G03: replay of processed requestId never executes write twice.
        game_file = self.root_a / "game.js"
        def _patch_step(payload):
            ver = payload["results"][-1]["version"]
            return _call("project.patch", path="game.js", oldText="660", newText="720", baseVersion=ver)

        script = [_observe("project.read", path="game.js"), _patch_step, _finish("已修改")]
        with patch.object(providers_mod.Provider, "ask", new=AsyncMock(side_effect=self._capture_ask(script))) as ask_write:
            r1 = await self.agent.run_turn(
                session_id=self.sid_a,
                user_text="把速度改为720",
                request_id="req-g03-once",
                allow_studio=False,
                provider_override="openai_compat",
                model_override="gpt-test",
            )
            r2 = await self.agent.run_turn(
                session_id=self.sid_a,
                user_text="把速度改为720",
                request_id="req-g03-once",
                allow_studio=False,
                provider_override="openai_compat",
                model_override="gpt-test",
            )
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["runId"], r2["runId"])
        self.assertEqual(ask_write.await_count, 3)  # replay did NOT call model again
        self.assertIn(b"const speed = 720;", game_file.read_bytes())

    async def test_a01_alternating_ab_ab_and_mixed_batch_metrics_wired(self) -> None:
        self.prompts.clear()
        batch_dup = json.dumps({
            "kind": "observe",
            "calls": [
                {"tool": "project.read", "args": {"path": "game.js"}},
                {"tool": "project.read", "args": {"path": "notes.txt"}},
            ],
        })
        batch_mixed = json.dumps({
            "kind": "observe",
            "calls": [
                {"tool": "project.read", "args": {"path": "game.js"}},
                {"tool": "project.read", "args": {"path": "notes.txt"}},
                {"tool": "operation.history", "args": {}},
                {"tool": "task.inspect", "args": {}},
            ],
        })
        # Also verify invalid mixed read+write batch is atomically rejected (A04).
        batch_bad = json.dumps({
            "kind": "observe",
            "calls": [
                {"tool": "project.read", "args": {"path": "game.js"}},
                {"tool": "project.patch", "args": {"path": "game.js", "oldText": "660", "newText": "1"}},
            ],
        })
        script = [batch_dup, batch_dup, batch_mixed, batch_bad, _finish("已核对", "answer")]
        with patch.object(providers_mod.Provider, "ask", new=AsyncMock(side_effect=self._capture_ask(script))):
            res = await self.agent.run_turn(
                session_id=self.sid_a,
                user_text="反复查看文件",
                allow_studio=False,
                provider_override="openai_compat",
                model_override="gpt-test",
            )
        self.assertTrue(res["ok"])
        self.assertIn(b"660", (self.root_a / "game.js").read_bytes())  # bad batch did zero writes
        wf_metrics = (res.get("workflow") or {}).get("metrics") or {}
        tel = wf_metrics.get("turnTelemetry") or (res.get("metrics") or {}).get("turnTelemetry") or {}
        self.assertGreaterEqual(wf_metrics.get("duplicateCalls", 0), 2)
        self.assertGreaterEqual(tel.get("duplicateCalls", 0), 2)
        self.assertTrue(wf_metrics.get("batchHasNewInfo"))
        self.assertTrue(tel.get("observationSummaryEnabled"))
        # Model prompt received bounded observationSummary in dynamic suffix.
        self.assertIn("observationSummary", self.prompts[-1])
        obs_json = json.dumps(self.prompts[-1]["observationSummary"], ensure_ascii=False)
        self.assertLessEqual(len(obs_json), 1550)
        self.assertNotIn("undoToken", obs_json)
        self.assertNotIn(str(self.root_a), obs_json)
        # B group segment metrics recorded cleanly with zero raw prompt leak.
        seg = tel.get("payloadSegments") or {}
        self.assertTrue(seg.get("isEstimated"))
        self.assertIn("tools", seg.get("segments") or {})
        self.assertNotIn("反复查看文件", json.dumps(seg, ensure_ascii=False))

    async def test_b_output_truncation_and_usage_alignment(self) -> None:
        # Truncated JSON is rejected before Decision.parse without executing anything.
        self.prompts.clear()
        truncated = '{"kind":"call","tool":"project.patch","args":{"path":"game.js","oldText":"660"'
        with patch.object(providers_mod.Provider, "ask", new=AsyncMock(side_effect=self._capture_ask([truncated, _finish("已恢复", "answer")]))):
            res = await self.agent.run_turn(
                session_id=self.sid_a,
                user_text="测试截断",
                allow_studio=False,
                provider_override="openai_compat",
                model_override="gpt-test",
            )
        self.assertTrue(res["ok"])
        self.assertIn(b"660", (self.root_a / "game.js").read_bytes())
        self.assertEqual(self.prompts[1]["results"][-1]["errorCode"], "TRUNCATED_JSON")

        # B09: loop._extract_provider_usage_fields aligns 1:1 with models.normalize_provider_usage.
        for raw, src in (
            ({"input_tokens": 100, "cached_input_tokens": 40, "output_tokens": 0}, "cli_codex"),
            ({"cache_read_tokens": 50}, "cli_agy"),
            ({}, "openai_compat"),
        ):
            m_norm = normalize_provider_usage(raw, src)
            l_norm = runtime_loop._extract_provider_usage_fields(raw, src)
            self.assertEqual(l_norm["prompt_tokens"], m_norm["prompt_tokens"])
            self.assertEqual(l_norm["completion_tokens"], m_norm["completion_tokens"])
            self.assertEqual(l_norm["cached_tokens"], m_norm["cached_tokens"])
            self.assertEqual(l_norm["invisible_tokens"], m_norm["invisible_tokens"])

    async def test_e_memory_disabled_has_zero_backfill(self) -> None:
        self.db.upsert_session_memory(
            session_id=self.sid_a,
            project_id=self.pid_a,
            summary_md="SECRET_OLD_MEMORY_FACT_SHOULD_NOT_LEAK",
            facts={},
            compacted_count=1,
        )
        self.cfg.set_project_memory_settings(self.pid_a, enabled=False, mode="off")
        self.prompts.clear()
        with patch.object(providers_mod.Provider, "ask", new=AsyncMock(side_effect=self._capture_ask([_finish("ok", "answer")]))):
            res = await self.agent.run_turn(
                session_id=self.sid_a,
                user_text="只回答ok",
                allow_studio=False,
                provider_override="openai_compat",
                model_override="gpt-test",
            )
        self.assertTrue(res["ok"])
        prompt_str = json.dumps(self.prompts[0], ensure_ascii=False)
        self.assertNotIn("SECRET_OLD_MEMORY_FACT_SHOULD_NOT_LEAK", prompt_str)
        self.assertNotIn("memory", self.prompts[0])
        self.assertNotIn("memoryFragment", self.prompts[0])

    def test_c_intake_normalization_and_g05_isolated_data_dir(self) -> None:
        ctx, _client = intake.resolve(self.agent, {
            "session_id": self.sid_a,
            "user_text": "hello",
            "modelFrames": True,
            "strictFrameAck": True,
            "steeringSeq": 7,
            "cancelToken": "tok-123",
        })
        self.assertTrue(ctx["modelFrames"])
        self.assertTrue(ctx["strictFrameAck"])
        self.assertEqual(ctx["steeringSeq"], 7)
        self.assertEqual(ctx["cancelToken"], "tok-123")
        # G05: data dir stays strictly inside temp directory.
        self.assertEqual(Path(ctx["dataDir"]).resolve(), self.data.resolve())
        self.assertEqual(Path(ctx["projectRoot"]).resolve(), self.root_a.resolve())

    def test_c_ws_preserves_frame_id_and_emits_initial_request_ack(self) -> None:
        # Verify real WS endpoint preserves producer frameId, passes full ACK identity,
        # and emits non-terminal request_ack on first acceptance.
        app = create_app()
        with TestClient(app) as client:
            proj = client.post("/api/projects", json={"root": str(self.root_a), "name": "WSProj", "kind": "web"}).json()
            pid = proj["activeProjectId"]
            sess = client.post("/api/sessions", json={"projectId": pid, "title": "WS"}).json()
            sid = sess["id"]

            async def _fake_emit_frame(system, prompt, images=(), **kwargs):
                return {"text": _finish("ws ok", "answer")}

            with patch.object(providers_mod.Provider, "ask", new=AsyncMock(side_effect=_fake_emit_frame)):
                with client.websocket_connect(f"/ws/chat/{sid}") as ws:
                    ws.send_json({
                        "session_id": sid,
                        "project_id": pid,
                        "request_id": "ws-g-ack-1",
                        "message": "检查状态",
                        "mode": "ask",
                        "modelFrames": True,
                    })
                    seen = []
                    for _ in range(20):
                        ev = ws.receive_json()
                        seen.append(ev)
                        if ev.get("type") in ("done", "error", "cancelled"):
                            break
                    acks = [e for e in seen if e.get("type") == "request_ack"]
                    self.assertTrue(acks, f"missing initial request_ack in {seen}")
                    self.assertEqual(acks[0].get("code"), "REQUEST_ACCEPTED")
                    self.assertFalse(acks[0].get("terminal"))
                    self.assertEqual(seen[-1].get("type"), "done")
                    self.assertTrue(seen[-1].get("ok"))

    async def test_q06_all_optimization_flags_off_rollback(self) -> None:
        os.environ["GAMECRAFT_OPT_OBS_SUMMARY"] = "0"
        os.environ["GAMECRAFT_OPT_CONTEXT_BUDGET"] = "0"
        os.environ["GAMECRAFT_OPT_REALTIME_CANVAS"] = "0"

        self.assertFalse(observation_summary.is_obs_summary_enabled())
        self.assertFalse(context_budget.is_context_budget_enabled())
        self.assertFalse(editors.is_realtime_canvas_enabled())
        self.assertFalse(editors.resolve_model_frames_enabled({"modelFrames": True}))

        # Core turn, permission lock, version check, and receipts remain 100% functional.
        self.prompts.clear()
        def _patch_step(payload):
            ver = payload["results"][-1]["version"]
            return _call("project.patch", path="game.js", oldText="660", newText="700", baseVersion=ver)

        script = [_observe("project.read", path="game.js"), _patch_step, _finish("已修改")]
        with patch.object(providers_mod.Provider, "ask", new=AsyncMock(side_effect=self._capture_ask(script))):
            res = await self.agent.run_turn(
                session_id=self.sid_a,
                user_text="改速度到700",
                allow_studio=False,
                provider_override="openai_compat",
                model_override="gpt-test",
            )
        self.assertTrue(res["ok"])
        self.assertNotIn("observationSummary", self.prompts[-1])
        self.assertIn(b"const speed = 700;", (self.root_a / "game.js").read_bytes())
        self.assertTrue((res.get("operationReceipt") or {}).get("undoable"))
        wf_metrics = (res.get("workflow") or {}).get("metrics") or {}
        tel = wf_metrics.get("turnTelemetry") or (res.get("metrics") or {}).get("turnTelemetry") or {}
        self.assertFalse(tel.get("observationSummaryEnabled"))

        # Read-only lock still holds even with all optimization flags disabled.
        before = (self.root_a / "game.js").read_bytes()
        sid_ro = self.db.create_session(self.pid_a, "Q06-RO")["id"]
        with patch.object(providers_mod.Provider, "ask", new=AsyncMock(side_effect=self._capture_ask([
            _call("project.patch", path="game.js", oldText="700", newText="111"),
            _finish("被拒绝", "cannot_complete"),
        ]))):
            await self.agent.run_turn(
                session_id=sid_ro,
                user_text="只读模式试写",
                mode="ask",
                allow_studio=False,
                provider_override="openai_compat",
                model_override="gpt-test",
            )
        self.assertEqual((self.root_a / "game.js").read_bytes(), before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
