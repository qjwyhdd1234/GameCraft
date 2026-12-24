"""Batch 2.7 M4 Identity, Vision, and Complex-Model Pagination Regression Tests.

Covers all 6 P1 + 1 P2 findings from the 8th independent review (GameCraft-8f96004-Audit.md):
  - P1-01: Strict instanceHandle identity verification (missing handle -> TARGET_UNVERIFIABLE / unverified_handle,
           replaced handle -> TARGET_REPLACED, zero silent backfill).
  - P1-02: pick_at_uv -> scene.resolve(candidate=...) -> scene.inspect -> first scene.patch zero false conflict.
  - P2-01: Unified validate_target_ref_boundary() shared by transactions.py and scene.py.
  - P1-04: Generation/sequence/request-time guarded camera sync & manager-level _camera_sync_task cleanup.
  - P1-05: Multi-owner frame pinning (concurrent runs share frameId without premature eviction or double-counting).
  - P1-06: Strict tri-state evidence.compare when studioId/sceneIdentityKey/generation/fov/viewportSize are missing.
  - P1-03: Complex 96/120-part model scene.inspect pagination under loop.summarize(), view=children/summary,
           stale cursor rejection, last-page patch+undo, and scene.resolve(level="nearest").
"""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import struct
import sys
import tempfile
import time
import unittest
import zlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from gas.agent.runtime import evidence, loop, scene, scene_luau, transactions  # noqa: E402
from gas.agent.runtime.contracts import Decision  # noqa: E402
from gas.agent.runtime.journal import Journal  # noqa: E402
from gas.engines.viewport_stream import ViewportStreamManager  # noqa: E402


def _make_png(width: int = 16, height: int = 16, color: tuple[int, int, int] = (40, 120, 60)) -> bytes:
    raw = b"".join(b"\x00" + bytes(color) * width for _ in range(height))

    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b"")


def _extract_scene_payload(script: str) -> dict[str, Any]:
    m = re.search(r"JSONDecode\(\[=*\[(.*?)\]=*\]\)", script, re.S)
    assert m is not None, f"Could not extract Luau JSON payload from script: {script[:200]}"
    return json.loads(m.group(1))


def _make_journal(td: Path) -> Journal:
    db_path = str(td / "journal.sqlite3")

    def _connect():
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    return Journal(SimpleNamespace(_connect=_connect))


def _ingest_frame(
    vs: ViewportStreamManager,
    *,
    color: tuple[int, int, int] = (30, 110, 50),
    camera: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if camera is not None:
        vs.set_camera_snapshot(camera)
    frame = np.zeros((180, 320, 3), dtype=np.uint8)
    frame[:, :] = color
    vs._ingest_bgr_frame(frame, time.perf_counter())
    snap = vs.get_latest_frame_snapshot()
    assert snap is not None
    return snap


def _make_ctx(tmp_path: Path, studio_id: str = "studio-1", *, run_id: str = "run_27", call_id: str = "call_1") -> dict[str, Any]:
    return {
        "projectId": "proj_27",
        "sessionId": "sess_27",
        "runId": run_id,
        "callId": call_id,
        "dataDir": str(tmp_path),
        "studioId": studio_id,
        "studioFile": "map.rbxl",
        "studioTarget": {"file": "map.rbxl", "name": "Map27", "placeName": None, "placeId": None, "universeId": None},
        "sceneIdentity": {"placeId": 1001, "gameId": 2002, "name": "Map27"},
        "sceneSelection": [],
        "selection": [],
        "allowStudio": True,
        "context_ok": lambda: True,
    }


class _ComplexFakeStudio:
    """Deterministic Studio bridge supporting instanceHandle enforcement, pick_at_uv, and 96/120-part models."""

    def __init__(self, *, part_count: int = 2, include_handles: bool = True) -> None:
        self.studio_id = "studio-1"
        self.identity = {"placeId": 1001, "gameId": 2002, "name": "Map27"}
        self.selection: list[str] = []
        self.camera: dict[str, Any] = {
            "position": [0.0, 14.0, 28.0],
            "lookVector": [0.0, -0.35, -0.9367],
            "fov": 70.0,
            "viewportSize": [1280, 720],
        }
        self.parts: dict[str, dict[str, Any]] = {}
        self.models: dict[str, dict[str, Any]] = {}
        self.payloads: list[dict[str, Any]] = []
        self.write_count = 0
        self.resolve_candidate_handle: str | None = "debug:h_model_1" if include_handles else ""
        self.pick_result: dict[str, Any] = {
            "ok": True,
            "name": "TreeRight",
            "fullName": "Workspace.Forest.TreeRight",
            "className": "Model",
            "instanceId": "gc_tree_right",
            "instanceHandle": "debug:h_tree_right" if include_handles else "",
            "hitPart": "Trunk",
            "hitPartId": "gc_trunk_right",
            "hitPartHandle": "debug:h_trunk_right" if include_handles else "",
            "nearestModelId": "gc_tree_right",
            "nearestModelHandle": "debug:h_tree_right" if include_handles else "",
            "outerModelId": "gc_tree_right",
            "outerModelHandle": "debug:h_tree_right" if include_handles else "",
            "position": [10.0, 2.0, 0.0],
        }
        if part_count == 2:
            self.parts["gc_tree_right"] = {
                "id": "gc_tree_right",
                "instanceHandle": "debug:h_tree_right" if include_handles else "",
                "name": "TreeRight",
                "className": "Part",
                "path": "Workspace.Forest.TreeRight",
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
            }
        else:
            model_parts = []
            for idx in range(part_count):
                pid = f"gc_p_{idx:03d}"
                sub_group = f"Wing_{idx // 24}"
                p = {
                    "id": pid,
                    "instanceHandle": f"debug:h_{pid}" if include_handles else "",
                    "name": f"Block_{idx:03d}",
                    "className": "Part",
                    "path": f"Workspace.GrandCastle.{sub_group}.Block_{idx:03d}",
                    "position": [float(idx % 12) * 4.0, float(idx // 12) * 3.0, 0.0],
                    "rotation": [0.0, 0.0, 0.0],
                    "size": [3.5, 2.5, 3.5],
                    "color": "#8899AA",
                    "rgb": [136, 153, 170],
                    "frame": [float(idx % 12) * 4.0, float(idx // 12) * 3.0, 0.0, 1, 0, 0, 0, 1, 0, 0, 0, 1],
                    "material": "SmoothPlastic",
                    "transparency": 0.0,
                    "canCollide": True,
                    "locked": False,
                    "anchored": True,
                    "shape": "Block",
                    "revision": "",
                }
                model_parts.append(p)
                self.parts[pid] = p
            self.models["gc_castle"] = {
                "id": "gc_castle",
                "name": "GrandCastle",
                "instanceHandle": "debug:h_castle" if include_handles else "",
                "parts": model_parts,
            }
            self.resolve_candidate_handle = "debug:h_castle" if include_handles else ""

    async def list_studios(self, **_kwargs: Any) -> list[dict[str, Any]]:
        return [{"id": self.studio_id, "mode": "Edit", "connected": True, "file": "map.rbxl", "name": "Map27"}]

    def _collect_for_scope(self, scope: dict[str, Any]) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[str]]:
        if scope.get("modelId"):
            m = self.models.get(scope["modelId"])
            if not m:
                return None, [], []
            return {"id": m["id"], "name": m["name"], "instanceHandle": m.get("instanceHandle", "")}, [dict(p) for p in m["parts"]], [m["id"]]
        if scope.get("ids"):
            ids = list(scope["ids"])
            found: list[dict[str, Any]] = []
            roots: list[str] = []
            for tid in ids:
                if tid in self.models:
                    m = self.models[tid]
                    roots.append(tid)
                    found.extend(dict(p) for p in m["parts"])
                elif tid in self.parts:
                    roots.append(tid)
                    found.append(dict(self.parts[tid]))
            return None, found, roots
        return None, [], []

    async def execute_luau(self, script: str, **_kwargs: Any) -> dict[str, Any]:
        # ViewportStreamManager pick_at_uv_exec calls raw Luau without JSONDecode
        if "Raycast(" in script and "JSONDecode" not in script:
            return dict(self.pick_result)
        if "ViewportSize" in script and "JSONDecode" not in script:
            return {"w": 1280, "h": 720}

        q = _extract_scene_payload(script)
        self.payloads.append(q)
        op = q.get("op")
        req = q.get("request")

        if op == "bind":
            return {"request": req, "ok": True, "identity": self.identity, "selection": list(self.selection)}

        if op == "read":
            scope = q.get("scope") or {}
            if q.get("view") == "children":
                return {
                    "request": req,
                    "ok": True,
                    "state": {
                        "parts": [],
                        "roots": ["gc_castle"],
                        "children": [
                            {"id": "gc_wing_0", "instanceHandle": "debug:h_wing_0", "name": "Wing_0", "className": "Model", "path": "Workspace.GrandCastle.Wing_0", "partCount": 24, "childCount": 24},
                            {"id": "gc_wing_1", "instanceHandle": "debug:h_wing_1", "name": "Wing_1", "className": "Model", "path": "Workspace.GrandCastle.Wing_1", "partCount": 24, "childCount": 24},
                        ],
                    },
                }
            model_meta, parts, roots = self._collect_for_scope(scope)
            # Simulate Luau readLimit cap
            read_limit = int(q.get("readLimit") or 96)
            parts = parts[:read_limit]
            return {"request": req, "ok": True, "state": {"model": model_meta, "parts": parts, "roots": roots}}

        if op == "resolve":
            target_id = "gc_castle" if "gc_castle" in self.models else "gc_tree_right"
            target_name = "GrandCastle" if target_id == "gc_castle" else "TreeRight"
            cand: dict[str, Any] = {
                "candidateId": "01",
                "instanceId": target_id,
                "id": target_id,
                "name": target_name,
                "fullName": f"Workspace.{target_name}",
                "className": "Model" if target_id == "gc_castle" else "Part",
            }
            if self.resolve_candidate_handle:
                cand["instanceHandle"] = self.resolve_candidate_handle
            return {
                "request": req,
                "ok": True,
                "viewportSize": list(self.camera["viewportSize"]),
                "camera": dict(self.camera),
                "candidates": [cand],
            }

        if op == "write":
            self.write_count += 1
            action = q.get("action")
            if action == "patch":
                for c in q["changes"]:
                    p = self.parts[c["id"]]
                    for k, v in c["set"].items():
                        p[k] = v
                    p["revision"] = q["token"]
                return {"request": req, "ok": True}
            if action == "restore":
                for c in q["changes"]:
                    restored = dict(c["restore"])
                    # Preserve instanceHandle on restored part
                    restored["instanceHandle"] = self.parts[c["id"]].get("instanceHandle", "")
                    self.parts[c["id"]] = restored
                    for m in self.models.values():
                        for idx, mp in enumerate(m["parts"]):
                            if mp["id"] == c["id"]:
                                m["parts"][idx] = restored
                return {"request": req, "ok": True}

        if op == "verify":
            model_meta, parts, roots = self._collect_for_scope(q.get("scope") or {})
            return {"request": req, "ok": True, "matched": True, "state": {"model": model_meta, "parts": parts, "roots": roots}}

        return {"request": req, "ok": False, "error": f"Unknown op {op}"}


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


class Batch27M4IdentityVisionPagingTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------------
    # P1-01: Strict instanceHandle identity verification
    # ------------------------------------------------------------------

    async def test_p1_01_missing_handle_is_unverifiable_and_replaced_handle_rejected(self) -> None:
        # Verify Luau template contains strict handle checks & ancestor handles
        self.assertIn("instanceHandle = instanceHandle(cur)", scene_luau.SCRIPT)
        self.assertIn("Target instance handle unavailable", scene_luau.SCRIPT)
        self.assertIn("actualHandle ~= expHandles[id]", scene_luau.SCRIPT)

        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            # Case A: resolve returns candidate WITHOUT instanceHandle -> editable=False, identityStatus=unverified_handle
            studio_no_handle = _ComplexFakeStudio(part_count=2, include_handles=False)
            vs = ViewportStreamManager(studio_no_handle)
            snap = _ingest_frame(vs, camera=studio_no_handle.camera)
            agent = SimpleNamespace(studio_bridge=studio_no_handle, viewport_stream=vs)
            ctx = _make_ctx(tmp_path)

            r_res = await scene.invoke(
                agent,
                "scene.resolve",
                {"frameId": snap["frameId"], "generation": snap["generation"], "uv": [0.5, 0.5]},
                ctx,
            )
            self.assertTrue(r_res["ok"])
            self.assertFalse(r_res["data"]["editable"])
            self.assertEqual(r_res["data"]["identityStatus"], "unverified_handle")
            tref_unverified = r_res["data"]["targetRef"]

            r_insp_bad = await scene.invoke(agent, "scene.inspect", {"targetRef": tref_unverified}, ctx)
            self.assertFalse(r_insp_bad["ok"])
            self.assertEqual(r_insp_bad["errorCode"], "TARGET_UNVERIFIABLE")

            r_patch_bad = await scene.invoke(
                agent,
                "scene.patch",
                {"targetRef": tref_unverified, "changes": [{"id": "gc_tree_right", "fingerprint": "s123456", "set": {"color": "#FF0000"}}]},
                ctx,
            )
            self.assertFalse(r_patch_bad["ok"])
            self.assertEqual(studio_no_handle.write_count, 0)

            # Case B: Valid resolve with handle, then readback loses handle -> TARGET_UNVERIFIABLE;
            # readback has different handle -> TARGET_REPLACED (0 writes)
            studio = _ComplexFakeStudio(part_count=2, include_handles=True)
            studio.resolve_candidate_handle = "debug:h_tree_right"
            vs2 = ViewportStreamManager(studio)
            snap2 = _ingest_frame(vs2, camera=studio.camera)
            agent2 = SimpleNamespace(studio_bridge=studio, viewport_stream=vs2)
            ctx2 = _make_ctx(tmp_path, run_id="run_27b")

            r_ok = await scene.invoke(
                agent2,
                "scene.resolve",
                {"frameId": snap2["frameId"], "generation": snap2["generation"], "uv": [0.5, 0.5]},
                ctx2,
            )
            self.assertTrue(r_ok["ok"])
            self.assertTrue(r_ok["data"]["editable"])
            self.assertEqual(r_ok["data"]["identityStatus"], "verified_handle")
            tref = r_ok["data"]["targetRef"]

            insp1 = await scene.invoke(agent2, "scene.inspect", {"targetRef": tref}, ctx2)
            self.assertTrue(insp1["ok"])
            fp = insp1["data"]["parts"][0]["fingerprint"]

            # Simulate missing handle on readback
            studio.parts["gc_tree_right"]["instanceHandle"] = ""
            insp_missing = await scene.invoke(agent2, "scene.inspect", {"targetRef": tref}, ctx2)
            self.assertFalse(insp_missing["ok"])
            self.assertEqual(insp_missing["errorCode"], "TARGET_UNVERIFIABLE")

            # Simulate replaced instance with same gc_id but different handle
            studio.parts["gc_tree_right"]["instanceHandle"] = "debug:h_tree_right_REPLACED"
            patch_replaced = await scene.invoke(
                agent2,
                "scene.patch",
                {"targetRef": tref, "changes": [{"id": "gc_tree_right", "fingerprint": fp, "set": {"color": "#FF0000"}}]},
                ctx2,
            )
            self.assertFalse(patch_replaced["ok"])
            self.assertEqual(patch_replaced["errorCode"], "TARGET_REPLACED")
            self.assertEqual(studio.write_count, 0)

    # ------------------------------------------------------------------
    # P1-02: pick_at_uv -> resolve(candidate) -> inspect -> first patch
    # ------------------------------------------------------------------

    async def test_p1_02_pick_at_uv_resolve_inspect_first_patch_zero_false_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            studio = _ComplexFakeStudio(part_count=2, include_handles=True)
            vs = ViewportStreamManager(studio)
            _ingest_frame(vs, camera=studio.camera)

            pick_out = await vs.pick_at_uv(0.6, 0.5)
            self.assertTrue(pick_out["ok"])
            self.assertEqual(pick_out["pick"]["instanceHandle"], "debug:h_tree_right")
            hl = vs.get_local_highlight()
            self.assertIsNotNone(hl)
            self.assertEqual(hl["instanceHandle"], "debug:h_tree_right")
            self.assertEqual(hl["hitPartHandle"], "debug:h_trunk_right")
            self.assertEqual(hl["nearestModelHandle"], "debug:h_tree_right")
            self.assertEqual(hl["outerModelHandle"], "debug:h_tree_right")

            # Now resolve from candidate (simulating observation candidate carrying the picked handle)
            agent = SimpleNamespace(studio_bridge=studio, viewport_stream=vs)
            ctx = _make_ctx(tmp_path, run_id="run_p102")
            obs_rec = {
                "observationId": "obs_pick_1",
                "studioId": studio.studio_id,
                "sceneIdentityKey": scene._digest(studio.identity),
                "alignment": "camera_aligned",
                "spatialVerified": True,
                "candidates": [
                    {
                        "candidateId": "01",
                        "instanceId": hl["instanceId"],
                        "instanceHandle": hl["instanceHandle"],
                        "name": hl["name"],
                        "fullName": hl["fullName"],
                        "className": hl["className"],
                    }
                ],
            }
            ctx["_observations"] = {"obs_pick_1": obs_rec}

            r_res = await scene.invoke(
                agent,
                "scene.resolve",
                {"observationId": "obs_pick_1", "candidate": "01"},
                ctx,
            )
            self.assertTrue(r_res["ok"])
            self.assertTrue(r_res["data"]["editable"])
            tref = r_res["data"]["targetRef"]
            self.assertEqual(ctx["_targetRefs"][tref]["instanceHandle"], "debug:h_tree_right")

            r_insp = await scene.invoke(agent, "scene.inspect", {"targetRef": tref}, ctx)
            self.assertTrue(r_insp["ok"])
            fp = r_insp["data"]["parts"][0]["fingerprint"]

            ctx["callId"] = "call_first_patch"
            r_patch = await scene.invoke(
                agent,
                "scene.patch",
                {"targetRef": tref, "changes": [{"id": "gc_tree_right", "fingerprint": fp, "set": {"color": "#11AA22"}}]},
                ctx,
            )
            self.assertTrue(r_patch["ok"], f"First patch should succeed without false fingerprint conflict: {r_patch}")
            self.assertTrue(r_patch["verified"])
            self.assertEqual(studio.parts["gc_tree_right"]["color"], "#11AA22")
            self.assertEqual(studio.write_count, 1)

    # ------------------------------------------------------------------
    # P2-01: Unified validate_target_ref_boundary
    # ------------------------------------------------------------------

    async def test_p2_01_unified_target_ref_boundary_blocks_stale_generation_with_zero_writes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            studio = _ComplexFakeStudio(part_count=2, include_handles=True)
            studio.resolve_candidate_handle = "debug:h_tree_right"
            vs = ViewportStreamManager(studio)
            snap = _ingest_frame(vs, camera=studio.camera)
            agent = SimpleNamespace(
                studio_bridge=studio,
                viewport_stream=vs,
                journal=_make_journal(tmp_path),
                write_lock=asyncio.Lock(),
                steer_broker=None,
            )
            ctx = _make_ctx(tmp_path, run_id="run_p201")
            r_res = await scene.invoke(
                agent,
                "scene.resolve",
                {"frameId": snap["frameId"], "generation": snap["generation"], "uv": [0.5, 0.5]},
                ctx,
            )
            tref = r_res["data"]["targetRef"]
            r_insp = await scene.invoke(agent, "scene.inspect", {"targetRef": tref}, ctx)
            fp = r_insp["data"]["parts"][0]["fingerprint"]

            # Bump generation after resolve/inspect -> both transactions and scene.write reject via shared helper
            with vs._lock:
                vs._bump_generation_locked()

            boundary = transactions.validate_target_ref_boundary(
                agent, ctx, {"targetRef": tref}, target="scene", effect="scene.patch"
            )
            self.assertIsNotNone(boundary)
            self.assertEqual(boundary["code"], "TARGET_GENERATION_CHANGED")

            decision = Decision(
                kind="call",
                message="",
                tool="scene.patch",
                args={"targetRef": tref, "changes": [{"id": "gc_tree_right", "fingerprint": fp, "set": {"color": "#FF00FF"}}]},
            )
            registry = {"scene.patch": (scene.SCHEMAS["scene.patch"], scene.invoke)}
            out = await transactions.execute(agent, ctx, decision, registry, step=1)
            self.assertFalse(out["ok"])
            self.assertEqual(out["status"], "stale_target")
            self.assertEqual(out["code"], "TARGET_GENERATION_CHANGED")
            self.assertEqual(studio.write_count, 0)

    # ------------------------------------------------------------------
    # P1-04: Delayed camera sync from gen 1 cannot pollute gen 2 & WS cleanup
    # ------------------------------------------------------------------

    async def test_p1_04_delayed_camera_sync_discarded_after_generation_bump_and_ws_cleanup(self) -> None:
        sync_started = asyncio.Event()
        release_sync = asyncio.Event()

        class _DelayedCameraBridge:
            async def execute_luau(self, script: str, **_kwargs: Any) -> dict[str, Any]:
                if "Camera" in script:
                    sync_started.set()
                    await release_sync.wait()
                    return {
                        "ok": True,
                        "position": [1.0, 2.0, 3.0],
                        "lookVector": [0.0, 0.0, -1.0],
                        "fov": 70.0,
                        "viewportSize": [1280, 720],
                    }
                return {"ok": False}

        vs = ViewportStreamManager(_DelayedCameraBridge())
        sync_task = asyncio.create_task(vs.sync_camera_from_studio())
        await asyncio.wait_for(sync_started.wait(), timeout=2.0)

        # Bump generation while sync_camera_from_studio is in flight
        with vs._lock:
            vs._bump_generation_locked()
            self.assertEqual(vs._generation, 2)

        release_sync.set()
        cam_out = await asyncio.wait_for(sync_task, timeout=2.0)
        self.assertIsNone(cam_out)

        # New frame in generation 2 MUST remain image_only (unpolluted by gen 1 camera)
        snap_gen2 = _ingest_frame(vs, camera=None)
        self.assertEqual(snap_gen2["generation"], 2)
        self.assertEqual(snap_gen2["alignment"], "image_only")
        self.assertIsNone(snap_gen2["camera"])

        # Manager-level _camera_sync_task starts on WS connect and stops on last WS disconnect
        class _FastCamBridge:
            async def execute_luau(self, _script: str, **_kwargs: Any) -> dict[str, Any]:
                return {
                    "ok": True,
                    "position": [0.0, 10.0, 20.0],
                    "lookVector": [0.0, 0.0, -1.0],
                    "fov": 70.0,
                    "viewportSize": [1280, 720],
                }

        vs_ws = ViewportStreamManager(_FastCamBridge())
        vs_ws.start = lambda: None  # type: ignore[method-assign]
        vs_ws._stop_if_idle = lambda: None  # type: ignore[method-assign]
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        ws = _FakeWebSocket(q)
        ws_task = asyncio.create_task(vs_ws.handle_websocket(ws))
        await asyncio.sleep(0.05)
        self.assertIsNotNone(vs_ws._camera_sync_task)
        self.assertFalse(vs_ws._camera_sync_task.done())

        await q.put({"_close": True})
        await asyncio.wait_for(ws_task, timeout=2.0)
        self.assertIsNone(vs_ws._camera_sync_task)

    # ------------------------------------------------------------------
    # P1-05: Multi-owner frame pinning
    # ------------------------------------------------------------------

    async def test_p1_05_multi_owner_frame_pinning_preserves_shared_frame(self) -> None:
        vs = ViewportStreamManager(SimpleNamespace())
        vs._frame_ring_max = 2
        cam = {"position": [0.0, 10.0, 20.0], "lookVector": [0.0, 0.0, -1.0], "fov": 70.0, "viewportSize": [1280, 720]}
        snap1 = _ingest_frame(vs, color=(10, 20, 30), camera=cam)
        fid = snap1["frameId"]

        self.assertIsNotNone(vs.pin_frame(fid, owner="run_A", ttl_sec=60.0))
        bytes_after_a = sum(int(m.get("bytes", 0)) for m in vs._pinned_meta.values())
        self.assertGreater(bytes_after_a, 0)

        self.assertIsNotNone(vs.pin_frame(fid, owner="run_B", ttl_sec=60.0))
        # Bytes counted once even with two owners
        self.assertEqual(sum(int(m.get("bytes", 0)) for m in vs._pinned_meta.values()), bytes_after_a)

        # Roll ring buffer past frame 1
        _ingest_frame(vs, color=(40, 50, 60), camera=cam)
        _ingest_frame(vs, color=(70, 80, 90), camera=cam)
        self.assertIsNotNone(vs.get_frame(fid, generation=1))

        # Releasing run_B MUST keep frame alive for run_A
        vs.release_pinned_frames(owner="run_B")
        self.assertIsNotNone(vs.get_frame(fid, generation=1))
        self.assertEqual(sum(int(m.get("bytes", 0)) for m in vs._pinned_meta.values()), bytes_after_a)

        # Releasing run_A evicts frame cleanly
        vs.release_pinned_frames(owner="run_A")
        self.assertIsNone(vs.get_frame(fid, generation=1))
        self.assertEqual(sum(int(m.get("bytes", 0)) for m in vs._pinned_meta.values()), 0)

        # Generation bump evicts all owners
        snap_g1 = _ingest_frame(vs, color=(100, 100, 100), camera=cam)
        self.assertIsNotNone(vs.pin_frame(snap_g1["frameId"], owner="run_C", ttl_sec=60.0))
        with vs._lock:
            vs._bump_generation_locked()
        self.assertEqual(sum(int(m.get("bytes", 0)) for m in vs._pinned_meta.values()), 0)
        self.assertIsNone(vs.get_frame(snap_g1["frameId"], generation=1))

    # ------------------------------------------------------------------
    # P1-06: Strict tri-state evidence.compare
    # ------------------------------------------------------------------

    async def test_p1_06_evidence_compare_tri_state_on_missing_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            png1 = _make_png(16, 16, (10, 20, 30))
            png2 = _make_png(16, 16, (40, 50, 60))
            ctx = {"dataDir": str(data_dir), "projectId": "p1", "sessionId": "s1", "context_ok": lambda: True}
            full_cam = {"position": [0, 10, 20], "lookVector": [0, 0, -1], "fov": 70.0, "viewportSize": [1280, 720]}

            # Missing studioId / sceneIdentityKey / generation
            ev_missing_ctx_a = evidence.save_screenshot_evidence(data_dir, "p1", "s1", "r1", png1, camera=full_cam)
            ev_missing_ctx_b = evidence.save_screenshot_evidence(data_dir, "p1", "s1", "r2", png2, camera=full_cam)
            res_no_ctx = await evidence.invoke(
                None,
                "evidence.compare",
                {"beforeEvidenceId": ev_missing_ctx_a["evidenceId"], "afterEvidenceId": ev_missing_ctx_b["evidenceId"]},
                ctx,
            )
            self.assertTrue(res_no_ctx["ok"])
            d = res_no_ctx["data"]
            self.assertFalse(d["comparable"])
            self.assertEqual(d["comparabilityStatus"], "unknown")
            self.assertFalse(d["studioMatch"])
            self.assertEqual(d["studioStatus"], "unknown")
            self.assertEqual(d["sceneStatus"], "unknown")
            self.assertEqual(d["generationStatus"], "unknown")
            self.assertIn("before.studioId", d["missingFields"])
            self.assertIn("before.sceneIdentityKey", d["missingFields"])
            self.assertIn("before.generation", d["missingFields"])

            # Missing fov / viewportSize in camera
            partial_cam = {"position": [0, 10, 20], "lookVector": [0, 0, -1]}
            ev_part_a = evidence.save_screenshot_evidence(
                data_dir, "p1", "s1", "r3", png1, studio_id="st1", scene_identity_key="sc1", generation=1, camera=partial_cam
            )
            ev_part_b = evidence.save_screenshot_evidence(
                data_dir, "p1", "s1", "r4", png2, studio_id="st1", scene_identity_key="sc1", generation=1, camera=partial_cam
            )
            res_part = await evidence.invoke(
                None,
                "evidence.compare",
                {"beforeEvidenceId": ev_part_a["evidenceId"], "afterEvidenceId": ev_part_b["evidenceId"]},
                ctx,
            )
            dp = res_part["data"]
            self.assertFalse(dp["comparable"])
            self.assertFalse(dp["cameraMatch"])
            self.assertEqual(dp["cameraStatus"], "unknown")
            self.assertEqual(dp["comparabilityStatus"], "unknown")
            self.assertIn("before.camera.fov", dp["missingFields"])
            self.assertIn("before.camera.viewportSize", dp["missingFields"])

            # Complete matching metadata -> comparable=True, comparabilityStatus="matched", accurate sameFrame
            ev_full_a = evidence.save_screenshot_evidence(
                data_dir, "p1", "s1", "r5", png1, studio_id="st1", scene_identity_key="sc1", generation=1, frame_id="f_10", camera=full_cam
            )
            ev_full_b = evidence.save_screenshot_evidence(
                data_dir, "p1", "s1", "r6", png2, studio_id="st1", scene_identity_key="sc1", generation=1, frame_id="f_11", camera=full_cam
            )
            res_ok = await evidence.invoke(
                None,
                "evidence.compare",
                {"beforeEvidenceId": ev_full_a["evidenceId"], "afterEvidenceId": ev_full_b["evidenceId"]},
                ctx,
            )
            dok = res_ok["data"]
            self.assertTrue(dok["comparable"])
            self.assertEqual(dok["comparabilityStatus"], "matched")
            self.assertEqual(dok["missingFields"], [])
            self.assertFalse(dok["sameFrame"])

            res_same_frame = await evidence.invoke(
                None,
                "evidence.compare",
                {"beforeEvidenceId": ev_full_a["evidenceId"], "afterEvidenceId": ev_full_a["evidenceId"]},
                ctx,
            )
            self.assertTrue(res_same_frame["data"]["sameFrame"])

    # ------------------------------------------------------------------
    # P1-03: Complex 96/120-part pagination, summarize(), views, level
    # ------------------------------------------------------------------

    async def test_p1_03_complex_model_pagination_under_summarize_patch_undo_and_level(self) -> None:
        self.assertIn("q.level", scene_luau.SCRIPT)
        self.assertIn("q.readLimit", scene_luau.SCRIPT)

        for count in (96, 120):
            with tempfile.TemporaryDirectory() as td:
                tmp_path = Path(td)
                studio = _ComplexFakeStudio(part_count=count, include_handles=True)
                vs = ViewportStreamManager(studio)
                snap = _ingest_frame(vs, camera=studio.camera)
                agent = SimpleNamespace(studio_bridge=studio, viewport_stream=vs)
                ctx = _make_ctx(tmp_path, run_id=f"run_p103_{count}")

                # Verify scene.resolve passes level="nearest" to Luau
                r_res = await scene.invoke(
                    agent,
                    "scene.resolve",
                    {"frameId": snap["frameId"], "generation": snap["generation"], "uv": [0.5, 0.5], "level": "nearest"},
                    ctx,
                )
                self.assertTrue(r_res["ok"])
                self.assertEqual(studio.payloads[-1].get("level"), "nearest")
                tref = r_res["data"]["targetRef"]

                # Paginate through ALL parts, passing every page through loop.summarize()
                seen_fps: dict[str, str] = {}
                cursor: str | None = None
                pages = 0
                first_next_cursor: str | None = None
                while True:
                    pages += 1
                    self.assertLess(pages, 30, "Pagination loop did not terminate")
                    args: dict[str, Any] = {"targetRef": tref}
                    if cursor is not None:
                        args["cursor"] = cursor
                    res = await scene.invoke(agent, "scene.inspect", args, ctx)
                    self.assertTrue(res["ok"], res)
                    raw_len = len(json.dumps(res, ensure_ascii=False))
                    self.assertLess(raw_len, 36000, f"Page {pages} exceeded summarize limit: {raw_len}")

                    summarized = loop.summarize(res)
                    self.assertFalse(summarized.get("truncated"), f"Page {pages} was truncated by loop.summarize()")
                    data = summarized["data"]
                    for p in data["parts"]:
                        self.assertNotIn(p["id"], seen_fps, f"Duplicate part across pages: {p['id']}")
                        seen_fps[p["id"]] = p["fingerprint"]
                    if pages == 1:
                        first_next_cursor = data.get("nextCursor")
                    if not data["hasMore"]:
                        self.assertIsNone(data["nextCursor"])
                        break
                    cursor = data["nextCursor"]
                    self.assertTrue(cursor)

                self.assertGreater(pages, 1)
                self.assertEqual(len(seen_fps), count)

                # Test view="summary" and view="children"
                r_sum = await scene.invoke(agent, "scene.inspect", {"targetRef": tref, "view": "summary"}, ctx)
                self.assertTrue(r_sum["ok"])
                self.assertEqual(r_sum["data"]["view"], "summary")
                self.assertEqual(r_sum["data"]["total"], count)

                r_ch = await scene.invoke(agent, "scene.inspect", {"targetRef": tref, "view": "children"}, ctx)
                self.assertTrue(r_ch["ok"])
                self.assertEqual(r_ch["data"]["view"], "children")
                self.assertEqual(len(r_ch["data"]["children"]), 2)

                # Patch the very last part using its paginated fingerprint, then undo cleanly
                last_id = f"gc_p_{count - 1:03d}"
                last_fp = seen_fps[last_id]
                ctx["callId"] = f"call_patch_last_{count}"
                r_patch = await scene.invoke(
                    agent,
                    "scene.patch",
                    {"targetRef": tref, "changes": [{"id": last_id, "fingerprint": last_fp, "set": {"color": "#DD3311"}}]},
                    ctx,
                )
                self.assertTrue(r_patch["ok"], r_patch)
                self.assertTrue(r_patch["verified"])
                self.assertEqual(studio.parts[last_id]["color"], "#DD3311")

                # Old cursor from before mutation MUST now be rejected as stale
                if first_next_cursor:
                    r_stale_cur = await scene.invoke(
                        agent, "scene.inspect", {"targetRef": tref, "cursor": first_next_cursor}, ctx
                    )
                    self.assertFalse(r_stale_cur["ok"])
                    self.assertEqual(r_stale_cur["errorCode"], "CURSOR_STALE")

                ctx["callId"] = f"call_undo_last_{count}"
                r_undo = await scene.invoke(agent, "scene.undo", {"undoToken": r_patch["undoToken"]}, ctx)
                self.assertTrue(r_undo["ok"], r_undo)
                self.assertTrue(r_undo["verified"])
                self.assertEqual(studio.parts[last_id]["color"], "#8899AA")


if __name__ == "__main__":
    unittest.main()
