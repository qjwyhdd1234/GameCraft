"""v0.10.12 Group C permanent regressions: realtime canvas frame contract, 3-value version separation,
steering/stop guards, post-write unknown reconciliation, preview-failure draft recovery,
stage.refine same-name disambiguation, and Web takeover/stale-build protection (C01-C06, D04, D07, D11).
"""

from __future__ import annotations

import asyncio
import copy
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from gas.agent import editor_tasks as tasks
from gas.agent.creator_workbench_tools import workbench_service
from gas.agent.runtime import editors, mesh
from gas.agent.runtime.contracts import digest
from gas.engines.asset_vfx_workbench import AssetWorkbenchManager
from gas.engines.web import WebPreviewManager, build_web_project, initialize_web_project


def _part(name: str, *, y: float = 0.5, color: str = "#88aaee") -> dict:
    return {
        "name": name,
        "shape": "block",
        "pos": [0.0, y, 0.0],
        "size": [1.0, 1.0, 1.0],
        "color": color,
    }


class _FakeControl:
    def __init__(
        self,
        project_id: str,
        session_id: str,
        *,
        editor: str = "workbench",
        parts: list[dict] | None = None,
        placements: list[dict] | None = None,
        values: dict | None = None,
        fail_bind: bool = False,
        timeout_apply: bool = False,
    ) -> None:
        self.project_id = project_id
        self.session_id = session_id
        self.editor = editor
        self.parts = copy.deepcopy(parts if parts is not None else [])
        self.placements = copy.deepcopy(placements if placements is not None else [])
        self.values = copy.deepcopy(values if values is not None else {"seed": 1, "maxItems": 2, "minSpacing": 4})
        self.title = "Preview"
        self.revision = "render_rev_0"
        self.draft_id = ""
        self.version_id = ""
        self.dirty = False
        self.fail_bind = fail_bind
        self.timeout_apply = timeout_apply
        self.ui_state = {"connected": True}
        self.calls: list[tuple[str, dict]] = []

    async def dispatch_command(self, action: str, payload: dict, source: str = "", wait_ack: bool = True, timeout: int = 6):
        self.calls.append((action, copy.deepcopy(payload)))
        ed = payload.get("editor", self.editor)
        if action == "agent.stage_snapshot":
            if ed == "map":
                return {
                    "ok": True,
                    "result": {
                        "ok": True,
                        "editor": "map",
                        "project": self.project_id,
                        "session": self.session_id,
                        "revision": self.revision,
                        "values": copy.deepcopy(self.values),
                        "placements": copy.deepcopy(self.placements),
                        "assets": {},
                        "dirty": False,
                    },
                }
            return {
                "ok": True,
                "result": {
                    "ok": True,
                    "editor": "workbench",
                    "project": self.project_id,
                    "session": self.session_id,
                    "revision": self.revision,
                    "title": self.title,
                    "parts": copy.deepcopy(self.parts),
                    "dirty": self.dirty,
                    "draftId": self.draft_id,
                    "versionId": self.version_id,
                },
            }
        if action == "agent.stage_apply":
            if self.timeout_apply:
                return {"ok": False, "ackTimeout": True, "dispatched": True, "result": {}}
            self.revision = f"render_rev_{len(self.calls)}"
            if ed == "map":
                self.placements = copy.deepcopy(payload.get("placements", self.placements))
                self.values = copy.deepcopy(payload.get("values", self.values))
                return {
                    "ok": True,
                    "result": {
                        "ok": True,
                        "editor": "map",
                        "project": self.project_id,
                        "session": self.session_id,
                        "revision": self.revision,
                        "values": copy.deepcopy(self.values),
                        "placements": copy.deepcopy(self.placements),
                        "refined": payload.get("refineId"),
                    },
                }
            self.parts = copy.deepcopy(payload.get("parts", self.parts))
            if payload.get("buildTitle"):
                self.title = payload["buildTitle"]
            return {
                "ok": True,
                "result": {
                    "ok": True,
                    "editor": "workbench",
                    "project": self.project_id,
                    "session": self.session_id,
                    "revision": self.revision,
                    "title": self.title,
                    "parts": copy.deepcopy(self.parts),
                    "draftId": self.draft_id,
                    "versionId": self.version_id,
                },
            }
        if action == "agent.bind_draft":
            if self.fail_bind:
                return {"ok": False, "result": {"ok": False, "error": "canvas disconnected"}}
            self.draft_id = payload["draftId"]
            self.version_id = payload["versionId"]
            return {"ok": True, "result": {"ok": True}}
        raise AssertionError(f"Unexpected action: {action}")


def _base_ctx(data_dir: Path, *, project_id: str = "proj_c", session_id: str = "sess_c", **extra) -> dict:
    ctx = {
        "dataDir": data_dir,
        "projectId": project_id,
        "sessionId": session_id,
        "requestId": "req_c_1",
        "runId": "run_c_1",
        "turnId": "turn_c_1",
        "callId": "call_c_1",
        "operationId": "op_c_1",
        "taskId": "task_c_1",
        "engineKind": "roblox",
        "mode": "agent",
        "context_ok": lambda: True,
    }
    ctx.update(extra)
    return ctx


def _strict_ack(ev: dict, *, render_rev: str, visible: bool = False, **overrides) -> dict:
    ack = {
        "ok": True,
        "contractVersion": "2",
        "frameId": ev["frameId"],
        "requestId": ev["requestId"],
        "runId": ev["runId"],
        "turnId": ev["turnId"],
        "callId": ev["callId"],
        "projectId": ev["projectId"],
        "sessionId": ev["sessionId"],
        "draftId": ev["draftId"],
        "step": ev["step"],
        "seq": ev["seq"],
        "editor": ev.get("editor", "workbench"),
        "draftVersion": ev["draftVersion"],
        "contentDigest": ev["contentDigest"],
        "renderRevision": render_rev,
        "revision": render_rev,
        "visible": visible,
    }
    ack.update(overrides)
    return ack


class TestC01FrameContractAndThreeVersions(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="gc_v01012_c_")
        self.data_dir = Path(self._tmp.name).resolve()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    async def test_c01_mesh_reads_camel_case_modelFrames_and_emits_step0_before_step1(self) -> None:
        """Reproduces intake.py modelFrames bug: mesh.py MUST honor camelCase modelFrames, emit step=0 then step=1,
        and separate contentDigest / draftVersion / renderRevision cleanly.
        """
        parts = [_part("Base", y=0.5), _part("Roof", y=1.5, color="#3366cc")]
        events: list[dict] = []

        async def _emit(ev: dict):
            events.append(copy.deepcopy(ev))
            rrev = "render_snap_0" if ev["step"] == 0 else "render_apply_1"
            return _strict_ack(ev, render_rev=rrev, visible=ev["step"] >= 1)

        # Simulate intake.py output: ONLY camelCase `modelFrames=True` (no snake_case key!)
        ctx = _base_ctx(
            self.data_dir,
            modelFrames=True,
            strictFrameAck=True,
            emit=_emit,
            modelContext={"editor": "workbench", "revision": "render_snap_0"},
        )
        ok = await mesh._emit_model_frame_with_ack(
            ctx,
            draft_id="draft_mesh_1",
            version_id="ver_db_abc123",
            title="Pavilion",
            parts=parts,
            toon_profile={"shading": "toon", "bands": 3},
            materials={"primary": {"baseColor": "#88aaee"}},
        )
        self.assertTrue(ok)
        self.assertEqual([e["step"] for e in events], [0, 1])
        self.assertEqual([e["seq"] for e in events], [0, 1])

        ev0, ev1 = events
        for ev in (ev0, ev1):
            for key in (
                "contractVersion",
                "requestId",
                "runId",
                "callId",
                "projectId",
                "sessionId",
                "editor",
                "target",
                "draftId",
                "frameId",
                "baseRevision",
                "contentDigest",
                "batchDigest",
                "draftVersion",
                "deliveryMode",
            ):
                self.assertIn(key, ev, f"Missing contract field {key} in step {ev['step']}")

        # Three-value version separation: contentDigest != draftVersion != renderRevision
        self.assertEqual(ev1["draftVersion"], "ver_db_abc123")
        self.assertEqual(ev1["contentDigest"], digest(parts))
        self.assertEqual(ev1["batchDigest"], ev1["contentDigest"])
        self.assertEqual(ev1["baseRevision"], "render_snap_0")
        self.assertEqual(ctx["_frameRevision"], "render_apply_1")
        self.assertNotEqual(ev1["contentDigest"], ev1["draftVersion"])
        self.assertNotEqual(ev1["draftVersion"], ctx["_frameRevision"])
        self.assertNotEqual(ev1["contentDigest"], ctx["_frameRevision"])
        self.assertEqual(ev1["deliveryMode"], "atomic_final")
        self.assertTrue(ctx["canvasRendered"])
        self.assertTrue(ctx["canvasVisible"])
        self.assertEqual(ctx["_pendingModelFrames"], {})

    async def test_c01_legacy_snake_case_model_frames_still_supported_and_flag_off_fallback(self) -> None:
        events: list[dict] = []

        async def _emit(ev: dict):
            events.append(ev)
            return _strict_ack(ev, render_rev="r0" if ev["step"] == 0 else "r1", visible=True)

        # Legacy snake_case key still works
        ctx_snake = _base_ctx(self.data_dir, model_frames=True, emit=_emit)
        self.assertTrue(
            await mesh._emit_model_frame_with_ack(
                ctx_snake,
                draft_id="d_snake",
                version_id="v_snake",
                title="SnakeCompat",
                parts=[_part("A")],
                toon_profile=None,
                materials={},
            )
        )
        self.assertEqual([e["step"] for e in events], [0, 1])

        # Feature flag GAMECRAFT_OPT_REALTIME_CANVAS=0 cleanly disables streaming while preserving final draft save
        events.clear()
        with patch.dict(os.environ, {"GAMECRAFT_OPT_REALTIME_CANVAS": "0"}):
            ctx_off = _base_ctx(self.data_dir, modelFrames=True, emit=_emit)
            res = await editors.invoke(None, "model.create", {"title": "FallbackModel", "parts": [_part("A")]}, ctx_off)
            self.assertTrue(res["ok"])
            self.assertTrue(res["draftSaved"])
            self.assertTrue(res["localSaved"])
            self.assertFalse(res["previewRendered"])
            self.assertFalse(res["canvasRendered"])
            self.assertEqual(events, [])


class TestC02AckValidationAndLateFrames(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="gc_v01012_c02_")
        self.data_dir = Path(self._tmp.name).resolve()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_c02_validate_ack_rejects_empty_wrong_identity_version_skip_and_duplicate(self) -> None:
        ctx = _base_ctx(self.data_dir)
        ev = editors.build_model_frame_event(
            ctx,
            step=1,
            title="Tower",
            parts=[_part("P1")],
            editing=False,
            base_render_revision="r0",
            draft_id="d1",
            draft_version="v1",
            delivery_mode="atomic_final",
        )
        # Empty ACK must be rejected
        ok, code, _ = editors.validate_model_frame_ack(ev, {"ok": True}, base_render_revision="r0")
        self.assertFalse(ok)
        self.assertTrue(code.startswith("MISSING_ACK_FIELD:"))

        # Wrong project / session / callId / frameId / requestId / draftVersion / contentDigest
        for bad_field, bad_val in (
            ("projectId", "other_proj"),
            ("sessionId", "other_sess"),
            ("callId", "other_call"),
            ("frameId", "wrong_frame"),
            ("requestId", "wrong_req"),
            ("draftVersion", "v_stale"),
            ("contentDigest", "deadbeef"),
        ):
            bad_ack = _strict_ack(ev, render_rev="r1", **{bad_field: bad_val})
            ok, code, _ = editors.validate_model_frame_ack(ev, bad_ack, base_render_revision="r0", strict=True)
            self.assertFalse(ok, f"Expected rejection for {bad_field}={bad_val}")
            self.assertIn(bad_field, code)

        # Render revision not advanced on step >= 1
        ok, code, _ = editors.validate_model_frame_ack(
            ev, _strict_ack(ev, render_rev="r0"), base_render_revision="r0", strict=True
        )
        self.assertFalse(ok)
        self.assertEqual(code, "RENDER_REVISION_NOT_ADVANCED")

        # Step skipped
        ok, code, _ = editors.validate_model_frame_ack(
            ev, _strict_ack(ev, render_rev="r1"), base_render_revision="r0", expected_step=2
        )
        self.assertFalse(ok)
        self.assertEqual(code, "STEP_SKIPPED")

        # Strict mode rejects missing optional-in-legacy identity fields
        legacy_ack = {
            "ok": True,
            "runId": ev["runId"],
            "draftId": ev["draftId"],
            "step": ev["step"],
            "seq": ev["seq"],
            "revision": "r1",
        }
        ok, code, _ = editors.validate_model_frame_ack(ev, legacy_ack, base_render_revision="r0", strict=True)
        self.assertFalse(ok)
        self.assertTrue(code.startswith("MISSING_STRICT_ACK_FIELD:"))

        # Duplicate ACK rejected
        seen: set = set()
        good = _strict_ack(ev, render_rev="r1")
        ok1, _, _ = editors.validate_model_frame_ack(ev, good, base_render_revision="r0", acked_keys=seen)
        ok2, code2, info2 = editors.validate_model_frame_ack(ev, good, base_render_revision="r0", acked_keys=seen)
        self.assertTrue(ok1)
        self.assertFalse(ok2)
        self.assertEqual(code2, "DUPLICATE_ACK")
        self.assertTrue(info2["duplicate"])

        # Sender-controlled strictness: dropping or downgrading ACK contractVersion cannot bypass v2 proof!
        downgraded_ack = _strict_ack(ev, render_rev="r1", visible=True)
        downgraded_ack["contractVersion"] = "1"
        downgraded_ack.pop("contentDigest", None)
        ok_dg, code_dg, info_dg = editors.validate_model_frame_ack(ev, downgraded_ack, base_render_revision="r0")
        self.assertFalse(ok_dg)
        self.assertEqual(code_dg, "MISSING_STRICT_ACK_FIELD:contentDigest")
        self.assertFalse(info_dg["visible"])

        no_editor_ack = _strict_ack(ev, render_rev="r1", visible=True)
        no_editor_ack.pop("editor", None)
        ok_ne, code_ne, info_ne = editors.validate_model_frame_ack(ev, no_editor_ack, base_render_revision="r0")
        self.assertFalse(ok_ne)
        self.assertEqual(code_ne, "MISSING_STRICT_ACK_FIELD:editor")
        self.assertFalse(info_ne["visible"])

        no_rrev_ack = _strict_ack(ev, render_rev="r1", visible=True)
        no_rrev_ack.pop("renderRevision", None)
        no_rrev_ack.pop("revision", None)
        ok_nr, code_nr, info_nr = editors.validate_model_frame_ack(ev, no_rrev_ack, base_render_revision="r0")
        self.assertFalse(ok_nr)
        self.assertEqual(code_nr, "MISSING_STRICT_ACK_FIELD:renderRevision")
        self.assertFalse(info_nr["visible"])

        # New unsaved draft explicitly reports draftVersionState="unassigned" and forbids fake version
        ev_new = editors.build_model_frame_event(
            ctx,
            step=1,
            title="NewDraft",
            parts=[_part("P1")],
            editing=False,
            base_render_revision="r0",
            draft_id="preview_new",
            draft_version="",
        )
        self.assertEqual(ev_new["draftVersion"], "")
        self.assertEqual(ev_new["draftVersionState"], "unassigned")
        ok_fake_ver, code_fake_ver, _ = editors.validate_model_frame_ack(
            ev_new, _strict_ack(ev_new, render_rev="r1", draftVersion="fake_v1"), base_render_revision="r0"
        )
        self.assertFalse(ok_fake_ver)
        self.assertEqual(code_fake_ver, "ACK_VERSION_MISMATCH:draftVersion")

    async def test_c02_timeout_cleans_pending_and_late_frame_cannot_revive_cancelled_task(self) -> None:
        async def _timeout_emit(ev: dict):
            raise asyncio.TimeoutError("canvas timed out")

        ctx_to = _base_ctx(self.data_dir, modelFrames=True, emit=_timeout_emit)
        ok = await mesh._emit_model_frame_with_ack(
            ctx_to, draft_id="d_to", version_id="v_to", title="Timeout", parts=[_part("A")], toon_profile=None, materials={}
        )
        self.assertFalse(ok)
        self.assertEqual(ctx_to["_pendingModelFrames"], {})
        self.assertFalse(bool(ctx_to.get("canvasRendered")))

        # Late ACK after cancelToken flips during emit must be rejected
        cancel_ev = threading.Event()

        async def _late_emit(ev: dict):
            cancel_ev.set()
            return _strict_ack(ev, render_rev="r0" if ev["step"] == 0 else "r1", visible=True)

        ctx_late = _base_ctx(self.data_dir, modelFrames=True, cancelToken=cancel_ev, emit=_late_emit)
        ok_late = await mesh._emit_model_frame_with_ack(
            ctx_late, draft_id="d_late", version_id="v_late", title="Late", parts=[_part("A")], toon_profile=None, materials={}
        )
        self.assertFalse(ok_late)
        self.assertEqual(ctx_late["_lastMeshFrameError"], "LATE_FRAME_REJECTED")
        self.assertFalse(bool(ctx_late.get("canvasRendered")))
        self.assertIsNot(ctx_late.get("canvasVisible"), True)
        self.assertEqual(ctx_late["_pendingModelFrames"], {})


class TestC03C04C05C06GuardsAndRecovery(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="gc_v01012_c_guard_")
        self.data_dir = Path(self._tmp.name).resolve()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    async def test_c03_steering_seq_and_selection_change_block_stale_write(self) -> None:
        state = {"steer": 1}
        ctrl = _FakeControl("proj_c", "sess_c")

        async def _steer_during_emit(ev: dict):
            state["steer"] = 2
            return _strict_ack(ev, render_rev="render_rev_0" if ev["step"] == 0 else "render_rev_1")

        ctx = _base_ctx(
            self.data_dir,
            control=ctrl,
            modelFrames=True,
            getSteeringSeq=lambda: state["steer"],
            emit=_steer_during_emit,
        )
        res = await editors.invoke(None, "model.create", {"title": "Steered", "parts": [_part("A")]}, ctx)
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "stale_target")
        self.assertEqual(res["errorCode"], "USER_STEER_PENDING")
        self.assertTrue(res["interruptedBySteer"])
        self.assertFalse(res["canvasVisible"])
        self.assertFalse(res["canvasRendered"])
        self.assertFalse(res["previewRendered"])
        self.assertFalse(res["mutated"])
        self.assertEqual(workbench_service(AssetWorkbenchManager, self.data_dir).list_drafts(), [])

        # Resetting for a steered new callId in the same turn allows step=0 re-initialization and blue draft delivery
        editors.reset_frame_state_for_new_call(ctx, new_call_id="call_c_steer_2")
        async def _emit_after_steer(ev: dict):
            rrev = "render_rev_0" if ev["step"] == 0 else "render_rev_2"
            ctrl.revision = rrev
            if ev["step"] >= 1:
                ctrl.parts = copy.deepcopy(ev["parts"])
                ctrl.title = ev["title"]
            return _strict_ack(ev, render_rev=rrev, visible=ev["step"] >= 1)
        ctx["emit"] = _emit_after_steer
        res_new = await editors.invoke(
            None,
            "model.create",
            {"title": "SteeredBlue", "parts": [_part("A", color="#0000ff")]},
            ctx,
        )
        self.assertTrue(res_new["ok"], res_new)
        self.assertTrue(res_new["draftSaved"])
        self.assertTrue(res_new["canvasRendered"])
        self.assertTrue(res_new["canvasVisible"])
        self.assertEqual(res_new["draftVersionState"], "assigned")

        # Selection change during snapshot blocks queued stage.edit before dispatch
        ctx_sel = _base_ctx(self.data_dir, control=ctrl, selection=["PartA"])

        orig_dispatch = ctrl.dispatch_command

        async def _mutate_sel(action, payload, **kw):
            out = await orig_dispatch(action, payload, **kw)
            if action == "agent.stage_snapshot":
                ctx_sel["selection"] = ["PartB"]
            return out

        ctrl.dispatch_command = _mutate_sel  # type: ignore[method-assign]
        res_sel = await editors.invoke(
            None,
            "stage.edit",
            {"editor": "workbench", "baseRevision": "render_rev_0", "edits": [{"index": 0, "name": "A", "color": "#112233"}]},
            ctx_sel,
        )
        self.assertFalse(res_sel["ok"])
        self.assertFalse(res_sel["mutated"])
        self.assertEqual(sum(1 for a, _ in ctrl.calls if a == "agent.stage_apply"), 0)

    async def test_c04_post_write_ack_timeout_marks_unknown_and_requires_reconcile(self) -> None:
        ctrl = _FakeControl("proj_c", "sess_c", parts=[_part("Body")], timeout_apply=True)
        ctx = _base_ctx(self.data_dir, control=ctrl)
        res = await editors.invoke(
            None,
            "stage.edit",
            {"editor": "workbench", "baseRevision": "render_rev_0", "edits": [{"index": 0, "name": "Body", "color": "#ff0000"}]},
            ctx,
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "unknown")
        self.assertTrue(res["outcomeUnknown"])
        self.assertTrue(res["requiresReconcile"])
        self.assertEqual(res["reconcileAction"], "stage.read")
        self.assertFalse(res["retryAllowed"])

        # Reconcile read-back succeeds without retrying the write
        ctrl.timeout_apply = False
        rb = await editors.invoke(None, "stage.read", {"editor": "workbench"}, _base_ctx(self.data_dir, control=ctrl))
        self.assertTrue(rb["ok"])
        self.assertEqual(sum(1 for a, _ in ctrl.calls if a == "agent.stage_apply"), 1)

    async def test_c05_hard_stop_freezes_dispatch_but_free_text_never_blocked(self) -> None:
        cancel_ev = threading.Event()
        cancel_ev.set()
        ctrl = _FakeControl("proj_c", "sess_c")
        ctx_stop = _base_ctx(self.data_dir, control=ctrl, cancelToken=cancel_ev)
        r1 = await editors.invoke(None, "model.create", {"title": "ShouldStop", "parts": [_part("A")]}, ctx_stop)
        r2 = await editors.invoke(None, "model.create", {"title": "ShouldStop", "parts": [_part("A")]}, ctx_stop)
        for r in (r1, r2):
            self.assertFalse(r["ok"])
            self.assertEqual(r["status"], "cancelled")
            self.assertEqual(r["errorCode"], "CANCELLED_BY_STOP")
            self.assertFalse(r["mutated"])
        self.assertEqual(ctrl.calls, [])

        # Free-text mentioning "不要停止" / "把停止按钮改小" must NOT trigger cancel!
        ctx_text = _base_ctx(self.data_dir, instruction="不要停止，把停止按钮改小")
        r_ok = await editors.invoke(
            None,
            "model.create",
            {"title": "不要停止-把停止按钮改小", "parts": [_part("StopBtn")]},
            ctx_text,
        )
        self.assertTrue(r_ok["ok"], r_ok)
        self.assertTrue(r_ok["draftSaved"])

    async def test_c06_preview_failure_preserves_saved_draft_and_restart_recovers(self) -> None:
        ctrl = _FakeControl("proj_c", "sess_c", fail_bind=True)

        async def _emit(ev: dict):
            rrev = "render_rev_0" if ev["step"] == 0 else "render_rev_2"
            ctrl.revision = rrev
            if ev["step"] >= 1:
                ctrl.parts = copy.deepcopy(ev["parts"])
                ctrl.title = ev["title"]
            return _strict_ack(ev, render_rev=rrev)

        ctx = _base_ctx(self.data_dir, control=ctrl, modelFrames=True, emit=_emit)
        out = await editors.invoke(None, "model.create", {"title": "RecoverableLantern", "parts": [_part("Core")]}, ctx)
        self.assertEqual(out["status"], "partial")
        self.assertTrue(out["draftSaved"])
        self.assertTrue(out["localSaved"])
        self.assertFalse(out["previewRendered"])
        self.assertFalse(out["canvasRendered"])
        self.assertTrue(out["recoveryAvailable"])
        draft_id = out["draftId"]
        draft_ver = out["draftVersion"]
        self.assertEqual(draft_ver, out["draftVersionId"])

        # Simulate session restart with fresh context -> reopen by (draftId, versionId) without regenerating
        restart_ctx = _base_ctx(self.data_dir, runId="run_restart", callId="call_restart")
        reopen = await editors.invoke(
            None, "model.reopen", {"draftId": draft_id, "versionId": draft_ver}, restart_ctx
        )
        self.assertTrue(reopen["ok"], reopen)
        self.assertEqual(reopen["data"]["draftId"], draft_id)
        self.assertEqual(reopen["data"]["versionId"], draft_ver)
        self.assertFalse(reopen["data"]["isHistoricalVersion"])
        self.assertEqual(reopen["data"]["parts"][0]["name"], "Core")


class TestD04D07D11SurfacesAndDeliveryModes(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="gc_v01012_c_surf_")
        self.base = Path(self._tmp.name).resolve()
        self.data_dir = self.base / "data"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.web_root = self.base / "web_game"
        self.web_root.mkdir(parents=True, exist_ok=True)
        self.mgr = WebPreviewManager()

    def tearDown(self) -> None:
        self.mgr.stop_all()
        self._tmp.cleanup()

    async def test_d04_stage_refine_same_name_two_towers_preserves_pose_and_neighbor(self) -> None:
        tower_a_parts = [_part("Base", y=0.5, color="#888888"), _part("Roof", y=1.5, color="#aa3333")]
        tower_b_parts = [_part("Base", y=0.5, color="#888888"), _part("Roof", y=1.5, color="#aa3333")]
        neighbor = {
            "objectId": "obj_bridge",
            "assetId": "asset_bridge",
            "name": "石桥",
            "pos": [10, 0, 0],
            "rot": [0, 0, 0],
            "parts": [_part("Deck")],
        }
        tower_a = {
            "objectId": "tower_west",
            "assetId": "asset_tower_w",
            "name": "哨塔",
            "pos": [4, 0, 2],
            "rot": [0, 1.57, 0],
            "parts": tower_a_parts,
        }
        tower_b = {
            "objectId": "tower_east",
            "assetId": "asset_tower_e",
            "name": "哨塔",
            "pos": [-4, 0, 2],
            "rot": [0, 0, 0],
            "parts": tower_b_parts,
        }
        ctrl = _FakeControl(
            "proj_c",
            "sess_c",
            editor="map",
            placements=[tower_a, tower_b, neighbor],
        )
        ctx = _base_ctx(self.data_dir, control=ctrl)
        res = await editors.invoke(
            None,
            "stage.refine",
            {
                "objectId": "tower_west",
                "baseRevision": "render_rev_0",
                "edits": [{"index": 1, "name": "Roof", "color": "#2266dd"}],
            },
            ctx,
        )
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["undoToken"].startswith("stage_"))
        by_id = {p["objectId"]: p for p in ctrl.placements}
        # Only tower_west's roof changed; pose preserved
        self.assertEqual(by_id["tower_west"]["pos"], [4, 0, 2])
        self.assertEqual(by_id["tower_west"]["rot"], [0, 1.57, 0])
        self.assertEqual(by_id["tower_west"]["parts"][1]["color"], "#2266dd")
        # Same-name tower_east and neighbor untouched byte-for-byte
        self.assertEqual(by_id["tower_east"], tower_b)
        self.assertEqual(by_id["obj_bridge"], neighbor)

    def test_d07_web_takeover_defers_reload_and_failed_build_keeps_last_working(self) -> None:
        initialize_web_project(self.web_root, project_id="proj_web")
        seq1 = self.mgr.next_build_seq(project_id="proj_web")
        b1 = build_web_project(self.web_root, project_id="proj_web")
        self.assertTrue(b1["ok"], b1)
        self.mgr.record_build(project_id="proj_web", build_result=b1, build_seq=seq1)
        started = self.mgr.start(
            project_id="proj_web",
            serve_dir=b1["snapshotDir"],
            artifact_id=b1["artifactId"],
            source_revision=b1["sourceRevision"],
            artifact_digest=b1["artifactDigest"],
        )
        self.assertTrue(started["ok"])

        # User takes over preview control
        self.mgr.set_user_takeover(project_id="proj_web", taken_over=True, reason="user_playing")
        seq2 = self.mgr.next_build_seq(project_id="proj_web")
        (self.web_root / "src" / "main.js").write_text("console.log('v2');\n", encoding="utf-8")
        b2 = build_web_project(self.web_root, project_id="proj_web")
        self.assertTrue(b2["ok"], b2)
        self.mgr.record_build(project_id="proj_web", build_result=b2, build_seq=seq2)

        # Non-forced start MUST preserve user's running v1 preview!
        deferred = self.mgr.start(
            project_id="proj_web",
            serve_dir=b2["snapshotDir"],
            artifact_id=b2["artifactId"],
            source_revision=b2["sourceRevision"],
            artifact_digest=b2["artifactDigest"],
        )
        self.assertTrue(deferred["ok"])
        self.assertTrue(deferred["deferredReload"])
        self.assertTrue(deferred["preservedRunning"])
        self.assertTrue(deferred["newBuildAvailable"])
        self.assertEqual(deferred["staleReason"], "user_takeover_deferred")
        self.assertEqual(deferred["artifactId"], b1["artifactId"])
        self.assertEqual(deferred["inputOwner"], "user")

        st = self.mgr.status(project_id="proj_web")
        self.assertTrue(st["newBuildAvailable"])
        self.assertTrue(st["showingStalePreview"])
        self.assertEqual(st["staleReason"], "newer_build_available")
        self.assertEqual(st["artifactId"], b1["artifactId"])

        # Failed build preserves last working artifact and marks build_failed
        seq3 = self.mgr.next_build_seq(project_id="proj_web")
        self.mgr.record_build(
            project_id="proj_web",
            build_result={"ok": False, "error": "syntax error", "sourceRevision": "rev_bad"},
            build_seq=seq3,
        )
        st_fail = self.mgr.status(project_id="proj_web")
        self.assertTrue(st_fail["lastBuildFailed"])
        self.assertTrue(st_fail["showingStalePreview"])
        self.assertEqual(st_fail["staleReason"], "build_failed")
        self.assertEqual(st_fail["artifactId"], b1["artifactId"])

        # Explicit user force_reload switches cleanly to b2
        reloaded = self.mgr.start(
            project_id="proj_web",
            serve_dir=b2["snapshotDir"],
            artifact_id=b2["artifactId"],
            source_revision=b2["sourceRevision"],
            artifact_digest=b2["artifactDigest"],
            force_reload=True,
        )
        self.assertTrue(reloaded["ok"])
        self.assertFalse(reloaded.get("deferredReload", False))
        self.assertEqual(reloaded["artifactId"], b2["artifactId"])

    async def test_d11_honest_delivery_mode_atomic_vs_batch_display_no_fake_delay(self) -> None:
        events: list[dict] = []

        async def _emit(ev: dict):
            events.append(ev)
            return _strict_ack(ev, render_rev=f"rev_{ev['step']}")

        # Single atomic response -> atomic_final
        t0 = time.perf_counter()
        ctx_atomic = _base_ctx(self.data_dir, modelFrames=True, emit=_emit)
        r_atomic = await editors.invoke(
            None, "model.create", {"title": "AtomicBox", "parts": [_part("Box")]}, ctx_atomic
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertTrue(r_atomic["ok"])
        self.assertEqual(r_atomic["deliveryMode"], "atomic_final")
        self.assertLess(elapsed_ms, 500.0)

        # Single model response containing multiple batches -> batch_display (NOT streaming_incremental!)
        events.clear()
        ctx_batch = _base_ctx(self.data_dir, runId="run_batch", callId="call_batch", modelFrames=True, emit=_emit)
        r_batch = await editors.invoke(
            None,
            "model.create",
            {"title": "BatchedPavilion", "batches": [[_part("Base")], [_part("Roof", y=1.5)]]},
            ctx_batch,
        )
        self.assertTrue(r_batch["ok"])
        self.assertEqual(r_batch["deliveryMode"], "batch_display")
        self.assertEqual([e["step"] for e in events], [0, 1, 2])
        self.assertTrue(all(e["deliveryMode"] == "batch_display" for e in events))


if __name__ == "__main__":
    unittest.main()
