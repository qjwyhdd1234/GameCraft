"""Batch 2.7.1 Regression Tests: Pick Level Switch Identity & Crop Mode Camera Sync Resume.

Covers all 3 Codex Round 9 scenarios:
  1. 500-part complex model 12-page pagination through loop.summarize() -> edit 500th part -> readback -> undo.
  2. P1-A: pick_at_uv -> frontend-shaped WS set_highlight level switches (outer -> nearest -> part)
           preserve verified instanceHandle via backend _verified_picks without relaxing scene.py,
           while rejecting client-forged handles (TARGET_UNVERIFIABLE).
  3. P1-B: WS config cropMode toggle (auto -> full) bumps generation 1 -> 2, automatically restarts
           manager-level _camera_sync_task so gen-2 frames recover camera_aligned, while discarding
           late gen-1 camera responses.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from gas.agent.runtime import loop, scene  # noqa: E402
from gas.engines.viewport_stream import ViewportStreamManager  # noqa: E402


def _extract_scene_payload(script: str) -> dict[str, Any]:
    m = re.search(r"JSONDecode\(\[=*\[(.*?)\]=*\]\)", script, re.S)
    assert m is not None, f"Could not extract Luau JSON payload from script: {script[:200]}"
    return json.loads(m.group(1))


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


def _make_ctx(tmp_path: Path, *, run_id: str = "run_271", call_id: str = "call_1") -> dict[str, Any]:
    return {
        "projectId": "proj_271",
        "sessionId": "sess_271",
        "runId": run_id,
        "callId": call_id,
        "dataDir": str(tmp_path),
        "studioId": "studio-1",
        "studioFile": "map.rbxl",
        "studioTarget": {"file": "map.rbxl", "name": "Map271", "placeName": None, "placeId": None, "universeId": None},
        "sceneIdentity": {"placeId": 1001, "gameId": 2002, "name": "Map271"},
        "sceneSelection": [],
        "selection": [],
        "allowStudio": True,
        "context_ok": lambda: True,
    }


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


class _TreeHierarchyStudio:
    """Simulated Studio with 3-tier tree hierarchy (Forest -> Pine_10 -> Trunk) and optional 500-part model."""

    def __init__(self, *, part_count: int = 0) -> None:
        self.studio_id = "studio-1"
        self.identity = {"placeId": 1001, "gameId": 2002, "name": "Map271"}
        self.camera: dict[str, Any] = {
            "position": [0.0, 14.0, 28.0],
            "lookVector": [0.0, -0.35, -0.9367],
            "fov": 70.0,
            "viewportSize": [1280, 720],
        }
        self.parts: dict[str, dict[str, Any]] = {}
        self.models: dict[str, dict[str, Any]] = {}
        self.write_count = 0

        if part_count > 0:
            model_parts: list[dict[str, Any]] = []
            for idx in range(part_count):
                pid = f"gc_p_{idx:03d}"
                p = {
                    "id": pid,
                    "instanceHandle": f"debug:h_{pid}",
                    "name": f"Block_{idx:03d}",
                    "className": "Part",
                    "path": f"Workspace.MegaTower.Floor_{idx // 25}.Block_{idx:03d}",
                    "position": [float(idx % 20) * 3.0, float(idx // 20) * 2.5, 0.0],
                    "rotation": [0.0, 0.0, 0.0],
                    "size": [2.5, 2.0, 2.5],
                    "color": "#778899",
                    "rgb": [119, 136, 153],
                    "frame": [float(idx % 20) * 3.0, float(idx // 20) * 2.5, 0.0, 1, 0, 0, 0, 1, 0, 0, 0, 1],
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
            self.models["gc_mega"] = {
                "id": "gc_mega",
                "name": "MegaTower",
                "instanceHandle": "debug:h_mega",
                "parts": model_parts,
            }
        else:
            trunk = {
                "id": "gc_trunk_010",
                "instanceHandle": "debug:h_trunk_010",
                "name": "Trunk",
                "className": "Part",
                "path": "Workspace.Forest.Pine_10.Trunk",
                "position": [8.0, 3.0, 0.0],
                "rotation": [0.0, 0.0, 0.0],
                "size": [1.5, 6.0, 1.5],
                "color": "#6B4423",
                "rgb": [107, 68, 35],
                "frame": [8.0, 3.0, 0.0, 1, 0, 0, 0, 1, 0, 0, 0, 1],
                "material": "Wood",
                "transparency": 0.0,
                "canCollide": True,
                "locked": False,
                "anchored": True,
                "shape": "Block",
                "revision": "",
            }
            canopy = {
                "id": "gc_canopy_010",
                "instanceHandle": "debug:h_canopy_010",
                "name": "Canopy",
                "className": "Part",
                "path": "Workspace.Forest.Pine_10.Canopy",
                "position": [8.0, 8.0, 0.0],
                "rotation": [0.0, 0.0, 0.0],
                "size": [5.0, 5.0, 5.0],
                "color": "#2E8B57",
                "rgb": [46, 139, 87],
                "frame": [8.0, 8.0, 0.0, 1, 0, 0, 0, 1, 0, 0, 0, 1],
                "material": "Grass",
                "transparency": 0.0,
                "canCollide": True,
                "locked": False,
                "anchored": True,
                "shape": "Block",
                "revision": "",
            }
            self.parts["gc_trunk_010"] = trunk
            self.parts["gc_canopy_010"] = canopy
            self.models["gc_pine_010"] = {
                "id": "gc_pine_010",
                "name": "Pine_10",
                "instanceHandle": "debug:h_pine_010",
                "parts": [trunk, canopy],
            }
            self.models["gc_forest_root"] = {
                "id": "gc_forest_root",
                "name": "Forest",
                "instanceHandle": "debug:h_forest_root",
                "parts": [trunk, canopy],
            }

        self.pick_result: dict[str, Any] = {
            "ok": True,
            "name": "Forest",
            "partName": "Trunk",
            "className": "Model",
            "fullName": "Workspace.Forest",
            "instanceId": "gc_forest_root",
            "instanceHandle": "debug:h_forest_root",
            "hitPart": "Workspace.Forest.Pine_10.Trunk",
            "hitPartId": "gc_trunk_010",
            "hitPartHandle": "debug:h_trunk_010",
            "nearestModel": "Workspace.Forest.Pine_10",
            "nearestModelId": "gc_pine_010",
            "nearestModelHandle": "debug:h_pine_010",
            "outerModel": "Workspace.Forest",
            "outerModelId": "gc_forest_root",
            "outerModelHandle": "debug:h_forest_root",
            "partBox": {"u1": 0.28, "v1": 0.42, "u2": 0.34, "v2": 0.62},
            "nearestBox": {"u1": 0.22, "v1": 0.30, "u2": 0.42, "v2": 0.64},
            "outerBox": {"u1": 0.20, "v1": 0.25, "u2": 0.45, "v2": 0.65},
            "box": {"u1": 0.20, "v1": 0.25, "u2": 0.45, "v2": 0.65},
            "camera": dict(self.camera),
        }

    async def list_studios(self, **_kwargs: Any) -> list[dict[str, Any]]:
        return [{"id": self.studio_id, "mode": "Edit", "connected": True, "file": "map.rbxl", "name": "Map271"}]

    def _collect_for_scope(self, scope: dict[str, Any]) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[str]]:
        if scope.get("modelId"):
            m = self.models.get(scope["modelId"])
            if not m:
                return None, [], []
            return {"id": m["id"], "name": m["name"], "instanceHandle": m["instanceHandle"]}, [dict(p) for p in m["parts"]], [m["id"]]
        if scope.get("ids"):
            found: list[dict[str, Any]] = []
            roots: list[str] = []
            for tid in scope["ids"]:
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
        if "Raycast(" in script and "JSONDecode" not in script:
            return dict(self.pick_result)
        if "ViewportSize" in script and "JSONDecode" not in script:
            return {"w": 1280, "h": 720}

        q = _extract_scene_payload(script)
        op = q.get("op")
        req = q.get("request")

        if op == "bind":
            return {"request": req, "ok": True, "identity": self.identity, "selection": []}
        if op == "read":
            model_meta, parts, roots = self._collect_for_scope(q.get("scope") or {})
            read_limit = int(q.get("readLimit") or 96)
            return {"request": req, "ok": True, "state": {"model": model_meta, "parts": parts[:read_limit], "roots": roots}}
        if op == "resolve":
            return {
                "request": req,
                "ok": True,
                "viewportSize": list(self.camera["viewportSize"]),
                "camera": dict(self.camera),
                "candidates": [
                    {
                        "candidateId": "01",
                        "instanceId": "gc_mega",
                        "id": "gc_mega",
                        "name": "MegaTower",
                        "fullName": "Workspace.MegaTower",
                        "className": "Model",
                        "instanceHandle": "debug:h_mega",
                    }
                ],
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
                    restored["instanceHandle"] = self.parts[c["id"]]["instanceHandle"]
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


class Batch271PickLevelAndCameraResumeTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------------
    # Scenario 1: 500-part model 12-page pagination -> edit 500th -> undo
    # ------------------------------------------------------------------

    async def test_500_part_model_12_page_pagination_edit_500th_and_undo(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            studio = _TreeHierarchyStudio(part_count=500)
            vs = ViewportStreamManager(studio)
            snap = _ingest_frame(vs, camera=studio.camera)
            agent = SimpleNamespace(studio_bridge=studio, viewport_stream=vs)
            ctx = _make_ctx(tmp_path, run_id="run_500")

            r_res = await scene.invoke(
                agent,
                "scene.resolve",
                {"frameId": snap["frameId"], "generation": snap["generation"], "uv": [0.5, 0.5]},
                ctx,
            )
            self.assertTrue(r_res["ok"])
            tref = r_res["data"]["targetRef"]

            seen_fps: dict[str, str] = {}
            cursor: str | None = None
            pages = 0
            while True:
                pages += 1
                self.assertLess(pages, 30)
                args: dict[str, Any] = {"targetRef": tref}
                if cursor is not None:
                    args["cursor"] = cursor
                res = await scene.invoke(agent, "scene.inspect", args, ctx)
                self.assertTrue(res["ok"], res)
                summarized = loop.summarize(res)
                self.assertFalse(summarized.get("truncated"), f"Page {pages} truncated by loop.summarize()")
                data = summarized["data"]
                for p in data["parts"]:
                    self.assertNotIn(p["id"], seen_fps)
                    seen_fps[p["id"]] = p["fingerprint"]
                if not data["hasMore"]:
                    self.assertIsNone(data["nextCursor"])
                    break
                cursor = data["nextCursor"]

            self.assertEqual(len(seen_fps), 500)
            self.assertGreaterEqual(pages, 10)

            last_id = "gc_p_499"
            ctx["callId"] = "call_patch_500"
            r_patch = await scene.invoke(
                agent,
                "scene.patch",
                {"targetRef": tref, "changes": [{"id": last_id, "fingerprint": seen_fps[last_id], "set": {"color": "#E63946"}}]},
                ctx,
            )
            self.assertTrue(r_patch["ok"], r_patch)
            self.assertTrue(r_patch["verified"])
            self.assertEqual(studio.parts[last_id]["color"], "#E63946")
            self.assertEqual(studio.parts["gc_p_000"]["color"], "#778899")
            self.assertEqual(studio.parts["gc_p_498"]["color"], "#778899")

            ctx["callId"] = "call_undo_500"
            r_undo = await scene.invoke(agent, "scene.undo", {"undoToken": r_patch["undoToken"]}, ctx)
            self.assertTrue(r_undo["ok"], r_undo)
            self.assertTrue(r_undo["verified"])
            self.assertEqual(studio.parts[last_id]["color"], "#778899")

    # ------------------------------------------------------------------
    # Scenario 2 (P1-A): Pick -> frontend WS set_highlight level switch
    #                    keeps verified identity; forged handles rejected
    # ------------------------------------------------------------------

    async def test_p1_a_pick_level_switch_preserves_verified_handle_and_rejects_forged(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            studio = _TreeHierarchyStudio(part_count=0)
            vs = ViewportStreamManager(studio)
            vs.start = lambda: None  # type: ignore[method-assign]
            vs._stop_if_idle = lambda: None  # type: ignore[method-assign]
            _ingest_frame(vs, camera=studio.camera)

            pick_out = await vs.pick_at_uv(0.5, 0.5)
            self.assertTrue(pick_out["ok"])
            pick = pick_out["pick"]
            pick_id = pick["pickId"]
            self.assertTrue(pick_id.startswith("pick_1_"))

            # Simulate frontend LiveStudioViewport sending WS set_highlight on level switches
            # Test BOTH with pickId/handles AND even legacy payload omitting *Handle fields!
            q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
            ws = _FakeWebSocket(q)
            ws_task = asyncio.create_task(vs.handle_websocket(ws))
            await asyncio.sleep(0.03)

            agent = SimpleNamespace(studio_bridge=studio, viewport_stream=vs)

            for idx, (lvl, expected_id, expected_handle, expected_part_id) in enumerate(
                [
                    ("nearest", "gc_pine_010", "debug:h_pine_010", "gc_trunk_010"),
                    ("part", "gc_trunk_010", "debug:h_trunk_010", "gc_trunk_010"),
                    ("outer", "gc_forest_root", "debug:h_forest_root", "gc_trunk_010"),
                ],
                start=1,
            ):
                # Frontend-shaped payload (note: omits *Handle on idx==2 to also prove backend restores via pickId)
                hl_payload: dict[str, Any] = {
                    "pickId": pick_id,
                    "name": pick["name"],
                    "fullName": pick["fullName"],
                    "className": pick["className"],
                    "instanceId": expected_id,
                    "hitPart": pick["hitPart"],
                    "hitPartId": pick["hitPartId"],
                    "nearestModel": pick["nearestModel"],
                    "nearestModelId": pick["nearestModelId"],
                    "outerModel": pick["outerModel"],
                    "outerModelId": pick["outerModelId"],
                    "level": lvl,
                    "frameId": pick_out["frameId"],
                    "generation": pick_out["generation"],
                }
                if idx != 2:
                    hl_payload["instanceHandle"] = expected_handle
                    hl_payload["hitPartHandle"] = pick["hitPartHandle"]
                    hl_payload["nearestModelHandle"] = pick["nearestModelHandle"]
                    hl_payload["outerModelHandle"] = pick["outerModelHandle"]

                await q.put({"type": "set_highlight", "highlight": hl_payload})
                await asyncio.sleep(0.03)

                hl = vs.get_local_highlight()
                self.assertIsNotNone(hl)
                self.assertEqual(hl["level"], lvl)
                self.assertEqual(hl["pickId"], pick_id)
                self.assertEqual(hl["instanceId"], expected_id)
                self.assertEqual(hl["instanceHandle"], expected_handle)

                # Resolve via candidate from updated local highlight -> MUST remain editable & readable
                ctx = _make_ctx(tmp_path, run_id=f"run_lvl_{lvl}", call_id=f"call_lvl_{lvl}")
                ctx["_observations"] = {
                    "obs_hl": {
                        "observationId": "obs_hl",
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
                }
                r_res = await scene.invoke(agent, "scene.resolve", {"observationId": "obs_hl", "candidate": "01"}, ctx)
                self.assertTrue(r_res["ok"], r_res)
                self.assertTrue(r_res["data"]["editable"], f"Level {lvl} lost editability: {r_res}")
                self.assertEqual(r_res["data"]["identityStatus"], "verified_handle")
                tref = r_res["data"]["targetRef"]

                r_insp = await scene.invoke(agent, "scene.inspect", {"targetRef": tref}, ctx)
                self.assertTrue(r_insp["ok"], f"Level {lvl} inspect failed: {r_insp}")
                part_map = {p["id"]: p["fingerprint"] for p in r_insp["data"]["parts"]}
                self.assertIn(expected_part_id, part_map)

                new_color = f"#22{idx}4AA"
                r_patch = await scene.invoke(
                    agent,
                    "scene.patch",
                    {"targetRef": tref, "changes": [{"id": expected_part_id, "fingerprint": part_map[expected_part_id], "set": {"color": new_color}}]},
                    ctx,
                )
                self.assertTrue(r_patch["ok"], f"Level {lvl} patch failed: {r_patch}")
                self.assertEqual(studio.parts[expected_part_id]["color"], new_color)

            # Security check: client-forged set_highlight for an unpicked object MUST NOT trust forged handle
            await q.put(
                {
                    "type": "set_highlight",
                    "highlight": {
                        "pickId": "pick_forged_999",
                        "name": "ForgedPart",
                        "fullName": "Workspace.Secret.ForgedPart",
                        "instanceId": "gc_trunk_010",
                        "instanceHandle": "debug:h_trunk_010",
                        "hitPart": "Workspace.Secret.ForgedPart",
                        "hitPartHandle": "debug:h_trunk_010",
                        "level": "part",
                    },
                }
            )
            await asyncio.sleep(0.03)
            forged_hl = vs.get_local_highlight()
            self.assertIsNotNone(forged_hl)
            self.assertEqual(forged_hl["instanceHandle"], "")
            self.assertEqual(forged_hl["hitPartHandle"], "")
            self.assertEqual(forged_hl["pickId"], "")

            ctx_bad = _make_ctx(tmp_path, run_id="run_forged")
            ctx_bad["_observations"] = {
                "obs_forged": {
                    "observationId": "obs_forged",
                    "studioId": studio.studio_id,
                    "sceneIdentityKey": scene._digest(studio.identity),
                    "alignment": "camera_aligned",
                    "spatialVerified": True,
                    "candidates": [
                        {
                            "candidateId": "01",
                            "instanceId": forged_hl["instanceId"],
                            "instanceHandle": forged_hl["instanceHandle"],
                            "name": forged_hl["name"],
                            "fullName": forged_hl["fullName"],
                            "className": "Part",
                        }
                    ],
                }
            }
            r_forged = await scene.invoke(agent, "scene.resolve", {"observationId": "obs_forged", "candidate": "01"}, ctx_bad)
            self.assertTrue(r_forged["ok"])
            self.assertFalse(r_forged["data"]["editable"])
            self.assertEqual(r_forged["data"]["identityStatus"], "unverified_handle")
            r_forged_insp = await scene.invoke(agent, "scene.inspect", {"targetRef": r_forged["data"]["targetRef"]}, ctx_bad)
            self.assertFalse(r_forged_insp["ok"])
            self.assertEqual(r_forged_insp["errorCode"], "TARGET_UNVERIFIABLE")

            await q.put({"_close": True})
            await asyncio.wait_for(ws_task, timeout=2.0)

    # ------------------------------------------------------------------
    # Scenario 3 (P1-B): WS config cropMode toggle auto-restarts camera sync
    #                    while discarding late gen-1 camera response
    # ------------------------------------------------------------------

    async def test_p1_b_crop_mode_toggle_restarts_camera_sync_and_discards_late_gen1(self) -> None:
        gen1_cam_started = asyncio.Event()
        release_gen1_cam = asyncio.Event()
        gen2_cam_fetched = asyncio.Event()
        call_count = 0

        class _CropToggleCameraBridge:
            async def execute_luau(self, script: str, **_kwargs: Any) -> dict[str, Any]:
                nonlocal call_count
                if "LookVector" in script:
                    call_count += 1
                    idx = call_count
                    if idx == 1:
                        # Slow gen-1 camera call that completes AFTER generation bumps to 2
                        gen1_cam_started.set()
                        await release_gen1_cam.wait()
                        return {
                            "ok": True,
                            "position": [999.0, 999.0, 999.0],
                            "lookVector": [0.0, 0.0, -1.0],
                            "fov": 70.0,
                            "viewportSize": [1280, 720],
                        }
                    # Fast gen-2 camera call
                    gen2_cam_fetched.set()
                    return {
                        "ok": True,
                        "position": [12.0, 8.0, 24.0],
                        "lookVector": [0.0, -0.2, -0.98],
                        "fov": 70.0,
                        "viewportSize": [1280, 720],
                    }
                if "ViewportSize" in script:
                    return {"w": 1280, "h": 720}
                return {"ok": False}

        vs = ViewportStreamManager(_CropToggleCameraBridge())
        vs.start = lambda: None  # type: ignore[method-assign]
        vs._stop_if_idle = lambda: None  # type: ignore[method-assign]

        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        ws = _FakeWebSocket(q)
        ws_task = asyncio.create_task(vs.handle_websocket(ws))

        # Wait until gen-1 camera sync is in flight
        await asyncio.wait_for(gen1_cam_started.wait(), timeout=2.0)
        old_task = vs._camera_sync_task
        self.assertIsNotNone(old_task)
        self.assertEqual(vs._generation, 1)

        # Toggle cropMode auto -> full via WS config message
        await q.put({"type": "config", "cropMode": "full"})
        await asyncio.wait_for(gen2_cam_fetched.wait(), timeout=2.0)

        self.assertEqual(vs._generation, 2)
        new_task = vs._camera_sync_task
        self.assertIsNotNone(new_task)
        self.assertIsNot(new_task, old_task)
        self.assertFalse(new_task.done())

        # Release the delayed gen-1 camera call (already cancelled or sequence-mismatched)
        release_gen1_cam.set()
        await asyncio.sleep(0.05)

        # Ingest frame in gen-2 -> MUST be camera_aligned with gen-2 camera (NOT [999, 999, 999]!)
        snap_gen2 = _ingest_frame(vs, color=(50, 80, 120), camera=None)
        self.assertEqual(snap_gen2["generation"], 2)
        self.assertEqual(snap_gen2["alignment"], "camera_aligned")
        self.assertIsNotNone(snap_gen2["camera"])
        self.assertEqual(snap_gen2["camera"]["position"], [12.0, 8.0, 24.0])

        await q.put({"_close": True})
        await asyncio.wait_for(ws_task, timeout=2.0)
        self.assertIsNone(vs._camera_sync_task)

    # ------------------------------------------------------------------
    # Scenario 4 (Batch 2.7.2 P1-01): Same-name sibling parts under same
    #   parent model must never cross-bind on legacy/unknown/mismatched pickId
    # ------------------------------------------------------------------

    async def test_batch272_same_name_sibling_parts_prevent_cross_binding(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            studio = _TreeHierarchyStudio(part_count=0)
            trunk_b = dict(studio.parts["gc_trunk_010"])
            trunk_b["id"] = "gc_trunk_011"
            trunk_b["instanceHandle"] = "debug:h_trunk_011"
            studio.parts["gc_trunk_011"] = trunk_b
            studio.models["gc_pine_010"]["parts"].append(trunk_b)
            studio.models["gc_forest_root"]["parts"].append(trunk_b)

            vs = ViewportStreamManager(studio)
            vs.start = lambda: None  # type: ignore[method-assign]
            vs._stop_if_idle = lambda: None  # type: ignore[method-assign]
            _ingest_frame(vs, camera=studio.camera)
            agent = SimpleNamespace(studio_bridge=studio, viewport_stream=vs)

            # Pick A (gc_trunk_010)
            pick_a = await vs.pick_at_uv(0.4, 0.5)
            self.assertTrue(pick_a["ok"])
            pick_id_a = pick_a["pick"]["pickId"]

            # Pick B (same fullName Workspace.Forest.Pine_10.Trunk, different id/handle)
            studio.pick_result = {
                **studio.pick_result,
                "hitPartId": "gc_trunk_011",
                "hitPartHandle": "debug:h_trunk_011",
            }
            pick_b = await vs.pick_at_uv(0.6, 0.5)
            self.assertTrue(pick_b["ok"])
            pick_id_b = pick_b["pick"]["pickId"]
            self.assertNotEqual(pick_id_a, pick_id_b)

            base_req_a = {
                "name": "Trunk",
                "fullName": "Workspace.Forest.Pine_10.Trunk",
                "className": "Part",
                "instanceId": "gc_trunk_010",
                "hitPart": "Workspace.Forest.Pine_10.Trunk",
                "hitPartId": "gc_trunk_010",
                "nearestModel": "Workspace.Forest.Pine_10",
                "nearestModelId": "gc_pine_010",
                "outerModel": "Workspace.Forest",
                "outerModelId": "gc_forest_root",
                "level": "part",
            }

            # 1. Valid pickId for A -> binds strictly to A
            hl_valid = vs.set_local_highlight({**base_req_a, "pickId": pick_id_a})
            self.assertIsNotNone(hl_valid)
            self.assertEqual(hl_valid["instanceId"], "gc_trunk_010")
            self.assertEqual(hl_valid["instanceHandle"], "debug:h_trunk_010")
            self.assertEqual(hl_valid["pickId"], pick_id_a)

            # 2. Legacy payload (no pickId) requesting A -> matches A by per-level ID, NEVER B
            hl_legacy = vs.set_local_highlight(dict(base_req_a))
            self.assertIsNotNone(hl_legacy)
            self.assertEqual(hl_legacy["instanceId"], "gc_trunk_010")
            self.assertEqual(hl_legacy["instanceHandle"], "debug:h_trunk_010")
            self.assertEqual(hl_legacy["pickId"], pick_id_a)

            # 3. Unknown pickId -> MUST reject trusted handle recovery (no fallback to B or A)
            hl_unknown = vs.set_local_highlight({**base_req_a, "pickId": "pick_unknown_999"})
            self.assertIsNotNone(hl_unknown)
            self.assertEqual(hl_unknown["instanceHandle"], "")
            self.assertEqual(hl_unknown["pickId"], "")

            # 4. Mismatched pickId (pickId of B while requesting A) -> MUST reject trusted handle recovery
            hl_mismatch = vs.set_local_highlight({**base_req_a, "pickId": pick_id_b})
            self.assertIsNotNone(hl_mismatch)
            self.assertEqual(hl_mismatch["instanceHandle"], "")
            self.assertEqual(hl_mismatch["pickId"], "")

            # 5. Ambiguous legacy payload (no pickId, no hitPartId/instanceId on part level, only shared parent IDs) -> reject
            hl_ambig = vs.set_local_highlight({
                "name": "Trunk",
                "fullName": "Workspace.Forest.Pine_10.Trunk",
                "className": "Part",
                "hitPart": "Workspace.Forest.Pine_10.Trunk",
                "nearestModel": "Workspace.Forest.Pine_10",
                "nearestModelId": "gc_pine_010",
                "outerModel": "Workspace.Forest",
                "outerModelId": "gc_forest_root",
                "level": "part",
            })
            self.assertIsNotNone(hl_ambig)
            self.assertEqual(hl_ambig["instanceHandle"], "")
            self.assertEqual(hl_ambig["pickId"], "")

            # Verify scene.resolve marks unknown pickId as non-editable and inspect refuses TARGET_UNVERIFIABLE
            ctx = _make_ctx(tmp_path, run_id="run_272_unknown")
            ctx["_observations"] = {
                "obs_u": {
                    "observationId": "obs_u",
                    "studioId": studio.studio_id,
                    "sceneIdentityKey": scene._digest(studio.identity),
                    "alignment": "camera_aligned",
                    "spatialVerified": True,
                    "candidates": [
                        {
                            "candidateId": "01",
                            "instanceId": hl_unknown["instanceId"],
                            "instanceHandle": hl_unknown["instanceHandle"],
                            "name": hl_unknown["name"],
                            "fullName": hl_unknown["fullName"],
                            "className": "Part",
                        }
                    ],
                }
            }
            r_res = await scene.invoke(agent, "scene.resolve", {"observationId": "obs_u", "candidate": "01"}, ctx)
            self.assertTrue(r_res["ok"])
            self.assertFalse(r_res["data"]["editable"])
            r_insp = await scene.invoke(agent, "scene.inspect", {"targetRef": r_res["data"]["targetRef"]}, ctx)
            self.assertFalse(r_insp["ok"])
            self.assertEqual(r_insp["errorCode"], "TARGET_UNVERIFIABLE")


if __name__ == "__main__":
    unittest.main()
