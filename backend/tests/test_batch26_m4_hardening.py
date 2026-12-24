"""Batch 2.6 M4 hardening regression tests.

Covers all 5 P1 findings from the 7th independent review (73cb072):
  P1-01: Stream generation change during scene.patch prepare() with NO manual highlight
         aborts with stale_target / TARGET_GENERATION_CHANGED and 0 writes.
  P1-02: Same GameCraftObjectId / gc_id reused on a replacement instance (different path,
         same path, or duplicate coexistence) is rejected via instanceHandle with 0 writes,
         while normal rename/reparent of the same instance keeps its instanceHandle and succeeds.
  P1-03: AI-observed live frame is pinned on capture, survives 32+ frame rollover, releases on
         turn end / generation bump / TTL / count cap; sync_camera_from_studio aligns future
         frames without ever backfilling older frames.
  P1-04: TARGET_PENDING awaits event-driven pick settlement with 0 model calls during wait,
         and blocks cleanly on timeout instead of spinning 16 model calls.
  P1-05: evidence.compare normalizes lookAt & lookVector cameras (catching FOV/viewport deltas)
         and rejects studio_mismatch and scene_mismatch even within the same project/session.
"""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import numpy as np

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from gas.agent.runtime import evidence, intake, loop, scene, scene_luau, tools, transactions  # noqa: E402
from gas.agent.runtime.contracts import Binding, Decision  # noqa: E402
from gas.agent.runtime.journal import Journal  # noqa: E402
from gas.agent.workflow import SteerBroker  # noqa: E402
from gas.engines.viewport_stream import ViewportStreamManager  # noqa: E402


def _make_journal(td: Path) -> Journal:
    db_path = str(td / "journal.sqlite3")

    def _connect():
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    return Journal(SimpleNamespace(_connect=_connect))


class _DummyPolicy:
    max_steps_per_turn = 16

    def check_turn_budget(self, step: int, _tokens: int):
        return (step <= 16, "")


class _DummyDB:
    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []

    def list_messages(self, _sid: str, limit: int = 16):
        return list(self.messages)

    def add_message(self, _sid: str, role: str, content: str, **kwargs: Any):
        msg = {"id": f"m_{len(self.messages) + 1}", "role": role, "content": content, "meta": kwargs.get("meta") or {}}
        self.messages.append(msg)
        return msg

    def update_session(self, _sid: str, **_kwargs: Any):
        return None

    def get_session_memory(self, _sid: str):
        return None


class _DummyRulesStore:
    def build_prompt_block(self, **_kwargs: Any):
        return ("", [])


def _extract_scene_payload(script: str) -> dict[str, Any] | None:
    m = re.search(r"JSONDecode\(\[=*\[(.*?)\]=*\]\)", script, re.S)
    if m is None:
        return None
    return json.loads(m.group(1))


class _FakeStudioV2:
    """In-memory Studio simulator supporting instanceHandle, duplicates, and camera sync."""

    def __init__(self) -> None:
        self.studio_id = "studio-1"
        self.identity = {"placeId": 1001, "gameId": 2002, "name": "MapA"}
        self.selection: list[str] = ["gc_left"]
        self.parts_list: list[dict[str, Any]] = [
            {
                "id": "gc_left",
                "instanceHandle": "debug:handle_left_1",
                "name": "Tree",
                "className": "Part",
                "path": "Workspace.Left.Tree",
                "position": [-10.0, 2.0, 0.0],
                "rotation": [0.0, 0.0, 0.0],
                "size": [4.0, 8.0, 4.0],
                "color": "#228B22",
                "rgb": [34, 139, 34],
                "frame": [-10.0, 2.0, 0.0, 1, 0, 0, 0, 1, 0, 0, 0, 1],
                "material": "Plastic",
                "transparency": 0.0,
                "canCollide": True,
                "locked": False,
                "anchored": True,
                "shape": "Block",
                "revision": "",
            },
            {
                "id": "gc_right",
                "instanceHandle": "debug:handle_right_1",
                "name": "Tree",
                "className": "Part",
                "path": "Workspace.Right.Tree",
                "position": [10.0, 2.0, 0.0],
                "rotation": [0.0, 0.0, 0.0],
                "size": [4.0, 8.0, 4.0],
                "color": "#2E8B57",
                "rgb": [46, 139, 87],
                "frame": [10.0, 2.0, 0.0, 1, 0, 0, 0, 1, 0, 0, 0, 1],
                "material": "Plastic",
                "transparency": 0.0,
                "canCollide": True,
                "locked": False,
                "anchored": True,
                "shape": "Block",
                "revision": "",
            },
        ]
        self.camera: dict[str, Any] = {
            "position": [0.0, 12.0, 24.0],
            "lookVector": [0.0, -0.35, -0.9367],
            "fov": 70.0,
            "viewportSize": [1280, 720],
        }
        self.write_count = 0
        self.on_read: Any = None
        self.payloads: list[dict[str, Any]] = []

    def get_part(self, pid: str) -> dict[str, Any] | None:
        return next((p for p in self.parts_list if p["id"] == pid), None)

    async def list_studios(self, **_kwargs: Any) -> list[dict[str, Any]]:
        return [{"id": self.studio_id, "mode": "Edit", "connected": True, "file": "map.rbxl", "name": "MapA"}]

    def _state_for_scope(self, scope: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
        if scope.get("ids"):
            ids = list(scope["ids"])
            exp_handles = scope.get("expectedHandles") if isinstance(scope.get("expectedHandles"), dict) else {}
            found = []
            for target_id in ids:
                matches = [p for p in self.parts_list if p["id"] == target_id]
                if len(matches) > 1:
                    return None, "Duplicate object id"
                if not matches:
                    return None, "Missing target"
                part = matches[0]
                exp_h = exp_handles.get(target_id)
                if exp_h and part.get("instanceHandle") and part["instanceHandle"] != exp_h:
                    return None, "Instance handle changed"
                found.append(dict(part))
            return {"model": None, "parts": found, "roots": [p["id"] for p in found]}, None
        found = [dict(p) for p in self.parts_list if p["id"] in self.selection]
        return {"model": None, "parts": found, "roots": [p["id"] for p in found]}, None

    async def execute_luau(self, script: str, **_kwargs: Any) -> dict[str, Any]:
        q = _extract_scene_payload(script)
        if q is None:
            if "workspace.CurrentCamera" in script and "lookVector" in script:
                return dict(self.camera)
            return {"ok": False, "error": "Unsupported raw Luau"}
        self.payloads.append(q)
        op = q.get("op")
        req = q.get("request")
        if op == "bind":
            return {"request": req, "ok": True, "identity": self.identity, "selection": list(self.selection)}
        if op == "read":
            if callable(self.on_read):
                cb = self.on_read
                self.on_read = None
                res = cb(q)
                if asyncio.iscoroutine(res):
                    await res
            state, err = self._state_for_scope(q.get("scope") or {})
            if err:
                return {"request": req, "ok": False, "error": err}
            return {"request": req, "ok": True, "state": state}
        if op == "resolve":
            right = self.get_part("gc_right")
            cands = []
            if right:
                cands.append(
                    {
                        "candidateId": "01",
                        "instanceId": right["id"],
                        "id": right["id"],
                        "instanceHandle": right["instanceHandle"],
                        "name": right["name"],
                        "fullName": right["path"],
                        "className": right["className"],
                    }
                )
            return {
                "request": req,
                "ok": True,
                "viewportSize": list(self.camera["viewportSize"]),
                "camera": dict(self.camera),
                "candidates": cands,
            }
        if op == "write":
            self.write_count += 1
            if q.get("action") == "patch":
                for c in q["changes"]:
                    part = self.get_part(c["id"])
                    assert part is not None
                    for k, v in c["set"].items():
                        part[k] = v
                    part["revision"] = q["token"]
                return {"request": req, "ok": True}
            return {"request": req, "ok": True}
        if op == "verify":
            state, err = self._state_for_scope(q.get("scope") or {})
            if err:
                return {"request": req, "ok": False, "error": err}
            return {"request": req, "ok": True, "matched": True, "state": state}
        return {"request": req, "ok": False, "error": f"Unknown op {op}"}


def _make_ctx(tmp_path: Path, studio: _FakeStudioV2, *, run_id: str = "run_b26", call_id: str = "call_1") -> dict[str, Any]:
    return {
        "projectId": "proj_1",
        "sessionId": "sess_1",
        "runId": run_id,
        "callId": call_id,
        "dataDir": str(tmp_path),
        "studioId": studio.studio_id,
        "studioFile": "map.rbxl",
        "studioTarget": {"file": "map.rbxl", "name": "MapA", "placeName": None, "placeId": None, "universeId": None},
        "sceneIdentity": dict(studio.identity),
        "sceneSelection": list(studio.selection),
        "selection": [],
        "allowStudio": True,
        "context_ok": lambda: True,
    }


def _ingest_frame(
    vs: ViewportStreamManager,
    *,
    color: tuple[int, int, int] = (40, 120, 60),
    camera: dict[str, Any] | None = None,
    keep_existing_camera: bool = False,
) -> dict[str, Any]:
    if not keep_existing_camera:
        vs.set_camera_snapshot(camera)
    frame = np.zeros((180, 320, 3), dtype=np.uint8)
    frame[:, :] = color
    vs._ingest_bgr_frame(frame, time.perf_counter())
    snap = vs.get_latest_frame_snapshot()
    assert snap is not None
    return snap


def _png_bytes(w: int = 32, h: int = 32, marker: bytes = b"A") -> bytes:
    return b"\x89PNG\r\n\x1a\n" + b"\x00" * 8 + w.to_bytes(4, "big") + h.to_bytes(4, "big") + marker * 16


class Batch26M4HardeningTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------------
    # P1-01: Stream generation change during patch without manual highlight
    # ------------------------------------------------------------------

    async def test_generation_change_during_patch_without_highlight_aborts_stale_target(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            studio = _FakeStudioV2()
            vs = ViewportStreamManager(studio)
            self.assertEqual(vs.get_highlight_version(), 0)
            snap = _ingest_frame(vs, camera=studio.camera)
            agent = SimpleNamespace(
                studio_bridge=studio,
                viewport_stream=vs,
                journal=_make_journal(tmp_path),
                write_lock=asyncio.Lock(),
                steer_broker=SteerBroker(),
            )
            ctx = _make_ctx(tmp_path, studio, run_id="run_p101", call_id="call_p101")
            ctx["expectedHighlightVersion"] = vs.get_highlight_version()

            res_resolve = await scene.invoke(
                agent,
                "scene.resolve",
                {"frameId": snap["frameId"], "generation": snap["generation"], "uv": [0.75, 0.5]},
                ctx,
            )
            self.assertTrue(res_resolve["ok"])
            tref = res_resolve["data"]["targetRef"]

            res_inspect = await scene.invoke(agent, "scene.inspect", {"targetRef": tref}, ctx)
            self.assertTrue(res_inspect["ok"])
            fp = res_inspect["data"]["parts"][0]["fingerprint"]

            def _bump_gen_during_prepare(_q: dict[str, Any]) -> None:
                with vs._lock:
                    vs._bump_generation_locked()

            studio.on_read = _bump_gen_during_prepare
            decision = Decision(
                kind="call",
                message="",
                tool="scene.patch",
                args={"targetRef": tref, "changes": [{"id": "gc_right", "fingerprint": fp, "set": {"color": "#FF0000"}}]},
            )
            registry = {"scene.patch": (scene.SCHEMAS["scene.patch"], scene.invoke)}
            out = await transactions.execute(agent, ctx, decision, registry, step=1)
            self.assertFalse(out["ok"])
            self.assertEqual(out["status"], "stale_target")
            self.assertEqual(out["code"], "TARGET_GENERATION_CHANGED")
            self.assertEqual(vs.get_highlight_version(), 0)
            self.assertEqual(studio.write_count, 0)
            self.assertEqual(studio.get_part("gc_right")["color"], "#2E8B57")

            db_path = tmp_path / "scene_operations.sqlite3"
            if db_path.exists():
                with closing(sqlite3.connect(db_path)) as conn:
                    sent_rows = conn.execute("SELECT COUNT(*) FROM scene_ops WHERE status='sent'").fetchone()[0]
                    self.assertEqual(sent_rows, 0)

    # ------------------------------------------------------------------
    # P1-02: Same-ID replacement rejected; normal rename/move allowed
    # ------------------------------------------------------------------

    async def test_same_id_replacement_rejected_and_normal_rename_allowed(self) -> None:
        self.assertIn("instanceHandle", scene_luau.SCRIPT)
        self.assertIn("expectedHandles", scene_luau.SCRIPT)

        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            studio = _FakeStudioV2()
            vs = ViewportStreamManager(studio)
            snap = _ingest_frame(vs, camera=studio.camera)
            agent = SimpleNamespace(studio_bridge=studio, viewport_stream=vs)
            ctx = _make_ctx(tmp_path, studio)

            res_resolve = await scene.invoke(
                agent,
                "scene.resolve",
                {"frameId": snap["frameId"], "generation": snap["generation"], "uv": [0.75, 0.5]},
                ctx,
            )
            self.assertTrue(res_resolve["ok"])
            tref = res_resolve["data"]["targetRef"]

            res_inspect = await scene.invoke(agent, "scene.inspect", {"targetRef": tref}, ctx)
            self.assertTrue(res_inspect["ok"])
            fp = res_inspect["data"]["parts"][0]["fingerprint"]

            # Case 1: Delete original & create replacement at different path with SAME gc_right ID
            orig_right = dict(studio.get_part("gc_right"))
            studio.parts_list = [p for p in studio.parts_list if p["id"] != "gc_right"]
            studio.parts_list.append(
                {
                    **orig_right,
                    "instanceHandle": "debug:handle_replacement_2",
                    "name": "Replacement",
                    "path": "Workspace.Other.Replacement",
                }
            )
            self.assertFalse((await scene.invoke(agent, "scene.inspect", {"targetRef": tref}, ctx))["ok"])
            ctx["callId"] = "call_rep_diff_path"
            res_p1 = await scene.invoke(
                agent,
                "scene.patch",
                {"targetRef": tref, "changes": [{"id": "gc_right", "fingerprint": fp, "set": {"color": "#FF0000"}}]},
                ctx,
            )
            self.assertFalse(res_p1["ok"])
            self.assertEqual(studio.write_count, 0)

            # Case 2: Replacement at SAME name & SAME path with SAME gc_right ID (different instanceHandle)
            studio.parts_list = [p for p in studio.parts_list if p["id"] != "gc_right"]
            studio.parts_list.append(
                {
                    **orig_right,
                    "instanceHandle": "debug:handle_replacement_3",
                }
            )
            self.assertFalse((await scene.invoke(agent, "scene.inspect", {"targetRef": tref}, ctx))["ok"])
            ctx["callId"] = "call_rep_same_path"
            res_p2 = await scene.invoke(
                agent,
                "scene.patch",
                {"targetRef": tref, "changes": [{"id": "gc_right", "fingerprint": fp, "set": {"color": "#FF0000"}}]},
                ctx,
            )
            self.assertFalse(res_p2["ok"])
            self.assertEqual(studio.write_count, 0)

            # Case 3: Duplicate same-ID coexistence rejected
            studio.parts_list.append(dict(orig_right))
            self.assertFalse((await scene.invoke(agent, "scene.inspect", {"targetRef": tref}, ctx))["ok"])
            self.assertEqual(studio.write_count, 0)

            # Case 4: Restore original instanceHandle, rename & reparent (normal edit of SAME instance) -> ALLOWED
            studio.parts_list = [p for p in studio.parts_list if p["id"] != "gc_right"]
            studio.parts_list.append(
                {
                    **orig_right,
                    "name": "TreeRenamed",
                    "path": "Workspace.MovedFolder.TreeRenamed",
                }
            )
            res_inspect_renamed = await scene.invoke(agent, "scene.inspect", {"targetRef": tref}, ctx)
            self.assertTrue(res_inspect_renamed["ok"])
            fp_renamed = res_inspect_renamed["data"]["parts"][0]["fingerprint"]
            ctx["callId"] = "call_patch_renamed"
            res_patch_renamed = await scene.invoke(
                agent,
                "scene.patch",
                {"targetRef": tref, "changes": [{"id": "gc_right", "fingerprint": fp_renamed, "set": {"color": "#00FF00"}}]},
                ctx,
            )
            self.assertTrue(res_patch_renamed["ok"])
            self.assertEqual(studio.write_count, 1)
            self.assertEqual(studio.get_part("gc_right")["color"], "#00FF00")

    # ------------------------------------------------------------------
    # P1-03: Pinned AI frame survives rollover + camera sync without backfill
    # ------------------------------------------------------------------

    async def test_captured_live_frame_pinned_survives_rollover_and_releases(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            studio = _FakeStudioV2()
            vs = ViewportStreamManager(studio)
            agent = SimpleNamespace(studio_bridge=studio, viewport_stream=vs)
            ctx = _make_ctx(Path(td), studio, run_id="run_pin_1")

            snap1 = _ingest_frame(vs, color=(20, 120, 40), camera=studio.camera)
            cap = await scene.invoke(agent, "scene.capture", {"useLiveFrame": True, "label": "observe"}, ctx)
            self.assertTrue(cap["ok"])
            self.assertEqual(cap["data"]["frameId"], snap1["frameId"])
            self.assertEqual(cap["data"]["alignment"], "camera_aligned")

            # Push 45 frames (> 32 ring buffer) while model thinks
            for i in range(45):
                _ingest_frame(vs, color=(20 + (i % 40), 120, 40), camera=studio.camera)

            # Frame 1 must still resolve cleanly because it was pinned on capture
            res_resolve = await scene.invoke(
                agent,
                "scene.resolve",
                {"frameId": snap1["frameId"], "generation": snap1["generation"], "uv": [0.75, 0.5]},
                ctx,
            )
            self.assertTrue(res_resolve["ok"])
            self.assertTrue(res_resolve["data"]["editable"])
            self.assertEqual(res_resolve["data"]["alignment"], "camera_aligned")

            # Release by owner removes the pin -> frame 1 is now gone
            released = vs.release_pinned_frames(owner="run_pin_1")
            self.assertEqual(released, 1)
            self.assertIsNone(vs.get_frame(snap1["frameId"], generation=snap1["generation"]))

            # Verify bounded pin count & TTL expiry
            vs._pin_max_count = 3
            pinned_ids = []
            for i in range(5):
                s = _ingest_frame(vs, color=(10 + i, 50, 50), camera=studio.camera)
                vs.pin_frame(s["frameId"], generation=s["generation"], owner="cap_test", ttl_sec=60.0)
                pinned_ids.append(s["frameId"])
            self.assertLessEqual(len(vs._pinned_frames), 3)

            s_ttl = _ingest_frame(vs, color=(99, 99, 99), camera=studio.camera)
            vs.pin_frame(s_ttl["frameId"], generation=s_ttl["generation"], owner="ttl_test", ttl_sec=0.05)
            # Evict s_ttl from ring buffer too
            for i in range(35):
                _ingest_frame(vs, color=(i % 200, 10, 10), camera=studio.camera)
            await asyncio.sleep(0.08)
            self.assertIsNone(vs.get_frame(s_ttl["frameId"], generation=s_ttl["generation"]))

    async def test_sync_camera_from_studio_aligns_future_frames_without_backfill(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            studio = _FakeStudioV2()
            vs = ViewportStreamManager(studio)
            agent = SimpleNamespace(studio_bridge=studio, viewport_stream=vs)
            ctx = _make_ctx(Path(td), studio)

            # Frame 1 captured before camera sync -> image_only
            snap1 = _ingest_frame(vs, color=(10, 20, 30), camera=None)
            self.assertEqual(snap1["alignment"], "image_only")

            cam = await vs.sync_camera_from_studio()
            self.assertIsNotNone(cam)
            self.assertEqual(cam["position"], studio.camera["position"])

            # Frame 1 must remain image_only (never backfilled with future camera!)
            snap1_recheck = vs.get_frame(snap1["frameId"], generation=snap1["generation"])
            self.assertIsNotNone(snap1_recheck)
            self.assertEqual(snap1_recheck["alignment"], "image_only")
            self.assertIsNone(snap1_recheck["camera"])

            # Frame 2 captured AFTER sync -> camera_aligned
            snap2 = _ingest_frame(vs, color=(40, 80, 120), keep_existing_camera=True)
            self.assertEqual(snap2["alignment"], "camera_aligned")
            self.assertEqual(snap2["camera"]["position"], studio.camera["position"])

            # Moving camera causes resolve on frame 2 to reject CAMERA_DRIFTED
            studio.camera["position"] = [25.0, 12.0, 24.0]
            res_drift = await scene.invoke(
                agent,
                "scene.resolve",
                {"frameId": snap2["frameId"], "generation": snap2["generation"], "uv": [0.75, 0.5]},
                ctx,
            )
            self.assertFalse(res_drift["ok"])
            self.assertEqual(res_drift["errorCode"], "CAMERA_DRIFTED")

    # ------------------------------------------------------------------
    # P1-04: TARGET_PENDING waits event-driven & blocks cleanly on timeout
    # ------------------------------------------------------------------

    async def test_target_pending_waits_for_settlement_without_spinning_model(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            studio = _FakeStudioV2()
            vs = ViewportStreamManager(studio)
            _gen, _ep, req_seq = vs.begin_pick_request()
            self.assertTrue(vs.is_pick_pending())

            async def _settle_soon() -> None:
                await asyncio.sleep(0.12)
                vs.set_local_highlight(
                    {"instanceId": "gc_right", "name": "RightTree", "fullName": "Workspace.Right.Tree"}
                )
                vs.cancel_pending_pick(req_seq)

            agent = SimpleNamespace(
                studio_bridge=studio,
                viewport_stream=vs,
                journal=_make_journal(tmp_path),
                db=_DummyDB(),
                rules_store=_DummyRulesStore(),
                policy_store=SimpleNamespace(load=lambda: _DummyPolicy()),
                config_store=SimpleNamespace(get_project=lambda _pid: {"id": _pid, "name": "TestProject"}),
                running={},
                broadcast=AsyncMock(),
                usage_ledger=SimpleNamespace(record_turn=lambda *a, **kw: None),
                write_lock=asyncio.Lock(),
                steer_broker=SteerBroker(),
            )
            calls = 0
            settle_task: asyncio.Task[Any] | None = None

            async def _fake_decide(_client: Any, prompt_json: str, _acc: Any, _c: Any, _a: Any) -> str:
                nonlocal calls, settle_task
                calls += 1
                prompt = json.loads(prompt_json)
                if calls == 1:
                    settle_task = asyncio.create_task(_settle_soon())
                    return json.dumps(
                        {
                            "kind": "call",
                            "tool": "scene.create",
                            "args": {"name": "Marker", "parts": [{"name": "P", "position": [0, 1, 0], "size": [1, 1, 1]}]},
                        }
                    )
                hl = prompt.get("localHighlight") or {}
                if calls == 2:
                    self.assertEqual(hl.get("instanceId"), "gc_right")
                    return json.dumps({"kind": "finish", "message": "已切换到右侧树"})
                return json.dumps({"kind": "finish", "message": "done"})

            ctx = _make_ctx(tmp_path, studio, run_id="run_p104_ok", call_id="c1")
            ctx.update(
                worker="main",
                mode="agent",
                origin="chat",
                requestId="req_p104_ok",
                selectionDetails=[],
                focusedPartPaths=[],
                modelContext={},
            )
            client = SimpleNamespace(binding=Binding("google", "gemini-test", "low"))
            req = {"user_text": "修改这棵树", "session_id": "sess_1", "project_id": "proj_1"}

            orig_resolve, orig_decide, orig_reg = intake.resolve, loop.decide, tools.registry
            try:
                intake.resolve = lambda _a, _r: (ctx, client)
                loop.decide = _fake_decide
                tools.registry = lambda _c: {"scene.create": (scene.SCHEMAS["scene.create"], scene.invoke)}
                res = await loop.run(agent, req)
            finally:
                intake.resolve, loop.decide, tools.registry = orig_resolve, orig_decide, orig_reg
                if settle_task is not None:
                    await settle_task

            self.assertEqual(res["status"], "answered")
            self.assertEqual(calls, 2)
            self.assertEqual(studio.write_count, 0)

    async def test_target_pending_timeout_blocks_cleanly_without_16_calls(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            studio = _FakeStudioV2()
            vs = ViewportStreamManager(studio)
            vs.begin_pick_request()

            # Speed up timeout in unit test
            orig_wait = vs.wait_for_pick_settlement
            vs.wait_for_pick_settlement = lambda timeout_sec=3.0: orig_wait(timeout_sec=0.08)  # type: ignore[method-assign]

            agent = SimpleNamespace(
                studio_bridge=studio,
                viewport_stream=vs,
                journal=_make_journal(tmp_path),
                db=_DummyDB(),
                rules_store=_DummyRulesStore(),
                policy_store=SimpleNamespace(load=lambda: _DummyPolicy()),
                config_store=SimpleNamespace(get_project=lambda _pid: {"id": _pid, "name": "TestProject"}),
                running={},
                broadcast=AsyncMock(),
                usage_ledger=SimpleNamespace(record_turn=lambda *a, **kw: None),
                write_lock=asyncio.Lock(),
                steer_broker=SteerBroker(),
            )
            calls = 0

            async def _fake_decide(_client: Any, _prompt_json: str, _acc: Any, _c: Any, _a: Any) -> str:
                nonlocal calls
                calls += 1
                return json.dumps(
                    {
                        "kind": "call",
                        "tool": "scene.create",
                        "args": {"name": "Marker", "parts": [{"name": "P", "position": [0, 1, 0], "size": [1, 1, 1]}]},
                    }
                )

            ctx = _make_ctx(tmp_path, studio, run_id="run_p104_to", call_id="c1")
            ctx.update(
                worker="main",
                mode="agent",
                origin="chat",
                requestId="req_p104_to",
                selectionDetails=[],
                focusedPartPaths=[],
                modelContext={},
            )
            client = SimpleNamespace(binding=Binding("google", "gemini-test", "low"))
            req = {"user_text": "修改这棵树", "session_id": "sess_1", "project_id": "proj_1"}

            orig_resolve, orig_decide, orig_reg = intake.resolve, loop.decide, tools.registry
            try:
                intake.resolve = lambda _a, _r: (ctx, client)
                loop.decide = _fake_decide
                tools.registry = lambda _c: {"scene.create": (scene.SCHEMAS["scene.create"], scene.invoke)}
                res = await loop.run(agent, req)
            finally:
                intake.resolve, loop.decide, tools.registry = orig_resolve, orig_decide, orig_reg

            self.assertEqual(res["status"], "blocked")
            self.assertEqual(calls, 1)
            self.assertEqual(studio.write_count, 0)

    # ------------------------------------------------------------------
    # P1-05: evidence.compare lookAt FOV & studioId / sceneIdentityKey
    # ------------------------------------------------------------------

    async def test_evidence_compare_lookat_fov_and_studio_scene_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            ctx = {
                "dataDir": str(data_dir),
                "projectId": "proj_1",
                "sessionId": "sess_1",
                "runId": "run_ev",
                "context_ok": lambda: True,
            }
            agent = SimpleNamespace()

            ev_fov40 = evidence.save_screenshot_evidence(
                data_dir,
                "proj_1",
                "sess_1",
                "run_ev",
                _png_bytes(32, 32, b"A"),
                studio_id="studio-1",
                scene_identity_key="scene_A",
                camera={"position": [0, 10, 20], "lookAt": [0, 10, 0], "fov": 40.0, "viewportSize": [1280, 720]},
                generation=1,
            )
            ev_fov90 = evidence.save_screenshot_evidence(
                data_dir,
                "proj_1",
                "sess_1",
                "run_ev",
                _png_bytes(32, 32, b"B"),
                studio_id="studio-1",
                scene_identity_key="scene_A",
                camera={"position": [0, 10, 20], "lookAt": [0, 10, 0], "fov": 90.0, "viewportSize": [1280, 720]},
                generation=1,
            )
            cmp_fov = await evidence.invoke(
                agent,
                "evidence.compare",
                {"beforeEvidenceId": ev_fov40["evidenceId"], "afterEvidenceId": ev_fov90["evidenceId"]},
                ctx,
            )
            self.assertTrue(cmp_fov["ok"])
            self.assertFalse(cmp_fov["data"]["comparable"])
            self.assertFalse(cmp_fov["data"]["cameraMatch"])
            self.assertEqual(cmp_fov["data"]["comparabilityReason"], "camera_mismatch")

            # Equivalent lookVector camera matches lookAt camera
            ev_lookvec = evidence.save_screenshot_evidence(
                data_dir,
                "proj_1",
                "sess_1",
                "run_ev",
                _png_bytes(32, 32, b"C"),
                studio_id="studio-1",
                scene_identity_key="scene_A",
                camera={"position": [0, 10, 20], "lookVector": [0, 0, -1], "fov": 40.0, "viewportSize": [1280, 720]},
                generation=1,
            )
            cmp_equiv = await evidence.invoke(
                agent,
                "evidence.compare",
                {"beforeEvidenceId": ev_fov40["evidenceId"], "afterEvidenceId": ev_lookvec["evidenceId"]},
                ctx,
            )
            self.assertTrue(cmp_equiv["data"]["comparable"])
            self.assertTrue(cmp_equiv["data"]["cameraMatch"])
            self.assertEqual(cmp_equiv["data"]["comparabilityReason"], "camera_matched")

            # Different studioId rejected
            ev_studio2 = evidence.save_screenshot_evidence(
                data_dir,
                "proj_1",
                "sess_1",
                "run_ev",
                _png_bytes(32, 32, b"D"),
                studio_id="studio-2",
                scene_identity_key="scene_A",
                camera={"position": [0, 10, 20], "lookAt": [0, 10, 0], "fov": 40.0, "viewportSize": [1280, 720]},
                generation=1,
            )
            cmp_studio = await evidence.invoke(
                agent,
                "evidence.compare",
                {"beforeEvidenceId": ev_fov40["evidenceId"], "afterEvidenceId": ev_studio2["evidenceId"]},
                ctx,
            )
            self.assertFalse(cmp_studio["data"]["comparable"])
            self.assertFalse(cmp_studio["data"]["studioMatch"])
            self.assertEqual(cmp_studio["data"]["comparabilityReason"], "studio_mismatch")

            # Different sceneIdentityKey rejected
            ev_scene_b = evidence.save_screenshot_evidence(
                data_dir,
                "proj_1",
                "sess_1",
                "run_ev",
                _png_bytes(32, 32, b"E"),
                studio_id="studio-1",
                scene_identity_key="scene_B",
                camera={"position": [0, 10, 20], "lookAt": [0, 10, 0], "fov": 40.0, "viewportSize": [1280, 720]},
                generation=1,
            )
            cmp_scene = await evidence.invoke(
                agent,
                "evidence.compare",
                {"beforeEvidenceId": ev_fov40["evidenceId"], "afterEvidenceId": ev_scene_b["evidenceId"]},
                ctx,
            )
            self.assertFalse(cmp_scene["data"]["comparable"])
            self.assertFalse(cmp_scene["data"]["sceneMatch"])
            self.assertEqual(cmp_scene["data"]["comparabilityReason"], "scene_mismatch")


if __name__ == "__main__":
    unittest.main()
