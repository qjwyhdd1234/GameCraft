"""Tests for native/compat loop data closure, TTFT/milestones, read cache, and usage ledger API."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from gas.agent.runtime import loop, native_loop, transactions
from gas.agent.runtime.providers import Provider
from gas.agent.runtime.telemetry import TurnTelemetry
from gas.agent.runtime.tool_bridge import ToolBridge
from gas.agent.runtime.provider_contracts import ToolCallEnvelope, ToolResultEnvelope
from gas.app import create_app
from test_r5_r7_main_chain_runtime import _make_agent, _ScriptedNativeAdapter


class _WireMetricsNativeAdapter(_ScriptedNativeAdapter):
    def __init__(self, turns, *, wire_metrics_list=None, emit_delay=0.01):
        super().__init__(turns)
        self._wire_metrics_list = list(wire_metrics_list or [])
        self._emit_delay = emit_delay

    async def run_turn(self, session, request):
        idx = self.turn_idx
        if idx < len(self._wire_metrics_list):
            request.wire_metrics.update(self._wire_metrics_list[idx])
        if self._emit_delay > 0:
            await asyncio.sleep(self._emit_delay)
        async for ev in super().run_turn(session, request):
            if ev.type == "model_usage":
                script = self.turns[min(idx, len(self.turns) - 1)]
                u_item = next((x for x in script if x.get("type") == "usage"), {})
                if u_item.get("cacheReadTokens") is not None:
                    ev.payload["cacheReadTokens"] = u_item["cacheReadTokens"]
                if u_item.get("cacheWriteTokens") is not None:
                    ev.payload["cacheWriteTokens"] = u_item["cacheWriteTokens"]
            yield ev


class NativeLoopClosureTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_ttft_prompt_profile_milestones_and_savings(self):
        with tempfile.TemporaryDirectory() as td:
            agent, _, _, pid, _, sid, _, root, _ = _make_agent(Path(td))
            (root / "notes.txt").write_text("hello world", encoding="utf-8")

            turns = [
                [
                    {"type": "tool_call", "callId": "c_write", "name": "project.create",
                     "args": {"path": "created.txt", "content": "abc"}},
                    {"type": "usage", "inputTokens": 120, "outputTokens": 30, "cacheReadTokens": 20, "cacheWriteTokens": 10},
                    {"type": "completed"},
                ],
                [
                    {"type": "text", "text": "已创建文件。"},
                    {"type": "usage", "inputTokens": 100, "outputTokens": 15, "cacheReadTokens": 80},
                    {"type": "completed"},
                ],
            ]
            wire_metrics = [
                {
                    "requestBytes": 1200,
                    "estimatedTokens": 300,
                    "microCompactedResults": 2,
                    "microCompactedSavedChars": 450,
                },
                {
                    "requestBytes": 1800,
                    "estimatedTokens": 450,
                },
            ]
            adapter = _WireMetricsNativeAdapter(turns, wire_metrics_list=wire_metrics, emit_delay=0.01)

            out = await agent.run_turn(
                session_id=sid,
                user_text="创建 created.txt",
                mode="agent",
                allow_studio=False,
                tool_mode="native",
                provider_adapter=adapter,
            )

            self.assertTrue(out["ok"], out)
            metrics = out["workflow"]["metrics"]
            self.assertIsNotNone(metrics.get("ttftSec"))
            self.assertGreaterEqual(metrics["ttftSec"], 0.0)

            tel = metrics["turnTelemetry"]
            self.assertIsNotNone(tel["eventsMs"].get("firstTransportChunk"))
            self.assertIsNotNone(tel.get("firstUserVisibleMs"))
            self.assertEqual(tel["usage"].get("cacheWriteTokens"), 10)
            self.assertEqual(tel["tokenSavings"].get("microCompactedResults"), 2)
            self.assertEqual(tel["tokenSavings"].get("microCompactedSavedChars"), 450)

            milestones = metrics["milestones"]
            self.assertIsNotNone(milestones.get("firstUserVisibleSec"))

            eff = metrics["efficiencyProfile"]
            self.assertIsNotNone(eff.get("firstUserVisibleSec"))
            self.assertIsNotNone(eff.get("firstWriteSec"))

            pp = metrics["promptProfile"]
            self.assertEqual(pp["steps"], 2)
            self.assertEqual(pp["avgPromptChars"], 1500)
            self.assertEqual(pp["maxPromptChars"], 1800)
            self.assertEqual(pp["lastBreakdown"].get("requestBytes"), 1800)

    async def test_native_read_cache_hits_and_invalidates_on_write_and_respects_gates(self):
        with tempfile.TemporaryDirectory() as td:
            agent, _, _, pid, _, sid, _, root, _ = _make_agent(Path(td))
            (root / "notes.txt").write_text("alpha", encoding="utf-8")
            bridge = ToolBridge(max_parallel_reads=4)
            read_cache = {}
            tel = TurnTelemetry(turn_id="t_cache", project_id=pid, enabled=True)
            ctx = {
                "projectId": pid,
                "sessionId": sid,
                "runId": "r_cache",
                "mode": "agent",
                "scopeEpoch": "1",
                "root": root,
                "projectRoot": str(root),
                "context_ok": lambda: True,
                "dataDir": Path(td) / "data",
                "allowStudio": False,
            }

            exec_count = 0
            orig_exec = transactions.execute

            async def _counting_exec(*args, **kwargs):
                nonlocal exec_count
                dec = args[2]
                if dec.tool == "project.read":
                    exec_count += 1
                return await orig_exec(*args, **kwargs)

            with patch.object(transactions, "execute", new=_counting_exec):
                # 1. Miss on first read
                c1 = ToolCallEnvelope("c1", "c1", "project.read", {"path": "notes.txt"}, pid, sid, "1")
                r1, h1, _ = await native_loop._execute_native_batch_with_cache(
                    bridge, read_cache, agent, ctx, [c1], step=1, cancel_event=None, turn_tel=tel
                )
                self.assertTrue(r1[0].ok)
                self.assertEqual(h1, [False])
                self.assertEqual(exec_count, 1)

                # 2. Hit on second read with new call_id
                c2 = ToolCallEnvelope("c2", "c2", "project.read", {"path": "notes.txt"}, pid, sid, "1")
                r2, h2, _ = await native_loop._execute_native_batch_with_cache(
                    bridge, read_cache, agent, ctx, [c2], step=2, cancel_event=None, turn_tel=tel
                )
                self.assertTrue(r2[0].ok)
                self.assertEqual(h2, [True])
                self.assertEqual(exec_count, 1)
                self.assertEqual(tel.cache_stats["hits"], 1)
                self.assertEqual(tel.cache_stats["misses"], 1)

                # 3. Duplicate call_id must be rejected by ToolBridge, never served from cache
                c_dup = ToolCallEnvelope("c2", "c2", "project.read", {"path": "notes.txt"}, pid, sid, "1")
                r_dup, h_dup, _ = await native_loop._execute_native_batch_with_cache(
                    bridge, read_cache, agent, ctx, [c_dup], step=3, cancel_event=None, turn_tel=tel
                )
                self.assertFalse(r_dup[0].ok)
                self.assertEqual(r_dup[0].data.get("code"), "DUPLICATE_CALL_ID")
                self.assertEqual(h_dup, [False])

                # 4. Wrong scope epoch must be rejected by ToolBridge, never served from cache
                c_bad_scope = ToolCallEnvelope("c3", "c3", "project.read", {"path": "notes.txt"}, pid, sid, "999")
                r_bad, h_bad, _ = await native_loop._execute_native_batch_with_cache(
                    bridge, read_cache, agent, ctx, [c_bad_scope], step=4, cancel_event=None, turn_tel=tel
                )
                self.assertFalse(r_bad[0].ok)
                self.assertEqual(r_bad[0].error_code, "TOOL_SCOPE_DENIED")
                self.assertEqual(h_bad, [False])

                # 5. Write clears cache; subsequent read misses and re-executes
                c_write = ToolCallEnvelope(
                    "c4", "c4", "project.create", {"path": "extra.txt", "content": "hi"}, pid, sid, "1"
                )
                c_read_after = ToolCallEnvelope("c5", "c5", "project.read", {"path": "notes.txt"}, pid, sid, "1")
                rw, hw, _ = await native_loop._execute_native_batch_with_cache(
                    bridge, read_cache, agent, ctx, [c_write, c_read_after], step=5, cancel_event=None, turn_tel=tel
                )
                self.assertTrue(rw[0].ok)
                self.assertTrue(rw[1].ok)
                self.assertEqual(hw, [False, False])
                self.assertEqual(exec_count, 2)

    async def test_native_web_build_and_verify_milestones_and_cancel_stage_ms(self):
        with tempfile.TemporaryDirectory() as td:
            agent, _, _, pid, _, sid, _, root, _ = _make_agent(Path(td))
            fake_build = ToolResultEnvelope("cb", True, True, False, "completed", "built", data={"entry": "index.html"})
            fake_verify = ToolResultEnvelope("cv", True, True, False, "completed", "verified", data={"entry": "index.html"})

            async def _fake_batch(bridge, read_cache, ag, cx, calls, **kw):
                out_envs = []
                for c in calls:
                    if c.name == "web.build":
                        out_envs.append(fake_build)
                    elif c.name == "web.verify":
                        out_envs.append(fake_verify)
                return out_envs, [False] * len(out_envs), [(0.0, 0.0)] * len(out_envs)

            turns = [
                [
                    {"type": "tool_call", "callId": "cb", "name": "web__build", "args": {}},
                    {"type": "tool_call", "callId": "cv", "name": "web__verify", "args": {}},
                    {"type": "completed"},
                ],
                [
                    {"type": "text", "text": "构建并验证完成。"},
                    {"type": "completed"},
                ],
            ]
            adapter = _ScriptedNativeAdapter(turns)
            with patch.object(native_loop, "_execute_native_batch_with_cache", new=_fake_batch), \
                 patch.object(native_loop.native_tool_schema, "build_catalog_tool_definitions", return_value=[
                     {"name": "web__build", "description": "b", "inputSchema": {"type": "object", "properties": {}}},
                     {"name": "web__verify", "description": "v", "inputSchema": {"type": "object", "properties": {}}},
                 ]), \
                 patch.object(native_loop.native_tool_schema, "build_name_reverse_map", return_value={
                     "web__build": "web.build", "web__verify": "web.verify",
                 }):
                out = await agent.run_turn(
                    session_id=sid,
                    user_text="构建并验证",
                    mode="agent",
                    allow_studio=False,
                    tool_mode="native",
                    provider_adapter=adapter,
                )

            eff = out["workflow"]["metrics"]["efficiencyProfile"]
            self.assertIsNotNone(eff.get("firstBuildSec"))
            self.assertIsNotNone(eff.get("firstInteractionVerifiedSec"))

            # Cancel timing test
            cancel_ev = asyncio.Event()
            cancel_ev.set()
            cancel_adapter = _ScriptedNativeAdapter([[{"type": "text", "text": "never"}]])
            c_out = await agent.run_turn(
                session_id=sid,
                user_text="立即取消",
                mode="agent",
                allow_studio=False,
                tool_mode="native",
                provider_adapter=cancel_adapter,
                cancel_event=cancel_ev,
            )
            self.assertEqual(c_out["status"], "cancelled")
            stage_ms = c_out["workflow"]["metrics"]["turnTelemetry"]["stageMs"]
            self.assertIsNotNone(stage_ms.get("cancelToStoppedMs"))
            self.assertGreaterEqual(stage_ms["cancelToStoppedMs"], 0.0)


class LoopAndDeliveryClosureTests(unittest.IsolatedAsyncioTestCase):
    async def test_compat_loop_first_user_visible_sec_and_truncation_savings(self):
        with tempfile.TemporaryDirectory() as td:
            agent, _, _, pid, _, sid, _, root, _ = _make_agent(Path(td))
            for kind, msg in (
                ("finish", "回答完成。"),
                ("clarify", "请问你要修改哪个文件？"),
                ("propose", "建议先备份再修改。"),
            ):
                with self.subTest(kind=kind):
                    async def _ask(*args, **kwargs):
                        return {"text": json.dumps({"kind": kind, "message": msg}, ensure_ascii=False)}

                    with patch.object(Provider, "ask", new=_ask):
                        res = await agent.run_turn(session_id=sid, user_text=f"测试 {kind}", allow_studio=False)
                    metrics = res["workflow"]["metrics"]
                    self.assertIsNotNone(metrics["milestones"].get("firstUserVisibleSec"))
                    self.assertIsNotNone(metrics["efficiencyProfile"].get("firstUserVisibleSec"))

            # Truncation savings helper
            tel = TurnTelemetry(turn_id="t_trunc", project_id=pid, enabled=True)
            recorded = []
            tel.record_token_savings = lambda **kw: recorded.append(kw)
            with patch.object(loop, "summarize", return_value={"ok": True, "truncated": True, "omittedChars": 1234}):
                projected = loop._summarize_with_tel({"ok": True, "content": "x" * 2000}, tel)
            self.assertTrue(projected["truncated"])
            self.assertEqual(recorded, [{"truncated_tool_results": 1, "truncated_omitted_chars": 1234}])

    async def test_delivery_passes_extended_fields_to_usage_ledger(self):
        with tempfile.TemporaryDirectory() as td:
            agent, _, _, pid, _, sid, _, root, _ = _make_agent(Path(td))
            captured = {}

            def _record_turn(
                metrics,
                *,
                session_id="",
                project_id="",
                run_id="",
                status="",
                protocol="",
                tool_mode="",
                tool_calls=0,
                retries=0,
                error_code="",
                policy_version=1,
            ):
                captured.update(
                    session_id=session_id,
                    project_id=project_id,
                    run_id=run_id,
                    status=status,
                    protocol=protocol,
                    tool_mode=tool_mode,
                    tool_calls=tool_calls,
                    retries=retries,
                    error_code=error_code,
                    policy_version=policy_version,
                )
                return {}

            agent.usage_ledger = SimpleNamespace(record_turn=_record_turn)
            adapter = _ScriptedNativeAdapter([
                [{"type": "text", "text": "完成"}, {"type": "completed"}]
            ])
            res = await agent.run_turn(
                session_id=sid,
                user_text="测试账本字段",
                mode="agent",
                allow_studio=False,
                tool_mode="native",
                provider_adapter=adapter,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(captured["session_id"], sid)
            self.assertEqual(captured["project_id"], pid)
            self.assertEqual(captured["run_id"], res["runId"])
            self.assertEqual(captured["status"], "ok")
            self.assertEqual(captured["tool_mode"], "native")
            self.assertEqual(captured["retries"], 0)
            self.assertEqual(captured["error_code"], "")
            self.assertGreaterEqual(captured["policy_version"], 1)


class UsageLedgerApiTests(unittest.TestCase):
    def test_usage_ledger_endpoint_passes_project_and_session_filters(self):
        with tempfile.TemporaryDirectory() as td:
            _, cfg, db, _, _, _, _, _, _ = _make_agent(Path(td))
            calls = {"summarize": [], "list_recent": []}

            def _summarize(limit=100, project_id="", session_id=""):
                calls["summarize"].append((limit, project_id, session_id))
                return {"turnCount": 1, "projectId": project_id, "sessionId": session_id}

            def _list_recent(limit=50, project_id="", session_id=""):
                calls["list_recent"].append((limit, project_id, session_id))
                return [{"projectId": project_id, "sessionId": session_id}]

            app = create_app(config_store=cfg, db=db)
            client = TestClient(app)
            with patch("gas.agent.telemetry.AgentUsageLedger.summarize", side_effect=_summarize), \
                 patch("gas.agent.telemetry.AgentUsageLedger.list_recent", side_effect=_list_recent):
                resp = client.get("/api/agent/usage-ledger?limit=25&project_id=proj_1&session_id=sess_2")
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertTrue(body["ok"])
            self.assertEqual(calls["summarize"], [(100, "proj_1", "sess_2")])
            self.assertEqual(calls["list_recent"], [(25, "proj_1", "sess_2")])
            self.assertEqual(body["summary"]["projectId"], "proj_1")
            self.assertEqual(body["recent"][0]["sessionId"], "sess_2")


if __name__ == "__main__":
    unittest.main()
