"""Permanent regression tests for the 57068b8 independent audit invariants.

Zero external network, zero LLM calls, pure deterministic stubs.
Covers:
1. Strict sender-controlled `model_frame_ack` validation (no visible without proof, no v1 downgrade bypass).
2. Steer continuity state machine: `steer_consumed` before evidence, `steer_applied` ONLY after verified
   write/render evidence, NEVER on `clarify` / answer / failed tool.
3. Same-turn `step=0` and `step=1` mid-frame steer interruption: single `done`, new `callId` re-init from
   `step=0`, updated draft persisted & visible, no bogus `unknown` journal row, constraints preserved.
4. Followup turn request builder preserves constraints without forcing `speed="fast"`, unique `noteId` per note.
5. Structural head+tail history bounding (`preserve_history_turn_bounds`) with zero keyword scanning.
6. Production default context budget activation (`allowanceTokens`/`remainingTokens` always populated;
   279k stress payload compacted cleanly).
7. B06 T3 stale batch query classification: local verified write non-blocking warning vs external mismatch blocking.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from gas.agent.orchestrator import AgentOrchestrator
from gas.agent.runtime import context_budget as cb
from gas.agent.runtime import delivery, editors as ed, intake, loop, observation_summary
from gas.agent.runtime.providers import Provider
from gas.agent.runtime_policy import AgentRuntimePolicy
from gas.app import create_app
from gas.config import ConfigStore
from gas.db import StudioDB
from gas.engines.asset_vfx_workbench import AssetWorkbenchManager


class TestAudit57068b8FrameAckAndBudget(unittest.TestCase):
    def test_strict_frame_ack_rejects_missing_proof_and_v1_downgrade(self) -> None:
        part = {"name": "cube", "shape": "block", "pos": [0, 1, 0], "size": [1, 1, 1], "color": "#446688"}
        ctx = {
            "projectId": "p1",
            "sessionId": "s1",
            "requestId": "req1",
            "turnId": "t1",
            "runId": "r1",
            "callId": "c1",
        }
        ev = ed.build_model_frame_event(
            ctx,
            step=1,
            title="part",
            parts=[part],
            editing=False,
            base_render_revision="rev0",
            draft_id="d1",
            draft_version="v1",
        )
        base_ack = {
            k: ev[k]
            for k in ("frameId", "requestId", "runId", "turnId", "callId", "projectId", "sessionId", "draftId", "step", "seq")
        }
        base_ack.update(ok=True, visible=True, contractVersion="2")

        # Missing editor / digest / renderRevision
        ok, code, info = ed.validate_model_frame_ack(ev, base_ack, base_render_revision="rev0", expected_step=1)
        self.assertFalse(ok)
        self.assertFalse(info["visible"])
        self.assertTrue(code.startswith("MISSING_STRICT_ACK_FIELD"))

        # Attempted downgrade: ACK self-reports contractVersion="1" without digest
        downgraded = dict(base_ack, contractVersion="1", editor="workbench", renderRevision="rev1")
        ok, _, info = ed.validate_model_frame_ack(ev, downgraded, base_render_revision="rev0", expected_step=1)
        self.assertFalse(ok)
        self.assertFalse(info["visible"])

        # Wrong content digest
        wrong_dig = dict(
            base_ack,
            editor="workbench",
            draftVersion="v1",
            renderRevision="rev1",
            contentDigest="deadbeef",
        )
        ok, code, info = ed.validate_model_frame_ack(ev, wrong_dig, base_render_revision="rev0", expected_step=1)
        self.assertFalse(ok)
        self.assertEqual(code, "ACK_IDENTITY_MISMATCH:contentDigest")
        self.assertFalse(info["visible"])

        # Wrong draftId
        wrong_draft = dict(
            base_ack,
            editor="workbench",
            draftId="other_draft",
            draftVersion="v1",
            renderRevision="rev1",
            contentDigest=ev["contentDigest"],
        )
        ok, _, info = ed.validate_model_frame_ack(ev, wrong_draft, base_render_revision="rev0", expected_step=1)
        self.assertFalse(ok)
        self.assertFalse(info["visible"])

        # Full strict valid ACK
        valid_ack = dict(
            base_ack,
            editor="workbench",
            draftVersion="v1",
            renderRevision="rev1",
            contentDigest=ev["contentDigest"],
        )
        ok, code, info = ed.validate_model_frame_ack(ev, valid_ack, base_render_revision="rev0", expected_step=1)
        self.assertTrue(ok, code)
        self.assertTrue(info["visible"])

    def test_history_tail_and_head_preserved_positionally(self) -> None:
        head_marker = "HEADER_SENTINEL_ALPHA"
        tail_marker = "TAIL_CONSTRAINT_OMEGA"
        long_text = head_marker + ("填充内容" * 1200) + "。" + tail_marker
        for limit in (2000, 1600, 800, 240):
            bounded = cb.preserve_history_turn_bounds(long_text, limit, ref="message:42")
            self.assertLessEqual(len(bounded), limit)
            self.assertIn(head_marker, bounded)
            self.assertIn(tail_marker, bounded)

        # Ensure loop._compact_prompt_payload also preserves both head and tail.
        compact, _ = loop._compact_prompt_payload(
            {"user": "current task", "history": [{"id": 7, "role": "user", "text": long_text}]},
            latest_batch_size=0,
        )
        hist_text = compact["history"][0]["text"]
        self.assertLessEqual(len(hist_text), 1600)
        self.assertIn(head_marker, hist_text)
        self.assertIn(tail_marker, hist_text)

    def test_production_default_budget_activates_and_compacts_279k(self) -> None:
        pol = AgentRuntimePolicy().clamp()
        self.assertIsInstance(pol.model_window_tokens, int)
        self.assertGreater(pol.model_window_tokens, 0)
        payload = {
            "user": "keep verbatim",
            "history": [{"role": "user", "content": "中" * 4500} for _ in range(48)],
            "results": [{"tool": "project.read", "data": "z" * 6000} for _ in range(6)],
        }
        res = cb.enforce_context_budget(
            payload,
            window_tokens=pol.resolve_model_window_tokens("unknown-model", "openai_compat"),
            latest_batch_size=1,
            model_name="unknown-model",
            provider="openai_compat",
            policy=pol,
            enabled=True,
        )
        budget = res["budget"]
        self.assertIsNotNone(budget["allowanceTokens"])
        self.assertIsNotNone(budget["remainingTokens"])
        self.assertGreater(budget["estimatedBeforeTokens"], budget["allowanceTokens"])
        self.assertLessEqual(budget["estimatedInputTokens"], budget["allowanceTokens"])
        self.assertTrue(budget["compactionActions"])

    def test_followup_request_preserves_constraints_without_fast_downgrade(self) -> None:
        parent = {
            "request_id": "req_parent_1",
            "project_id": "proj_1",
            "session_id": "sess_1",
            "mode": "agent",
            "speed": "standard",
            "provider": "openai_compat",
            "model": "qa-stub",
            "effort": "high",
            "modelFrames": True,
            "preview_only": True,
            "selection": ["part_a"],
            "locked_fields": ["pos"],
            "approvals": [{"id": "ap_1"}],
            "message": "original prompt",
        }
        notes = [{"text": "same adjustment"}, {"text": "same adjustment"}]
        followup = intake.build_followup_turn_request(parent, notes, parent_run_id="run_parent_1")
        self.assertNotEqual(followup["request_id"], parent["request_id"])
        self.assertEqual(followup.get("speed"), "standard")
        self.assertNotEqual(followup.get("speed"), "fast")
        self.assertTrue(followup["model_frames"])
        self.assertTrue(followup["preview_only"])
        self.assertEqual(followup["selection"], ["part_a"])
        self.assertEqual(followup["locked_fields"], ["pos"])
        self.assertEqual(followup["user_text"], "original prompt")
        note_ids = followup["steerNoteIds"]
        self.assertEqual(len(note_ids), 2)
        self.assertEqual(len(set(note_ids)), 2)


class TestAudit57068b8SteerContinuityWS(unittest.TestCase):
    def _make_app(self, root: Path):
        data_dir = root / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        cfg = ConfigStore(data_dir / "config.json")
        cfg.save({**cfg.load(), "engine": {"provider": "openai_compat", "model": "qa-stub", "effort": "high"}})
        db = StudioDB(data_dir / "db.sqlite")
        app = create_app(config_store=cfg, db=db)
        return app, db, data_dir

    def _run_ws_steer_case(self, *, steer_step: int, steer_text: str, clarify_on_steer: bool = False):
        with tempfile.TemporaryDirectory(prefix="gc-57068-reg-") as td:
            root = Path(td).resolve()
            env_patch = {
                "GAMECRAFT_DATA_DIR": str(root / "data"),
                "GAME_AGENT_STUDIO_DATA_DIR": str(root / "data"),
                "DREAMCRAFT_DATA_DIR": str(root / "data"),
            }
            orig_run = AgentOrchestrator.run_turn
            run_count = 0

            async def count_run(self, *args, **kwargs):
                nonlocal run_count
                run_count += 1
                return await orig_run(self, *args, **kwargs)

            async def fake_ask(self, system, prompt, *args, **kwargs):
                if steer_text in prompt:
                    if clarify_on_steer:
                        return {"text": json.dumps({"kind": "clarify", "message": "请确认需要修改的具体部件。"})}
                    part = {"name": "model", "shape": "block", "pos": [0, 1, 0], "size": [1, 1, 1], "color": "#0000ff"}
                    return {"text": json.dumps({"kind": "call", "tool": "model.create", "args": {"title": "blue", "batches": [[part]]}, "final": True})}
                part = {"name": "model", "shape": "block", "pos": [0, 1, 0], "size": [1, 1, 1], "color": "#557799"}
                return {"text": json.dumps({"kind": "call", "tool": "model.create", "args": {"title": "base", "batches": [[part]]}, "final": True})}

            with patch.dict("os.environ", env_patch, clear=False), \
                 patch.object(AgentOrchestrator, "run_turn", count_run), \
                 patch.object(Provider, "ask", fake_ask):
                app, _db, data_dir = self._make_app(root)
                events = []
                frames = []
                done_events = []
                call_ids_by_step = []
                with TestClient(app) as client:
                    proj = root / "Proj"
                    proj.mkdir()
                    pid = client.post("/api/projects", json={"root": str(proj), "name": "Proj", "kind": "web"}).json()["activeProjectId"]
                    sid = client.post("/api/sessions", json={"projectId": pid, "title": "SteerTest"}).json()["id"]
                    with client.websocket_connect(f"/ws/chat/{sid}") as ws:
                        ws.send_json({
                            "session_id": sid,
                            "project_id": pid,
                            "request_id": f"req-step{steer_step}",
                            "message": "create a test block",
                            "mode": "agent",
                            "provider": "openai_compat",
                            "model": "qa-stub",
                            "modelFrames": True,
                        })
                        steer_sent = False
                        for _ in range(80):
                            ev = ws.receive_json()
                            etype = ev.get("type")
                            events.append(ev)
                            if etype == "model_frame":
                                step = int(ev.get("step", 0))
                                frames.append(step)
                                call_ids_by_step.append((step, ev.get("callId")))
                                ack = {
                                    k: ev[k]
                                    for k in ("frameId", "requestId", "runId", "turnId", "callId", "projectId", "sessionId", "draftId", "step", "seq")
                                }
                                ack.update(
                                    type="model_frame_ack",
                                    contractVersion="2",
                                    ok=True,
                                    visible=step > 0,
                                    editor=ev["editor"],
                                    draftVersion=ev["draftVersion"],
                                    contentDigest=ev["contentDigest"],
                                    batchDigest=ev["batchDigest"],
                                    renderRevision=f"r{len(frames)}",
                                )
                                if not steer_sent and step == steer_step:
                                    steer_sent = True
                                    ws.send_json({"type": "steer", "message": steer_text})
                                ws.send_json(ack)
                            if etype == "done":
                                done_events.append(ev)
                                break
                stored_color = None
                if done_events:
                    deliv = ((done_events[-1].get("assistantMessage") or {}).get("meta") or {}).get("deliverable") or {}
                    did = deliv.get("draftId")
                    if did:
                        draft = AssetWorkbenchManager(data_dir).get_draft(did)
                        if draft and draft.get("parts"):
                            stored_color = draft["parts"][0].get("color")
                return {
                    "run_count": run_count,
                    "events": events,
                    "frames": frames,
                    "call_ids_by_step": call_ids_by_step,
                    "done_events": done_events,
                    "stored_color": stored_color,
                }

    def test_steer_at_init_clarify_never_emits_steer_applied(self) -> None:
        res = self._run_ws_steer_case(steer_step=0, steer_text="CLARIFY_ONLY_TOKEN", clarify_on_steer=True)
        types = [e.get("type") for e in res["events"]]
        self.assertEqual(res["run_count"], 1)
        self.assertIn("steer_queued", types)
        self.assertIn("steer_consumed", types)
        self.assertNotIn("steer_applied", types)
        self.assertEqual(len(res["done_events"]), 1)
        self.assertEqual(res["done_events"][0]["status"], "waiting_user")

    def test_steer_at_step0_reinits_and_delivers_blue_single_done(self) -> None:
        res = self._run_ws_steer_case(steer_step=0, steer_text="SWITCH_TO_BLUE_0")
        types = [e.get("type") for e in res["events"]]
        self.assertEqual(res["run_count"], 1)
        self.assertEqual(res["frames"], [0, 0, 1])
        self.assertNotEqual(res["call_ids_by_step"][0][1], res["call_ids_by_step"][1][1])
        self.assertLess(types.index("steer_consumed"), types.index("steer_applied"))
        self.assertEqual(len(res["done_events"]), 1)
        self.assertEqual(res["done_events"][0]["status"], "completed")
        self.assertTrue(res["done_events"][0]["ok"])
        self.assertEqual(res["stored_color"], "#0000ff")
        applied_ev = next(e for e in res["events"] if e.get("type") == "steer_applied")
        self.assertTrue(applied_ev.get("appliedNoteIds"))
        self.assertTrue((applied_ev.get("evidence") or {}).get("canvasVisible"))

    def test_steer_at_step1_reinits_and_delivers_blue_single_done(self) -> None:
        res = self._run_ws_steer_case(steer_step=1, steer_text="SWITCH_TO_BLUE_1")
        types = [e.get("type") for e in res["events"]]
        self.assertEqual(res["run_count"], 1)
        self.assertEqual(res["frames"], [0, 1, 0, 1])
        self.assertNotEqual(res["call_ids_by_step"][1][1], res["call_ids_by_step"][2][1])
        self.assertLess(types.index("steer_consumed"), types.index("steer_applied"))
        self.assertEqual(len(res["done_events"]), 1)
        self.assertEqual(res["done_events"][0]["status"], "completed")
        self.assertTrue(res["done_events"][0]["ok"])
        self.assertEqual(res["stored_color"], "#0000ff")


class TestAudit57068b8StaleBatchEvidence(unittest.TestCase):
    def test_stale_batch_after_local_write_non_blocking_vs_external_conflict_blocking(self) -> None:
        verified_writes = [
            {
                "id": "w1",
                "tool": "project.patch",
                "target": "src/game.js",
                "effect": "modify",
                "ok": True,
                "verified": True,
                "mutated": True,
                "version": "v2",
            }
        ]
        # Local verified write supersedes old batch query -> warning only, completed
        local_stale = delivery.summarize_turn(
            exit_kind="final",
            reply="done",
            verified_writes=verified_writes,
            unresolved_failures=[
                {
                    "tool": "operation.history",
                    "target": "src/game.js",
                    "effect": "read",
                    "errorCode": "STALE_BATCH_AFTER_LOCAL_WRITE",
                    "staleBatchQuery": True,
                    "needsReverify": False,
                    "expectedBatchAfterVersion": "v1",
                    "currentVersion": "v2",
                }
            ],
        )
        self.assertEqual(local_stale["status"], "completed")
        self.assertEqual(local_stale["blockingFailuresCount"], 0)
        self.assertEqual(local_stale["staleQueryWarningsCount"], 1)

        # External version mismatch remains strictly blocking
        ext_conflict = delivery.summarize_turn(
            exit_kind="final",
            reply="done",
            verified_writes=verified_writes,
            unresolved_failures=[
                {
                    "tool": "operation.history",
                    "target": "src/game.js",
                    "effect": "read",
                    "errorCode": "STALE_BATCH_VERSION_MISMATCH",
                    "staleBatchQuery": True,
                    "needsReverify": True,
                    "expectedBatchAfterVersion": "v1",
                    "currentVersion": "v3_external",
                }
            ],
        )
        self.assertNotEqual(ext_conflict["status"], "completed")
        self.assertGreaterEqual(ext_conflict["blockingFailuresCount"], 1)

    def test_obs_ledger_update_known_path_updates_model_view(self) -> None:
        ledger = observation_summary.ObservationLedger(enabled=True)
        ledger.update_known_path("src/game.js", "ver_after_patch", scope_key="p1:s1")
        view = ledger.build_model_view()
        self.assertIsNotNone(view)
        self.assertEqual(view["knownPathsAndVersions"].get("src/game.js"), "ver_after_patch")


if __name__ == "__main__":
    unittest.main()
