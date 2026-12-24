"""Batch 2.4 & 2.5 target consistency, write protection, and AI visual target closure tests.

Covers all 5 P1 findings from the 6th independent review (7cfd5cb):
  A. Post-write-lock / pre-read target change (highlight / pending pick / steer) aborts with stale_target & 0 writes.
  B. Same-WebSocket rapid consecutive picks cancel superseded raycast (STALE_PICK) and keep latest pick.
  C. Mid-resolve stream generation bump / frame eviction rejects STALE_FRAME without polluting state;
     image_only frames forbid editable targetRef.
  D. targetRef end-to-end closure across scene.inspect / scene.patch / scene.undo ignoring Studio Selection,
     and failing safely with 0 writes when target is deleted or recreated with the same name.
  E. Atomic same-frame capture (useLiveFrame/frameId) with measured camera + evidence.compare drift & generation checks.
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

import numpy as np

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from unittest.mock import AsyncMock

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
    max_steps_per_turn = 6

    def check_turn_budget(self, step: int, tokens: int):
        return (step <= 6, "")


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


def _extract_scene_payload(script: str) -> dict[str, Any]:
    m = re.search(r"JSONDecode\(\[=*\[(.*?)\]=*\]\)", script, re.S)
    assert m is not None, f"Could not extract Luau JSON payload from script: {script[:200]}"
    return json.loads(m.group(1))


class _FakeStudio:
    """In-memory deterministic Studio model simulator supporting read/write/verify/resolve."""

    def __init__(self) -> None:
        self.studio_id = "studio-1"
        self.identity = {"placeId": 1001, "gameId": 2002, "name": "MapA"}
        self.selection: list[str] = ["gc_left"]
        self.parts: dict[str, dict[str, Any]] = {
            "gc_left": {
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
            "gc_right": {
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
        }
        self.models: dict[str, dict[str, Any]] = {}
        self.camera: dict[str, Any] = {
            "position": [0.0, 12.0, 24.0],
            "lookVector": [0.0, -0.35, -0.9367],
            "fov": 70.0,
            "viewportSize": [1280, 720],
        }
        self.payloads: list[dict[str, Any]] = []
        self.write_count: int = 0
        self.on_read: Any = None
        self.on_resolve: Any = None
        self.capture_bytes: bytes = (
            b"\x89PNG\r\n\x1a\n"
            + b"\x00" * 8
            + (16).to_bytes(4, "big")
            + (16).to_bytes(4, "big")
            + b"\x00" * 16
        )

    async def list_studios(self, **_kwargs: Any) -> list[dict[str, Any]]:
        return [{"id": self.studio_id, "mode": "Edit", "connected": True, "file": "map.rbxl", "name": "MapA"}]

    async def capture_edit_viewport(self) -> bytes:
        return self.capture_bytes

    def _state_for_scope(self, scope: dict[str, Any]) -> dict[str, Any]:
        if scope.get("modelId"):
            mid = scope["modelId"]
            m = self.models.get(mid)
            if not m:
                return {"model": None, "parts": [], "roots": []}
            return {"model": {"id": mid, "name": m["name"]}, "parts": [dict(p) for p in m["parts"]], "roots": [mid]}
        if scope.get("ids"):
            ids = list(scope["ids"])
            found = [dict(self.parts[i]) for i in ids if i in self.parts]
            return {"model": None, "parts": found, "roots": [p["id"] for p in found]}
        found = [dict(self.parts[i]) for i in self.selection if i in self.parts]
        return {"model": None, "parts": found, "roots": [p["id"] for p in found]}

    async def execute_luau(self, script: str, **_kwargs: Any) -> dict[str, Any]:
        q = _extract_scene_payload(script)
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
            return {"request": req, "ok": True, "state": self._state_for_scope(q.get("scope") or {})}

        if op == "resolve":
            if callable(self.on_resolve):
                cb = self.on_resolve
                self.on_resolve = None
                res = cb(q)
                if asyncio.iscoroutine(res):
                    await res
            return {
                "request": req,
                "ok": True,
                "viewportSize": list(self.camera["viewportSize"]),
                "camera": dict(self.camera),
                "candidates": [
                    {
                        "candidateId": "01",
                        "instanceId": "gc_right",
                        "id": "gc_right",
                        "instanceHandle": "debug:handle_right_1",
                        "name": "Tree",
                        "fullName": "Workspace.Right.Tree",
                        "className": "Part",
                    }
                ],
            }

        if op == "write":
            self.write_count += 1
            action = q.get("action")
            if action == "create":
                mid = q["token"]
                created_parts = []
                for idx, p in enumerate(q["parts"]):
                    pid = f"{mid}_{idx}"
                    created_parts.append(
                        {
                            "id": pid,
                            "name": p["name"],
                            "className": "Part",
                            "path": f"Workspace.{q['name']}.{p['name']}",
                            "position": list(p["position"]),
                            "rotation": list(p.get("rotation", [0.0, 0.0, 0.0])),
                            "size": list(p["size"]),
                            "color": p.get("color", "#FFFFFF"),
                            "rgb": [255, 255, 255],
                            "frame": list(p["position"]) + [1, 0, 0, 0, 1, 0, 0, 0, 1],
                            "material": p.get("material", "Plastic"),
                            "transparency": float(p.get("transparency", 0.0)),
                            "canCollide": bool(p.get("canCollide", True)),
                            "locked": False,
                            "anchored": True,
                            "shape": p.get("shape", "Block"),
                            "revision": q["token"],
                        }
                    )
                self.models[mid] = {"name": q["name"], "parts": created_parts}
                return {"request": req, "ok": True}
            if action == "patch":
                for c in q["changes"]:
                    part = self.parts[c["id"]]
                    for k, v in c["set"].items():
                        part[k] = v
                    part["revision"] = q["token"]
                return {"request": req, "ok": True}
            if action == "restore":
                for c in q["changes"]:
                    self.parts[c["id"]] = dict(c["restore"])
                return {"request": req, "ok": True}
            if action == "remove":
                self.models.pop(q["scope"]["modelId"], None)
                return {"request": req, "ok": True}

        if op == "verify":
            return {"request": req, "ok": True, "matched": True, "state": self._state_for_scope(q.get("scope") or {})}

        return {"request": req, "ok": False, "error": f"Unknown op {op}"}


def _make_ctx(tmp_path: Path, studio: _FakeStudio, *, run_id: str = "run_1", call_id: str = "call_1") -> dict[str, Any]:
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


def _ingest_test_frame(
    vs: ViewportStreamManager,
    *,
    color: tuple[int, int, int] = (40, 120, 60),
    camera: dict[str, Any] | None = None,
) -> dict[str, Any]:
    vs.set_camera_snapshot(camera)
    frame = np.zeros((180, 320, 3), dtype=np.uint8)
    frame[:, :] = color
    vs._ingest_bgr_frame(frame, time.perf_counter())
    snap = vs.get_latest_frame_snapshot()
    assert snap is not None
    return snap


class _FakeWebSocket:
    def __init__(self, incoming: asyncio.Queue[dict[str, Any]]) -> None:
        self.incoming = incoming
        self.sent: list[dict[str, Any]] = []

    async def accept(self) -> None:
        return None

    async def receive_json(self) -> dict[str, Any]:
        item = await self.incoming.get()
        if item.get("_close"):
            raise RuntimeError("ws closed")
        return item

    async def send_json(self, payload: dict[str, Any]) -> None:
        self.sent.append(payload)

    async def send_bytes(self, _data: bytes) -> None:
        return None


class Batch24And25TargetClosureTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------------
    # Item A: Post-lock / pre-read target change aborts with stale_target
    # ------------------------------------------------------------------

    async def test_post_lock_pre_read_highlight_change_aborts_stale_write(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            studio = _FakeStudio()
            vs = ViewportStreamManager(studio)
            vs.set_local_highlight({"instanceId": "gc_left", "name": "LeftTree", "fullName": "Workspace.Left.Tree"})
            steer = SteerBroker()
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
                steer_broker=steer,
            )

            order: list[str] = []
            decisions_made = 0

            async def _fake_decide(_client: Any, prompt_json: str, _acc: Any, _c: Any, _a: Any) -> str:
                nonlocal decisions_made
                decisions_made += 1
                prompt = json.loads(prompt_json)
                hl = prompt.get("localHighlight") or {}
                name = hl.get("name") or "Unknown"
                if decisions_made == 1:
                    order.append(f"decide_{name}")

                    def _flip_during_read(_q: dict[str, Any]) -> None:
                        order.append("highlight_changed_during_prepare")
                        vs.set_local_highlight(
                            {"instanceId": "gc_right", "name": "RightTree", "fullName": "Workspace.Right.Tree"}
                        )

                    studio.on_read = _flip_during_read
                    return json.dumps(
                        {
                            "kind": "call",
                            "tool": "scene.create",
                            "args": {"name": "AtLeft", "parts": [{"name": "P", "position": [-10, 2, 0], "size": [1, 1, 1]}]},
                        }
                    )
                if decisions_made == 2:
                    order.append(f"decide_{name}")
                    return json.dumps(
                        {
                            "kind": "call",
                            "tool": "scene.create",
                            "args": {"name": "AtRight", "parts": [{"name": "P", "position": [10, 2, 0], "size": [1, 1, 1]}]},
                        }
                    )
                return json.dumps({"kind": "finish", "message": "done"})

            ctx = _make_ctx(tmp_path, studio, run_id="run_a1", call_id="c1")
            ctx.update(
                worker="main",
                mode="agent",
                origin="chat",
                requestId="req_a1",
                selectionDetails=[],
                focusedPartPaths=[],
                modelContext={},
            )
            client = SimpleNamespace(binding=Binding("google", "gemini-test", "low"))
            req = {"user_text": "put marker on tree", "session_id": "sess_1", "project_id": "proj_1"}

            orig_resolve = intake.resolve
            orig_decide = loop.decide
            orig_reg = tools.registry
            try:
                intake.resolve = lambda _a, _r: (ctx, client)
                loop.decide = _fake_decide
                tools.registry = lambda _c: {"scene.create": (scene.SCHEMAS["scene.create"], scene.invoke)}
                res = await loop.run(agent, req)
            finally:
                intake.resolve = orig_resolve
                loop.decide = orig_decide
                tools.registry = orig_reg

            self.assertEqual(res["status"], "completed")
            self.assertEqual(order, ["decide_LeftTree", "highlight_changed_during_prepare", "decide_RightTree"])
            self.assertEqual(studio.write_count, 1)
            self.assertEqual([m["name"] for m in studio.models.values()], ["AtRight"])

    async def test_post_lock_pre_read_pending_pick_and_steer_abort_with_zero_writes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            for mode in ("pending_pick", "pending_steer"):
                sub = tmp_path / mode
                sub.mkdir()
                studio = _FakeStudio()
                vs = ViewportStreamManager(studio)
                vs.set_local_highlight({"instanceId": "gc_left", "name": "LeftTree", "fullName": "Workspace.Left.Tree"})
                steer = SteerBroker()
                agent = SimpleNamespace(
                    studio_bridge=studio,
                    viewport_stream=vs,
                    journal=_make_journal(sub),
                    write_lock=asyncio.Lock(),
                    steer_broker=steer,
                )
                ctx = _make_ctx(sub, studio, run_id="run_m", call_id="call_m")
                ctx["expectedHighlightVersion"] = vs.get_highlight_version()

                def _trigger(_q: dict[str, Any], _mode: str = mode, _vs: Any = vs, _steer: Any = steer) -> None:
                    if _mode == "pending_pick":
                        _vs.begin_pick_request()
                    else:
                        _steer.push("sess_1", "等一下，改成右侧那棵")

                studio.on_read = _trigger
                decision = Decision(
                    kind="call",
                    message="",
                    tool="scene.create",
                    args={"name": "StaleObj", "parts": [{"name": "P", "position": [0, 1, 0], "size": [1, 1, 1]}]},
                )
                registry = {"scene.create": (scene.SCHEMAS["scene.create"], scene.invoke)}
                out = await transactions.execute(agent, ctx, decision, registry, step=1)
                self.assertFalse(out["ok"])
                self.assertEqual(out["status"], "stale_target")
                self.assertEqual(out["code"], "TARGET_PENDING" if mode == "pending_pick" else "USER_STEER_PENDING")
                self.assertEqual(studio.write_count, 0)
                db_path = sub / "scene_operations.sqlite3"
                if db_path.exists():
                    with closing(sqlite3.connect(db_path)) as conn:
                        rows = conn.execute("SELECT COUNT(*) FROM scene_ops").fetchone()[0]
                        self.assertEqual(rows, 0)

    # ------------------------------------------------------------------
    # Item B: Same-WebSocket rapid consecutive picks cancel slow first
    # ------------------------------------------------------------------

    async def test_ws_rapid_consecutive_picks_cancel_stale_and_keep_latest(self) -> None:
        pick1_started = asyncio.Event()
        pick2_done = asyncio.Event()
        call_idx = 0

        class _SlowFirstBridge:
            async def execute_luau(self, script: str, **_kwargs: Any) -> dict[str, Any]:
                nonlocal call_idx
                if "ViewportSize" in script and "Raycast" not in script:
                    return {"w": 1280, "h": 720}
                call_idx += 1
                if call_idx == 1:
                    pick1_started.set()
                    await asyncio.sleep(5.0)
                    return {"ok": True, "name": "LeftTree", "fullName": "Workspace.Left.Tree", "instanceId": "gc_left"}
                pick2_done.set()
                return {"ok": True, "name": "RightTree", "fullName": "Workspace.Right.Tree", "instanceId": "gc_right"}

        vs = ViewportStreamManager(_SlowFirstBridge())
        vs.start = lambda: None  # type: ignore[method-assign]
        vs._stop_if_idle = lambda: None  # type: ignore[method-assign]
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        ws = _FakeWebSocket(q)

        ws_task = asyncio.create_task(vs.handle_websocket(ws))
        await q.put({"type": "pick", "u": 0.2, "v": 0.5, "requestSeq": 1})
        await asyncio.wait_for(pick1_started.wait(), timeout=2.0)
        self.assertTrue(vs.is_pick_pending())

        await q.put({"type": "pick", "u": 0.8, "v": 0.5, "requestSeq": 2})
        await asyncio.wait_for(pick2_done.wait(), timeout=2.0)
        await asyncio.sleep(0.05)

        await q.put({"_close": True})
        await asyncio.wait_for(ws_task, timeout=2.0)

        pick_acks = [m for m in ws.sent if m.get("type") == "pick_ack"]
        self.assertTrue(
            any(a.get("requestSeq") == 1 and a.get("stale") is True and a.get("errorCode") == "STALE_PICK" for a in pick_acks)
        )
        self.assertTrue(
            any(a.get("requestSeq") == 2 and a.get("ok") is True and (a.get("pick") or {}).get("instanceId") == "gc_right" for a in pick_acks)
        )
        hl = vs.get_local_highlight()
        self.assertIsNotNone(hl)
        self.assertEqual(hl["instanceId"], "gc_right")
        self.assertFalse(vs.is_pick_pending())

    async def test_ws_set_highlight_cancels_inflight_pick_and_disconnect_clears_pending(self) -> None:
        pick_started = asyncio.Event()

        class _SlowBridge:
            async def execute_luau(self, script: str, **_kwargs: Any) -> dict[str, Any]:
                if "ViewportSize" in script and "Raycast" not in script:
                    return {"w": 1280, "h": 720}
                pick_started.set()
                await asyncio.sleep(5.0)
                return {"ok": True, "name": "Stale", "fullName": "Workspace.Stale", "instanceId": "gc_stale"}

        vs = ViewportStreamManager(_SlowBridge())
        vs.start = lambda: None  # type: ignore[method-assign]
        vs._stop_if_idle = lambda: None  # type: ignore[method-assign]
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        ws = _FakeWebSocket(q)

        ws_task = asyncio.create_task(vs.handle_websocket(ws))
        await q.put({"type": "pick", "u": 0.2, "v": 0.5, "requestSeq": 7})
        await asyncio.wait_for(pick_started.wait(), timeout=2.0)
        self.assertTrue(vs.is_pick_pending())

        await q.put(
            {
                "type": "set_highlight",
                "highlight": {"instanceId": "gc_right", "name": "RightTree", "fullName": "Workspace.Right.Tree"},
            }
        )
        await asyncio.sleep(0.05)
        self.assertFalse(vs.is_pick_pending())
        hl = vs.get_local_highlight()
        self.assertIsNotNone(hl)
        self.assertEqual(hl["instanceId"], "gc_right")

        pick_started.clear()
        await q.put({"type": "pick", "u": 0.3, "v": 0.5, "requestSeq": 8})
        await asyncio.wait_for(pick_started.wait(), timeout=2.0)
        self.assertTrue(vs.is_pick_pending())
        await q.put({"_close": True})
        await asyncio.wait_for(ws_task, timeout=2.0)
        self.assertFalse(vs.is_pick_pending())

    # ------------------------------------------------------------------
    # Item C: Mid-resolve generation bump / frame eviction & image_only
    # ------------------------------------------------------------------

    async def test_resolve_generation_bump_during_raycast_rejects_without_polluting_ctx(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            studio = _FakeStudio()
            vs = ViewportStreamManager(studio)
            snap = _ingest_test_frame(vs, camera=studio.camera)
            agent = SimpleNamespace(studio_bridge=studio, viewport_stream=vs)
            ctx = _make_ctx(Path(td), studio)

            def _bump_gen(_q: dict[str, Any]) -> None:
                with vs._lock:
                    vs._bump_generation_locked()

            studio.on_resolve = _bump_gen
            res = await scene.invoke(
                agent,
                "scene.resolve",
                {"frameId": snap["frameId"], "generation": snap["generation"], "uv": [0.5, 0.5]},
                ctx,
            )
            self.assertFalse(res["ok"])
            self.assertEqual(res["errorCode"], "STALE_FRAME")
            self.assertFalse(ctx.get("_observations"))
            self.assertFalse(ctx.get("_observationIndex"))
            self.assertFalse(ctx.get("candidates"))
            self.assertFalse(ctx.get("_targetRefs"))

    async def test_resolve_frame_evicted_during_raycast_rejects_stale_frame(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            studio = _FakeStudio()
            vs = ViewportStreamManager(studio)
            vs._frame_ring_max = 2
            snap1 = _ingest_test_frame(vs, camera=studio.camera)
            agent = SimpleNamespace(studio_bridge=studio, viewport_stream=vs)
            ctx = _make_ctx(Path(td), studio)

            def _evict_frame1(_q: dict[str, Any]) -> None:
                _ingest_test_frame(vs, color=(10, 20, 30), camera=studio.camera)
                _ingest_test_frame(vs, color=(20, 30, 40), camera=studio.camera)

            studio.on_resolve = _evict_frame1
            res = await scene.invoke(
                agent,
                "scene.resolve",
                {"frameId": snap1["frameId"], "generation": snap1["generation"], "uv": [0.5, 0.5]},
                ctx,
            )
            self.assertFalse(res["ok"])
            self.assertEqual(res["errorCode"], "STALE_FRAME")
            self.assertFalse(ctx.get("_targetRefs"))

    async def test_resolve_image_only_frame_forbids_editable_target_ref(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            studio = _FakeStudio()
            vs = ViewportStreamManager(studio)
            snap = _ingest_test_frame(vs, camera=None)
            self.assertEqual(snap["alignment"], "image_only")
            agent = SimpleNamespace(studio_bridge=studio, viewport_stream=vs)
            ctx = _make_ctx(Path(td), studio)

            res = await scene.invoke(
                agent,
                "scene.resolve",
                {"frameId": snap["frameId"], "generation": snap["generation"], "uv": [0.5, 0.5]},
                ctx,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["data"]["alignment"], "image_only")
            self.assertFalse(res["data"]["spatialVerified"])
            self.assertFalse(res["data"]["editable"])
            tref = res["data"]["targetRef"]
            self.assertTrue(isinstance(tref, str) and tref.startswith("tref_"))
            self.assertEqual(len(res["data"]["candidates"]), 1)

            obs_id = res["data"]["observationId"]
            res2 = await scene.invoke(
                agent,
                "scene.resolve",
                {"observationId": obs_id, "candidate": "01"},
                ctx,
            )
            self.assertTrue(res2["ok"])
            self.assertFalse(res2["data"]["editable"])
            self.assertFalse(res2["data"]["spatialVerified"])
            tref2 = res2["data"]["targetRef"]
            self.assertTrue(isinstance(tref2, str) and tref2.startswith("tref_"))

            # image_only targetRef must be rejected on inspect & patch with 0 Studio writes
            res_inspect_bad = await scene.invoke(agent, "scene.inspect", {"targetRef": tref}, ctx)
            self.assertFalse(res_inspect_bad["ok"])
            res_patch_bad = await scene.invoke(
                agent,
                "scene.patch",
                {"targetRef": tref2, "changes": [{"id": "gc_right", "fingerprint": "s123456", "set": {"color": "#FF0000"}}]},
                ctx,
            )
            self.assertFalse(res_patch_bad["ok"])
            self.assertEqual(studio.write_count, 0)

    # ------------------------------------------------------------------
    # Item D: targetRef end-to-end closure (inspect / patch / undo)
    # ------------------------------------------------------------------

    async def test_target_ref_inspect_patch_undo_ignores_studio_selection(self) -> None:
        self.assertIn('GetAttribute("gc_id")', scene_luau.SCRIPT)
        with tempfile.TemporaryDirectory() as td:
            studio = _FakeStudio()
            self.assertEqual(studio.selection, ["gc_left"])
            vs = ViewportStreamManager(studio)
            snap = _ingest_test_frame(vs, camera=studio.camera)
            agent = SimpleNamespace(studio_bridge=studio, viewport_stream=vs)
            ctx = _make_ctx(Path(td), studio)

            res_resolve = await scene.invoke(
                agent,
                "scene.resolve",
                {"frameId": snap["frameId"], "generation": snap["generation"], "uv": [0.75, 0.5]},
                ctx,
            )
            self.assertTrue(res_resolve["ok"])
            tref = res_resolve["data"]["targetRef"]
            self.assertTrue(tref)
            self.assertTrue(res_resolve["data"]["editable"])

            res_inspect = await scene.invoke(agent, "scene.inspect", {"targetRef": tref}, ctx)
            self.assertTrue(res_inspect["ok"])
            self.assertEqual(res_inspect["data"]["targetId"], "gc_right")
            parts = res_inspect["data"]["parts"]
            self.assertEqual(len(parts), 1)
            self.assertEqual(parts[0]["id"], "gc_right")
            read_payload = studio.payloads[-1]
            self.assertEqual(read_payload["op"], "read")
            self.assertEqual(
                read_payload["scope"],
                {"ids": ["gc_right"], "debug": False, "expectedHandles": {"gc_right": "debug:handle_right_1"}},
            )
            self.assertNotIn("selection", read_payload)

            fp = parts[0]["fingerprint"]
            ctx["callId"] = "call_patch_right"
            res_patch = await scene.invoke(
                agent,
                "scene.patch",
                {"targetRef": tref, "changes": [{"id": "gc_right", "fingerprint": fp, "set": {"color": "#00FF00"}}]},
                ctx,
            )
            self.assertTrue(res_patch["ok"])
            self.assertTrue(res_patch["verified"])
            self.assertEqual(studio.parts["gc_right"]["color"], "#00FF00")
            self.assertEqual(studio.parts["gc_left"]["color"], "#228B22")
            write_payload = next(p for p in reversed(studio.payloads) if p.get("op") == "write")
            self.assertNotIn("selection", write_payload)

            undo_token = res_patch["undoToken"]
            ctx["callId"] = "call_undo_right"
            res_undo = await scene.invoke(agent, "scene.undo", {"undoToken": undo_token}, ctx)
            self.assertTrue(res_undo["ok"])
            self.assertTrue(res_undo["verified"])
            self.assertEqual(studio.parts["gc_right"]["color"], "#2E8B57")
            self.assertEqual(studio.parts["gc_left"]["color"], "#228B22")

    async def test_target_ref_deleted_or_recreated_same_name_fails_with_zero_writes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            studio = _FakeStudio()
            vs = ViewportStreamManager(studio)
            snap = _ingest_test_frame(vs, camera=studio.camera)
            agent = SimpleNamespace(studio_bridge=studio, viewport_stream=vs)
            ctx = _make_ctx(Path(td), studio)

            res_resolve = await scene.invoke(
                agent,
                "scene.resolve",
                {"frameId": snap["frameId"], "generation": snap["generation"], "uv": [0.75, 0.5]},
                ctx,
            )
            tref = res_resolve["data"]["targetRef"]
            res_inspect = await scene.invoke(agent, "scene.inspect", {"targetRef": tref}, ctx)
            fp = res_inspect["data"]["parts"][0]["fingerprint"]

            old_right = studio.parts.pop("gc_right")
            studio.parts["gc_right_v2"] = {**old_right, "id": "gc_right_v2"}

            res_inspect_after = await scene.invoke(agent, "scene.inspect", {"targetRef": tref}, ctx)
            self.assertFalse(res_inspect_after["ok"])

            ctx["callId"] = "call_patch_deleted"
            res_patch_after = await scene.invoke(
                agent,
                "scene.patch",
                {"targetRef": tref, "changes": [{"id": "gc_right", "fingerprint": fp, "set": {"color": "#FF0000"}}]},
                ctx,
            )
            self.assertFalse(res_patch_after["ok"])
            self.assertEqual(studio.write_count, 0)
            self.assertEqual(studio.parts["gc_right_v2"]["color"], "#2E8B57")
            self.assertEqual(studio.parts["gc_left"]["color"], "#228B22")

    # ------------------------------------------------------------------
    # Item E: Atomic same-frame capture & evidence.compare gates
    # ------------------------------------------------------------------

    async def test_capture_use_live_frame_and_evidence_compare(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            studio = _FakeStudio()
            vs = ViewportStreamManager(studio)
            agent = SimpleNamespace(studio_bridge=studio, viewport_stream=vs)
            ctx = _make_ctx(Path(td), studio)

            res_empty = await scene.invoke(agent, "scene.capture", {"useLiveFrame": True}, ctx)
            self.assertFalse(res_empty["ok"])
            self.assertEqual(res_empty["errorCode"], "NO_LIVE_FRAME")

            cam_a = dict(studio.camera)
            snap1 = _ingest_test_frame(vs, color=(30, 100, 30), camera=cam_a)
            snap2 = _ingest_test_frame(vs, color=(30, 180, 30), camera=cam_a)

            cap1 = await scene.invoke(
                agent,
                "scene.capture",
                {"useLiveFrame": True, "frameId": snap1["frameId"], "generation": snap1["generation"], "label": "before"},
                ctx,
            )
            cap2 = await scene.invoke(
                agent,
                "scene.capture",
                {"useLiveFrame": True, "frameId": snap2["frameId"], "generation": snap2["generation"], "label": "after"},
                ctx,
            )
            self.assertTrue(cap1["ok"])
            self.assertTrue(cap1["data"]["cameraMeasured"])
            self.assertEqual(cap1["data"]["alignment"], "camera_aligned")
            self.assertTrue(cap2["ok"])
            self.assertEqual(cap2["data"]["frameId"], snap2["frameId"])

            cmp_ok = await evidence.invoke(
                agent,
                "evidence.compare",
                {"beforeEvidenceId": cap1["data"]["evidenceId"], "afterEvidenceId": cap2["data"]["evidenceId"]},
                ctx,
            )
            self.assertTrue(cmp_ok["ok"])
            self.assertTrue(cmp_ok["data"]["comparable"])
            self.assertTrue(cmp_ok["data"]["cameraMatch"])
            self.assertTrue(cmp_ok["data"]["generationMatch"])
            self.assertEqual(cmp_ok["data"]["comparabilityReason"], "camera_matched")
            self.assertTrue(cmp_ok["data"]["changed"])

            cam_b = {**cam_a, "position": [5.0, 12.0, 24.0]}
            snap3 = _ingest_test_frame(vs, color=(80, 180, 30), camera=cam_b)
            cap3 = await scene.invoke(agent, "scene.capture", {"useLiveFrame": True, "frameId": snap3["frameId"]}, ctx)
            cmp_drift = await evidence.invoke(
                agent,
                "evidence.compare",
                {"beforeEvidenceId": cap1["data"]["evidenceId"], "afterEvidenceId": cap3["data"]["evidenceId"]},
                ctx,
            )
            self.assertFalse(cmp_drift["data"]["comparable"])
            self.assertFalse(cmp_drift["data"]["cameraMatch"])
            self.assertEqual(cmp_drift["data"]["comparabilityReason"], "camera_mismatch")

            with vs._lock:
                vs._bump_generation_locked()
            snap4 = _ingest_test_frame(vs, color=(30, 180, 30), camera=cam_a)
            self.assertEqual(snap4["generation"], 2)
            cap4 = await scene.invoke(agent, "scene.capture", {"useLiveFrame": True}, ctx)
            cmp_gen = await evidence.invoke(
                agent,
                "evidence.compare",
                {"beforeEvidenceId": cap1["data"]["evidenceId"], "afterEvidenceId": cap4["data"]["evidenceId"]},
                ctx,
            )
            self.assertFalse(cmp_gen["data"]["comparable"])
            self.assertFalse(cmp_gen["data"]["generationMatch"])
            self.assertEqual(cmp_gen["data"]["comparabilityReason"], "generation_mismatch")

            res_stale = await scene.invoke(
                agent, "scene.capture", {"useLiveFrame": True, "frameId": snap1["frameId"], "generation": 1}, ctx
            )
            self.assertFalse(res_stale["ok"])
            self.assertEqual(res_stale["errorCode"], "STALE_FRAME")

            cap_bridge = await scene.invoke(
                agent,
                "scene.capture",
                {"label": "bridge", "cameraPosition": [0, 10, 20], "lookAtPosition": [0, 0, 0]},
                ctx,
            )
            self.assertTrue(cap_bridge["ok"])
            self.assertIsNone(cap_bridge["data"]["camera"])
            self.assertFalse(cap_bridge["data"]["cameraMeasured"])
            self.assertEqual(cap_bridge["data"]["alignment"], "image_only")
            self.assertEqual(cap_bridge["data"]["requestedCamera"], {"position": [0, 10, 20], "lookAt": [0, 0, 0]})


if __name__ == "__main__":
    unittest.main()
