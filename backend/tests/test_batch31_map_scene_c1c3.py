"""Batch 3.1 Map Editor & Complex Scene Tests (C1 / C2 / C3 / A2 / J03 / J04 / J06 / N10-N13).

Offline regression coverage:
- C1 / J01 / N10: scene.inspect/overview pagination boundaries (96/97/512/513),
  coverageComplete=false on truncated reads, mid-pagination deletion CURSOR_STALE,
  and deduplication across resumed pages.
- C1 / J03 / N12: read-only spatial probe/audit distinguishing measured facts,
  suspect items, and uncovered checks (floating vs intentional suspension,
  cross-floor projection overlap, hollow bbox overlap, glass occlusion, road & lock keepouts).
- A2 / N11: hard rejection (zero writes) for locked child parts, external mechanical
  joints (Weld/WeldConstraint/Motor6D/HingeConstraint), and unresolved endpoints;
  internal self-closed constraint groups still transform cleanly.
- C2 / C3 / N13: preview summary breakdown, deterministic previewDigest invalidation
  on road/protection edits, locking objects, seed changes, and asset version replacement;
  region boundary & version checks before commit; itemized batch results; single-item
  undo preserving siblings & neighbors; independent terrain/atmosphere undo domains.
"""

from __future__ import annotations

import copy
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from gas.agent.runtime import scene, scene_luau  # noqa: E402
from gas.engines.map_editor import MapEditorEngine, scatter_request  # noqa: E402


def _extract_scene_payload(script: str) -> dict[str, Any]:
    m = re.search(r"JSONDecode\(\[=*\[(.*?)\]=*\]\)", script, re.S)
    assert m is not None, f"Could not extract Luau JSON payload: {script[:200]}"
    return json.loads(m.group(1))


def _make_part(
    pid: str,
    *,
    name: str | None = None,
    locked: bool = False,
    pos: list[float] | None = None,
    connections: list[dict[str, Any]] | None = None,
    tc: dict[str, Any] | None = None,
) -> dict[str, Any]:
    conns = list(connections or [])
    p_pos = list(pos or [0.0, 4.0, 0.0])
    default_tc = {
        "connected": len(conns) > 0,
        "connectionCount": len(conns),
        "jointTypes": sorted({str(c.get("type") or "") for c in conns if c.get("type")}),
        "surfaceSnapOnly": bool(conns) and all(c.get("type") in ("Snap", "Glue") for c in conns),
        "canDetachSurfaceSnaps": (not locked) and bool(conns) and all(c.get("type") in ("Snap", "Glue") for c in conns),
        "externalConnectionCount": sum(1 for c in conns if c.get("scope") == "external"),
        "unresolvedConnectionCount": sum(1 for c in conns if c.get("scope") == "unresolved"),
        "hasExternalConnections": any(c.get("scope") == "external" for c in conns),
        "hasUnresolvedConnections": any(c.get("scope") == "unresolved" for c in conns),
    }
    return {
        "id": pid,
        "instanceHandle": f"debug:h_{pid}",
        "name": name or pid,
        "className": "Part",
        "path": f"Workspace.Rig.{name or pid}",
        "position": p_pos,
        "rotation": [0.0, 0.0, 0.0],
        "size": [2.0, 2.0, 2.0],
        "frame": [*p_pos, 1, 0, 0, 0, 1, 0, 0, 0, 1],
        "color": "#557799",
        "rgb": [85 / 255, 119 / 255, 153 / 255],
        "material": "Plastic",
        "transparency": 0.0,
        "canCollide": True,
        "locked": locked,
        "anchored": True,
        "shape": "Block",
        "revision": "",
        "children": [],
        "connections": conns,
        "connectionCount": len(conns),
        "editableFields": [] if locked else (["color", "material", "transparency", "canCollide"] if conns else ["position", "rotation", "size", "color", "material", "transparency", "canCollide"]),
        "transformConstraints": dict(tc if tc is not None else default_tc),
    }


def _make_ctx(tmp: Path, *, selection: list | None = None, call_id: str = "c1") -> dict[str, Any]:
    return {
        "projectId": "proj_b31",
        "sessionId": "sess_b31",
        "runId": "run_b31",
        "callId": call_id,
        "dataDir": str(tmp),
        "studioId": "studio-b31",
        "studioFile": "qa_b31.rbxl",
        "studioTarget": {"file": "qa_b31.rbxl", "name": "QA_B31", "placeName": None, "placeId": None, "universeId": None},
        "sceneIdentity": {"workspace": "ws_b31", "place": "0", "universe": "0", "version": "1"},
        "sceneSelection": ['["Workspace.Rig","mdl_rig","dbg_rig"]'],
        "selection": list(selection or []),
        "allowStudio": True,
        "context_ok": lambda: True,
    }


class _SceneFakeBridge:
    def __init__(
        self,
        parts: list[dict[str, Any]],
        *,
        model_locked: bool = False,
        overview_response: dict[str, Any] | None = None,
        probe_response: dict[str, Any] | None = None,
        duplicate_read_part: bool = False,
    ) -> None:
        self.studio_id = "studio-b31"
        self.parts = copy.deepcopy(parts)
        self.model_locked = model_locked
        self.model_pivot = [0.0, 4.0, 0.0, 1, 0, 0, 0, 1, 0, 0, 0, 1]
        self.overview_response = overview_response
        self.probe_response = probe_response
        self.duplicate_read_part = duplicate_read_part
        self.write_count = 0
        self.last_write: dict[str, Any] | None = None

    async def list_studios(self, **_kwargs: Any) -> list[dict[str, Any]]:
        return [{"id": self.studio_id, "mode": "Edit", "connected": True, "reachable": True, "file": "qa_b31.rbxl", "name": "QA_B31"}]

    def _state(self, limit: int | None = None) -> tuple[dict[str, Any], bool, int]:
        total = len(self.parts)
        capped = self.parts if limit is None else self.parts[:limit]
        truncated = limit is not None and total > limit
        out_parts = copy.deepcopy(capped)
        if self.duplicate_read_part and len(out_parts) >= 2:
            out_parts.insert(1, copy.deepcopy(out_parts[0]))
        st: dict[str, Any] = {
            "parts": out_parts,
            "roots": ['["Workspace.Rig","mdl_rig","dbg_rig"]'],
            "modelPivot": list(self.model_pivot),
            "modelRootId": "mdl_rig",
            "model": {"id": "mdl_rig", "name": "Rig", "locked": self.model_locked},
        }
        return st, truncated, total

    async def execute_luau(self, script: str, **_kwargs: Any) -> dict[str, Any]:
        q = _extract_scene_payload(script)
        op = q.get("op")
        req = q.get("request")
        if op == "bind":
            return {"ok": True, "request": req, "identity": {"workspace": "ws_b31", "place": "0", "universe": "0", "version": "1"}, "selection": ['["Workspace.Rig","mdl_rig","dbg_rig"]']}
        if op == "overview":
            base = dict(self.overview_response or {"root": "Workspace", "totalInstances": 10, "items": [], "truncated": False, "depthTruncated": False, "coverageComplete": True})
            return {"ok": True, "request": req, **base}
        if op == "probe":
            base = dict(self.probe_response or {"kind": q.get("kind", "ground"), "hit": False})
            return {"ok": True, "request": req, **base}
        if op == "read":
            rl = int(q.get("readLimit") or 512)
            st, truncated, total = self._state(limit=rl)
            return {
                "ok": True,
                "request": req,
                "state": st,
                "focus": [0.0, 4.0, 0.0],
                "coverageComplete": not truncated,
                "truncated": truncated,
                "scanLimit": rl,
                "scannedCount": len(st["parts"]),
                "totalDetected": total,
                "overflowCount": max(0, total - rl),
                "coverageReason": "read_limit_exceeded" if truncated else "",
            }
        if op == "write":
            self.write_count += 1
            self.last_write = q
            action = q.get("action")
            if action == "model_transform":
                dp = q["modelTransform"]["deltaPosition"]
                self.model_pivot[0] += float(dp[0])
                self.model_pivot[1] += float(dp[1])
                self.model_pivot[2] += float(dp[2])
                for p in self.parts:
                    p["position"] = [p["position"][0] + float(dp[0]), p["position"][1] + float(dp[1]), p["position"][2] + float(dp[2])]
                    p["frame"][:3] = list(p["position"])
                    p["revision"] = q["token"]
                return {"ok": True, "request": req, "sent": True}
            if action == "model_transform_restore":
                rp = q["restorePivot"]
                dx, dy, dz = rp[0] - self.model_pivot[0], rp[1] - self.model_pivot[1], rp[2] - self.model_pivot[2]
                self.model_pivot = list(rp)
                revs = q.get("restoreRevisions") or {}
                for p in self.parts:
                    p["position"] = [p["position"][0] + dx, p["position"][1] + dy, p["position"][2] + dz]
                    p["frame"][:3] = list(p["position"])
                    p["revision"] = revs.get(p["id"], "")
                return {"ok": True, "request": req, "sent": True}
            return {"ok": False, "request": req, "error": f"Unexpected write action {action}"}
        if op == "verify":
            st, _, _ = self._state()
            return {"ok": True, "request": req, "matched": True, "state": st}
        return {"ok": False, "request": req, "error": f"Unknown op {op}"}


class _MapFakeBridge:
    def __init__(self, studio_id: str = "studio-map-31") -> None:
        self.studio_id = studio_id
        self.connected_studios = [{"id": studio_id, "name": "MapB31", "mode": "Edit"}]
        self.objects: dict[str, dict[str, Any]] = {}
        self.write_count = 0
        self.missing_on_readback: set[str] = set()
        self.last_atmosphere_luau = ""
        self.fail_atmosphere = False

    async def list_studios(self, poll_attempts: int = 1, poll_delay: float = 0.06) -> list[dict[str, Any]]:
        return list(self.connected_studios)

    async def execute_luau(self, luau: str, studio_id: str | None = None, timeout: float = 16.0) -> dict[str, Any]:
        if "local assetDefs = HttpService:JSONDecode(" in luau and "local instances = HttpService:JSONDecode(" in luau:
            self.write_count += 1
            m_defs = re.search(r'local assetDefs = HttpService:JSONDecode\(("(?:[^"\\]|\\.)*")\)', luau)
            m_inst = re.search(r'local instances = HttpService:JSONDecode\(("(?:[^"\\]|\\.)*")\)', luau)
            defs = json.loads(json.loads(m_defs.group(1))) if m_defs else {}
            insts = json.loads(json.loads(m_inst.group(1))) if m_inst else []
            placed = []
            for inst in insts:
                merged = dict(defs.get(str(inst.get("defKey") or "")) or {})
                merged.update(inst)
                oid = str(merged["objectId"])
                rec = {
                    "objectId": oid,
                    "assetId": str(merged.get("assetId") or ""),
                    "assetVersionId": str(merged.get("assetVersionId") or ""),
                    "name": str(merged.get("name") or oid),
                    "path": f"Workspace.__GAS_MAP_WORLD__.{merged.get('layer', 'default')}.{merged.get('name', oid)}",
                    "pos": [round(float(v), 2) for v in (merged.get("pos") or [0, 0, 0])],
                    "rotY": round(float(merged.get("rotY") or 0.0), 2),
                    "layer": str(merged.get("layer") or "default"),
                    "locked": bool(merged.get("locked", False)),
                }
                self.objects[oid] = rec
                placed.append(copy.deepcopy(rec))
            return {"ok": True, "placed": placed}

        if "d:Destroy()" in luau and "local removed = {}" in luau:
            self.write_count += 1
            m = re.search(r'HttpService:JSONDecode\(("(?:[^"\\]|\\.)*")\)', luau)
            oids = json.loads(json.loads(m.group(1))) if m else []
            removed = []
            for oid in oids:
                if oid in self.objects:
                    del self.objects[oid]
                    removed.append(oid)
            return {"ok": True, "removed": removed}

        if "local found = {}" in luau:
            m = re.search(r'HttpService:JSONDecode\(("(?:[^"\\]|\\.)*")\)', luau)
            oids = json.loads(json.loads(m.group(1))) if m else []
            return {
                "ok": True,
                "objects": {
                    oid: copy.deepcopy(self.objects[oid])
                    for oid in oids
                    if oid in self.objects and oid not in self.missing_on_readback
                },
            }

        if "local Lighting = game:GetService(\"Lighting\")" in luau:
            if "Lighting:FindFirstChildOfClass(\"Atmosphere\")" in luau and "Lighting.ClockTime =" not in luau:
                return {
                    "ok": True,
                    "atmosphere": copy.deepcopy(getattr(self, "lighting_state", {
                        "clockTime": 14.0,
                        "brightness": 2.0,
                        "ambient": [110, 125, 145],
                        "outdoorAmbient": [135, 150, 170],
                        "exposureCompensation": 0.0,
                        "globalShadows": True,
                        "fogDensity": 0.25,
                        "fogColor": [196, 218, 240],
                    })),
                }
            self.last_atmosphere_luau = luau
            if self.fail_atmosphere:
                return {"ok": False, "error": "lighting_write_failed"}
            self.write_count += 1
            cur_l = dict(getattr(self, "lighting_state", {
                "clockTime": 14.0,
                "brightness": 2.0,
                "ambient": [110, 125, 145],
                "outdoorAmbient": [135, 150, 170],
                "exposureCompensation": 0.0,
                "globalShadows": True,
                "fogDensity": 0.25,
                "fogColor": [196, 218, 240],
            }))
            mc = re.search(r"Lighting\.ClockTime\s*=\s*([0-9.+-]+)", luau)
            mb = re.search(r"Lighting\.Brightness\s*=\s*([0-9.+-]+)", luau)
            if mc:
                cur_l["clockTime"] = float(mc.group(1))
            if mb:
                cur_l["brightness"] = float(mb.group(1))
            self.lighting_state = cur_l
            return {"ok": True}

        if "Terrain:ReadVoxels" in luau and "beforeSnap" not in luau:
            m = re.search(
                r"Region3\.new\(Vector3\.new\((-?\d+),\s*(-?\d+),\s*(-?\d+)\),\s*Vector3\.new\((-?\d+),\s*(-?\d+),\s*(-?\d+)\)\)",
                luau,
            )
            if m:
                x1, y1, z1, x2, y2, z2 = [int(v) for v in m.groups()]
            else:
                x1, y1, z1, x2, y2, z2 = -16, -16, -16, 16, 16, 16
            sx, sy, sz = (x2 - x1) // 4, (y2 - y1) // 4, (z2 - z1) // 4
            vol = sx * sy * sz
            return {
                "ok": True,
                "min": [x1, y1, z1],
                "max": [x2, y2, z2],
                "size": [sx, sy, sz],
                "resolution": 4,
                "palette": ["Grass"],
                "runs": [[1, 1000, vol]],
            }

        if "Terrain:FillBall" in luau or "Terrain:FillBlock" in luau or "Terrain:ReplaceMaterial" in luau:
            self.write_count += 1
            return {"ok": True}

        if "beforeSnap" in luau and "Terrain:WriteVoxels" in luau:
            self.write_count += 1
            return {"ok": True, "status": "undone", "restoredCount": 5, "conflictCount": 0, "skippedUntouchedCount": 995}

        return {"ok": False, "error": f"Unknown Luau: {luau[:100]}"}


class Batch31MapSceneTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------------
    # C1 / J01 / N10: Luau structure, pagination boundaries, coverageComplete
    # ------------------------------------------------------------------
    def test_scene_luau_pagination_constraint_and_ordering_invariants(self) -> None:
        script = scene_luau.SCRIPT
        # attachmentPart must be declared before collectWorkspaceConstraintsFor calls it
        idx_attach = script.find("local function attachmentPart(")
        idx_collect = script.find("local function collectWorkspaceConstraintsFor(")
        self.assertGreater(idx_attach, 0)
        self.assertGreater(idx_collect, idx_attach)
        # Preserve required markers checked by existing suites
        for marker in (
            "depthTruncated",
            "coverageComplete",
            "coverageReason",
            "isGlassLike",
            "p0:IsDescendantOf(workspace)",
            "ap0:IsDescendantOf(workspace)",
            "read_limit_exceeded",
            "selfClosed=",
            "table.insert(state.parts,describe(p, memberSet))",
            "originals[c.id]=describe(p, memberSet)",
        ):
            self.assertIn(marker, script)
        # Bounded read truncation must only skip hard fail when q.op == "read"
        self.assertIn('if q.op == "read" then', script)
        self.assertIn('return fail("Select fewer parts")', script)

    async def test_c1_inspect_boundaries_96_97_512_513_and_coverage_complete(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            for count, expect_source_trunc in ((96, False), (97, False), (512, False), (513, True)):
                parts = [_make_part(f"p_{i:04d}", pos=[float(i), 2.0, 0.0]) for i in range(count)]
                bridge = _SceneFakeBridge(parts)
                agent = SimpleNamespace(studio_bridge=bridge)
                ctx = _make_ctx(tmp, call_id=f"c_{count}")

                seen: list[str] = []
                cursor = None
                pages = 0
                while True:
                    args: dict[str, Any] = {"limit": 96}
                    if cursor:
                        args["cursor"] = cursor
                    res = await scene.invoke(agent, "scene.inspect", args, ctx)
                    self.assertTrue(res["ok"], f"count={count}: {res}")
                    self.assertFalse(res["mutated"])
                    data = res["data"]
                    pages += 1
                    for p in data["parts"]:
                        self.assertNotIn(p["id"], seen, f"duplicate part id {p['id']} on count={count}")
                        seen.append(p["id"])
                    if data["hasMore"]:
                        self.assertFalse(data["coverageComplete"])
                        self.assertIsNotNone(data["nextCursor"])
                        cursor = data["nextCursor"]
                    else:
                        if expect_source_trunc:
                            self.assertFalse(data["coverageComplete"])
                            self.assertTrue(data["sourceTruncated"])
                            self.assertTrue(data["truncated"])
                            self.assertEqual(data["coverageReason"], "read_limit_exceeded")
                            self.assertEqual(data["totalDetected"], 513)
                            self.assertIn("coverageComplete=false", res["summary"])
                        else:
                            self.assertTrue(data["coverageComplete"])
                            self.assertFalse(data["sourceTruncated"])
                        break
                self.assertEqual(len(seen), min(count, 512))
                if count == 513:
                    # Summary view must also refuse to claim complete coverage
                    summ = await scene.invoke(agent, "scene.inspect", {"view": "summary"}, ctx)
                    self.assertTrue(summ["ok"])
                    self.assertFalse(summ["data"]["coverageComplete"])
                    self.assertTrue(summ["data"]["sourceTruncated"])
                    self.assertEqual(summ["data"]["totalDetected"], 513)
                    self.assertIn("coverageComplete=false", summ["summary"])
                self.assertEqual(bridge.write_count, 0)

    async def test_c1_mid_pagination_deletion_invalidates_cursor_and_deduplicates(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            parts = [_make_part(f"p_{i:03d}", pos=[float(i), 2.0, 0.0]) for i in range(40)]
            bridge = _SceneFakeBridge(parts)
            agent = SimpleNamespace(studio_bridge=bridge)
            ctx = _make_ctx(tmp)

            page1 = await scene.invoke(agent, "scene.inspect", {"limit": 10}, ctx)
            self.assertTrue(page1["ok"])
            self.assertTrue(page1["data"]["hasMore"])
            cursor = page1["data"]["nextCursor"]
            self.assertTrue(cursor)

            # Simulate human deleting 1 object and adding 1 object mid-pagination
            bridge.parts.pop(25)
            bridge.parts.append(_make_part("p_new_999"))
            stale = await scene.invoke(agent, "scene.inspect", {"limit": 10, "cursor": cursor}, ctx)
            self.assertFalse(stale["ok"])
            self.assertEqual(stale["errorCode"], "CURSOR_STALE")
            self.assertIn("删除 1", stale["summary"])
            self.assertIn("新增 1", stale["summary"])
            self.assertEqual(bridge.write_count, 0)

            # Deduplication check when a duplicate row sneaks into page payload
            dup_bridge = _SceneFakeBridge(parts[:6], duplicate_read_part=True)
            dup_agent = SimpleNamespace(studio_bridge=dup_bridge)
            dup_res = await scene.invoke(dup_agent, "scene.inspect", {"limit": 10}, _make_ctx(tmp))
            self.assertTrue(dup_res["ok"])
            ids = [p["id"] for p in dup_res["data"]["parts"]]
            self.assertEqual(len(ids), len(set(ids)))
            self.assertEqual(dup_res["data"]["deduplicatedCount"], 1)

    async def test_c1_overview_reports_depth_and_item_truncation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            # Only depth truncated (items under maxItems, yet deeper children exist)
            bridge = _SceneFakeBridge(
                [],
                overview_response={
                    "root": "Workspace",
                    "totalInstances": 12,
                    "items": [],
                    "truncated": False,
                    "depthTruncated": True,
                },
            )
            res = await scene.invoke(SimpleNamespace(studio_bridge=bridge), "scene.overview", {"maxDepth": 2}, _make_ctx(tmp))
            self.assertTrue(res["ok"])
            self.assertFalse(res["data"]["coverageComplete"])
            self.assertTrue(res["data"]["depthTruncated"])
            self.assertEqual(res["data"]["coverageReason"], "max_depth_reached")
            self.assertEqual(res["data"]["coverageScope"], "subtree_partial")
            self.assertIn("coverageComplete=false", res["summary"])
            self.assertEqual(bridge.write_count, 0)

    # ------------------------------------------------------------------
    # C1 / J03 / N12: Spatial probe & audit classification (zero writes)
    # ------------------------------------------------------------------
    async def test_c1_probe_glass_occlusion_classification(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            bridge = _SceneFakeBridge(
                [],
                probe_response={
                    "kind": "raycast",
                    "hit": True,
                    "material": "Glass",
                    "transparency": 0.7,
                    "isGlassLike": True,
                    "position": [0, 5, 0],
                    "normal": [0, 1, 0],
                    "distance": 4.0,
                },
            )
            res = await scene.invoke(
                SimpleNamespace(studio_bridge=bridge),
                "scene.probe",
                {"kind": "raycast", "origin": [0, 9, 0], "direction": [0, -1, 0]},
                _make_ctx(tmp),
            )
            self.assertTrue(res["ok"])
            self.assertFalse(res["mutated"])
            self.assertTrue(res["data"]["readOnly"])
            self.assertEqual(res["data"]["occlusionNote"], "glass_or_transparent_hit")
            ec = res["data"]["evidenceClassification"]
            self.assertIn("glass_or_transparent_surface_occludes_ray", ec["suspectItems"])
            self.assertIn("geometry_behind_transparent_surface", ec["uncoveredChecks"])
            self.assertEqual(bridge.write_count, 0)

    def test_j03_n12_spatial_audit_distinguishes_measured_suspect_uncovered(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            me = MapEditorEngine(Path(td))
            me.register_road_corridor("road_main", [[0, -50], [0, 50]], width=8.0)
            me.register_locked_object("lock_statue", pos=[20.0, 0.0, 0.0], radius=5.0, name="Statue")
            me._state = me._load()
            me._state["batches"].append({
                "batchId": "b_audit",
                "status": "committed",
                "objectIds": ["road_box", "hanging_lamp", "true_float", "floor1_crate", "floor2_crate", "hollow_arch", "arch_prop", "near_statue"],
                "committedObjects": {
                    "road_box": {"objectId": "road_box", "pos": [0.5, 0.0, 0.0]},
                    "hanging_lamp": {"objectId": "hanging_lamp", "pos": [15.0, 12.0, 10.0], "suspended": True},
                    "true_float": {"objectId": "true_float", "pos": [30.0, 6.0, 20.0]},
                    "floor1_crate": {"objectId": "floor1_crate", "pos": [40.0, 0.0, 0.0], "floor": 1},
                    "floor2_crate": {"objectId": "floor2_crate", "pos": [40.0, 14.0, 0.0], "floor": 2},
                    "hollow_arch": {"objectId": "hollow_arch", "pos": [55.0, 0.0, 0.0], "isHollow": True},
                    "arch_prop": {"objectId": "arch_prop", "pos": [55.2, 0.0, 0.1]},
                    "near_statue": {"objectId": "near_statue", "pos": [22.0, 0.0, 0.0]},
                },
            })
            me._save()

            audit = me.validate_spatial_layout(
                raycast_samples={
                    "true_float": {"hit": True, "material": "Glass", "transparency": 0.65, "isGlassLike": True},
                },
            )
            self.assertTrue(audit["ok"])
            self.assertTrue(audit["readOnly"])
            self.assertFalse(audit["mutated"])
            self.assertFalse(audit["coverageComplete"])

            codes_measured = {x["code"] for x in audit["measuredFacts"]}
            codes_suspect = {x["code"] for x in audit["suspectItems"]}
            self.assertIn("road_intrusion", codes_measured)
            self.assertIn("locked_keepout_intrusion", codes_measured)
            self.assertIn("intentional_suspension_preserved", codes_measured)
            self.assertIn("cross_floor_projection_overlap", codes_suspect)
            self.assertIn("suspect_bbox_overlap", codes_suspect)
            self.assertIn("glass_raycast_occlusion", codes_suspect)
            self.assertIn("geometry_behind_transparent_surface", audit["uncoveredChecks"])
            self.assertIn("hidden_under_bridge_geometry", audit["uncoveredChecks"])

            # Hanging lamp MUST NOT appear as floating_or_buried issue
            floating_ids = {x["objectId"] for x in audit["issues"] if x["code"] == "floating_or_buried"}
            self.assertNotIn("hanging_lamp", floating_ids)
            self.assertIn("true_float", floating_ids)

            # Cross-floor crates MUST NOT appear as overlap_collision error
            overlap_pairs = {(x["objectId"], x.get("otherObjectId")) for x in audit["issues"] if x["code"] == "overlap_collision"}
            self.assertNotIn(("floor1_crate", "floor2_crate"), overlap_pairs)
            self.assertNotIn(("hollow_arch", "arch_prop"), overlap_pairs)

    # ------------------------------------------------------------------
    # A2 / N11: Mechanical joints & locked parts hard rejection
    # ------------------------------------------------------------------
    async def test_a2_n11_model_transform_rejects_locked_external_and_unresolved(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cases = [
                ("locked_model", [_make_part("p1")], True, "locked"),
                ("locked_child", [_make_part("p1"), _make_part("p2", locked=True)], False, "locked part"),
                (
                    "external_weld",
                    [_make_part("p1", connections=[{"type": "Weld", "scope": "external", "targetId": "ext_1", "targetPath": "Workspace.Wall"}])],
                    False,
                    "external constraint",
                ),
                (
                    "external_weld_constraint_no_scope",
                    [_make_part("p1", connections=[{"type": "WeldConstraint", "targetId": "ext_2"}])],
                    False,
                    "external constraint",
                ),
                (
                    "external_motor6d",
                    [_make_part("p1", connections=[{"type": "Motor6D", "scope": "external", "targetId": "ext_3"}])],
                    False,
                    "external constraint",
                ),
                (
                    "external_hinge",
                    [_make_part("p1", connections=[{"type": "HingeConstraint", "scope": "external", "targetId": "ext_4"}])],
                    False,
                    "external constraint",
                ),
                (
                    "fake_internal_outside_member_set",
                    [_make_part("p1", connections=[{"type": "HingeConstraint", "scope": "internal", "targetId": "outside_9"}])],
                    False,
                    "external constraint",
                ),
                (
                    "unresolved_endpoint",
                    [_make_part("p1", connections=[{"type": "HingeConstraint", "scope": "unresolved", "targetId": ""}])],
                    False,
                    "unresolved constraint endpoint",
                ),
            ]
            for label, parts, model_locked, expected_phrase in cases:
                bridge = _SceneFakeBridge(parts, model_locked=model_locked)
                pivot_before = list(bridge.model_pivot)
                res = await scene.invoke(
                    SimpleNamespace(studio_bridge=bridge),
                    "scene.patch",
                    {"modelTransform": {"deltaPosition": [0.0, 2.0, 0.0]}},
                    _make_ctx(tmp, call_id=f"c_{label}"),
                )
                self.assertFalse(res["ok"], f"{label} unexpectedly succeeded: {res}")
                self.assertIn(expected_phrase, res["summary"].lower(), label)
                self.assertEqual(bridge.write_count, 0, f"{label} sent a write!")
                self.assertEqual(bridge.model_pivot, pivot_before, f"{label} moved model pivot!")

    async def test_a2_n11_internal_self_closed_model_moves_and_undoes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            p1 = _make_part("p1", pos=[0.0, 2.0, 0.0], connections=[{"type": "HingeConstraint", "scope": "internal", "targetId": "p2"}])
            p2 = _make_part("p2", pos=[0.0, 5.0, 0.0], connections=[{"type": "HingeConstraint", "scope": "internal", "targetId": "p1"}])
            bridge = _SceneFakeBridge([p1, p2])
            agent = SimpleNamespace(studio_bridge=bridge)
            ctx = _make_ctx(tmp, call_id="c_internal_move")

            res = await scene.invoke(agent, "scene.patch", {"modelTransform": {"deltaPosition": [0.0, 2.0, 0.0]}}, ctx)
            self.assertTrue(res["ok"] and res["verified"], res)
            self.assertEqual(bridge.model_pivot[:3], [0.0, 6.0, 0.0])
            self.assertEqual(bridge.parts[0]["position"], [0.0, 4.0, 0.0])
            self.assertEqual(bridge.parts[1]["position"], [0.0, 7.0, 0.0])

            # Per-part transform with detachSurfaceSnaps=True MUST still reject mechanical joints
            ins = await scene.invoke(agent, "scene.inspect", {}, ctx)
            fp1 = ins["data"]["parts"][0]["fingerprint"]
            writes_before = bridge.write_count
            ctx["callId"] = "c_bad_detach"
            bad = await scene.invoke(
                agent,
                "scene.patch",
                {"changes": [{"id": "p1", "fingerprint": fp1, "set": {"position": [1, 1, 1]}, "detachSurfaceSnaps": True}]},
                ctx,
            )
            self.assertFalse(bad["ok"])
            self.assertIn("mechanical joint", bad["summary"].lower())
            self.assertEqual(bridge.write_count, writes_before)

            # Undo restores whole model pivot cleanly
            ctx["callId"] = "c_internal_undo"
            undone = await scene.invoke(agent, "scene.undo", {"undoToken": res["undoToken"]}, ctx)
            self.assertTrue(undone["ok"] and undone["verified"], undone)
            self.assertEqual(bridge.model_pivot[:3], [0.0, 4.0, 0.0])

    # ------------------------------------------------------------------
    # C2 / C3 / N13: Preview invalidation, itemized commit, single-item undo
    # ------------------------------------------------------------------
    async def test_c2_n13_preview_summary_and_all_four_invalidation_causes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            me = MapEditorEngine(Path(td))
            bridge = _MapFakeBridge()
            reg = me.library.register_asset({"assetId": "custom_lamp_b31", "name": "B31Lamp", "color": "#ffaa44", "triangles": 150})
            self.assertTrue(reg["ok"])
            av1 = reg["assetVersionId"]

            me.register_road_corridor("main_road", [[0, -40], [0, 40]], width=8.0)
            me.register_locked_object("lock_a", pos=[-12, 0, -10], radius=5.0, name="KeepA")

            base_req = {
                "projectId": "p_n13",
                "region": [-30, -30, 30, 30],
                "assetIds": ["custom_lamp_b31"],
                "maxItems": 6,
                "density": 0.02,
                "minSpacing": 6.0,
                "seed": 42,
            }
            pre = await scatter_request(me, base_req, apply=False, bridge=bridge)
            self.assertTrue(pre["ok"])
            ps = pre["previewSummary"]
            self.assertEqual(ps["added"], len(pre["placements"]))
            self.assertEqual(ps["adjusted"], 0)
            self.assertEqual(ps["neighborWrites"], 0)
            self.assertEqual(ps["lockedObjectCount"], 1)
            self.assertEqual(ps["roadCorridorCount"], 1)
            self.assertTrue(pre["previewDigest"].startswith("prv_"))

            # 1) Edit protection zone / road corridor -> old preview rejected
            me.register_road_corridor("side_road", [[-30, 5], [30, 5]], width=6.0)
            r_road = await scatter_request(me, {"planId": pre["planId"], "projectId": "p_n13"}, apply=True, bridge=bridge)
            self.assertFalse(r_road["ok"])
            self.assertEqual(r_road["errorCode"], "PREVIEW_STALE")
            self.assertIn("road_corridors_changed", r_road["staleReasons"])
            self.assertEqual(bridge.write_count, 0)

            # Recompute preview after road edit
            pre2 = await scatter_request(me, base_req, apply=False, bridge=bridge)
            self.assertNotEqual(pre2["previewDigest"], pre["previewDigest"])

            # 2) Lock another object -> old preview rejected
            me.register_locked_object("lock_b", pos=[12, 0, 12], radius=4.0, name="KeepB")
            r_lock = await scatter_request(me, {"planId": pre2["planId"], "projectId": "p_n13"}, apply=True, bridge=bridge)
            self.assertFalse(r_lock["ok"])
            self.assertEqual(r_lock["errorCode"], "PREVIEW_STALE")
            self.assertIn("locked_objects_changed", r_lock["staleReasons"])
            self.assertEqual(bridge.write_count, 0)

            # Recompute preview after lock edit
            pre3 = await scatter_request(me, base_req, apply=False, bridge=bridge)
            self.assertNotEqual(pre3["previewDigest"], pre2["previewDigest"])

            # 3) Change seed -> old preview rejected
            r_seed = await scatter_request(me, {**base_req, "seed": 99, "planId": pre3["planId"]}, apply=True, bridge=bridge)
            self.assertFalse(r_seed["ok"])
            self.assertEqual(bridge.write_count, 0)

            # 4) Replace asset version in library -> previewDigest invalidates & rejects direct apply
            reg2 = me.library.register_asset({"assetId": "custom_lamp_b31", "name": "B31Lamp", "color": "#44aaff", "triangles": 220})
            av2 = reg2["assetVersionId"]
            self.assertNotEqual(av1, av2)
            r_digest = await scatter_request(
                me,
                {"planId": pre3["planId"], "projectId": "p_n13", "previewDigest": pre3["previewDigest"]},
                apply=True,
                bridge=bridge,
            )
            self.assertFalse(r_digest["ok"])
            self.assertEqual(r_digest["errorCode"], "PREVIEW_DIGEST_STALE")
            self.assertIn("asset_version_replaced", r_digest["staleReasons"])
            self.assertEqual(bridge.write_count, 0)

            # Out-of-region tampered frozen placement is hard-rejected (neighbor 0 writes)
            st = me._load()
            st["scatterPlans"][pre3["planId"]]["instances"][0]["pos"] = [200.0, 0.0, 200.0]
            me._state = st
            me._save()
            r_oob = await scatter_request(me, {"planId": pre3["planId"], "projectId": "p_n13"}, apply=True, bridge=bridge)
            self.assertFalse(r_oob["ok"])
            self.assertEqual(r_oob["errorCode"], "OUT_OF_REGION")
            self.assertEqual(bridge.write_count, 0)

    async def test_c3_item_results_single_item_undo_and_independent_terrain_atmosphere_undo(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            me = MapEditorEngine(Path(td))
            bridge = _MapFakeBridge()

            # 1) Apply batch and verify itemized results
            pre = await scatter_request(
                me,
                {"projectId": "p_c3", "region": [10, -20, 40, 20], "assetIds": ["camp_pine_tree"], "maxItems": 3, "density": 0.03, "minSpacing": 6.0, "seed": 7},
                apply=False,
                bridge=bridge,
            )
            self.assertTrue(pre["ok"] and len(pre["placements"]) == 3)
            applied = await scatter_request(
                me,
                {"planId": pre["planId"], "projectId": "p_c3", "previewDigest": pre["previewDigest"]},
                apply=True,
                bridge=bridge,
            )
            self.assertTrue(applied["ok"], applied)
            self.assertEqual(applied["neighborWrites"], 0)
            self.assertEqual(len(applied["itemResults"]), 3)
            self.assertTrue(all(r["status"] == "verified" for r in applied["itemResults"]))

            bid = applied["batchId"]
            oid0, oid1, oid2 = [o["objectId"] for o in applied["objects"]]

            # 2) Single-item undo removes ONLY oid0; oid1 & oid2 remain intact
            u0 = await me.undo_batch_item(bridge, oid0, batch_id=bid)
            self.assertTrue(u0["ok"], u0)
            self.assertEqual(u0["undoDomain"], "objects")
            self.assertEqual(u0["status"], "partially_undone")
            self.assertEqual(u0["removedIds"], [oid0])
            self.assertEqual(set(u0["remainingObjectIds"]), {oid1, oid2})
            self.assertNotIn(oid0, bridge.objects)
            self.assertIn(oid1, bridge.objects)
            self.assertIn(oid2, bridge.objects)

            # Repeat single-item undo is idempotent
            u0_again = await me.undo_batch_item(bridge, oid0, batch_id=bid)
            self.assertTrue(u0_again["ok"])
            self.assertEqual(u0_again["status"], "already_undone")

            # Locked or manually edited item refuses single-item undo
            bridge.objects[oid1]["pos"] = [99.0, 0.0, 99.0]
            u1_conflict = await me.undo_batch_item(bridge, oid1, batch_id=bid)
            self.assertFalse(u1_conflict["ok"])
            self.assertEqual(u1_conflict["status"], "conflict")
            self.assertIn(oid1, bridge.objects)

            me.register_locked_object(oid2, pos=bridge.objects[oid2]["pos"], radius=3.0)
            u2_locked = await me.undo_batch_item(bridge, oid2, batch_id=bid)
            self.assertFalse(u2_locked["ok"])
            self.assertEqual(u2_locked["status"], "conflict")
            self.assertEqual(u2_locked["conflicts"][0]["reason"], "locked")
            self.assertIn(oid2, bridge.objects)

            # 3) Independent terrain undo does not affect objects
            ter = await me.sculpt_terrain(bridge, op="raise", center=[0, 0, 0], radius=12, height=4, material="Grass", project_id="p_c3")
            self.assertTrue(ter["ok"])
            ter_undo = await me.undo_terrain_op(bridge, ter["terrainOp"]["opId"], project_id="p_c3")
            self.assertTrue(ter_undo["ok"])
            self.assertEqual(ter_undo["undoDomain"], "terrain")
            self.assertIn(oid1, bridge.objects)
            self.assertIn(oid2, bridge.objects)

            # 4) Independent atmosphere undo restores prior preset without touching objects
            a1 = await me.apply_atmosphere_preset(bridge, "outdoor_daylight")
            self.assertTrue(a1["ok"] and a1["undoDomain"] == "atmosphere")
            a2 = await me.apply_atmosphere_preset(bridge, "rainy_night")
            self.assertTrue(a2["ok"] and a2["reversible"])
            a_undo = await me.undo_atmosphere_op(bridge, a2["opId"])
            self.assertTrue(a_undo["ok"])
            self.assertEqual(a_undo["undoDomain"], "atmosphere")
            self.assertEqual(a_undo["restoredAtmosphere"]["id"], "outdoor_daylight")
            self.assertIn(oid1, bridge.objects)
            self.assertIn(oid2, bridge.objects)

            # 5) Partial readback missing reports itemized results
            bridge.missing_on_readback.add("miss_item")
            miss_out = await me._execute_batch(
                bridge,
                studio_id=bridge.studio_id,
                placements=[
                    {"objectId": "ok_item", "assetId": "camp_pine_tree", "assetVersionId": "builtin_camp_pine_tree_v1", "pos": [20, 0, 0]},
                    {"objectId": "miss_item", "assetId": "camp_pine_tree", "assetVersionId": "builtin_camp_pine_tree_v1", "pos": [26, 0, 0]},
                ],
                kind="place_asset",
                label="partial_readback_test",
            )
            self.assertFalse(miss_out["ok"])
            self.assertEqual(miss_out["status"], "unverified")
            by_id = {r["objectId"]: r["status"] for r in miss_out["itemResults"]}
            self.assertEqual(by_id, {"ok_item": "verified", "miss_item": "missing"})

    def test_e1_01_resolve_historical_draft_version_read_only_and_guards(self) -> None:
        from unittest.mock import Mock, patch

        def _parts(x: float, shape: str = "block", count: int = 1) -> list[dict[str, Any]]:
            return [
                {"name": f"P{i}", "shape": shape, "color": "#4488CC", "pos": [x + i, 1, 0], "size": [1, 2, 1]}
                for i in range(count)
            ]

        with tempfile.TemporaryDirectory() as td:
            ctx = {"dataDir": Path(td), "projectId": "proj_a"}
            active_draft = {
                "draftId": "draft_e1",
                "versionId": "v2",
                "name": "Lantern",
                "status": "ready",
                "projectId": "proj_a",
                "parts": _parts(9),
                "versions": [
                    {"versionId": "v1", "state": {"name": "Lantern_v1", "parts": _parts(1)}},
                ],
            }
            orig = copy.deepcopy(active_draft)

            # 1) Historical v1 via store.get_draft_version preserves active v2 untouched
            store = Mock()
            store.get_draft.return_value = active_draft
            store.get_draft_version.return_value = {
                "ok": True,
                "draftId": "draft_e1",
                "versionId": "v1",
                "currentVersionId": "v2",
                "name": "Lantern_v1",
                "status": "ready",
                "parts": _parts(1),
                "isHistoricalVersion": True,
            }
            with patch("gas.agent.creator_workbench_tools.workbench_service", return_value=store):
                resolved, create_args, _ = scene._resolve_draft_placement(
                    ctx, {"draftId": "draft_e1", "versionId": "v1", "position": [2, 0, 0]}
                )
            self.assertEqual(resolved["versionId"], "v1")
            self.assertTrue(resolved["isHistoricalVersion"])
            self.assertEqual(create_args["name"], "Lantern_v1")
            self.assertEqual(create_args["parts"][0]["position"], [3.0, 1.0, 0.0])
            self.assertEqual(active_draft, orig)
            self.assertNotIn("draft_e1", ctx.get("_draftVersions") or {})

            # 2) Fallback to draft["versions"] when get_draft_version misses
            store_fb = Mock()
            store_fb.get_draft.return_value = active_draft
            store_fb.get_draft_version.return_value = {"ok": False, "error": "version_not_found"}
            with patch("gas.agent.creator_workbench_tools.workbench_service", return_value=store_fb):
                resolved_fb, create_fb, _ = scene._resolve_draft_placement(
                    {"dataDir": Path(td), "projectId": "proj_a"},
                    {"draftId": "draft_e1", "versionId": "v1", "position": [0, 0, 0]},
                )
            self.assertEqual(resolved_fb["versionId"], "v1")
            self.assertEqual(create_fb["parts"][0]["position"], [1.0, 1.0, 0.0])
            self.assertEqual(active_draft, orig)

            # 3) Hard reject unknown version, cross-project, cone, and >96 parts in history
            for bad_label, bad_snap, bad_proj, expect in (
                ("missing", {"ok": False, "error": "version_not_found"}, "proj_a", "版本"),
                ("cross_project", {"ok": True, "versionId": "v_x", "projectId": "proj_b", "status": "ready", "parts": _parts(1)}, "proj_a", "工程"),
                ("cone", {"ok": True, "versionId": "v_cone", "status": "ready", "parts": _parts(1, shape="cone")}, "proj_a", "cone"),
                ("over_96", {"ok": True, "versionId": "v_97", "status": "ready", "parts": _parts(0, count=97)}, "proj_a", "96"),
            ):
                bad_store = Mock()
                bad_store.get_draft.return_value = active_draft
                bad_store.get_draft_version.return_value = bad_snap
                ver_arg = "missing_ver" if bad_label == "missing" else bad_snap["versionId"]
                with patch("gas.agent.creator_workbench_tools.workbench_service", return_value=bad_store):
                    with self.assertRaises(ValueError, msg=bad_label) as cm:
                        scene._resolve_draft_placement(
                            {"dataDir": Path(td), "projectId": bad_proj},
                            {"draftId": "draft_e1", "versionId": ver_arg, "position": [0, 0, 0]},
                        )
                self.assertIn(expect, str(cm.exception), bad_label)
                self.assertEqual(active_draft, orig)

    async def test_p0_01_02_undo_guards_strict_force_project_and_atmosphere_chain_tip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            me = MapEditorEngine(Path(td))
            bridge = _MapFakeBridge()

            # Create batch in proj_a
            pre = await scatter_request(
                me,
                {"projectId": "proj_a", "region": [10, -20, 40, 20], "assetIds": ["camp_pine_tree"], "maxItems": 3, "density": 0.03, "minSpacing": 6.0, "seed": 7},
                apply=False,
                bridge=bridge,
            )
            applied = await scatter_request(
                me,
                {"planId": pre["planId"], "projectId": "proj_a", "previewDigest": pre["previewDigest"]},
                apply=True,
                bridge=bridge,
            )
            self.assertTrue(applied["ok"], applied)
            bid = applied["batchId"]
            oid0, oid1, oid2 = [o["objectId"] for o in applied["objects"]]

            # Strict bool force rejects string "false" / int 1 with zero writes
            bridge.objects[oid0]["pos"] = [88.0, 0.0, 88.0]
            w_before = bridge.write_count
            for bad_force in ("false", "true", 1, 0, None):
                r_bad = await me.undo_batch_item(bridge, oid0, batch_id=bid, force=bad_force, project_id="proj_a")  # type: ignore[arg-type]
                self.assertFalse(r_bad["ok"], f"bad_force={bad_force!r}")
                self.assertEqual(r_bad["status"], "invalid_force_type")
            self.assertEqual(bridge.write_count, w_before)
            self.assertIn(oid0, bridge.objects)

            # Wrong project refuses undo with zero writes
            r_proj = await me.undo_batch_item(bridge, oid1, batch_id=bid, project_id="proj_other")
            self.assertFalse(r_proj["ok"])
            self.assertEqual(r_proj["status"], "wrong_project")
            self.assertEqual(bridge.write_count, w_before)
            self.assertIn(oid1, bridge.objects)

            # Commit boundary abort after readback prevents delete
            r_cb = await me.undo_batch_item(
                bridge,
                oid1,
                batch_id=bid,
                project_id="proj_a",
                check_commit_boundary=lambda: {"ok": False, "status": "cancelled", "error": "context switched"},
            )
            self.assertFalse(r_cb["ok"])
            self.assertEqual(r_cb["status"], "cancelled")
            self.assertEqual(bridge.write_count, w_before)
            self.assertIn(oid1, bridge.objects)

            # Valid project + untouched item + passing boundary succeeds
            r_ok = await me.undo_batch_item(
                bridge,
                oid1,
                batch_id=bid,
                project_id="proj_a",
                check_commit_boundary=lambda: None,
            )
            self.assertTrue(r_ok["ok"], r_ok)
            self.assertNotIn(oid1, bridge.objects)
            self.assertIn(oid0, bridge.objects)
            self.assertIn(oid2, bridge.objects)

            # Atmosphere P0-02: chain-tip only, wrong_project, manual conflict, commit boundary
            a_day = await me.apply_atmosphere_preset(bridge, "outdoor_daylight", project_id="proj_a")
            a_night = await me.apply_atmosphere_preset(bridge, "rainy_night", project_id="proj_a")
            a_gold = await me.apply_atmosphere_preset(bridge, "golden_hour", project_id="proj_a")
            self.assertTrue(a_day["ok"] and a_night["ok"] and a_gold["ok"])

            w_atmo = bridge.write_count
            r_stale = await me.undo_atmosphere_op(bridge, a_night["opId"], project_id="proj_a")
            self.assertFalse(r_stale["ok"])
            self.assertEqual(r_stale["status"], "stale_atmosphere_op")
            self.assertEqual(bridge.write_count, w_atmo)

            r_atmo_proj = await me.undo_atmosphere_op(bridge, a_gold["opId"], project_id="proj_other")
            self.assertFalse(r_atmo_proj["ok"])
            self.assertEqual(r_atmo_proj["status"], "wrong_project")
            self.assertEqual(bridge.write_count, w_atmo)

            # Manual Lighting edit blocks undo
            bridge.lighting_state["brightness"] = 7.5
            r_atmo_conflict = await me.undo_atmosphere_op(bridge, a_gold["opId"], project_id="proj_a")
            self.assertFalse(r_atmo_conflict["ok"])
            self.assertEqual(r_atmo_conflict["status"], "conflict")
            self.assertEqual(bridge.write_count, w_atmo)

            # Restore expected brightness, then commit boundary blocks write
            bridge.lighting_state["brightness"] = 2.1
            r_atmo_cb = await me.undo_atmosphere_op(
                bridge,
                a_gold["opId"],
                project_id="proj_a",
                check_commit_boundary=lambda: False,
            )
            self.assertFalse(r_atmo_cb["ok"])
            self.assertEqual(bridge.write_count, w_atmo)

            # Undo chain tip succeeds -> restores rainy_night
            r_atmo_ok = await me.undo_atmosphere_op(bridge, a_gold["opId"], project_id="proj_a")
            self.assertTrue(r_atmo_ok["ok"], r_atmo_ok)
            self.assertEqual(r_atmo_ok["restoredAtmosphere"]["clockTime"], 22.5)


if __name__ == "__main__":
    unittest.main()
