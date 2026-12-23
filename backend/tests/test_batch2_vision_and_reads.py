"""Batch 2 permanent regression tests: V1 frame binding, V3 read-only resolve & same-name disambiguation, G4 project.read_many, S2/S3 skill contract."""

from __future__ import annotations

import asyncio
import json
import math
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import cv2
import numpy as np

from gas.agent import knowledge
from gas.agent.runtime import authz, project, scene, scene_luau, tools
from gas.engines import spatial_studio, viewport_stream, visual_parser


class _FakeBridge:
    def __init__(self, responses: list[dict] | None = None) -> None:
        self.responses = list(responses or [])
        self.calls: list[dict] = []

    def get_sessions(self) -> list[dict]:
        return [{"studioId": "studio_1", "connected": True}]

    async def list_studios(self, **kwargs) -> list[dict]:
        return [
            {
                "id": "studio_1",
                "mode": "Edit",
                "connected": True,
                "reachable": True,
                "file": "demo.rbxl",
                "name": "demo",
                "placeName": "demo",
                "placeId": 1,
                "universeId": 2,
            }
        ]

    async def execute_luau(
        self,
        code: str,
        *,
        studio_id: str = "",
        datamodel_type: str = "Edit",
        timeout: float = 15.0,
    ) -> dict:
        import re

        self.calls.append({"studio_id": studio_id, "code": code, "datamodel_type": datamodel_type})
        if self.responses:
            payload = dict(self.responses.pop(0))
        else:
            payload = {"ok": True}
        m = re.search(r'"request"\s*:\s*"([^"]+)"', code)
        if m and "request" not in payload:
            payload["request"] = m.group(1)
        return payload


class Batch2V1FrameBindingTests(unittest.TestCase):
    def test_map_subimage_point_to_viewport_uv_exact(self) -> None:
        res = viewport_stream.map_subimage_point_to_viewport_uv(
            (80, 45),
            original_size_px=(1600, 900),
            viewport_rect_px=(160, 90, 1280, 720),
            crop_rect_px=(480, 270, 640, 360),
            subimage_size_px=(320, 180),
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["originalPointPx"], [640.0, 360.0])
        self.assertEqual(res["uv"], [0.375, 0.375])

    def test_map_subimage_point_rejects_toolbar_letterbox_and_non_finite(self) -> None:
        # Lands at original y=10 (top toolbar, outside viewport y=90..810)
        toolbar = viewport_stream.map_subimage_point_to_viewport_uv(
            (50, 10),
            original_size_px=(1600, 900),
            viewport_rect_px=(160, 90, 1280, 720),
            crop_rect_px=(0, 0, 1600, 900),
            subimage_size_px=(1600, 900),
        )
        self.assertFalse(toolbar["ok"])
        self.assertEqual(toolbar["errorCode"], "OUT_OF_VIEWPORT")

        out_sub = viewport_stream.map_subimage_point_to_viewport_uv(
            (400, 45),
            original_size_px=(1600, 900),
            viewport_rect_px=(160, 90, 1280, 720),
            crop_rect_px=(480, 270, 640, 360),
            subimage_size_px=(320, 180),
        )
        self.assertFalse(out_sub["ok"])
        self.assertEqual(out_sub["errorCode"], "OUT_OF_SUBIMAGE")

        nan_pt = viewport_stream.map_subimage_point_to_viewport_uv(
            (math.nan, 45),
            original_size_px=(1600, 900),
            viewport_rect_px=(160, 90, 1280, 720),
            crop_rect_px=(480, 270, 640, 360),
            subimage_size_px=(320, 180),
        )
        self.assertFalse(nan_pt["ok"])
        self.assertEqual(nan_pt["errorCode"], "NON_FINITE")

    def test_ring_buffer_pin_eviction_and_generation_bump(self) -> None:
        mgr = viewport_stream.ViewportStreamManager(_FakeBridge())
        mgr._crop_mode = "full"
        img = np.full((120, 160, 3), 80, dtype=np.uint8)
        mgr._ingest_bgr_frame(img, 0.0)
        snap1 = mgr.get_latest_frame_snapshot()
        self.assertIsNotNone(snap1)
        assert snap1 is not None
        self.assertEqual(snap1["frameId"], 1)
        self.assertEqual(snap1["generation"], 1)

        # Pin frame 1 so ring eviction (>32 frames) preserves it
        pinned = mgr.pin_frame(1)
        self.assertIsNotNone(pinned)
        for _ in range(36):
            mgr._ingest_bgr_frame(img, 0.0)

        # Frame 2 was evicted, frame 1 is still pinned
        self.assertIsNone(mgr.get_frame(2))
        self.assertIsNotNone(mgr.get_frame(1, generation=1))
        self.assertIsNone(mgr.get_frame(1, generation=2))

        # Release frame 1 -> now gone
        self.assertTrue(mgr.release_frame(1))
        self.assertIsNone(mgr.get_frame(1))

        # Crop mode change bumps generation and clears unpinned ring
        old_latest = mgr.get_latest_frame_snapshot()
        assert old_latest is not None
        mgr.update_config(crop_mode="auto")
        self.assertGreater(mgr._generation, old_latest["generation"])
        self.assertIsNone(mgr.get_frame(old_latest["frameId"], generation=old_latest["generation"]))

        # Stale frameId on pick_at_uv returns STALE_FRAME
        pick_res = asyncio.run(mgr.pick_at_uv(0.5, 0.5, frame_id=9999, generation=1))
        self.assertFalse(pick_res["ok"])
        self.assertEqual(pick_res["errorCode"], "STALE_FRAME")


class Batch2V3DisambiguationAndResolveTests(unittest.TestCase):
    def test_spatial_studio_luau_keys_by_instance_not_fullname(self) -> None:
        src = spatial_studio.CAPTURE_METADATA_LUAU
        self.assertIn("local instToId = {}", src)
        self.assertIn("instToId[root]", src)
        self.assertNotIn("pathToId[fp]", src)
        self.assertIn("candidateId = string.format(\"%02d\", nextId)", src)

    def test_visual_parser_disambiguates_same_fullname_siblings(self) -> None:
        # 20x10 ray grid: left half = id 1, right half = id 2, BOTH named Workspace.Tree
        gw, gh = 20, 10
        runs = []
        for _ in range(gh):
            runs.append([1, 10])
            runs.append([2, 10])
        ray_grid = {
            "w": gw,
            "h": gh,
            "runs": runs,
            "palette": [
                {"id": 1, "candidateId": "01", "name": "Tree", "fullName": "Workspace.Tree", "className": "Model"},
                {"id": 2, "candidateId": "02", "name": "Tree", "fullName": "Workspace.Tree", "className": "Model"},
            ],
        }
        masks, discovered = visual_parser._build_raygrid_masks_from_studio_payload(ray_grid, 200, 100)
        self.assertIn("id:1", masks)
        self.assertIn("id:2", masks)
        self.assertNotIn("Workspace.Tree", masks)  # ambiguous fullName must not clobber
        self.assertEqual(len(discovered), 2)
        self.assertLess(discovered[0]["box"][2], 0.6)
        self.assertGreater(discovered[1]["box"][0], 0.4)

        with tempfile.TemporaryDirectory() as td:
            img_path = Path(td) / "frame.png"
            cv2.imwrite(str(img_path), np.full((100, 200, 3), 120, dtype=np.uint8))
            regions = visual_parser.build_hybrid_studio_regions(
                img_path,
                meta={"rayGrid": ray_grid, "objects": []},
                base_regions=[],
                include_sam_fill=False,
            )
            tree_regions = [r for r in regions if r.get("fullName") == "Workspace.Tree"]
            self.assertEqual(len(tree_regions), 2)
            self.assertEqual({r.get("candidateId") for r in tree_regions}, {"01", "02"})

    def test_scene_luau_resolve_is_strictly_read_only(self) -> None:
        self.assertIn('if q.op == "resolve" then', scene_luau.SCRIPT)
        self.assertNotIn("Selection:Set", scene_luau.SCRIPT)
        self.assertIn("scene.resolve", tools.READS)
        self.assertIn("scene.resolve", authz.READS)

    def test_scene_resolve_issues_target_ref_and_rejects_stale_frame(self) -> None:
        mgr = viewport_stream.ViewportStreamManager(_FakeBridge())
        mgr._crop_mode = "full"
        mgr._ingest_bgr_frame(np.full((120, 160, 3), 90, dtype=np.uint8), 0.0)
        snap = mgr.get_latest_frame_snapshot()
        assert snap is not None

        identity = {"workspace": "w1", "place": "1", "universe": "2", "version": "3"}
        bridge = _FakeBridge(
            responses=[
                {
                    "ok": True,
                    "candidates": [
                        {
                            "candidateId": "01",
                            "id": "debug:abc",
                            "name": "Tree",
                            "className": "Model",
                            "fullName": "Workspace.Tree",
                            "hitPart": {"name": "Trunk", "className": "Part", "path": "Workspace.Tree.Trunk", "id": "debug:p1"},
                            "nearestModel": {"name": "Tree", "className": "Model", "path": "Workspace.Tree", "id": "debug:abc"},
                            "outerModel": {"name": "Tree", "className": "Model", "path": "Workspace.Tree", "id": "debug:abc"},
                            "box2d": [0.1, 0.2, 0.3, 0.4],
                        }
                    ],
                    "count": 1,
                    "viewportSize": [1280, 720],
                },
            ]
        )
        agent = SimpleNamespace(studio_bridge=bridge, viewport_stream=mgr)
        ctx = {
            "allowStudio": True,
            "context_ok": lambda: True,
            "studioId": "studio_1",
            "studioFile": "demo.rbxl",
            "studioTarget": {"file": "demo.rbxl", "name": "demo", "placeName": "demo", "placeId": 1, "universeId": 2},
            "sceneIdentity": identity,
            "sceneSelection": [],
            "projectId": "p1",
            "sessionId": "s1",
        }

        # Valid frame + uv
        res = asyncio.run(
            scene.invoke(
                agent,
                "scene.resolve",
                {"frameId": snap["frameId"], "generation": snap["generation"], "uv": [0.5, 0.5]},
                ctx,
            )
        )
        self.assertTrue(res["ok"])
        self.assertFalse(res["mutated"])
        tref = res["data"]["targetRef"]
        self.assertTrue(isinstance(tref, str) and tref.startswith("tref_"))
        self.assertIn(tref, ctx["_targetRefs"])

        # Stale frameId
        stale = asyncio.run(
            scene.invoke(
                agent,
                "scene.resolve",
                {"frameId": 9999, "generation": 1, "uv": [0.5, 0.5]},
                ctx,
            )
        )
        self.assertFalse(stale["ok"])
        self.assertEqual(stale["errorCode"], "STALE_FRAME")


class Batch2G4ProjectReadManyTests(unittest.TestCase):
    def test_project_read_many_partial_budget_and_limits(self) -> None:
        self.assertIn("project.read_many", tools.READS)
        self.assertIn("project.read_many", authz.READS)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "proj"
            data_dir = Path(td) / "data"
            root.mkdir()
            data_dir.mkdir()
            (root / "a.luau").write_text("local a = 1\nreturn a\n", encoding="utf-8")
            (root / "b.luau").write_text("local b = 2\nreturn b\n", encoding="utf-8")
            (root / "big1.luau").write_text(("x" * 100 + "\n") * 200, encoding="utf-8")
            (root / "big2.luau").write_text(("y" * 100 + "\n") * 200, encoding="utf-8")
            (root / "big3.luau").write_text(("z" * 100 + "\n") * 200, encoding="utf-8")
            (root / "big4.luau").write_text(("w" * 100 + "\n") * 200, encoding="utf-8")

            ctx = {"root": root, "dataDir": data_dir, "context_ok": lambda: True}

            # Partial success (2 valid + 1 missing)
            partial = asyncio.run(
                project.invoke(None, "project.read_many", {"paths": ["a.luau", "missing.luau", "b.luau"]}, ctx)
            )
            self.assertTrue(partial["ok"])
            self.assertEqual(partial["status"], "partial")
            items = partial["items"]
            self.assertEqual(len(items), 3)
            self.assertTrue(items[0]["ok"] and items[0]["revision"])
            self.assertFalse(items[1]["ok"])
            self.assertEqual(items[1]["errorCode"], "NOT_FOUND")
            self.assertTrue(items[2]["ok"] and items[2]["revision"])

            # Empty and >4 paths rejected
            empty = asyncio.run(project.invoke(None, "project.read_many", {"paths": []}, ctx))
            self.assertFalse(empty["ok"])
            too_many = asyncio.run(
                project.invoke(
                    None,
                    "project.read_many",
                    {"paths": ["a.luau", "b.luau", "big1.luau", "big2.luau", "big3.luau"]},
                    ctx,
                )
            )
            self.assertFalse(too_many["ok"])

            # Shared JSON budget <= 28000 chars
            budgeted = asyncio.run(
                project.invoke(
                    None,
                    "project.read_many",
                    {"paths": ["big1.luau", "big2.luau", "big3.luau", "big4.luau"], "maxChars": 16000},
                    ctx,
                )
            )
            self.assertTrue(budgeted["ok"])
            serialized_len = len(json.dumps(budgeted["items"], ensure_ascii=False))
            self.assertLessEqual(serialized_len, project._MAX_RANGE_JSON_CHARS + 1200)


class Batch2S2S3SkillContractTests(unittest.TestCase):
    def test_skill_error_codes_unclosed_fence_and_partial_sections(self) -> None:
        # NOT_FOUND
        nf = knowledge.load_skill_section("__definitely_missing_skill_xyz__")
        self.assertFalse(nf["ok"])
        self.assertEqual(nf["errorCode"], "NOT_FOUND")

        # Pick any real skill file from knowledge/
        sample_files = sorted(knowledge.KNOWLEDGE_DIR.rglob("*.md"))
        self.assertTrue(sample_files)
        skill_id = sample_files[0].stem

        # INVALID_SECTION
        bad_sec = knowledge.load_skill_section(skill_id, section="__nonexistent_section_xyz__")
        self.assertFalse(bad_sec["ok"])
        self.assertEqual(bad_sec["errorCode"], "INVALID_SECTION")

        # Partial multi-section
        partial = knowledge.load_skill_section(skill_id, sections=["1", "__nonexistent_section_xyz__"])
        self.assertTrue(partial["ok"])
        self.assertEqual(partial["status"], "partial")
        self.assertEqual(len(partial["failedSections"]), 1)
        self.assertEqual(partial["failedSections"][0]["errorCode"], "INVALID_SECTION")

        # REVISION_CHANGED & INVALID_CURSOR
        stale = knowledge.load_skill_section(skill_id, section="full", cursor="v1:000000000000:00000000:10")
        self.assertFalse(stale["ok"])
        self.assertEqual(stale["errorCode"], "REVISION_CHANGED")

        bad_cur = knowledge.load_skill_section(skill_id, section="full", cursor="not-a-cursor")
        self.assertFalse(bad_cur["ok"])
        self.assertEqual(bad_cur["errorCode"], "INVALID_CURSOR")

        # Unclosed code fence detection on a skill containing a code fence
        found_fence_case = False
        for sf in sample_files:
            raw = sf.read_text(encoding="utf-8")
            idx = raw.find("```")
            if idx != -1:
                page = knowledge.load_skill_section(sf.stem, section="full", max_chars=idx + 12)
                if page.get("ok") and page.get("unclosedCodeFence") is True:
                    found_fence_case = True
                    break
        self.assertTrue(found_fence_case)

    def test_zero_legacy_tool_names_in_knowledge(self) -> None:
        legacy = (
            "read_skill_section",
            "search_project_files",
            "read_project_file",
            "patch_project_file",
            "studio_execute_luau",
        )
        hits: list[str] = []
        for sf in knowledge.KNOWLEDGE_DIR.rglob("*.md"):
            text = sf.read_text(encoding="utf-8")
            for name in legacy:
                if name in text:
                    hits.append(f"{sf.name}:{name}")
        self.assertEqual(hits, [])


class Batch21RemediationTests(unittest.TestCase):
    def test_p0_01_scene_resolve_follow_up_by_candidate_id(self) -> None:
        mgr = viewport_stream.ViewportStreamManager(_FakeBridge())
        mgr._crop_mode = "full"
        mgr._ingest_bgr_frame(np.full((120, 160, 3), 90, dtype=np.uint8), 0.0)
        snap = mgr.get_latest_frame_snapshot()
        assert snap is not None

        identity = {"workspace": "w1", "place": "1", "universe": "2", "version": "3"}
        bridge = _FakeBridge(
            responses=[
                {
                    "ok": True,
                    "candidates": [
                        {
                            "candidateId": "01",
                            "id": "gc_ground",
                            "name": "PlayableGround",
                            "className": "Part",
                            "fullName": "Workspace.PlayableGround",
                            "box2d": [0.0, 0.5, 1.0, 1.0],
                        },
                        {
                            "candidateId": "02",
                            "id": "gc_sapling_2",
                            "name": "CompanionSapling_2",
                            "className": "Model",
                            "fullName": "Workspace.CompanionSapling_2",
                            "box2d": [0.2, 0.3, 0.35, 0.6],
                        },
                    ],
                    "count": 2,
                    "viewportSize": [872, 440],
                }
            ]
        )
        agent = SimpleNamespace(studio_bridge=bridge, viewport_stream=mgr)
        ctx = {
            "allowStudio": True,
            "context_ok": lambda: True,
            "studioId": "studio_1",
            "studioFile": "demo.rbxl",
            "studioTarget": {"file": "demo.rbxl", "name": "demo", "placeName": "demo", "placeId": 1, "universeId": 2},
            "sceneIdentity": identity,
            "sceneSelection": [],
            "projectId": "p1",
            "sessionId": "s1",
        }
        r1 = asyncio.run(
            scene.invoke(
                agent,
                "scene.resolve",
                {"frameId": snap["frameId"], "generation": snap["generation"], "box": [0.0, 0.0, 1.0, 1.0]},
                ctx,
            )
        )
        self.assertTrue(r1["ok"])
        self.assertEqual(len(r1["data"]["candidates"]), 2)

        # Immediate follow-up referencing candidate "02" on the same frame/generation MUST succeed
        r2 = asyncio.run(
            scene.invoke(
                agent,
                "scene.resolve",
                {"frameId": snap["frameId"], "generation": snap["generation"], "candidate": "02"},
                ctx,
            )
        )
        self.assertTrue(r2["ok"], r2)
        c2 = r2["data"].get("candidate") or (r2["data"].get("candidates") or [{}])[0]
        self.assertEqual(c2["name"], "CompanionSapling_2")
        self.assertEqual(c2["id"], "gc_sapling_2")
        self.assertTrue(str(r2["data"]["targetRef"]).startswith("tref_"))

    def test_p0_02_03_04_05_06_viewport_pick_readonly_stop_clear_and_camera_drift(self) -> None:
        cam_a = {"position": [0.0, 10.0, 20.0], "lookVector": [0.0, 0.0, -1.0], "fov": 52.0, "viewportSize": [872, 440]}
        cam_b = {"position": [50.0, 10.0, 20.0], "lookVector": [0.0, 0.0, -1.0], "fov": 52.0, "viewportSize": [872, 440]}
        bridge = _FakeBridge(
            responses=[
                {
                    "ok": True,
                    "name": "雨夜松树_10",
                    "partName": "Trunk",
                    "className": "Model",
                    "fullName": "Workspace.foliage.雨夜松树_10",
                    "instanceId": "gc_pine_v2_010",
                    "hitPart": "Workspace.foliage.雨夜松树_10.Trunk",
                    "hitPartId": "gc_trunk_010",
                    "nearestModel": "Workspace.foliage.雨夜松树_10",
                    "nearestModelId": "gc_pine_v2_010",
                    "outerModel": "Workspace.foliage.雨夜松树_10",
                    "outerModelId": "gc_pine_v2_010",
                    "selectionSynced": False,
                    "camera": cam_a,
                    "box": {"u1": 0.2, "v1": 0.2, "u2": 0.4, "v2": 0.6},
                },
                {
                    "ok": True,
                    "camera": cam_b,
                    "name": "Tree",
                    "fullName": "Workspace.Tree",
                },
                {
                    "ok": True,
                    "name": "雨夜松树_10",
                    "fullName": "Workspace.foliage.雨夜松树_10",
                    "className": "Model",
                    "instanceId": "gc_pine_v2_010",
                    "cameraMoved": False,
                },
            ]
        )
        mgr = viewport_stream.ViewportStreamManager(bridge)
        mgr._crop_mode = "full"
        mgr._running = True
        mgr.set_camera_snapshot(cam_a)
        mgr._ingest_bgr_frame(np.full((120, 160, 3), 80, dtype=np.uint8), 0.0)
        snap = mgr.get_latest_frame_snapshot()
        assert snap is not None
        self.assertEqual(snap["alignment"], "camera_aligned")

        # P0-02/P0-03: Default pick_at_uv is strictly read-only (no Selection:Set in Luau)
        pick_res = asyncio.run(mgr.pick_at_uv(0.5, 0.5, frame_id=snap["frameId"], generation=snap["generation"]))
        self.assertTrue(pick_res["ok"])
        self.assertFalse(pick_res["selectionSynced"])
        self.assertNotIn("Selection:Set(", bridge.calls[0]["code"])
        self.assertEqual(pick_res["pick"]["instanceId"], "gc_pine_v2_010")
        self.assertEqual(mgr.get_local_highlight()["instanceId"], "gc_pine_v2_010")

        # P0-06: Camera moved between capture and pick -> CAMERA_DRIFTED
        drifted = asyncio.run(mgr.pick_at_uv(0.5, 0.5, frame_id=snap["frameId"], generation=snap["generation"]))
        self.assertFalse(drifted["ok"])
        self.assertEqual(drifted["errorCode"], "CAMERA_DRIFTED")

        # P0-03: Explicit sync_selection_to_studio calls Selection:Set without camera move
        sync_res = asyncio.run(mgr.sync_selection_to_studio(instance_id="gc_pine_v2_010"))
        self.assertTrue(sync_res["ok"])
        self.assertTrue(sync_res["selectionSynced"])
        self.assertFalse(sync_res["cameraMoved"])
        self.assertIn("Selection:Set(", bridge.calls[2]["code"])

        # P0-04: User local highlight override stored cleanly
        mgr.set_local_highlight({"fullName": "Workspace.foliage.雨夜松树_10", "instanceId": "gc_map_162858608_010", "level": "part"})
        self.assertEqual(mgr.get_local_highlight()["instanceId"], "gc_map_162858608_010")

        # P0-05: stop() clears _latest_jpeg, ring, and pinned frames
        mgr.pin_frame(snap["frameId"])
        mgr.stop()
        self.assertEqual(mgr._latest_jpeg, b"")
        self.assertIsNone(mgr.get_latest_frame_snapshot())
        self.assertIsNone(mgr.get_frame(snap["frameId"]))

    def test_p0_07_reject_null_scope_and_p1_01_read_many_escaped_quotes_and_p1_02_visual_unseen(self) -> None:
        from gas.agent.runtime import loop as runtime_loop, transactions

        # P0-07: explicit scope=None rejected with ValueError
        with self.assertRaises(ValueError):
            asyncio.run(
                transactions.undo(
                    SimpleNamespace(),
                    "p1",
                    "s1",
                    "run_x",
                    scope=None,
                )
            )

        # P1-01: escaped quotes + tiny maxChars=10 -> zero content loss across read_many -> read_range cursor pagination
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "proj"
            data_dir = Path(td) / "data"
            root.mkdir()
            data_dir.mkdir()
            payload_lines = ['"' * 100 for _ in range(50)]  # 5000+ chars of escaped quotes
            payload = "\n".join(payload_lines)
            (root / "quotes.txt").write_text(payload, encoding="utf-8")
            ctx = {"root": root, "dataDir": data_dir, "context_ok": lambda: True}

            first = asyncio.run(project.invoke(None, "project.read_many", {"paths": ["quotes.txt"], "maxChars": 120}, ctx))
            self.assertTrue(first["ok"])
            item0 = first["items"][0]
            self.assertTrue(item0["ok"])
            self.assertTrue(item0["truncated"])
            self.assertIsNotNone(item0["nextCursor"])
            collected = [item0["content"]]
            cursor = item0["nextCursor"]
            for _ in range(200):
                if not cursor:
                    break
                nxt = asyncio.run(
                    project.invoke(None, "project.read_range", {"path": "quotes.txt", "maxChars": 120, "cursor": cursor}, ctx)
                )
                self.assertTrue(nxt["ok"], nxt)
                collected.append(nxt["content"])
                cursor = nxt.get("nextCursor")
            self.assertEqual("\n".join(collected), payload)

            tiny = asyncio.run(project.invoke(None, "project.read_many", {"paths": ["quotes.txt"], "maxChars": 10}, ctx))
            self.assertTrue(tiny["ok"])
            self.assertLessEqual(len(tiny["items"][0]["content"]), 10)

        # P0-00 / P1-02: keyword heuristic removed completely from loop.py
        self.assertFalse(hasattr(runtime_loop, "_VISUAL_UNSEEN_MARKERS"))
        self.assertFalse(hasattr(runtime_loop, "_indicates_visual_unseen"))

    def test_p1_04_and_p1_05_non_string_cursor_and_pure_skill_content(self) -> None:
        sample_files = sorted(knowledge.KNOWLEDGE_DIR.rglob("*.md"))
        self.assertTrue(sample_files)
        skill_id = sample_files[0].stem

        for bad_cursor in (False, 0, [], {}):
            res = knowledge.load_skill_section(skill_id, section="full", cursor=bad_cursor)  # type: ignore[arg-type]
            self.assertFalse(res["ok"])
            self.assertEqual(res["errorCode"], "INVALID_CURSOR")

        page = knowledge.load_skill_section(skill_id, section="full", max_chars=200)
        self.assertTrue(page["ok"])
        self.assertNotIn("...[truncated]", page["content"])
        if page.get("hasMore"):
            self.assertIn("truncationNotice", page)


class Batch22AiNativeAndIdentityTests(unittest.TestCase):
    @staticmethod
    def _make_orchestrator(td_p: Path):
        from gas.agent.orchestrator import AgentOrchestrator
        from gas.config import ConfigStore
        from gas.db import StudioDB

        proj = td_p / "proj"
        proj.mkdir(exist_ok=True)
        data_dir = td_p / "data"
        data_dir.mkdir(exist_ok=True)
        cfg = ConfigStore(data_dir / "config.json")
        cfg.save(
            {
                "activeProjectId": "p1",
                "projects": [{"id": "p1", "name": "P1", "root": str(proj), "kind": "roblox"}],
                "engine": {
                    "provider": "openai_compat",
                    "openaiApiKey": "sk-test",
                    "openaiBaseUrl": "http://127.0.0.1:9/v1",
                    "model": "gpt-4.1",
                    "openaiModel": "gpt-4.1",
                },
                "ui": {"theme": "dark", "splitRatio": 0.34},
            }
        )
        db = StudioDB(data_dir / "studio.db")
        sess = db.create_session("p1", "batch22-test")
        agent = AgentOrchestrator(cfg, db, None)  # type: ignore[arg-type]
        return proj, data_dir, cfg, db, sess, agent

    @staticmethod
    def _png_bytes(width: int = 160, height: int = 120) -> bytes:
        import struct

        ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
        return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr + b"\x00\x00\x00\x00"

    def test_p0_00_and_p1_02_structured_visual_assessment_no_keywords(self) -> None:
        from unittest import mock

        from gas.agent import models as m_mod
        from gas.agent.runtime import contracts, evidence as ev_mod, loop as runtime_loop

        self.assertFalse(hasattr(runtime_loop, "_VISUAL_UNSEEN_MARKERS"))
        self.assertFalse(hasattr(runtime_loop, "_indicates_visual_unseen"))

        dec_partial = contracts.Decision.parse(
            json.dumps(
                {
                    "kind": "finish",
                    "message": "树根被遮挡，但我看到了树冠和主干。",
                    "visualAssessment": {"status": "reviewed", "visibility": "partial"},
                }
            )
        )
        self.assertEqual(dec_partial.visualAssessment, {"status": "reviewed", "visibility": "partial"})

        def _run_visual_case(decision_payload: dict, req_id: str) -> dict:
            with tempfile.TemporaryDirectory() as td:
                _proj, data_dir, _cfg, _db, sess, agent = self._make_orchestrator(Path(td))
                ev = ev_mod.save_screenshot_evidence(
                    data_dir, "p1", sess["id"], "run_prev", self._png_bytes(), label="shot"
                )
                step = {"n": 0}

                async def _fake_chat(self_adapter, *, messages, tools=None, timeout=240.0, max_429_retries=0):
                    step["n"] += 1
                    if step["n"] == 1:
                        d = {
                            "kind": "observe",
                            "tool": "evidence.read",
                            "args": {"evidenceId": ev["evidenceId"], "visual": True},
                        }
                    else:
                        d = dict(decision_payload)
                        if isinstance(d.get("visualAssessment"), dict) and "evidenceId" not in d["visualAssessment"]:
                            d["visualAssessment"] = {**d["visualAssessment"], "evidenceId": ev["evidenceId"]}
                    return {"model": self_adapter.model, "choices": [{"message": {"content": json.dumps(d, ensure_ascii=False)}}]}

                with mock.patch.object(m_mod.OpenAICompatAdapter, "chat", new=_fake_chat):
                    return asyncio.run(
                        agent.run_turn(
                            session_id=sess["id"],
                            user_text="看看画面里这棵树",
                            request_id=req_id,
                            allow_studio=False,
                        )
                    )

        r_partial = _run_visual_case(
            {
                "kind": "finish",
                "message": "树根被遮挡，但我看到了树冠和主干。",
                "visualAssessment": {"status": "reviewed", "visibility": "partial"},
            },
            "req_b22_partial",
        )
        self.assertTrue(r_partial["workflow"]["visualState"]["visualReviewed"])
        self.assertEqual(r_partial["workflow"]["visualState"]["reviewStatus"], "reviewed")
        self.assertTrue(r_partial["workflow"]["gate"]["visualReviewed"])

        r_unseen = _run_visual_case(
            {
                "kind": "finish",
                "message": "画面里两棵树很清楚",
                "visualAssessment": {"status": "unseen", "visibility": "none"},
            },
            "req_b22_unseen",
        )
        self.assertFalse(r_unseen["workflow"]["visualState"]["visualReviewed"])
        self.assertEqual(r_unseen["workflow"]["visualState"]["reviewStatus"], "unseen")
        self.assertFalse(r_unseen["workflow"]["gate"]["visualReviewed"])

        r_clarify = _run_visual_case(
            {
                "kind": "clarify",
                "message": "你想调整哪一棵？",
            },
            "req_b22_clarify",
        )
        self.assertFalse(r_clarify["workflow"]["visualState"]["visualReviewed"])
        self.assertEqual(r_clarify["workflow"]["visualState"]["reviewStatus"], "unconfirmed")
        self.assertFalse(r_clarify["workflow"]["gate"]["visualReviewed"])

    def test_p0_01_user_highlight_injected_and_mid_turn_change_discards_stale_decision(self) -> None:
        from unittest import mock

        from gas.agent import models as m_mod

        mgr = viewport_stream.ViewportStreamManager(_FakeBridge())
        mgr.set_local_highlight(
            {
                "candidateId": "01",
                "instanceId": "gc_tree_1",
                "name": "Tree",
                "fullName": "Workspace.Tree",
                "level": "outer",
            }
        )
        seen_inputs: list[dict] = []
        emitted: list[dict] = []

        async def _emit(ev: dict):
            emitted.append(ev)

        async def _fake_chat(self_adapter, *, messages, tools=None, timeout=240.0, max_429_retries=0):
            user_content = messages[-1]["content"]
            payload = json.loads(user_content) if isinstance(user_content, str) else {}
            seen_inputs.append(payload)
            if len(seen_inputs) == 1:
                mgr.set_local_highlight(
                    {
                        "candidateId": "02",
                        "instanceId": "gc_tree_2_trunk",
                        "name": "Trunk",
                        "fullName": "Workspace.Tree.Trunk",
                        "level": "part",
                        "hitPart": "Workspace.Tree.Trunk",
                        "hitPartId": "gc_tree_2_trunk",
                    }
                )
                d = {"kind": "finish", "message": "STALE_REPLY_FOR_TREE_1"}
            else:
                d = {"kind": "finish", "message": "UPDATED_FOR_TREE_2_TRUNK"}
            return {"model": self_adapter.model, "choices": [{"message": {"content": json.dumps(d, ensure_ascii=False)}}]}

        with tempfile.TemporaryDirectory() as td:
            _proj, _data_dir, _cfg, _db, sess, agent = self._make_orchestrator(Path(td))
            agent.viewport_stream = mgr
            with mock.patch.object(m_mod.OpenAICompatAdapter, "chat", new=_fake_chat):
                out = asyncio.run(
                    agent.run_turn(
                        session_id=sess["id"],
                        user_text="把这棵树调高一点",
                        request_id="req_b22_hl",
                        allow_studio=False,
                        emit=_emit,
                    )
                )

        self.assertEqual(len(seen_inputs), 2)
        self.assertEqual(seen_inputs[0]["localHighlight"]["instanceId"], "gc_tree_1")
        self.assertEqual(seen_inputs[1]["localHighlight"]["instanceId"], "gc_tree_2_trunk")
        self.assertEqual(seen_inputs[1]["pendingUserCorrection"]["kind"], "target_changed")
        self.assertEqual(out["reply"], "UPDATED_FOR_TREE_2_TRUNK")
        self.assertTrue(any(ev.get("type") == "user_target_correction" for ev in emitted))

        prev_ver = mgr.get_highlight_version()
        mgr.set_local_highlight(None)
        self.assertEqual(mgr.get_highlight_version(), prev_ver + 1)
        self.assertEqual(mgr.get_last_highlight_event()["action"], "clear")

    def test_p0_02_unified_id_scoped_observation_and_same_name_disambiguation(self) -> None:
        self.assertIn('GetAttribute("GameCraftObjectId")', scene_luau.SCRIPT)
        self.assertIn('GetAttribute("gc_id")', scene_luau.SCRIPT)

        mgr = viewport_stream.ViewportStreamManager(_FakeBridge())
        mgr._crop_mode = "full"
        mgr._ingest_bgr_frame(np.full((120, 160, 3), 90, dtype=np.uint8), 0.0)
        snap1 = mgr.get_latest_frame_snapshot()
        assert snap1 is not None
        mgr._ingest_bgr_frame(np.full((120, 160, 3), 100, dtype=np.uint8), 0.0)
        snap2 = mgr.get_latest_frame_snapshot()
        assert snap2 is not None
        self.assertNotEqual(snap1["frameId"], snap2["frameId"])

        identity = {"workspace": "w1", "place": "1", "universe": "2", "version": "3"}
        bridge = _FakeBridge(
            responses=[
                {
                    "ok": True,
                    "candidates": [
                        {
                            "candidateId": "01",
                            "id": "gc_tree_a",
                            "name": "Tree",
                            "className": "Model",
                            "fullName": "Workspace.Tree",
                            "box2d": [0.1, 0.2, 0.3, 0.6],
                        },
                        {
                            "candidateId": "02",
                            "id": "gc_tree_b",
                            "name": "Tree",
                            "className": "Model",
                            "fullName": "Workspace.Tree",
                            "box2d": [0.6, 0.2, 0.8, 0.6],
                        },
                    ],
                    "count": 2,
                    "viewportSize": [872, 440],
                }
            ]
        )
        agent = SimpleNamespace(studio_bridge=bridge, viewport_stream=mgr)
        ctx = {
            "allowStudio": True,
            "context_ok": lambda: True,
            "studioId": "studio_1",
            "studioFile": "demo.rbxl",
            "studioTarget": {"file": "demo.rbxl", "name": "demo", "placeName": "demo", "placeId": 1, "universeId": 2},
            "sceneIdentity": identity,
            "sceneSelection": [],
            "projectId": "p1",
            "sessionId": "s1",
        }

        r1 = asyncio.run(
            scene.invoke(
                agent,
                "scene.resolve",
                {"frameId": snap1["frameId"], "generation": snap1["generation"], "box": [0.0, 0.0, 1.0, 1.0]},
                ctx,
            )
        )
        self.assertTrue(r1["ok"])
        obs_id = r1["data"].get("observationId")
        self.assertTrue(isinstance(obs_id, str) and obs_id.startswith("obs_"))

        # Cross-frame candidate lookup MUST NOT leak snap1's "02" onto snap2
        cross_frame = asyncio.run(
            scene.invoke(
                agent,
                "scene.resolve",
                {"frameId": snap2["frameId"], "generation": snap2["generation"], "candidate": "02"},
                ctx,
            )
        )
        self.assertFalse(cross_frame["ok"])

        # Same-name fullName without localHighlight MUST reject with AMBIGUOUS_TARGET
        ambig = asyncio.run(
            scene.invoke(
                agent,
                "scene.resolve",
                {
                    "frameId": snap1["frameId"],
                    "generation": snap1["generation"],
                    "observationId": obs_id,
                    "candidate": "Workspace.Tree",
                },
                ctx,
            )
        )
        self.assertFalse(ambig["ok"])
        self.assertEqual(ambig["errorCode"], "AMBIGUOUS_TARGET")

        # Setting localHighlight.instanceId disambiguates the shared fullName
        mgr.set_local_highlight({"fullName": "Workspace.Tree", "instanceId": "gc_tree_b", "level": "outer"})
        disambig = asyncio.run(
            scene.invoke(
                agent,
                "scene.resolve",
                {
                    "frameId": snap1["frameId"],
                    "generation": snap1["generation"],
                    "observationId": obs_id,
                    "candidate": "Workspace.Tree",
                },
                ctx,
            )
        )
        self.assertTrue(disambig["ok"], disambig)
        self.assertEqual(disambig["data"]["primary"]["id"], "gc_tree_b")

    def test_p0_03_subimage_pick_unified_camera_drift_and_stop_clears_camera(self) -> None:
        cam_base = {"position": [0.0, 10.0, 20.0], "lookVector": [0.0, 0.0, -1.0], "fov": 52.0, "viewportSize": [872, 440]}
        cam_fov = {**cam_base, "fov": 75.0}
        cam_pos = {**cam_base, "position": [0.15, 10.0, 20.0]}
        cam_vp = {**cam_base, "viewportSize": [440, 872]}

        self.assertFalse(viewport_stream.cameras_drifted(cam_base, dict(cam_base)))
        self.assertTrue(viewport_stream.cameras_drifted(cam_base, cam_fov))
        self.assertTrue(viewport_stream.cameras_drifted(cam_base, cam_pos))
        self.assertTrue(viewport_stream.cameras_drifted(cam_base, cam_vp))

        bridge = _FakeBridge(
            responses=[
                {
                    "ok": True,
                    "name": "Tree",
                    "partName": "Trunk",
                    "className": "Model",
                    "fullName": "Workspace.Tree",
                    "instanceId": "gc_tree_1",
                    "hitPart": "Workspace.Tree.Trunk",
                    "hitPartId": "gc_trunk_1",
                    "nearestModel": "Workspace.Tree",
                    "nearestModelId": "gc_tree_1",
                    "outerModel": "Workspace.Tree",
                    "outerModelId": "gc_tree_1",
                    "camera": cam_base,
                    "partBox": {"u1": 0.35, "v1": 0.4, "u2": 0.4, "v2": 0.6},
                    "nearestBox": {"u1": 0.3, "v1": 0.2, "u2": 0.45, "v2": 0.6},
                    "outerBox": {"u1": 0.3, "v1": 0.2, "u2": 0.45, "v2": 0.6},
                    "box": {"u1": 0.3, "v1": 0.2, "u2": 0.45, "v2": 0.6},
                }
            ]
        )
        mgr = viewport_stream.ViewportStreamManager(bridge)
        mgr._crop_mode = "full"
        mgr._running = True
        mgr.set_camera_snapshot(cam_base)
        mgr._ingest_bgr_frame(np.full((900, 1600, 3), 80, dtype=np.uint8), 0.0)
        snap = mgr.get_latest_frame_snapshot()
        assert snap is not None
        self.assertEqual(snap["alignment"], "camera_aligned")

        res = asyncio.run(
            mgr.pick_at_uv(
                0.0,
                0.0,
                frame_id=snap["frameId"],
                generation=snap["generation"],
                subimage_point_px=(80, 45),
                viewport_rect_px=(160, 90, 1280, 720),
                crop_rect_px=(480, 270, 640, 360),
                subimage_size_px=(320, 180),
            )
        )
        self.assertTrue(res["ok"], res)
        self.assertIn("vs.X * 0.375000, vs.Y * 0.375000", bridge.calls[0]["code"])
        self.assertIn('GetAttribute("GameCraftObjectId")', bridge.calls[0]["code"])

        mgr.stop()
        mgr._running = True
        mgr._ingest_bgr_frame(np.full((120, 160, 3), 70, dtype=np.uint8), 0.0)
        snap_after = mgr.get_latest_frame_snapshot()
        assert snap_after is not None
        self.assertEqual(snap_after["alignment"], "image_only")
        self.assertIsNone(snap_after["camera"])

    def test_p1_01_partial_undo_persists_recoveries_across_db_reopen(self) -> None:
        from gas.agent.runtime.journal import Journal
        from gas.db import StudioDB

        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "studio.db"
            db1 = StudioDB(db_path)
            j1 = Journal(db1)
            run_id, _ = j1.accept("s1", "p1", "req_partial_1", "fp_1", {"worker": False})
            j1.finish(
                run_id,
                "completed",
                {
                    "runId": run_id,
                    "reply": "done",
                    "operationReceipt": {
                        "operationIds": ["op_a", "op_b"],
                        "recoveries": [
                            {"operationId": "op_a", "label": "A", "undoable": True, "undone": False, "status": "applied"},
                            {"operationId": "op_b", "label": "B", "undoable": True, "undone": False, "status": "applied"},
                        ],
                    },
                },
            )
            j1.record_partial_undo(run_id, undone_ids={"op_a"}, remaining_ids=["op_b"])

            db2 = StudioDB(db_path)
            j2 = Journal(db2)
            row = j2.lookup("s1", "p1", run_id)
            rec = json.loads(row["response"])
            recoveries = rec["operationReceipt"]["recoveries"]
            by_id = {r["operationId"]: r for r in recoveries}
            self.assertFalse(by_id["op_a"]["undoable"])
            self.assertTrue(by_id["op_a"]["undone"])
            self.assertEqual(by_id["op_a"]["status"], "undone")
            self.assertTrue(by_id["op_b"]["undoable"])
            self.assertFalse(by_id["op_b"]["undone"])


if __name__ == "__main__":
    unittest.main()
