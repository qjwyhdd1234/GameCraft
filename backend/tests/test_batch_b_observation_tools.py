"""Batch B unit tests: scene.overview, scene.probe, scene.capture, evidence.read, project.search, project.read_range."""

from __future__ import annotations

import asyncio
import json
import struct
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from gas.agent.runtime import authz, evidence, project, scene, tools as rtools
from gas.agent.runtime.contracts import digest as _digest


def _minimal_png(width: int = 16, height: int = 12) -> bytes:
    """Build a valid minimal PNG header + IHDR + IEND for dimension/mime verification."""
    sig = b"\x89PNG\r\n\x1a\n"
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    ihdr = struct.pack(">I", len(ihdr_data)) + b"IHDR" + ihdr_data + b"\x00\x00\x00\x00"
    iend = struct.pack(">I", 0) + b"IEND" + b"\x00\x00\x00\x00"
    return sig + ihdr + iend


class _FakeStudioBridge:
    def __init__(self, *, capture_png: bytes | None = None, fail_capture_image: bool = False, edit_png: bytes | None = None):
        self.capture_png = capture_png
        self.fail_capture_image = fail_capture_image
        self.edit_png = edit_png
        self.executed_payloads: list[dict] = []

    async def list_studios(self, **_kwargs):
        return [
            {
                "id": "studio-test-1",
                "mode": "Edit",
                "reachable": True,
                "connected": True,
                "name": "DemoPlace",
                "file": "DemoPlace.rbxl",
                "placeName": "DemoPlace",
                "placeId": 123,
                "universeId": 456,
            }
        ]

    async def execute_luau(self, script: str, *, studio_id: str, datamodel_type: str = "Edit", timeout: float = 25):
        # Extract JSON payload passed via _luau_long_quote inside script header
        start = script.find("{")
        end = script.find("]==]", start)
        if end == -1:
            end = script.find("]]", start)
        payload = json.loads(script[start:end])
        self.executed_payloads.append(payload)
        req = payload["request"]
        op = payload.get("op")
        if op == "overview":
            return {
                "ok": True,
                "request": req,
                "root": payload.get("root", "Workspace"),
                "totalInstances": 42,
                "classCounts": {"Part": 30, "Model": 12},
                "hasTerrain": True,
                "bounds": {
                    "min": [-50, 0, -50],
                    "max": [50, 20, 50],
                    "center": [0, 10, 0],
                    "size": [100, 20, 100],
                },
                "lighting": {"clockTime": 14.5, "brightness": 2.0, "exposureCompensation": 0.0},
                "items": [{"name": "Village", "className": "Model", "path": "Workspace.Village", "depth": 1}],
                "truncated": False,
            }
        if op == "probe":
            kind = payload.get("kind", "ground")
            if kind == "ground":
                return {
                    "ok": True,
                    "request": req,
                    "kind": "ground",
                    "origin": payload["origin"],
                    "hit": True,
                    "position": [payload["origin"][0], 2.5, payload["origin"][2]],
                    "normal": [0, 1, 0],
                    "distance": payload["origin"][1] - 2.5,
                    "material": "Grass",
                    "instance": {"name": "Terrain", "className": "Terrain", "path": "Workspace.Terrain", "id": "t1"},
                }
            if kind == "raycast":
                return {
                    "ok": True,
                    "request": req,
                    "kind": "raycast",
                    "origin": payload["origin"],
                    "hit": True,
                    "position": [10, 5, 0],
                    "normal": [-1, 0, 0],
                    "distance": 10.0,
                    "material": "Brick",
                    "instance": {"name": "Wall", "className": "Part", "path": "Workspace.Wall", "id": "w1"},
                }
            if kind == "overlap":
                return {
                    "ok": True,
                    "request": req,
                    "kind": "overlap",
                    "origin": payload["origin"],
                    "hit": True,
                    "count": 1,
                    "hits": [{"name": "Tree1", "className": "Part", "path": "Workspace.Tree1", "id": "tr1"}],
                }
        return {"ok": False, "request": req, "error": f"Unexpected op: {op}"}

    async def capture_image(self, save_to: Path, **_kwargs):
        if self.fail_capture_image:
            raise RuntimeError("capture_image unavailable")
        if self.capture_png is None:
            raise RuntimeError("no image")
        Path(save_to).parent.mkdir(parents=True, exist_ok=True)
        Path(save_to).write_bytes(self.capture_png)
        return Path(save_to)

    async def capture_edit_viewport(self) -> bytes:
        if self.edit_png is None:
            raise RuntimeError("edit viewport unavailable")
        return self.edit_png


class BatchBObservationToolsTests(unittest.TestCase):
    def _make_scene_ctx(self, data_dir: Path, project_id: str = "proj_1", session_id: str = "sess_1", run_id: str = "run_1"):
        return {
            "projectId": project_id,
            "sessionId": session_id,
            "runId": run_id,
            "dataDir": data_dir,
            "allowStudio": True,
            "studioId": "studio-test-1",
            "studioFile": "DemoPlace.rbxl",
            "studioTarget": {
                "file": "DemoPlace.rbxl",
                "name": "DemoPlace",
                "placeName": "DemoPlace",
                "placeId": 123,
                "universeId": 456,
            },
            "sceneIdentity": {"workspace": "ws1", "place": "123", "universe": "456", "version": "1"},
            "sceneSelection": [],
            "selection": [],
            "context_ok": lambda: True,
        }

    # -- Registry & Authz --
    def test_registry_includes_all_six_batch_b_tools_as_reads(self) -> None:
        batch_b = {
            "scene.overview",
            "scene.probe",
            "scene.capture",
            "evidence.read",
            "project.search",
            "project.read_range",
        }
        self.assertTrue(batch_b <= authz.READS)
        self.assertTrue(batch_b <= rtools.READS)

        # Read-only ask mode with Studio connected should expose all 6 tools
        ctx_ro_studio = {
            "mode": "ask",
            "previewOnly": False,
            "worker": False,
            "allowStudio": True,
            "studioId": "studio-1",
        }
        reg = rtools.registry(ctx_ro_studio)
        self.assertTrue(batch_b <= set(reg.keys()))

        # Without Studio, project.* and evidence.read remain available, scene.* unavailable
        ctx_no_studio = {
            "mode": "ask",
            "previewOnly": False,
            "worker": True,
            "allowStudio": False,
            "studioId": "",
        }
        reg_no = rtools.registry(ctx_no_studio)
        self.assertTrue({"evidence.read", "project.search", "project.read_range"} <= set(reg_no.keys()))
        self.assertTrue({"scene.overview", "scene.probe", "scene.capture"}.isdisjoint(reg_no.keys()))

    # -- project.read_range & project.search --
    def test_project_read_range_large_file_pagination_and_security(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            data = Path(tmp) / "data"
            (root / "src").mkdir(parents=True)
            data.mkdir(parents=True)

            # Create a >40 KiB Luau file (exceeds 32 KiB project.read limit)
            lines = [f"local item_{i:04d} = {i} -- padding_text_for_large_script_check_0123456789" for i in range(1, 701)]
            (root / "src" / "BigScript.luau").write_text("\n".join(lines), encoding="utf-8")
            (root / "src" / "secret_file.luau").write_text("local api_key = 'sk-1234567890abcdef'\n", encoding="utf-8")

            ctx = {"root": root, "dataDir": data, "context_ok": lambda: True}
            p1 = asyncio.run(
                project.invoke(None, "project.read_range", {"path": "src/BigScript.luau", "startLine": 1, "endLine": 100}, ctx)
            )
            self.assertTrue(p1["ok"])
            self.assertFalse(p1["mutated"])
            self.assertEqual(p1["startLine"], 1)
            self.assertEqual(p1["endLine"], 100)
            self.assertEqual(p1["totalLines"], 700)
            self.assertTrue(p1["truncated"])
            self.assertEqual(p1["nextStartLine"], 101)
            self.assertIn("item_0001", p1["content"])

            p2 = asyncio.run(
                project.invoke(
                    None,
                    "project.read_range",
                    {"path": "src/BigScript.luau", "startLine": p1["nextStartLine"], "endLine": 700, "maxChars": 4000},
                    ctx,
                )
            )
            self.assertTrue(p2["ok"])
            self.assertEqual(p2["startLine"], 101)
            self.assertLess(p2["endLine"], 700)
            self.assertTrue(p2["truncated"])

            # Out-of-range startLine rejected
            oob = asyncio.run(
                project.invoke(None, "project.read_range", {"path": "src/BigScript.luau", "startLine": 9999}, ctx)
            )
            self.assertFalse(oob["ok"])

            # Path traversal rejected
            trav = asyncio.run(
                project.invoke(None, "project.read_range", {"path": "../outside.luau", "startLine": 1}, ctx)
            )
            self.assertFalse(trav["ok"])

            # Secret-containing file rejected
            sec = asyncio.run(
                project.invoke(None, "project.read_range", {"path": "src/secret_file.luau", "startLine": 1}, ctx)
            )
            self.assertFalse(sec["ok"])

    def test_project_search_filters_regex_and_skips_private(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            data = Path(tmp) / "data"
            (root / "src" / "server").mkdir(parents=True)
            (root / "node_modules" / "pkg").mkdir(parents=True)
            data.mkdir(parents=True)

            (root / "src" / "server" / "Combat.luau").write_text(
                "local DamageMultiplier = 1.5\nlocal function DealDamage(hp)\n    return hp - 10\nend\n",
                encoding="utf-8",
            )
            (root / "src" / "README.md").write_text("# Combat Notes\nDamageMultiplier docs\n", encoding="utf-8")
            (root / "node_modules" / "pkg" / "index.js").write_text("const DamageMultiplier = 99;\n", encoding="utf-8")
            (root / "src" / "leaked.txt").write_text("DamageMultiplier\npassword = 'supersecretvalue123'\n", encoding="utf-8")

            ctx = {"root": root, "dataDir": data, "context_ok": lambda: True}
            res = asyncio.run(
                project.invoke(None, "project.search", {"query": "DamageMultiplier", "glob": "*.luau"}, ctx)
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["totalMatches"], 1)
            self.assertEqual(res["matches"][0]["path"], "src/server/Combat.luau")
            self.assertEqual(res["matches"][0]["line"], 1)

            # Regex search across all allowed files still skips node_modules and secret-bearing files
            res_re = asyncio.run(
                project.invoke(None, "project.search", {"query": r"Deal\w+\(", "regex": True, "caseSensitive": True}, ctx)
            )
            self.assertTrue(res_re["ok"])
            self.assertEqual(res_re["totalMatches"], 1)

            # Invalid regex rejected cleanly
            bad_re = asyncio.run(
                project.invoke(None, "project.search", {"query": "[unclosed", "regex": True}, ctx)
            )
            self.assertFalse(bad_re["ok"])

    # -- scene.overview, scene.probe, scene.capture + evidence.read --
    def test_scene_overview_and_probe_modes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            data.mkdir(parents=True)
            bridge = _FakeStudioBridge()
            agent = SimpleNamespace(studio_bridge=bridge)
            ctx = self._make_scene_ctx(data)

            ov = asyncio.run(scene.invoke(agent, "scene.overview", {"maxDepth": 2, "maxItems": 50}, ctx))
            self.assertTrue(ov["ok"])
            self.assertTrue(ov["verified"])
            self.assertFalse(ov["mutated"])
            self.assertEqual(ov["data"]["totalInstances"], 42)
            self.assertTrue(ov["data"]["hasTerrain"])
            self.assertEqual(ov["data"]["lighting"]["clockTime"], 14.5)

            pr_ground = asyncio.run(scene.invoke(agent, "scene.probe", {"kind": "ground", "origin": [0, 50, 0]}, ctx))
            self.assertTrue(pr_ground["ok"])
            self.assertTrue(pr_ground["data"]["hit"])
            self.assertEqual(pr_ground["data"]["material"], "Grass")

            pr_ray = asyncio.run(
                scene.invoke(agent, "scene.probe", {"kind": "raycast", "origin": [0, 5, 0], "direction": [1, 0, 0]}, ctx)
            )
            self.assertTrue(pr_ray["ok"])
            self.assertEqual(pr_ray["data"]["instance"]["name"], "Wall")

            pr_ov = asyncio.run(
                scene.invoke(agent, "scene.probe", {"kind": "overlap", "origin": [0, 5, 0], "radius": 12}, ctx)
            )
            self.assertTrue(pr_ov["ok"])
            self.assertEqual(pr_ov["data"]["count"], 1)

            # Invalid raycast zero direction rejected
            bad_ray = asyncio.run(
                scene.invoke(agent, "scene.probe", {"kind": "raycast", "origin": [0, 5, 0], "direction": [0, 0, 0]}, ctx)
            )
            self.assertFalse(bad_ray["ok"])

    def test_scene_capture_and_evidence_read_roundtrip_and_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            data.mkdir(parents=True)
            png_bytes = _minimal_png(32, 24)
            bridge = _FakeStudioBridge(capture_png=png_bytes)
            fake_journal = MagicMock()
            fake_journal.lookup.return_value = {
                "id": "run_1",
                "state": "completed",
                "result": json.dumps({"operationReceipt": {"undoable": False}, "workflow": {"ok": True}}),
            }
            fake_journal.events.return_value = [{"kind": "tool_end", "tool": "scene.capture"}]
            fake_journal.writes.return_value = []
            fake_journal.last.return_value = {"id": "run_1", "state": "completed"}
            agent = SimpleNamespace(studio_bridge=bridge, journal=fake_journal)
            ctx = self._make_scene_ctx(data)

            cap = asyncio.run(scene.invoke(agent, "scene.capture", {"label": "riverbank_before"}, ctx))
            self.assertTrue(cap["ok"])
            self.assertTrue(cap["verified"])
            self.assertFalse(cap["mutated"])
            ev_id = cap["data"]["evidenceId"]
            self.assertEqual(cap["data"]["width"], 32)
            self.assertEqual(cap["data"]["height"], 24)
            self.assertEqual(cap["data"]["mimeType"], "image/png")

            # evidence.read by ID (with base64)
            ev_read = asyncio.run(
                evidence.invoke(agent, "evidence.read", {"evidenceId": ev_id, "includeBase64": True}, ctx)
            )
            self.assertTrue(ev_read["ok"])
            self.assertTrue(ev_read["data"]["exists"])
            self.assertIn("base64", ev_read["data"])

            # evidence.read list
            ev_list = asyncio.run(evidence.invoke(agent, "evidence.read", {"kind": "list"}, ctx))
            self.assertTrue(ev_list["ok"])
            self.assertEqual(ev_list["data"]["count"], 1)

            # evidence.read journal receipt & events
            ev_rcpt = asyncio.run(evidence.invoke(agent, "evidence.read", {"runId": "run_1", "kind": "receipt"}, ctx))
            self.assertTrue(ev_rcpt["ok"])
            self.assertEqual(ev_rcpt["data"]["runId"], "run_1")

            ev_evs = asyncio.run(evidence.invoke(agent, "evidence.read", {"runId": "run_1", "kind": "events"}, ctx))
            self.assertTrue(ev_evs["ok"])
            self.assertEqual(ev_evs["data"]["totalEvents"], 1)

            # Cross-session isolation and path traversal rejected
            other_ctx = self._make_scene_ctx(data, session_id="sess_other")
            denied_sess = asyncio.run(evidence.invoke(agent, "evidence.read", {"evidenceId": ev_id}, other_ctx))
            self.assertFalse(denied_sess["ok"])

            denied_trav = asyncio.run(evidence.invoke(agent, "evidence.read", {"evidenceId": "../escape"}, ctx))
            self.assertFalse(denied_trav["ok"])

            # Fallback to capture_edit_viewport when capture_image fails
            bridge_fb = _FakeStudioBridge(fail_capture_image=True, edit_png=png_bytes)
            agent_fb = SimpleNamespace(studio_bridge=bridge_fb, journal=fake_journal)
            cap_fb = asyncio.run(scene.invoke(agent_fb, "scene.capture", {"label": "fallback"}, ctx))
            self.assertTrue(cap_fb["ok"])
            self.assertEqual(cap_fb["data"]["source"], "studio_edit_viewport")

            # Fail cleanly when no capture source works (no fake blank image)
            bridge_fail = _FakeStudioBridge(fail_capture_image=True, edit_png=None)
            agent_fail = SimpleNamespace(studio_bridge=bridge_fail, journal=fake_journal)
            cap_fail = asyncio.run(scene.invoke(agent_fail, "scene.capture", {}, ctx))
            self.assertFalse(cap_fail["ok"])
            self.assertFalse(cap_fail["verified"])


if __name__ == "__main__":
    unittest.main()
