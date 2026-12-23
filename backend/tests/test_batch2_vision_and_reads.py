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

        # P1-02: visual unseen replies must NOT mark visualReviewed=True
        self.assertTrue(runtime_loop._indicates_visual_unseen("我没有看到图片，请重新发送"))
        self.assertTrue(runtime_loop._indicates_visual_unseen("看不见图片，无法判断"))
        self.assertFalse(runtime_loop._indicates_visual_unseen("画面中两棵松树间距合理，光照自然。"))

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


if __name__ == "__main__":
    unittest.main()
