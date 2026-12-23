"""Batch 2.3.1 regression gates covering P0-01..P0-06 and P1-01..P1-05."""

from __future__ import annotations

import asyncio
import json
import sys
import time
import unittest
from pathlib import Path
from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
for p in (str(ROOT), str(ROOT / "backend")):
    if p not in sys.path:
        sys.path.insert(0, p)

from gas.agent.runtime.loop import _visual_state, decide, run
from gas.agent.runtime.scene import _Scene
from gas.engines.viewport_stream import ViewportStreamManager
from gas.engines.voice_realtime import VoiceRealtimeEngine


class _SlowBridge:
    def __init__(self, responses: list[dict]):
        self.responses = list(responses)
        self.calls: list[str] = []
        self.gates: list[asyncio.Event] = []
        self.started: list[asyncio.Event] = []

    def add_gate(self) -> tuple[asyncio.Event, asyncio.Event]:
        started = asyncio.Event()
        gate = asyncio.Event()
        self.started.append(started)
        self.gates.append(gate)
        return started, gate

    async def execute_luau(self, code: str) -> dict:
        idx = len(self.calls)
        self.calls.append(code)
        if idx < len(self.started):
            self.started[idx].set()
        if idx < len(self.gates):
            await self.gates[idx].wait()
        resp = self.responses[idx] if idx < len(self.responses) else {"ok": False}
        return {"ok": True, "result": json.dumps(resp, ensure_ascii=False)}


class TestBatch231Gates(unittest.IsolatedAsyncioTestCase):
    async def test_p0_idempotent_empty_clear_and_generation_bump(self) -> None:
        vp = ViewportStreamManager(studio_bridge=SimpleNamespace(execute_luau=AsyncMock()))
        self.assertEqual(vp.get_highlight_version(), 0)
        # Clearing when already empty is a no-op on highlightVersion
        vp.set_local_highlight(None)
        vp.set_local_highlight({})
        self.assertEqual(vp.get_highlight_version(), 0)
        # Generation bump when empty does not bump highlightVersion
        with vp._lock:
            vp._bump_generation_locked()
        self.assertEqual(vp.get_highlight_version(), 0)
        # Setting a target bumps version to 1; setting identical target is idempotent
        vp.set_local_highlight({"instanceId": "id_1", "fullName": "Workspace.A", "level": "outer"})
        self.assertEqual(vp.get_highlight_version(), 1)
        vp.set_local_highlight({"instanceId": "id_1", "fullName": "Workspace.A", "level": "outer"})
        self.assertEqual(vp.get_highlight_version(), 1)
        # Clearing non-empty bumps version to 2; clearing again stays 2
        vp.set_local_highlight(None)
        self.assertEqual(vp.get_highlight_version(), 2)
        vp.set_local_highlight(None)
        self.assertEqual(vp.get_highlight_version(), 2)

    async def test_p0_late_pick_rejected_after_clear_or_newer_selection(self) -> None:
        bridge = _SlowBridge(
            [
                {
                    "ok": True,
                    "name": "OldTree",
                    "fullName": "Workspace.OldTree",
                    "instanceId": "gc_old",
                    "box": {"u1": 0.1, "v1": 0.1, "u2": 0.2, "v2": 0.2},
                    "outerBox": {"u1": 0.1, "v1": 0.1, "u2": 0.2, "v2": 0.2},
                }
            ]
        )
        started, gate = bridge.add_gate()
        vp = ViewportStreamManager(studio_bridge=bridge)

        task = asyncio.create_task(vp.pick_at_uv(0.5, 0.5))
        await started.wait()

        # User picks a new candidate before slow pick_at_uv returns
        vp.set_local_highlight({"instanceId": "gc_new", "fullName": "Workspace.NewTree", "level": "outer"})
        ver_before = vp.get_highlight_version()
        gate.set()
        res = await task

        self.assertFalse(res["ok"])
        self.assertTrue(res.get("stale"))
        self.assertEqual(res.get("errorCode"), "STALE_PICK")
        self.assertEqual(vp.get_highlight_version(), ver_before)
        hl = vp.get_local_highlight()
        self.assertIsNotNone(hl)
        self.assertEqual(hl["instanceId"], "gc_new")

    async def test_p1_01_voice_realtime_has_no_natural_language_sleep_word_interception(self) -> None:
        import inspect
        src_fusion = inspect.getsource(VoiceRealtimeEngine._run_fusion_auto_bridge)
        src_hybrid = inspect.getsource(VoiceRealtimeEngine._run_local_hybrid_bridge)
        self.assertNotIn("match_sleep_word", src_fusion)
        self.assertNotIn("match_sleep_word", src_hybrid)

    async def test_p1_02_scene_resolve_rejects_mismatched_or_unknown_observation_before_targetref(self) -> None:
        ctx = {
            "projectId": "p1",
            "studioId": "s1",
            "studioFile": "test.rbxl",
            "studioTarget": "s1",
            "sessionId": "sess_1",
            "sceneIdentity": "scene_A",
            "sceneSelection": [],
            "_sceneIdentityKey": "scene_A",
            "_observations": {
                "obs_1": {
                    "observationId": "obs_1",
                    "studioId": "s1",
                    "sceneIdentityKey": "scene_A",
                    "frameId": 10,
                    "generation": 1,
                    "streamGeneration": 1,
                    "candidates": [{"id": "gc_1", "name": "Tree", "path": "Workspace.Tree"}],
                },
                "obs_2": {
                    "observationId": "obs_2",
                    "studioId": "s1",
                    "sceneIdentityKey": "scene_A",
                    "frameId": 11,
                    "generation": 1,
                    "streamGeneration": 1,
                    "candidates": [{"id": "gc_2", "name": "Rock", "path": "Workspace.Rock"}],
                },
            },
            "_targetRefs": {
                "tref_1": {
                    "observationId": "obs_1",
                    "studioId": "s1",
                    "sceneIdentityKey": "scene_A",
                    "frameId": 10,
                    "generation": 1,
                    "streamGeneration": 1,
                    "primary": {"id": "gc_1", "name": "Tree", "path": "Workspace.Tree"},
                }
            },
        }
        scene = _Scene(SimpleNamespace(execute_luau=AsyncMock()), ctx)
        # Unknown observationId must be rejected even if candidate matches _targetRefs
        res_missing = await scene.resolve({"candidate": "tref_1", "observationId": "obs_missing"})
        self.assertFalse(res_missing["ok"])
        self.assertEqual(res_missing["errorCode"], "OBSERVATION_NOT_FOUND")
        # Mismatched observationId (obs_2 vs tref_1 from obs_1) must be rejected as STALE_OBSERVATION
        res_mismatch = await scene.resolve({"candidate": "tref_1", "observationId": "obs_2"})
        self.assertFalse(res_mismatch["ok"])
        self.assertEqual(res_mismatch["errorCode"], "STALE_OBSERVATION")

    async def test_p1_03_sync_selection_and_fly_to_target_instance_id_strict(self) -> None:
        bridge = _SlowBridge([{"ok": False, "error": "TARGET_NOT_FOUND"}, {"ok": False, "error": "NOT_FOUND"}])
        vp = ViewportStreamManager(studio_bridge=bridge)
        await vp.sync_selection_to_studio(instance_id="gc_missing", full_name="Workspace.Tree")
        self.assertIn("if not found and #wantId == 0 and #wantPath > 0 then", bridge.calls[0])
        await vp._fly_to_target(
            {"name": "Tree", "fullName": "Workspace.Tree", "instanceId": "gc_missing"},
            None,
            all_candidates=[{"name": "Tree", "fullName": "Workspace.Tree", "instanceId": "gc_missing", "box2d": [0.1, 0.2, 0.3, 0.4]}],
        )
        self.assertIn("if #wantId > 0 then", bridge.calls[1])
        self.assertIn("elseif #\"Workspace.Tree\" > 0 then", bridge.calls[1])

    async def test_p1_04_camera_wall_clock_and_age_ms(self) -> None:
        vp = ViewportStreamManager(studio_bridge=SimpleNamespace(execute_luau=AsyncMock()))
        vp.set_camera_snapshot({"position": [1, 2, 3], "lookVector": [0, 0, -1], "fov": 70})
        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        vp._ingest_bgr_frame(frame, time.perf_counter())
        snap = vp.get_frame(1)
        self.assertIsNotNone(snap)
        self.assertEqual(snap["alignment"], "camera_aligned")
        self.assertIsNotNone(snap["cameraCapturedAt"])
        self.assertLess(abs(snap["capturedAt"] - snap["cameraCapturedAt"]), 1.0)
        self.assertIsNotNone(snap["cameraAgeMs"])
        self.assertGreaterEqual(snap["cameraAgeMs"], 0.0)
        self.assertLessEqual(snap["cameraAgeMs"], 350.0)

    async def test_p1_05_visual_state_resets_on_new_image_and_preserves_by_evidence_id(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            img1 = Path(td) / "e1.png"
            img2 = Path(td) / "e2.png"
            img1.write_bytes(b"fake1")
            img2.write_bytes(b"fake2")

            ctx = {
                "runId": "r1",
                "visualState": {
                    "imageCaptured": True,
                    "imagePrepared": True,
                    "imageSubmitted": True,
                    "imageResponseReceived": True,
                    "visualReviewed": True,
                    "reviewStatus": "reviewed",
                    "visualAssessment": {"evidenceId": "ev_1", "status": "reviewed", "visibility": "full"},
                    "assessmentsByEvidenceId": {"ev_1": {"evidenceId": "ev_1", "status": "reviewed", "visibility": "full"}},
                    "latestSubmittedEvidenceIds": ["ev_1"],
                },
                "_pendingVisualAttachments": [{"path": str(img2), "evidenceId": "ev_2", "sha256": "abc", "bytes": 5}],
            }
            fake_client = SimpleNamespace(
                supports_images=lambda: True,
                binding=dataclass(type("_B", (), {"provider": "test", "model": "test"}))(),
                ask=AsyncMock(return_value={"text": '{"kind":"reply","message":"ok"}', "usage": None}),
            )
            fake_acc = SimpleNamespace(add_usage=lambda *a, **kw: None, add_cli_result=lambda *a, **kw: None)
            fake_agent = SimpleNamespace(journal=SimpleNamespace(event=lambda *a, **kw: None))
            await decide(fake_client, "{}", fake_acc, ctx, fake_agent)

            vs = _visual_state(ctx)
            # Before model confirms ev_2, previous ev_1 assessment must NOT leak as current visualAssessment
            self.assertIsNone(vs["visualAssessment"])
            self.assertFalse(vs["visualReviewed"])
            self.assertEqual(vs["reviewStatus"], "pending")
            self.assertEqual(vs["latestSubmittedEvidenceIds"], ["ev_2"])
            # Historical assessment for ev_1 remains intact in assessmentsByEvidenceId
            self.assertIn("ev_1", vs["assessmentsByEvidenceId"])


if __name__ == "__main__":
    unittest.main()
