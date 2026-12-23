"""Audit v0.10.8 regression tests for P0-01 (OperationReceipt) & P1-04 (resumable confirmations)."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from fastapi.testclient import TestClient

from gas.app import create_app
from gas.config import ConfigStore, get_local_auth_token
from gas.db import StudioDB
from gas.engines.intent_resolution import (
    PendingOperationStore,
    build_operation_receipt,
    can_undo_receipt,
    resolve_intent,
)


class _DummyCards:
    def __init__(self, preserve: list[str], updated_at: str = "v1") -> None:
        self.preserve = list(preserve)
        self.updated_at = updated_at

    def get_card(self, project_id: str) -> dict[str, Any]:
        return {
            "projectId": project_id,
            "mustPreserve": list(self.preserve),
            "updatedAt": self.updated_at,
        }


class _DummyM4Builder:
    def __init__(self, preserve: list[str], updated_at: str = "v1") -> None:
        self.cards = _DummyCards(preserve, updated_at=updated_at)


class _DummyMapEditor:
    def __init__(self, locked: dict[str, Any] | None = None, revision: str = "r1") -> None:
        self.locked = dict(locked or {})
        self.revision = revision

    def snapshot_state(self) -> dict[str, Any]:
        return {"lockedObjects": dict(self.locked), "revision": self.revision}


class TestOperationReceiptUnit(unittest.TestCase):
    def test_undo_handle_only_emitted_for_committed_mutated_turns(self) -> None:
        ok_rec = build_operation_receipt(
            project_id="proj_a",
            session_id="sess_1",
            status="committed",
            mutated=True,
            checkpoint_id="cp_turn_1",
        )
        self.assertTrue(can_undo_receipt(ok_rec))
        self.assertEqual(ok_rec["checkpointId"], "cp_turn_1")
        self.assertTrue(str(ok_rec["undoToken"]).startswith("undo:"))
        self.assertEqual(ok_rec["undoKind"], "checkpoint")

        for bad_status in ("executing", "awaiting_confirmation", "needs_clarification", "cancelled", "failed", "no_op"):
            rec = build_operation_receipt(
                project_id="proj_a",
                session_id="sess_1",
                status=bad_status,
                mutated=True,  # even if caller mistakenly passes mutated=True
                checkpoint_id="cp_should_be_stripped",
                undo_token="undo_should_be_stripped",
            )
            self.assertFalse(can_undo_receipt(rec), f"{bad_status} must never be undoable")
            self.assertFalse(rec["mutated"])
            self.assertIsNone(rec["checkpointId"])
            self.assertIsNone(rec["undoToken"])

        noop_rec = build_operation_receipt(
            project_id="proj_a",
            session_id="sess_1",
            status="committed",
            mutated=False,
            checkpoint_id="cp_prev",
        )
        self.assertFalse(can_undo_receipt(noop_rec))
        self.assertIsNone(noop_rec["checkpointId"])
        self.assertIsNone(noop_rec["undoToken"])


class TestPendingOperationStoreUnit(unittest.TestCase):
    def test_persistence_single_use_ttl_project_and_fingerprint_guards(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "pending.json"
            store = PendingOperationStore(path, ttl_sec=60.0)
            ir = resolve_intent("把红枫删掉", must_preserve=["红枫"])
            plan = store.create(
                project_id="proj_a",
                session_id="sess_1",
                strategy=ir["strategy"],
                original_message="把红枫删掉",
                intent_resolution=ir,
                pick_ids=["pick_1"],
                focused_part_paths=["Maple/Canopy"],
                mentioned_files=["src/forest.luau"],
                must_preserve=["红枫"],
                locked_objects=[],
                target_version="v1",
                now=100.0,
            )
            pid = plan["pendingOperationId"]

            # Reload from disk
            reloaded = PendingOperationStore(path, ttl_sec=60.0)
            self.assertIsNotNone(reloaded.get(pid))

            # Cross-project rejected
            got, err, _ = reloaded.consume(pid, decision="confirm", project_id="proj_b", session_id="sess_1", now=101.0)
            self.assertIsNone(got)
            self.assertEqual(err, "confirmation_project_mismatch")

            # Cross-session rejected
            got, err, _ = reloaded.consume(pid, decision="confirm", project_id="proj_a", session_id="sess_other", now=101.0)
            self.assertIsNone(got)
            self.assertEqual(err, "confirmation_session_mismatch")

            # Stale target version rejected
            got, err, _ = reloaded.consume(
                pid,
                decision="confirm",
                project_id="proj_a",
                session_id="sess_1",
                current_must_preserve=["红枫"],
                current_locked_objects=[],
                current_target_version="v2",
                now=101.0,
            )
            self.assertIsNone(got)
            self.assertEqual(err, "confirmation_stale_target_changed")

            # Expired plan rejected
            got, err, _ = reloaded.consume(
                pid,
                decision="confirm",
                project_id="proj_a",
                session_id="sess_1",
                current_must_preserve=["红枫"],
                current_locked_objects=[],
                current_target_version="v1",
                now=200.0,
            )
            self.assertIsNone(got)
            self.assertEqual(err, "confirmation_expired")

            # Fresh plan: consume once succeeds, replay fails
            plan2 = reloaded.create(
                project_id="proj_a",
                session_id="sess_1",
                strategy=ir["strategy"],
                original_message="把红枫删掉",
                intent_resolution=ir,
                must_preserve=["红枫"],
                target_version="v1",
                now=300.0,
            )
            pid2 = plan2["pendingOperationId"]
            got, err, _ = reloaded.consume(
                pid2,
                decision="confirm",
                project_id="proj_a",
                session_id="sess_1",
                current_must_preserve=["红枫"],
                current_target_version="v1",
                now=305.0,
            )
            self.assertIsNone(err)
            assert got is not None
            self.assertEqual(got["originalMessage"], "把红枫删掉")

            replay, replay_err, _ = reloaded.consume(
                pid2,
                decision="confirm",
                project_id="proj_a",
                session_id="sess_1",
                current_must_preserve=["红枫"],
                current_target_version="v1",
                now=306.0,
            )
            self.assertIsNone(replay)
            self.assertEqual(replay_err, "confirmation_already_used")


class TestChatTurnAndWsConfirmationFlow(unittest.TestCase):
    def _make_client_with_mocks(self, td: str, *, must_preserve: list[str]):
        root_a = Path(td) / "proj_a"
        root_b = Path(td) / "proj_b"
        root_a.mkdir(parents=True, exist_ok=True)
        root_b.mkdir(parents=True, exist_ok=True)
        cfg = ConfigStore(Path(td) / "config.json")
        cfg.save(
            {
                "activeProjectId": "proj_a",
                "projects": [
                    {"id": "proj_a", "name": "A", "root": str(root_a), "kind": "roblox"},
                    {"id": "proj_b", "name": "B", "root": str(root_b), "kind": "roblox"},
                ],
                "engine": {"provider": "cli_agy", "model": "", "effort": "high"},
                "ui": {"theme": "dark", "splitRatio": 0.34},
            }
        )
        db = StudioDB(Path(td) / "studio.db")
        sess = db.create_session("proj_a", "Test Session", "cli_agy")
        calls: list[dict[str, Any]] = []

        async def _fake_run_turn(**kwargs: Any) -> dict[str, Any]:
            calls.append(dict(kwargs))
            is_qa = "介绍" in str(kwargs.get("user_text") or "")
            missing_rec = "MISSING_RECEIPT_TEST" in str(kwargs.get("user_text") or "")
            tool_events = (
                [{"tool": "read_file", "ok": True, "summary": "read"}]
                if is_qa
                else [
                    {"tool": "checkpoint", "ok": True, "checkpoint_id": f"cp_turn_{len(calls)}"},
                    {"tool": "studio_exec", "ok": True, "summary": "applied"},
                ]
            )
            assistant_msg = {
                "id": f"msg_{len(calls)}",
                "session_id": kwargs["session_id"],
                "role": "assistant",
                "content": "done",
                "tool_events": tool_events,
                "pick_ids": [],
                "created_at": "2026-12-22T00:00:00Z",
            }
            wf = {"checkpoint": None if is_qa else {"id": f"cp_turn_{len(calls)}"}}
            extra_receipt = {} if missing_rec else {
                "operationReceipt": build_operation_receipt(
                    project_id="proj_a",
                    session_id=kwargs["session_id"],
                    status="committed" if not is_qa else "completed",
                    mutated=not is_qa,
                    checkpoint_id=None if is_qa else f"cp_turn_{len(calls)}",
                    undo_kind="none" if is_qa else "checkpoint",
                )
            }
            emit = kwargs.get("emit")
            if emit is not None:
                await emit({
                    "type": "done",
                    "message": assistant_msg,
                    "snapshot": None,
                    "workflow": wf,
                    **extra_receipt,
                })
            return {
                "assistantMessage": assistant_msg,
                "message": assistant_msg,
                "snapshot": None,
                "workflow": wf,
                **extra_receipt,
            }

        from unittest.mock import patch

        dummy_m4 = _DummyM4Builder(must_preserve)
        dummy_me = _DummyMapEditor()

        class _FakeOrch:
            def __init__(self, *_a: Any, **_kw: Any) -> None:
                self.steer_broker = MagicMock()
                self.steer_broker.has_pending.return_value = False
                self.steer_broker.clear.return_value = None
                self.worker_manager = None
                self.desktop_uia = None
                self.checkpoints = MagicMock()

            async def run_turn(self, **kwargs: Any) -> dict[str, Any]:
                return await _fake_run_turn(**kwargs)

        with patch("gas.app.AgentOrchestrator", _FakeOrch):
            app = create_app(config_store=cfg, db=db, studio_bridge=MagicMock())
            # Inject mock m4_builder & map_editor into the app's voice_adapter
            va = None
            for obj in (app.state,):
                va = getattr(obj, "voice_adapter", None)
            if va is None:
                # Extract from a route closure referencing voice_adapter
                for r in app.routes:
                    ep = getattr(r, "endpoint", None)
                    closure = getattr(ep, "__closure__", None)
                    code = getattr(ep, "__code__", None)
                    if closure and code and "voice_adapter" in code.co_freevars:
                        idx = code.co_freevars.index("voice_adapter")
                        va = closure[idx].cell_contents
                        break
            if va is not None:
                va.m4_builder = dummy_m4
                va.map_editor = dummy_me
            pending_store = None
            collect_ctx = None
            for r in app.routes:
                ep = getattr(r, "endpoint", None)
                closure = getattr(ep, "__closure__", None)
                code = getattr(ep, "__code__", None)
                if closure and code and "pending_intent_ops" in code.co_freevars:
                    idx = code.co_freevars.index("pending_intent_ops")
                    pending_store = closure[idx].cell_contents
                if closure and code and "_prepare_resumed_plan_execution" in code.co_freevars:
                    pfn = closure[code.co_freevars.index("_prepare_resumed_plan_execution")].cell_contents
                    pcode = getattr(pfn, "__code__", None)
                    pclos = getattr(pfn, "__closure__", None)
                    if pclos and pcode and "_collect_intent_context" in pcode.co_freevars:
                        collect_ctx = pclos[pcode.co_freevars.index("_collect_intent_context")].cell_contents
        client = TestClient(app)
        token = get_local_auth_token()
        headers = {"X-GameCraft-Token": token}
        return app, client, headers, token, sess, calls, dummy_m4, dummy_me, pending_store, collect_ctx

    def test_high_risk_gate_blind_confirm_blocked_and_resumable_once(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            _app, client, headers, _tok, sess, calls, _m4, _me, pending_store, collect_ctx = self._make_client_with_mocks(td, must_preserve=[])

            # 1) Batch 4 (N02): normal chat reaches run_turn directly without pre-model resolve_intent() blocking
            r_direct = client.post(
                "/api/chat/turn",
                headers=headers,
                json={
                    "session_id": sess["id"],
                    "project_id": "proj_a",
                    "message": "解释“清空整个场景”的意思",
                    "user_confirmed": True,
                },
            )
            self.assertEqual(r_direct.status_code, 200)
            self.assertFalse(r_direct.json().get("gated", False))
            self.assertEqual(len(calls), 1)
            calls.clear()

            # 2) Explicit pending_operation_id confirmation executes ORIGINAL message ONCE and returns committed+mutated receipt
            self.assertIsNotNone(pending_store)
            self.assertIsNotNone(collect_ctx)
            _pid_h, _wb_h, mp_h, lk_h, tv_h = collect_ctx("proj_a")
            ir_high = resolve_intent("清空整个场景，然后来个木屋")
            pend_rec = pending_store.create(
                project_id="proj_a",
                session_id=sess["id"],
                strategy=ir_high["strategy"],
                original_message="清空整个场景，然后来个木屋",
                intent_resolution=ir_high,
                must_preserve=mp_h,
                locked_objects=lk_h,
                target_version=tv_h,
            )
            pend_id = pend_rec["pendingOperationId"]
            r2 = client.post(
                "/api/chat/turn",
                headers=headers,
                json={
                    "session_id": sess["id"],
                    "project_id": "proj_a",
                    "message": "",
                    "pending_operation_id": pend_id,
                    "confirmation_decision": "confirm",
                },
            )
            self.assertEqual(r2.status_code, 200)
            body2 = r2.json()
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["user_text"], "清空整个场景，然后来个木屋")
            self.assertTrue(calls[0]["intent_resolution"]["confirmedByUser"])
            rec2 = body2["operationReceipt"]
            self.assertEqual(rec2["status"], "committed")
            self.assertTrue(rec2["mutated"])
            self.assertEqual(rec2["checkpointId"], "cp_turn_1")
            self.assertTrue(can_undo_receipt(rec2))

            # 3) Replay rejected with 409 and 0 extra executions
            r3 = client.post(
                "/api/intent/confirm",
                headers=headers,
                json={
                    "pendingOperationId": pend_id,
                    "decision": "confirm",
                    "sessionId": sess["id"],
                    "projectId": "proj_a",
                },
            )
            self.assertEqual(r3.status_code, 409)
            self.assertEqual(r3.json()["error"], "confirmation_already_used")
            self.assertEqual(len(calls), 1)

            # 4) If run_turn omits operationReceipt, /api/chat/turn MUST refuse to fabricate committed/undo
            r_no_rec = client.post(
                "/api/chat/turn",
                headers=headers,
                json={"session_id": sess["id"], "project_id": "proj_a", "message": "MISSING_RECEIPT_TEST"},
            )
            self.assertEqual(r_no_rec.status_code, 200)
            bad_rec = r_no_rec.json()["operationReceipt"]
            self.assertEqual(bad_rec["status"], "failed")
            self.assertFalse(bad_rec["mutated"])
            self.assertFalse(can_undo_receipt(bad_rec))

    def test_constraint_conflict_confirm_preserve_cancel_and_ws_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            _app, client, headers, token, sess, calls, m4, _me, pending_store, collect_ctx = self._make_client_with_mocks(td, must_preserve=["红枫"])
            self.assertIsNotNone(pending_store)
            self.assertIsNotNone(collect_ctx)

            def _seed_conflict(**extra: Any) -> str:
                _pid_c, _wb_c, mp_c, lk_c, tv_c = collect_ctx("proj_a")
                res = resolve_intent("把红枫删掉", must_preserve=mp_c)
                self.assertEqual(res["strategy"], "confirm_constraint_conflict")
                rec = pending_store.create(
                    project_id="proj_a",
                    session_id=sess["id"],
                    strategy=res["strategy"],
                    original_message="把红枫删掉",
                    intent_resolution=res,
                    must_preserve=mp_c,
                    locked_objects=lk_c,
                    target_version=tv_c,
                    **extra,
                )
                return rec["pendingOperationId"]

            # A) HTTP: confirm_constraint_conflict preserves picks/parts/files and does not re-trigger conflict
            pend_id = _seed_conflict(
                pick_ids=["pick_maple"],
                focused_part_paths=["Maple/Trunk"],
                mentioned_files=["map/forest.luau"],
            )
            r_ok = client.post(
                "/api/intent/confirm",
                headers=headers,
                json={
                    "pendingOperationId": pend_id,
                    "decision": "confirm",
                    "sessionId": sess["id"],
                    "projectId": "proj_a",
                },
            )
            self.assertEqual(r_ok.status_code, 200)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["user_text"], "把红枫删掉")
            self.assertEqual(calls[0]["pick_ids"], ["pick_maple"])
            self.assertEqual(calls[0]["focused_part_paths"], ["Maple/Trunk"])
            self.assertEqual(calls[0]["mentioned_files"], ["map/forest.luau"])
            self.assertEqual(calls[0]["intent_resolution"]["overriddenTargets"], ["红枫"])

            # B) Preserve decision retains protection
            pend2 = _seed_conflict()
            r_preserve = client.post(
                "/api/intent/confirm",
                headers=headers,
                json={
                    "pendingOperationId": pend2,
                    "decision": "preserve",
                    "sessionId": sess["id"],
                    "projectId": "proj_a",
                },
            )
            self.assertEqual(r_preserve.status_code, 200)
            self.assertEqual(len(calls), 2)
            self.assertIn("保留「红枫」", calls[1]["user_text"])
            self.assertEqual(calls[1]["intent_resolution"]["confirmationDecision"], "preserve")

            # C) Cancel decision never executes and returns cancelled receipt without undo handle
            pend3 = _seed_conflict()
            r_cancel = client.post(
                "/api/intent/confirm",
                headers=headers,
                json={
                    "pendingOperationId": pend3,
                    "decision": "cancel",
                    "sessionId": sess["id"],
                    "projectId": "proj_a",
                },
            )
            self.assertEqual(r_cancel.status_code, 200)
            self.assertTrue(r_cancel.json()["cancelled"])
            self.assertEqual(r_cancel.json()["operationReceipt"]["status"], "cancelled")
            self.assertFalse(can_undo_receipt(r_cancel.json()["operationReceipt"]))
            self.assertEqual(len(calls), 2)

            # D) Stale confirmation rejected when mustPreserve changes
            pend4 = _seed_conflict()
            m4.cards.updated_at = "v2"
            r_stale = client.post(
                "/api/intent/confirm",
                headers=headers,
                json={
                    "pendingOperationId": pend4,
                    "decision": "confirm",
                    "sessionId": sess["id"],
                    "projectId": "proj_a",
                },
            )
            self.assertEqual(r_stale.status_code, 409)
            self.assertEqual(r_stale.json()["error"], "confirmation_stale_target_changed")
            self.assertEqual(len(calls), 2)
            m4.cards.updated_at = "v1"

            # E) Pure read-only Q&A turn returns mutated=False and NO undo handle
            r_qa = client.post(
                "/api/chat/turn",
                headers=headers,
                json={"session_id": sess["id"], "project_id": "proj_a", "message": "介绍一下当前场景"},
            )
            self.assertEqual(r_qa.status_code, 200)
            qa_rec = r_qa.json()["operationReceipt"]
            self.assertFalse(qa_rec["mutated"])
            self.assertFalse(can_undo_receipt(qa_rec))
            self.assertIsNone(qa_rec["checkpointId"])

            # F) WebSocket roundtrip: explicit pending_operation_id confirm once -> committed receipt -> replay rejected
            ws_pend = _seed_conflict()
            with client.websocket_connect(f"/ws/chat/{sess['id']}?token={token}") as ws:
                ws.send_json(
                    {
                        "message": "",
                        "project_id": "proj_a",
                        "pending_operation_id": ws_pend,
                        "confirmation_decision": "confirm",
                    }
                )
                ev_res_ir = ws.receive_json()
                self.assertEqual(ev_res_ir["type"], "intent_resolution")
                self.assertTrue(ev_res_ir["resolution"]["confirmedByUser"])
                ev_res_done = ws.receive_json()
                self.assertEqual(ev_res_done["type"], "done")
                self.assertTrue(can_undo_receipt(ev_res_done["operationReceipt"]))
                self.assertEqual(calls[-1]["user_text"], "把红枫删掉")

                # Replay over WS rejected
                ws.send_json(
                    {
                        "message": "",
                        "project_id": "proj_a",
                        "pending_operation_id": ws_pend,
                        "confirmation_decision": "confirm",
                    }
                )
                ev_replay = ws.receive_json()
                self.assertEqual(ev_replay["type"], "done")
                self.assertFalse(ev_replay["ok"])
                self.assertEqual(ev_replay["error"], "confirmation_already_used")


if __name__ == "__main__":
    unittest.main()
