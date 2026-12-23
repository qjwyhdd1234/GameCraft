"""Batch 0 + Batch 1 + Minimal Timing regression tests for recoverable saved drafts."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from gas.agent.basic_models import save_model
from gas.agent.creator_workbench_tools import AssetWorkbenchManager, workbench_service
from gas.agent.orchestrator import AgentOrchestrator
from gas.agent.runtime import editors
from gas.agent.runtime.journal import Journal
from gas.agent.runtime.providers import Provider
from gas.app import create_app
from gas.config import ConfigStore, get_local_auth_token
from gas.db import StudioDB


_SAMPLE_PARTS = [
    {
        "name": "Body",
        "shape": "block",
        "pos": [0.0, 1.0, 0.0],
        "size": [2.0, 2.0, 2.0],
        "color": "#c84b31",
    },
    {
        "name": "Roof",
        "shape": "cone",
        "pos": [0.0, 2.75, 0.0],
        "size": [2.4, 1.5, 2.4],
        "color": "#346751",
    },
]


class _FakeControlPlane:
    def __init__(
        self,
        project_id: str,
        session_id: str,
        *,
        fail_bind: bool = False,
        fail_post_bind_snapshot: bool = False,
    ) -> None:
        self.project_id = project_id
        self.session_id = session_id
        self.fail_bind = fail_bind
        self.fail_post_bind_snapshot = fail_post_bind_snapshot
        self.ui_state = {"connected": True}
        self.parts = list(_SAMPLE_PARTS)
        self.title = "红色尖顶屋"
        self.revision = "rev_frame_1"
        self.draft_id = None
        self.version_id = None
        self.bound_once = False

    async def dispatch_command(
        self,
        action: str,
        payload: dict,
        *,
        source: str = "editor_agent",
        wait_ack: bool = True,
        timeout: float = 6.0,
    ) -> dict:
        if action == "agent.stage_snapshot":
            if self.bound_once and self.fail_post_bind_snapshot:
                return {"ok": False, "result": {"ok": False, "error": "snapshot readback timed out after bind"}}
            return {
                "ok": True,
                "result": {
                    "ok": True,
                    "editor": "workbench",
                    "project": self.project_id,
                    "session": self.session_id,
                    "title": self.title,
                    "revision": self.revision,
                    "parts": self.parts,
                    "dirty": False,
                    "draftId": self.draft_id,
                    "versionId": self.version_id,
                },
            }
        if action == "agent.bind_draft":
            if self.fail_bind:
                return {"ok": False, "result": {"ok": False, "error": "画布 WebSocket 已断开"}}
            self.bound_once = True
            self.draft_id = payload["draftId"]
            self.version_id = payload["versionId"]
            self.revision = "rev_bound_1"
            return {"ok": True, "result": {"ok": True, "revision": self.revision}}
        raise AssertionError(f"unexpected ui command: {action}")


class RuntimeDeliveryRecoveryTest(unittest.IsolatedAsyncioTestCase):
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
        self.pid_b = self.cfg.add_project(str(self.root_b))["activeProjectId"]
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
        self.ask_mock = AsyncMock(side_effect=AssertionError("unexpected Provider.ask"))
        self.enterContext(patch.object(Provider, "ask", new=self.ask_mock))

    def _script_provider(self, items: list) -> None:
        queue = list(items)

        async def _respond(system: str, prompt: str, images=()):
            if not queue:
                raise AssertionError("unexpected extra Provider.ask call")
            item = queue.pop(0)
            if isinstance(item, BaseException):
                raise item
            return {"text": json.dumps(item, ensure_ascii=False), "reported_model": "gpt-test"}

        self.ask_mock.side_effect = _respond

    def _make_emit(self, *, visible: bool | None = None):
        emitted: list[dict] = []

        async def _emit(ev: dict):
            emitted.append(ev)
            if ev.get("type") == "model_frame":
                ack = {
                    "ok": True,
                    "runId": ev["runId"],
                    "turnId": ev["turnId"],
                    "step": ev["step"],
                    "seq": ev["seq"],
                    "draftId": ev["draftId"],
                    "revision": "rev_frame_0" if ev["step"] == 0 else "rev_frame_1",
                }
                if visible is not None and ev["step"] >= 1:
                    ack["visible"] = visible
                return ack
            return None

        return emitted, _emit

    # --- Batch 0: Real draft endpoint vs wrong URL regression ---

    def test_batch0_real_draft_endpoint_returns_200_and_wrong_url_returns_404(self) -> None:
        manager = workbench_service(AssetWorkbenchManager, self.data)
        saved = save_model("红色尖顶屋", _SAMPLE_PARTS, {"projectId": self.pid}, manager=manager)
        draft_id = saved["draftId"]

        app = create_app()
        client = TestClient(app)
        headers = {"X-GameCraft-Token": get_local_auth_token()}

        ok_resp = client.get(f"/api/workbench/assets/{draft_id}/draft", headers=headers)
        self.assertEqual(ok_resp.status_code, 200)
        body = ok_resp.json()
        self.assertTrue(body["ok"])
        draft_obj = body["draft"]
        self.assertEqual(draft_obj["draftId"], draft_id)
        self.assertEqual(draft_obj["versionId"], saved["versionId"])
        self.assertEqual(len(draft_obj["parts"]), len(_SAMPLE_PARTS))

        wrong_resp = client.get(f"/api/workbench/drafts/{draft_id}", headers=headers)
        self.assertEqual(wrong_resp.status_code, 404)

    # --- Batch 1: Normal / Bind-Fail / Snapshot-Fail / Replay / Restart / Zero-Model Recovery ---

    async def test_batch1_normal_success_four_states_and_milestones(self) -> None:
        ctrl = _FakeControlPlane(self.pid, self.sid)
        self.agent.control_plane = ctrl
        _, emit = self._make_emit(visible=True)
        self._script_provider(
            [
                {
                    "kind": "call",
                    "tool": "model.create",
                    "args": {"title": "红色尖顶屋", "parts": _SAMPLE_PARTS},
                    "message": "已创建红色尖顶屋并绑定画布。",
                    "final": True,
                }
            ]
        )

        res = await self.agent.run_turn(
            session_id=self.sid,
            user_text="帮我做一个红色尖顶屋",
            emit=emit,
            request_id="req_normal_1",
            model_frames=True,
            allow_studio=False,
        )

        deliv = res.get("deliverable")
        self.assertIsNotNone(deliv, f"expected deliverable in result: {res}")
        receipt = res["operationReceipt"]
        self.assertEqual(deliv["status"], "ready")
        self.assertTrue(deliv["draftSaved"])
        self.assertTrue(deliv["previewBound"])
        self.assertTrue(deliv["canvasVisible"])
        self.assertFalse(deliv["placedInStudio"])
        self.assertTrue(deliv["recoveryAvailable"])
        self.assertIsNone(deliv["bindError"])
        self.assertEqual(deliv["projectId"], self.pid)
        self.assertEqual(receipt["draftSaved"], True)
        self.assertEqual(receipt["previewBound"], True)
        self.assertEqual(receipt["canvasVisible"], True)
        self.assertEqual(receipt["placedInStudio"], False)

        msg_obj = res.get("assistantMessage") or res.get("systemMessage")
        metrics = msg_obj["meta"]["metrics"]
        ms = metrics["milestones"]
        self.assertEqual(ms["requestId"], "req_normal_1")
        self.assertEqual(ms["runId"], res["runId"])
        self.assertEqual(ms["seq"], 1)
        self.assertIsInstance(ms["acceptedAtMs"], int)
        self.assertIsNotNone(ms["firstPreviewAckSec"])
        self.assertEqual(metrics["firstPreviewSec"], ms["firstPreviewAckSec"])
        self.assertIsNotNone(ms["firstVisibleSec"])
        self.assertIsNotNone(ms["savedAtSec"])
        self.assertIsNotNone(ms["deliveredAtSec"])

    async def test_batch1_bind_draft_failure_preserves_recoverable_draft_replay_and_restart(self) -> None:
        ctrl = _FakeControlPlane(self.pid, self.sid, fail_bind=True)
        self.agent.control_plane = ctrl
        _, emit = self._make_emit(visible=None)
        self._script_provider(
            [
                {
                    "kind": "call",
                    "tool": "model.create",
                    "args": {"title": "红色尖顶屋", "parts": _SAMPLE_PARTS},
                    "message": "模型已生成。",
                    "final": True,
                },
                {
                    "kind": "finish",
                    "message": "红色尖顶屋已保存到本地草稿，你可以稍后在画布重新打开。",
                },
            ]
        )

        res = await self.agent.run_turn(
            session_id=self.sid,
            user_text="帮我做一个红色尖顶屋",
            emit=emit,
            request_id="req_bind_fail_1",
            model_frames=True,
            allow_studio=False,
        )

        deliv = res.get("deliverable")
        self.assertIsNotNone(deliv, f"expected deliverable in result: {res}")
        receipt = res["operationReceipt"]
        self.assertEqual(deliv["status"], "saved_unbound")
        self.assertTrue(deliv["draftSaved"])
        self.assertFalse(deliv["previewBound"])
        self.assertIsNone(deliv["canvasVisible"])
        self.assertFalse(deliv["placedInStudio"])
        self.assertTrue(deliv["recoveryAvailable"])
        self.assertIn("画布 WebSocket 已断开", deliv["bindError"] or "")
        draft_id = deliv["draftId"]
        version_id = deliv["draftVersionId"]
        self.assertTrue(draft_id)
        self.assertTrue(version_id)

        self.assertTrue(receipt["draftSaved"])
        self.assertFalse(receipt["previewBound"])
        self.assertFalse(receipt["undoable"])
        self.assertIn("草稿已保存，画布连接失败", receipt["hostSummary"])

        # Timing milestones: firstPreviewAckSec recorded from step>=1, firstVisibleSec stays None
        msg_obj = res.get("assistantMessage") or res.get("systemMessage")
        metrics = msg_obj["meta"]["metrics"]
        ms = metrics["milestones"]
        self.assertIsNotNone(ms["firstPreviewAckSec"])
        self.assertEqual(metrics["firstPreviewSec"], ms["firstPreviewAckSec"])
        self.assertIsNone(ms["firstVisibleSec"])
        self.assertIsNotNone(ms["savedAtSec"])

        # Restart recovery: fresh Journal instance reads persisted operation result & linkage
        fresh_journal = Journal(StudioDB(self.data / "db.sqlite"))
        ops = fresh_journal.writes(res["runId"])
        self.assertTrue(ops)
        raw_op_res = ops[0]["result"]
        op_res = json.loads(raw_op_res) if isinstance(raw_op_res, str) else raw_op_res
        self.assertEqual(op_res["draftId"], draft_id)
        self.assertEqual(op_res["draftVersionId"], version_id)
        self.assertEqual(op_res["projectId"], self.pid)
        self.assertTrue(op_res["draftSaved"])
        self.assertFalse(op_res["previewBound"])
        self.assertTrue(op_res["recoveryAvailable"])

        # Idempotent replay: keeps deliverable with replayed=True & autoOpen=False, zero extra LLM calls
        calls_before_replay = self.ask_mock.call_count
        replay = await self.agent.run_turn(
            session_id=self.sid,
            user_text="帮我做一个红色尖顶屋",
            emit=emit,
            request_id="req_bind_fail_1",
            model_frames=True,
            allow_studio=False,
        )
        self.assertEqual(self.ask_mock.call_count, calls_before_replay)
        self.assertIsNotNone(replay["deliverable"])
        self.assertEqual(replay["deliverable"]["draftId"], draft_id)
        self.assertTrue(replay["deliverable"]["replayed"])
        self.assertFalse(replay["deliverable"]["autoOpen"])

        # Zero-model, zero-new-draft recovery via real draft endpoint
        manager = workbench_service(AssetWorkbenchManager, self.data)
        draft_count_before = len(manager.list_drafts())
        app = create_app()
        client = TestClient(app)
        resp = client.get(
            f"/api/workbench/assets/{draft_id}/draft",
            headers={"X-GameCraft-Token": get_local_auth_token()},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["draft"]["versionId"], version_id)
        self.assertEqual(len(manager.list_drafts()), draft_count_before)
        self.assertEqual(self.ask_mock.call_count, calls_before_replay)

    async def test_batch1_post_bind_snapshot_failure_preserves_saved_draft_data(self) -> None:
        ctrl = _FakeControlPlane(self.pid, self.sid, fail_post_bind_snapshot=True)
        _, emit = self._make_emit(visible=None)
        ctx = {
            "dataDir": self.data,
            "projectId": self.pid,
            "sessionId": self.sid,
            "runId": "run_snap_fail",
            "turnId": "run_snap_fail",
            "callId": "call_snap_fail",
            "operationId": "op_snap_fail",
            "taskId": "task_snap_fail",
            "control": ctrl,
            "emit": emit,
            "modelFrames": True,
            "context_ok": lambda: True,
        }
        out = await editors.invoke(
            self.agent,
            "model.create",
            {"title": "红色尖顶屋", "parts": _SAMPLE_PARTS},
            ctx,
        )
        self.assertFalse(out["ok"])
        self.assertEqual(out["status"], "partial")
        self.assertTrue(out["draftSaved"])
        self.assertFalse(out["previewBound"])
        self.assertTrue(out["recoveryAvailable"])
        self.assertTrue(out["data"].get("draftId"))
        self.assertTrue(out["data"].get("draftVersionId"))
        self.assertIn("草稿已保存，画布连接失败", out["summary"])

    async def test_batch1_model_patch_binds_version_checks_drift_and_project_match(self) -> None:
        manager = workbench_service(AssetWorkbenchManager, self.data)
        saved = save_model("红色尖顶屋", _SAMPLE_PARTS, {"projectId": self.pid}, manager=manager)
        draft_id = saved["draftId"]
        v1 = saved["versionId"]

        # Cross-project edit must be rejected
        ctx_other = {
            "dataDir": self.data,
            "projectId": self.pid_b,
            "sessionId": self.sid,
            "runId": "run_cross_proj",
            "callId": "call_cross",
            "emit": AsyncMock(),
            "context_ok": lambda: True,
        }
        cross = await editors.invoke(
            self.agent,
            "model.patch",
            {
                "draftId": draft_id,
                "versionId": v1,
                "edits": [{"index": 0, "name": "Body", "color": "#112233"}],
            },
            ctx_other,
        )
        self.assertFalse(cross["ok"])
        self.assertIn("不属于当前工程", cross["summary"])

        # Version drift must be rejected
        ctx_drift = {
            "dataDir": self.data,
            "projectId": self.pid,
            "sessionId": self.sid,
            "runId": "run_drift",
            "callId": "call_drift",
            "emit": AsyncMock(),
            "context_ok": lambda: True,
        }
        drift = await editors.invoke(
            self.agent,
            "model.patch",
            {
                "draftId": draft_id,
                "versionId": "stale_version_id",
                "edits": [{"index": 0, "name": "Body", "color": "#112233"}],
            },
            ctx_drift,
        )
        self.assertFalse(drift["ok"])
        self.assertIn("版本", drift["summary"])

        # Valid patch saves updated draft while preserving prior draft in store
        ctx_ok = {
            "dataDir": self.data,
            "projectId": self.pid,
            "sessionId": self.sid,
            "runId": "run_patch_ok",
            "callId": "call_patch_ok",
            "emit": AsyncMock(),
            "context_ok": lambda: True,
        }
        patched = await editors.invoke(
            self.agent,
            "model.patch",
            {
                "draftId": draft_id,
                "versionId": v1,
                "edits": [{"index": 0, "name": "Body", "color": "#112233"}],
            },
            ctx_ok,
        )
        self.assertTrue(patched["ok"])
        self.assertTrue(patched["draftSaved"])
        self.assertNotEqual(patched["draftVersionId"], v1)
        # Prior draft record remains accessible in store
        self.assertIsNotNone(manager.get_draft(draft_id))

    async def test_timing_step0_excluded_and_non_preview_turn_has_null_first_preview(self) -> None:
        self._script_provider(
            [
                {
                    "kind": "finish",
                    "message": "纯文本回复，没有预览帧。",
                }
            ]
        )
        _, emit = self._make_emit()
        res = await self.agent.run_turn(
            session_id=self.sid,
            user_text="你好",
            emit=emit,
            request_id="req_no_preview",
        )
        msg_obj = res.get("assistantMessage") or res.get("systemMessage")
        metrics = msg_obj["meta"]["metrics"]
        self.assertIsNone(metrics["firstPreviewSec"])
        self.assertIsNone(metrics["milestones"]["firstPreviewAckSec"])
        self.assertIsNone(metrics["milestones"]["firstVisibleSec"])
        self.assertIsNotNone(metrics["milestones"]["deliveredAtSec"])


if __name__ == "__main__":
    unittest.main()
