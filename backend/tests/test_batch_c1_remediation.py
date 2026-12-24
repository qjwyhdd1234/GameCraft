"""Batch C.1 permanent regression tests for all P1-01..P2-02 remediation items."""

from __future__ import annotations

import asyncio
import json
import math
import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

from gas.agent.knowledge import load_skill_section
from dataclasses import dataclass

from gas.agent.basic_models import save_model
from gas.agent.orchestrator import AgentOrchestrator
from gas.agent.runtime import delivery, evidence, loop, project as project_tool, scene, tasks, tools, transactions
from gas.agent.runtime.contracts import digest
from gas.agent.runtime.journal import Journal
from gas.db import StudioDB


@dataclass
class _Binding:
    provider: str
    model: str
    base_url: str = ""
    api_key: str = ""


def _make_png(width: int = 8, height: int = 6, color: tuple[int, int, int] = (200, 120, 60)) -> bytes:
    """Create a valid minimal RGB PNG without external dependencies."""
    raw = b"".join(b"\x00" + bytes(color) * width for _ in range(height))

    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b"")


class _StubBridge:
    def __init__(self, studios: list[dict[str, Any]]) -> None:
        self._studios = studios

    async def list_studios(self, **kwargs: Any) -> list[dict[str, Any]]:
        return list(self._studios)


class _StubUndoAgent:
    def __init__(self, data_dir: Path, project_root: Path, project_id: str) -> None:
        self.data_dir = data_dir
        self.project_root = project_root
        self.project_id = project_id
        self.db = StudioDB(data_dir / "studio.db")
        self.journal = Journal(self.db)
        self.write_lock = asyncio.Lock()
        self.studio_bridge = _StubBridge([])
        self.config_store = MagicMock()
        self.config_store.data_dir = data_dir
        self.config_store.get_project.return_value = {
            "id": project_id,
            "root": str(project_root),
            "name": "TestProj",
        }
        self.config_store.load.return_value = {"activeProjectId": project_id}
        self.active_session_id = "s1"

    def current_context_ok(self, project_id: str, session_id: str) -> bool:
        return project_id == self.project_id and session_id == self.active_session_id

    async def undo_turn(
        self,
        project: str,
        session: str,
        token: str,
        *,
        operation_id: str | None = None,
        scope: str | None = None,
    ) -> dict[str, Any]:
        return await transactions.undo(
            self,
            project,
            session,
            token,
            operation_id=operation_id,
            scope=scope,
        )


class TestBatchC1Remediation(unittest.TestCase):
    # -- P1-01: Selective single-operation undo end-to-end --
    def test_p1_01_selective_undo_validation_and_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root = base / "proj"
            data_dir = base / "data"
            root.mkdir()
            data_dir.mkdir()
            agent = _StubUndoAgent(data_dir, root, "p1")
            sid = agent.db.create_session("p1", "UndoTest")["id"]
            agent.active_session_id = sid
            active = agent.config_store.get_project("p1")
            scope = {"projectBinding": digest(active), "studio": {}, "worker": False}
            run_id, _ = agent.journal.accept(sid, "p1", "req_undo_c1", "hash_c1", scope)
            ctx = {
                "projectId": "p1",
                "sessionId": sid,
                "runId": run_id,
                "root": root,
                "dataDir": data_dir,
                "context_ok": lambda: True,
            }
            # Create two real files via project.create so project.undo works end-to-end
            op_a = agent.journal.reserve(run_id, "project.create", "fp_a", 1)
            ctx["callId"] = op_a
            res_a = asyncio.run(
                project_tool.invoke(agent, "project.create", {"path": "a.luau", "content": "-- A\n"}, ctx)
            )
            self.assertTrue(res_a["ok"])
            agent.journal.mark(op_a, "verified", res_a)

            op_b = agent.journal.reserve(run_id, "project.create", "fp_b", 2)
            ctx["callId"] = op_b
            res_b = asyncio.run(
                project_tool.invoke(agent, "project.create", {"path": "b.luau", "content": "-- B\n"}, ctx)
            )
            self.assertTrue(res_b["ok"])
            agent.journal.mark(op_b, "verified", res_b)
            agent.journal.finish(run_id, "completed", {"runId": run_id, "status": "completed", "ok": True})

            # 1) Invalid scope/operationId combinations MUST fail without undoing anything
            with self.assertRaises(ValueError):
                asyncio.run(agent.undo_turn("p1", sid, run_id, scope="operation"))
            with self.assertRaises(ValueError):
                asyncio.run(agent.undo_turn("p1", sid, run_id, scope="turn", operation_id=op_a))
            with self.assertRaises(ValueError):
                asyncio.run(agent.undo_turn("p1", sid, run_id, scope="bogus"))
            with self.assertRaises(ValueError):
                asyncio.run(agent.undo_turn("p1", sid, run_id, scope="operation", operation_id="nonexistent"))
            self.assertTrue((root / "a.luau").exists())
            self.assertTrue((root / "b.luau").exists())

            # 2) Selective undo of op_a ONLY removes a.luau and keeps b.luau
            r1 = asyncio.run(agent.undo_turn("p1", sid, run_id, scope="operation", operation_id=op_a))
            self.assertTrue(r1["ok"])
            self.assertEqual(r1["scope"], "operation")
            self.assertEqual(r1["operationId"], op_a)
            self.assertTrue(r1["partialUndo"])
            self.assertEqual(r1["remainingCount"], 1)
            self.assertEqual(r1["undoneOperationIds"], [op_a])
            self.assertEqual(r1["remainingOperationIds"], [op_b])
            self.assertFalse((root / "a.luau").exists())
            self.assertTrue((root / "b.luau").exists())

            # 3) Repeating op_a fails cleanly
            with self.assertRaises(ValueError):
                asyncio.run(agent.undo_turn("p1", sid, run_id, scope="operation", operation_id=op_a))

            # 4) Journal persists partial undo across reload; undoing op_b completes turn
            reloaded = Journal(StudioDB(data_dir / "studio.db"))
            states = {w["id"]: w["state"] for w in reloaded.writes(run_id)}
            self.assertEqual(states[op_a], "undone")
            self.assertEqual(states[op_b], "verified")

            r2 = asyncio.run(agent.undo_turn("p1", sid, run_id, scope="operation", operation_id=op_b))
            self.assertTrue(r2["ok"])
            self.assertFalse(r2["partialUndo"])
            self.assertEqual(r2["remainingCount"], 0)
            self.assertFalse((root / "b.luau").exists())

    def test_p1_01_orchestrator_undo_turn_signature_accepts_scope_and_operation_id(self) -> None:
        import inspect

        sig = inspect.signature(AgentOrchestrator.undo_turn)
        self.assertIn("operation_id", sig.parameters)
        self.assertIn("scope", sig.parameters)

    # -- P1-02: Multimodal vision input loop & camera comparability --
    def test_p1_02_visual_attachment_reaches_multimodal_client_and_reports_unsupported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir()
            png = _make_png(12, 8, (10, 200, 30))
            rec = evidence.save_screenshot_evidence(
                data_dir,
                "p1",
                "s1",
                "run_vis",
                png,
                studio_id="st_1",
                label="front",
                camera={"position": [0, 10, 20], "lookAt": [0, 0, 0]},
            )
            ctx = {
                "dataDir": data_dir,
                "projectId": "p1",
                "sessionId": "s1",
                "runId": "run_vis",
                "context_ok": lambda: True,
                "images": (),
            }
            read_res = asyncio.run(
                evidence.invoke(None, "evidence.read", {"evidenceId": rec["evidenceId"], "attachImage": True}, ctx)
            )
            self.assertTrue(read_res["ok"])
            # Must NOT dump raw base64 into text payload
            self.assertNotIn("base64", read_res["data"])
            self.assertTrue(read_res["data"]["visualAttachmentRequested"])
            self.assertIn("_visualAttachment", read_res)
            # summarize() must strip _visualAttachment
            summarized = loop.summarize(read_res)
            self.assertNotIn("_visualAttachment", summarized)

            # Verify loop.decide delivers actual image Path to multimodal client and logs digest
            received_calls: list[tuple[Any, ...]] = []

            class _VisionClient:
                binding = _Binding(provider="openai", model="gpt-4o")

                def supports_images(self) -> bool:
                    return True

                async def ask(self, system: str, prompt: str, images: tuple[Any, ...] = ()) -> dict[str, Any]:
                    received_calls.append(images)
                    return {"text": '{"kind":"final","message":"ok"}', "usage": {}}

            class _FakeAcc:
                def add_usage(self, *a: Any, **kw: Any) -> None:
                    pass

                def add_cli_result(self, *a: Any, **kw: Any) -> None:
                    pass

            class _FakeAgent:
                journal = Journal(StudioDB(data_dir / "j.db"))

            ctx["_pendingVisualAttachments"] = [read_res["_visualAttachment"]]
            asyncio.run(loop.decide(_VisionClient(), "inspect screenshot", _FakeAcc(), ctx, _FakeAgent()))
            self.assertEqual(len(received_calls), 1)
            self.assertEqual(len(received_calls[0]), 1)
            self.assertEqual(Path(received_calls[0][0]).read_bytes(), png)
            self.assertEqual(len(ctx.get("providerReceivedImages") or []), 1)
            self.assertEqual(ctx["providerReceivedImages"][0]["evidenceId"], rec["evidenceId"])
            self.assertEqual(ctx["providerReceivedImages"][0]["sha256"], read_res["data"]["sha256"])

            # Verify text-only client records visualInputUnsupported and sends zero images
            received_text_only: list[tuple[Any, ...]] = []

            class _TextOnlyClient:
                binding = _Binding(provider="openai", model="text-only")

                def supports_images(self) -> bool:
                    return False

                async def ask(self, system: str, prompt: str, images: tuple[Any, ...] = ()) -> dict[str, Any]:
                    received_text_only.append(images)
                    return {"text": '{"kind":"final","message":"ok"}', "usage": {}}

            ctx2 = dict(ctx, providerReceivedImages=[], _pendingVisualAttachments=[read_res["_visualAttachment"]])
            asyncio.run(loop.decide(_TextOnlyClient(), "inspect screenshot", _FakeAcc(), ctx2, _FakeAgent()))
            self.assertEqual(received_text_only, [()])
            self.assertTrue(ctx2.get("visualInputUnsupported"))

    def test_p1_02_evidence_compare_camera_comparability(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir()
            png1 = _make_png(16, 16, (10, 20, 30))
            png2 = _make_png(16, 16, (40, 50, 60))
            ev_a = evidence.save_screenshot_evidence(
                data_dir,
                "p1",
                "s1",
                "r1",
                png1,
                studio_id="st_1",
                scene_identity_key="scene_1",
                generation=1,
                camera={"position": [0, 5, 10], "lookAt": [0, 0, 0], "fov": 70, "viewportSize": [1280, 720]},
            )
            ev_b = evidence.save_screenshot_evidence(
                data_dir,
                "p1",
                "s1",
                "r2",
                png2,
                studio_id="st_1",
                scene_identity_key="scene_1",
                generation=1,
                camera={"position": [0, 5, 10], "lookAt": [0, 0, 0], "fov": 70, "viewportSize": [1280, 720]},
            )
            ev_c = evidence.save_screenshot_evidence(
                data_dir,
                "p1",
                "s1",
                "r3",
                png2,
                studio_id="st_1",
                scene_identity_key="scene_1",
                generation=1,
                camera={"position": [20, 5, 10], "lookAt": [0, 0, 0], "fov": 70, "viewportSize": [1280, 720]},
            )
            ev_nocam = evidence.save_screenshot_evidence(
                data_dir,
                "p1",
                "s1",
                "r4",
                png2,
                studio_id="st_1",
                scene_identity_key="scene_1",
                generation=1,
                camera=None,
            )
            ctx = {"dataDir": data_dir, "projectId": "p1", "sessionId": "s1", "context_ok": lambda: True}

            r_same = asyncio.run(
                evidence.invoke(
                    None, "evidence.compare", {"beforeEvidenceId": ev_a["evidenceId"], "afterEvidenceId": ev_b["evidenceId"]}, ctx
                )
            )
            self.assertTrue(r_same["ok"])
            self.assertTrue(r_same["data"]["comparable"])
            self.assertTrue(r_same["data"]["cameraMatch"])
            self.assertEqual(r_same["data"]["comparabilityReason"], "camera_matched")

            r_diff = asyncio.run(
                evidence.invoke(
                    None, "evidence.compare", {"beforeEvidenceId": ev_a["evidenceId"], "afterEvidenceId": ev_c["evidenceId"]}, ctx
                )
            )
            self.assertTrue(r_diff["ok"])
            self.assertFalse(r_diff["data"]["comparable"])
            self.assertFalse(r_diff["data"]["cameraMatch"])
            self.assertEqual(r_diff["data"]["comparabilityReason"], "camera_mismatch")

            r_missing = asyncio.run(
                evidence.invoke(
                    None, "evidence.compare", {"beforeEvidenceId": ev_a["evidenceId"], "afterEvidenceId": ev_nocam["evidenceId"]}, ctx
                )
            )
            self.assertTrue(r_missing["ok"])
            self.assertFalse(r_missing["data"]["comparable"])
            self.assertEqual(r_missing["data"]["comparabilityReason"], "camera_metadata_missing")

    # -- P1-03: Draft-to-Studio fidelity + cross-turn placement receipt --
    def test_p1_03_cone_rejected_and_cylinder_axis_and_3d_rotation_aligned(self) -> None:
        from gas.agent.creator_workbench_tools import AssetWorkbenchManager, workbench_service

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir()
            store = workbench_service(AssetWorkbenchManager, data_dir)

            # 1) Cone draft must be rejected before Studio write
            cone_draft = save_model(
                "RoofCone",
                [{"name": "Roof", "shape": "cone", "pos": [0, 2, 0], "size": [4, 3, 4], "color": "#AA3333"}],
                {"projectId": "p1"},
                manager=store,
            )
            ctx = {"dataDir": data_dir, "projectId": "p1"}
            with self.assertRaises(ValueError) as cm:
                scene._resolve_draft_placement(ctx, {"draftId": cone_draft["draftId"]})
            self.assertIn("Roof(cone)", str(cm.exception))

            # 2) Cylinder height along Y -> Roblox Cylinder length along X + Z=+90 deg rotation
            cyl_draft = save_model(
                "Pillar",
                [
                    {
                        "name": "Shaft",
                        "shape": "cylinder",
                        "pos": [0, 3, 0],
                        "size": [2, 6, 2],
                        "rot": [0.0, 0.0, 0.0],
                        "color": "#CCCCCC",
                    },
                    {
                        "name": "TiltedCap",
                        "shape": "block",
                        "pos": [1, 0, 0],
                        "size": [2, 1, 2],
                        "rot": [math.radians(90), 0.0, 0.0],
                        "color": "#444444",
                    },
                ],
                {"projectId": "p1"},
                manager=store,
            )
            _, create_args, _ = scene._resolve_draft_placement(
                ctx,
                {"draftId": cyl_draft["draftId"], "position": [10, 0, 0], "rotation": [0, 90, 0], "scale": 2.0},
            )
            shaft = create_args["parts"][0]
            self.assertEqual(shaft["shape"], "Cylinder")
            # size=[sx=2, sy=6, sz=2] * scale 2 -> Roblox [sy*2=12, sx*2=4, sz*2=4]
            self.assertEqual(shaft["size"], [12.0, 4.0, 4.0])
            # Verify cylinder local X axis under composed rotation maps to world +Y (0, 1, 0)
            m_shaft = scene._rot_mat_xyz_deg(shaft["rotation"])
            world_axis = scene._mat_vec(m_shaft, [1.0, 0.0, 0.0])
            self.assertAlmostEqual(world_axis[0], 0.0, places=3)
            self.assertAlmostEqual(world_axis[1], 1.0, places=3)
            self.assertAlmostEqual(world_axis[2], 0.0, places=3)

            # Verify non-commutative 3D rotation for TiltedCap: R_place(Ry 90) @ R_part(Rx 90) != naive [90, 90, 0]
            cap = create_args["parts"][1]
            m_cap = scene._rot_mat_xyz_deg(cap["rotation"])
            expected = scene._mat_mul(scene._rot_mat_xyz_deg([0, 90, 0]), scene._rot_mat_xyz_deg([90, 0, 0]))
            for i in range(3):
                for j in range(3):
                    self.assertAlmostEqual(m_cap[i][j], expected[i][j], places=3)

    def test_p1_03_cross_turn_place_model_populates_top_level_deliverable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir()

            class _FakeJournal:
                def writes(self, rid: str) -> list[dict[str, Any]]:
                    return [
                        {
                            "id": "op_place_1",
                            "tool": "scene.place_model",
                            "state": "verified",
                            "result": json.dumps({"ok": True, "verified": True, "undoToken": "scene_tok_1"}),
                        }
                    ]

                def finish(self, *a: Any, **kw: Any) -> None:
                    pass

            db = StudioDB(data_dir / "studio.db")
            sid = db.create_session("p1", "PlaceTest")["id"]

            class _FakeAgent:
                journal = _FakeJournal()

                def __init__(self) -> None:
                    self.db = db
                    self.usage_ledger = MagicMock()

            ctx = {
                "projectId": "p1",
                "sessionId": sid,
                "runId": "run_place_2",
                "operationId": "op_place_1",
                "placedInStudio": True,
                "placedModel": {
                    "modelId": "mdl_123",
                    "draftId": "draft_prev",
                    "draftVersionId": "v2",
                    "name": "StonePillar",
                    "placement": {"position": [0, 0, 0], "rotation": [0, 0, 0], "scale": 1.0},
                    "partCount": 4,
                    "undoToken": "scene_tok_1",
                },
            }
            out = delivery.finish(
                _FakeAgent(),
                ctx,
                "completed",
                "已将模型放入 Studio",
                [],
                {"turns": 1},
                {"content": "把草稿放到 Studio"},
                verified_writes=[{"id": "op_place_1", "tool": "scene.place_model", "undoToken": "scene_tok_1"}],
            )
            self.assertIn("deliverable", out)
            self.assertTrue(out["deliverable"]["placedInStudio"])
            self.assertEqual(out["deliverable"]["draftId"], "draft_prev")
            self.assertEqual(out["deliverable"]["modelId"], "mdl_123")
            self.assertEqual(out["deliverable"]["partCount"], 4)
            self.assertTrue(out["operationReceipt"]["placedInStudio"])
            self.assertEqual(out["operationReceipt"]["draftId"], "draft_prev")

    # -- P1-04: Unified Studio binding snapshot --
    def test_p1_04_resolve_studio_binding_handles_multi_and_play_mode(self) -> None:
        now = 9999999999.0
        # 1) 2 live Edit studios -> NOT bound
        b_multi = _StubBridge(
            [
                {"id": "st1", "name": "PlaceA", "mode": "Edit", "lastSeen": now, "connected": True},
                {"id": "st2", "name": "PlaceB", "mode": "Edit", "lastSeen": now, "connected": True},
            ]
        )
        res_multi = asyncio.run(scene.resolve_studio_binding(b_multi))
        self.assertFalse(res_multi["studioBound"])
        self.assertEqual(res_multi["reason"], "multiple_studios_connected")

        # 2) 1 live Play studio -> NOT bound
        b_play = _StubBridge([{"id": "st1", "name": "PlaceA", "mode": "Play", "lastSeen": now, "connected": True}])
        res_play = asyncio.run(scene.resolve_studio_binding(b_play))
        self.assertFalse(res_play["studioBound"])
        self.assertEqual(res_play["reason"], "studio_not_in_edit_mode")

        # 3) 1 live Edit studio -> bound
        b_ok = _StubBridge([{"id": "st1", "mode": "Edit", "lastSeen": now, "connected": True, "name": "Demo"}])
        res_ok = asyncio.run(scene.resolve_studio_binding(b_ok))
        self.assertTrue(res_ok["studioBound"])
        self.assertEqual(res_ok["studioId"], "st1")

    # -- P1-05: Cross-session evidence continuity --
    def test_p1_05_cross_session_evidence_access_status_summary_and_rebind(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir()
            png = _make_png(10, 10, (50, 100, 150))
            ev_s1 = evidence.save_screenshot_evidence(data_dir, "p1", "sess_1", "run_1", png, label="before")

            # From sess_2: tasks._project_continuity_summary tags as requires_rebind
            ctx_s2 = {"dataDir": data_dir, "projectId": "p1", "sessionId": "sess_2", "runId": "run_2", "context_ok": lambda: True}
            summary = tasks._project_continuity_summary(MagicMock(list_project_tasks=lambda pid, limit=5: []), ctx_s2, "p1")
            self.assertEqual(len(summary["recentEvidence"]), 1)
            self.assertEqual(summary["recentEvidence"][0]["accessStatus"], "requires_rebind")
            self.assertTrue(summary["recentEvidence"][0]["rebindRequired"])

            # Default read from sess_2 stays blocked
            blocked = asyncio.run(evidence.invoke(None, "evidence.read", {"evidenceId": ev_s1["evidenceId"]}, ctx_s2))
            self.assertFalse(blocked["ok"])

            # mode="summary" succeeds safely with metadata only
            summ = asyncio.run(
                evidence.invoke(None, "evidence.read", {"evidenceId": ev_s1["evidenceId"], "mode": "summary"}, ctx_s2)
            )
            self.assertTrue(summ["ok"])
            self.assertTrue(summ["data"]["crossSessionSummary"])
            self.assertEqual(summ["data"]["accessStatus"], "requires_rebind")

            # rebind=True imports into sess_2 within same project and allows visual read
            rebound = asyncio.run(
                evidence.invoke(
                    None, "evidence.read", {"evidenceId": ev_s1["evidenceId"], "rebind": True, "attachImage": True}, ctx_s2
                )
            )
            self.assertTrue(rebound["ok"])
            self.assertTrue(rebound["data"]["rebound"])
            self.assertEqual(rebound["data"]["reboundFrom"], ev_s1["evidenceId"])
            self.assertEqual(rebound["data"]["sessionId"], "sess_2")
            self.assertIn("_visualAttachment", rebound)

            # Cross-project rebind MUST stay rejected
            ctx_other_proj = {"dataDir": data_dir, "projectId": "p_other", "sessionId": "sess_2", "context_ok": lambda: True}
            cross_proj = asyncio.run(
                evidence.invoke(None, "evidence.read", {"evidenceId": ev_s1["evidenceId"], "rebind": True}, ctx_other_proj)
            )
            self.assertFalse(cross_proj["ok"])

    # -- P1-06: Long single-line file pagination --
    def test_p1_06_long_single_line_cursor_pagination_and_stale_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            data_dir = Path(tmp) / "data"
            root.mkdir()
            data_dir.mkdir()
            payload = "".join(f"K{i:05d}=" for i in range(7500))  # 52,500 chars on a single line
            target = root / "huge_single_line.json"
            target.write_text(payload, encoding="utf-8")
            ctx = {"root": root, "dataDir": data_dir, "context_ok": lambda: True}

            collected = []
            cursor = None
            pages = 0
            while True:
                args: dict[str, Any] = {"path": "huge_single_line.json", "maxChars": 20000}
                if cursor is not None:
                    args["cursor"] = cursor
                res = asyncio.run(project_tool.invoke(None, "project.read_range", args, ctx))
                self.assertTrue(res["ok"])
                collected.append(res["content"])
                pages += 1
                cursor = res["nextCursor"]
                if cursor is None:
                    self.assertTrue(res["eof"])
                    break
            self.assertEqual(pages, 3)
            self.assertEqual("".join(collected), payload)

            # Modifying file invalidates previous cursor
            r_first = asyncio.run(
                project_tool.invoke(None, "project.read_range", {"path": "huge_single_line.json", "maxChars": 10000}, ctx)
            )
            stale_cursor = r_first["nextCursor"]
            target.write_text(payload + "CHANGED", encoding="utf-8")
            r_stale = asyncio.run(
                project_tool.invoke(
                    None,
                    "project.read_range",
                    {"path": "huge_single_line.json", "maxChars": 10000, "cursor": stale_cursor},
                    ctx,
                )
            )
            self.assertFalse(r_stale["ok"])

    # -- P2-01: Skill cursor binding, out-of-bounds rejection, multi-section & unknown arg rejection --
    def test_p2_01_skill_cursor_bounds_version_sections_and_unknown_args(self) -> None:
        # 1) Multi-section read via tools.knowledge
        r_multi = asyncio.run(
            tools.knowledge(None, "skills.read", {"id": "trees_foliage", "sections": ["3", "5"], "maxChars": 12000}, {})
        )
        self.assertTrue(r_multi["ok"])
        self.assertTrue(r_multi["verified"])
        self.assertEqual(r_multi["data"]["section"], ["3", "5"])

        # 2) Out-of-bounds cursor (999999) MUST fail with ok=False, verified=False
        r_oob = asyncio.run(
            tools.knowledge(None, "skills.read", {"id": "trees_foliage", "section": "5", "cursor": "999999"}, {})
        )
        self.assertFalse(r_oob["ok"])
        self.assertFalse(r_oob["verified"])

        # 3) Structured cursor works for same section and fails when reused on a different section
        r_p1 = load_skill_section("trees_foliage", section="full", max_chars=500)
        self.assertTrue(r_p1["ok"])
        self.assertTrue(r_p1["nextCursor"].startswith("v1:"))
        r_p2 = load_skill_section("trees_foliage", section="full", max_chars=500, cursor=r_p1["nextCursor"])
        self.assertTrue(r_p2["ok"])
        self.assertEqual(r_p2["offset"], 500)
        r_mismatch = load_skill_section("trees_foliage", section="5", max_chars=500, cursor=r_p1["nextCursor"])
        self.assertFalse(r_mismatch["ok"])

        # 4) Unknown argument key MUST be rejected instead of silently falling back
        r_unknown = asyncio.run(
            tools.knowledge(None, "skills.read", {"id": "trees_foliage", "unknownParam": True}, {})
        )
        self.assertFalse(r_unknown["ok"])
        self.assertFalse(r_unknown["verified"])


if __name__ == "__main__":
    unittest.main()
