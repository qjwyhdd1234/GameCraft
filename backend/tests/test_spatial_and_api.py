"""Comprehensive unit and API tests for GameCraft spatial grounding & dual-engine backend."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import math
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from PIL import Image, ImageDraw

from gas.agent.knowledge import build_experience_injection, detect_project_engine, read_knowledge_bundle
from gas.agent.models import (
    GeminiAPIAdapter,
    extract_responses_output,
    parse_openai_responses_body,
)
from gas.agent.orchestrator import build_spatial_context_prompt
from gas.app import create_app, get_local_auth_token
from gas.config import ConfigStore
from gas.db import StudioDB
from gas.engines.cc_switch import discover_cc_switch_providers
from gas.engines.spatial_3d import inspect_glb_hierarchy
from gas.engines.spatial_studio import (
    AUDIT_SCENE_LUAU,
    build_smart_camera_luau,
    project_world_to_uv,
    ray_from_camera_uv,
    render_pick_visuals,
    sample_rays_for_pick,
)
from gas.engines.visual_parser import (
    classify_visual_asset,
    extract_palette_summary,
    fallback_local_regions,
    segment_object_at_point,
)


def _make_sample_png_bytes(w: int = 320, h: int = 180) -> bytes:
    img = Image.new("RGB", (w, h), (38, 92, 110))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_minimal_glb(path: Path) -> Path:
    doc = {
        "asset": {"version": "2.0"},
        "materials": [{"name": "DreamTealMat"}],
        "accessors": [
            {"componentType": 5126, "count": 3, "type": "VEC3", "min": [-1.0, 0.0, -0.5], "max": [1.0, 2.5, 0.5]},
            {"componentType": 5123, "count": 3, "type": "SCALAR"},
        ],
        "meshes": [
            {"name": "RoofMesh", "primitives": [{"attributes": {"POSITION": 0}, "indices": 1, "material": 0}]}
        ],
        "nodes": [{"name": "Windmill_Roof", "mesh": 0, "translation": [0, 3, 0]}],
    }
    raw_json = json.dumps(doc).encode("utf-8")
    pad = (4 - (len(raw_json) % 4)) % 4
    raw_json += b" " * pad
    total = 12 + 8 + len(raw_json)
    header = struct.pack("<4sII", b"glTF", 2, total)
    chunk = struct.pack("<I4s", len(raw_json), b"JSON") + raw_json
    path.write_bytes(header + chunk)
    return path


class MockStudioBridge:
    def __init__(self, sample_png: bytes):
        self.sample_png = sample_png
        self.executed_scripts: list[str] = []

    async def list_studios(self, poll_attempts: int = 2, poll_delay: float = 0.1, *, use_cache_ttl: float = 0.0):
        return [{"id": "studio-test-1", "name": "place1.rbxl", "file": "place1.rbxl", "mode": "Edit"}]

    async def execute_luau(
        self,
        script: str,
        studio_id: str | None = None,
        timeout: float = 25.0,
        *,
        datamodel_type: str = "Edit",
        capture_warnings: bool = False,
    ):
        self.executed_scripts.append(script)
        if '"op": "bind"' in script or '"op":"bind"' in script:
            return {"ok": True, "identity": {"placeId": 0, "file": "place1.rbxl"}, "selection": []}
        if "__GAS_ISOLATE_STAGE__" in script and "cleaned = true" in script:
            return {"ok": True, "cleaned": True}
        if "__GAS_ISOLATE_STAGE__" in script and "TurntableDisc" in script:
            return {
                "ok": True,
                "targetName": "S3_Summit_WindmillLookoutTower",
                "targetFullName": "Workspace.SRDecoKit_v1.S3_Summit_WindmillLookoutTower",
                "className": "Model",
                "sizeStuds": [12.0, 18.0, 12.0],
                "partCount": 2,
                "meshPartCount": 1,
                "materials": ["WoodPlanks", "SmoothPlastic"],
                "partSummaries": [
                    {
                        "name": "RoofPlanks",
                        "fullName": "Workspace.SRDecoKit_v1.S3_Summit_WindmillLookoutTower.RoofPlanks",
                        "className": "MeshPart",
                        "size": [8.0, 3.0, 8.0],
                        "material": "WoodPlanks",
                        "color": "#C25B44",
                    },
                    {
                        "name": "TowerBase",
                        "fullName": "Workspace.SRDecoKit_v1.S3_Summit_WindmillLookoutTower.TowerBase",
                        "className": "Part",
                        "size": [10.0, 12.0, 10.0],
                        "material": "SmoothPlastic",
                        "color": "#EDE4D4",
                    },
                ],
                "center": [0.0, 8009.05, 0.0],
                "radius": 11.8,
                "savedCamera": {
                    "pos": [10.0, 20.0, 30.0],
                    "right": [1.0, 0.0, 0.0],
                    "up": [0.0, 1.0, 0.0],
                    "look": [0.0, 0.0, -1.0],
                    "fov": 70.0,
                },
            }
        if "__TARGET_CLONE__" in script and "projectPart" in script:
            return {
                "ok": True,
                "camera": {
                    "pos": [15.0, 8014.0, 20.0],
                    "right": [1.0, 0.0, 0.0],
                    "up": [0.0, 1.0, 0.0],
                    "look": [0.0, 0.0, -1.0],
                    "fov": 42.0,
                    "viewportWidth": 1280,
                    "viewportHeight": 720,
                },
                "objects": [
                    {
                        "name": "RoofPlanks",
                        "fullName": "Workspace.SRDecoKit_v1.S3_Summit_WindmillLookoutTower.RoofPlanks",
                        "realFullName": "Workspace.SRDecoKit_v1.S3_Summit_WindmillLookoutTower.RoofPlanks",
                        "className": "MeshPart",
                        "material": "WoodPlanks",
                        "worldPos": [0.0, 8014.0, 0.0],
                        "worldSize": [8.0, 3.0, 8.0],
                        "box": [0.34, 0.22, 0.66, 0.44],
                        "partHulls": [[[0.5, 0.22], [0.66, 0.44], [0.34, 0.44]]],
                        "depth": 22.0,
                    },
                    {
                        "name": "TowerBase",
                        "fullName": "Workspace.SRDecoKit_v1.S3_Summit_WindmillLookoutTower.TowerBase",
                        "realFullName": "Workspace.SRDecoKit_v1.S3_Summit_WindmillLookoutTower.TowerBase",
                        "className": "Part",
                        "material": "SmoothPlastic",
                        "worldPos": [0.0, 8006.0, 0.0],
                        "worldSize": [10.0, 12.0, 10.0],
                        "box": [0.38, 0.44, 0.62, 0.78],
                        "partHulls": [[[0.38, 0.44], [0.62, 0.44], [0.62, 0.78], [0.38, 0.78]]],
                        "depth": 23.0,
                    },
                ],
            }
        if "CurrentCamera" in script and "WorldToViewportPoint" in script:
            return {
                "ok": True,
                "camera": {
                    "pos": [10.0, 20.0, 30.0],
                    "right": [1.0, 0.0, 0.0],
                    "up": [0.0, 1.0, 0.0],
                    "look": [0.0, 0.0, -1.0],
                    "fov": 70.0,
                    "viewportWidth": 1280,
                    "viewportHeight": 720,
                },
                "objects": [
                    {
                        "name": "S3_Summit_WindmillLookoutTower",
                        "fullName": "Workspace.SRDecoKit_v1.S3_Summit_WindmillLookoutTower",
                        "className": "Model",
                        "worldPos": [10.0, 20.0, 5.0],
                        "worldSize": [12.0, 18.0, 12.0],
                        "childCount": 6,
                        "box": [0.35, 0.2, 0.65, 0.8],
                        "depth": 25.0,
                    }
                ],
                "terrainPresent": True,
            }
        if "workspace:Raycast" in script:
            return {
                "ok": True,
                "hitCount": 1,
                "primary": {
                    "tag": "center",
                    "u": 0.5,
                    "v": 0.5,
                    "worldPosition": [10.0, 22.5, 5.2],
                    "normal": [0.0, 1.0, 0.0],
                    "distance": 24.8,
                    "material": "WoodPlanks",
                    "hitInstance": {
                        "name": "RoofPlanks",
                        "fullName": "Workspace.SRDecoKit_v1.S3_Summit_WindmillLookoutTower.RoofPlanks",
                        "className": "MeshPart",
                    },
                    "ownerModel": {
                        "name": "S3_Summit_WindmillLookoutTower",
                        "fullName": "Workspace.SRDecoKit_v1.S3_Summit_WindmillLookoutTower",
                        "className": "Model",
                        "worldPos": [10.0, 20.0, 5.0],
                        "worldSize": [12.0, 18.0, 12.0],
                    },
                },
                "uniqueTargets": [
                    {
                        "name": "S3_Summit_WindmillLookoutTower",
                        "fullName": "Workspace.SRDecoKit_v1.S3_Summit_WindmillLookoutTower",
                        "className": "Model",
                        "hitCount": 1,
                    }
                ],
                "containedParts": [
                    {
                        "name": "RoofPlanks",
                        "fullName": "Workspace.SRDecoKit_v1.S3_Summit_WindmillLookoutTower.RoofPlanks",
                        "className": "MeshPart",
                        "position": [10.0, 22.5, 5.2],
                        "size": [8.0, 3.0, 8.0],
                        "material": "WoodPlanks",
                        "color": "#C25B44",
                    },
                    {
                        "name": "TowerBase",
                        "fullName": "Workspace.SRDecoKit_v1.S3_Summit_WindmillLookoutTower.TowerBase",
                        "className": "Part",
                        "position": [10.0, 14.0, 5.0],
                        "size": [10.0, 12.0, 10.0],
                        "material": "SmoothPlastic",
                        "color": "#EDE4D4",
                    },
                ],
                "nearbyObjects": [
                    {
                        "name": "PBR_AlpinePine_1",
                        "fullName": "Workspace.ArchipelagoWhitebox_v2.PBR_AlpinePine_1",
                        "className": "Model",
                        "worldPos": [18.0, 14.0, 7.0],
                        "distanceFromHit": 8.5,
                    }
                ],
            }
        return "OK"

    async def capture_image(self, save_to: Path, studio_id: str | None = None) -> Path:
        save_to.parent.mkdir(parents=True, exist_ok=True)
        save_to.write_bytes(self.sample_png)
        return save_to

    async def close(self) -> None:
        return None


class SpatialAndApiTests(unittest.TestCase):
    def test_ray_and_projection_roundtrip_arbitrary_rotated_camera(self):
        # Construct an arbitrary orthonormal camera basis (yaw + pitch)
        yaw, pitch = math.radians(37.0), math.radians(-22.0)
        look = (
            math.sin(yaw) * math.cos(pitch),
            math.sin(pitch),
            -math.cos(yaw) * math.cos(pitch),
        )
        world_up = (0.0, 1.0, 0.0)
        # right = normalize(cross(look, world_up))
        rx = look[1] * world_up[2] - look[2] * world_up[1]
        ry = look[2] * world_up[0] - look[0] * world_up[2]
        rz = look[0] * world_up[1] - look[1] * world_up[0]
        rlen = math.sqrt(rx * rx + ry * ry + rz * rz)
        right = (rx / rlen, ry / rlen, rz / rlen)
        # up = cross(right, look)
        up = (
            right[1] * look[2] - right[2] * look[1],
            right[2] * look[0] - right[0] * look[2],
            right[0] * look[1] - right[1] * look[0],
        )
        cam = {
            "pos": [123.4, 56.7, -89.1],
            "right": list(right),
            "up": list(up),
            "look": list(look),
            "fov": 65.0,
            "viewportWidth": 1920,
            "viewportHeight": 1080,
        }
        for u, v in [(0.5, 0.5), (0.12, 0.83), (0.91, 0.17), (0.33, 0.44)]:
            origin, direction = ray_from_camera_uv(cam, u, v)
            hit_pt = [origin[i] + direction[i] * 42.5 for i in range(3)]
            proj = project_world_to_uv(cam, hit_pt)
            self.assertIsNotNone(proj)
            assert proj is not None
            self.assertLess(abs(proj[0] - u), 1e-4)
            self.assertLess(abs(proj[1] - v), 1e-4)

    def test_sample_rays_box_and_pillow_crop_and_glb_inspect(self):
        cam = {
            "pos": [0, 5, 10],
            "right": [1, 0, 0],
            "up": [0, 1, 0],
            "look": [0, 0, -1],
            "fov": 70,
            "viewportWidth": 1280,
            "viewportHeight": 720,
        }
        rays = sample_rays_for_pick(cam, 0.5, 0.5, [0.3, 0.2, 0.7, 0.8])
        self.assertEqual(len(rays), 9)
        self.assertEqual(rays[0]["tag"], "center")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            src = tmp_p / "shot.png"
            src.write_bytes(_make_sample_png_bytes(640, 360))
            ann, crop = render_pick_visuals(src, 0.5, 0.5, [0.4, 0.3, 0.6, 0.7], tmp_p / "out")
            self.assertTrue(ann.is_file())
            self.assertTrue(crop.is_file())

            glb = _make_minimal_glb(tmp_p / "windmill.glb")
            info = inspect_glb_hierarchy(glb)
            self.assertEqual(info["partCount"], 1)
            self.assertEqual(info["parts"][0]["name"], "Windmill_Roof")
            self.assertEqual(info["parts"][0]["materials"], ["DreamTealMat"])
            self.assertEqual(info["parts"][0]["localSize"], [2.0, 2.5, 1.0])

    def test_full_api_capture_pick_3d_and_gemini_key_failover(self):
        async def _run():
            with tempfile.TemporaryDirectory() as tmp:
                tmp_p = Path(tmp)
                proj_dir = tmp_p / "demo_game"
                (proj_dir / "assets").mkdir(parents=True)
                _make_minimal_glb(proj_dir / "assets" / "tower.glb")

                cfg_store = ConfigStore(tmp_p / "config.json")
                cfg_store.save(
                    {
                        "activeProjectId": "demo_game",
                        "projects": [{"id": "demo_game", "name": "demo_game", "root": str(proj_dir), "kind": "roblox"}],
                        "engine": {
                            "provider": "gemini_api",
                            "model": "gemini-2.5-pro",
                            "geminiModel": "gemini-2.5-pro",
                            "geminiApiKeys": ["key-exhausted", "key-good"],
                            "autoCaptureAfterEdit": True,
                            "autoDecomposeSnapshot": False,
                        },
                    }
                )
                db = StudioDB(tmp_p / "studio.sqlite3")
                sample_png = _make_sample_png_bytes()
                bridge = MockStudioBridge(sample_png)
                app = create_app(config_store=cfg_store, db=db, studio_bridge=bridge, frontend_dist=tmp_p / "no_dist")

                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1", headers={"X-GameCraft-Token": get_local_auth_token()}) as client:
                    # 1. Capture live Studio spatial snapshot
                    r_cap = await client.post("/api/snapshots/capture-studio", json={"project_id": "demo_game"})
                    self.assertEqual(r_cap.status_code, 200, r_cap.text)
                    snap = r_cap.json()["snapshot"]
                    self.assertEqual(len(snap["regions"]), 1)
                    self.assertEqual(snap["regions"][0]["label"], "S3_Summit_WindmillLookoutTower")

                    # 2. Ground pixel click on snapshot -> exact 3D coord + child parts tree
                    r_pick = await client.post(f"/api/snapshots/{snap['id']}/pick", json={"u": 0.5, "v": 0.5})
                    self.assertEqual(r_pick.status_code, 200, r_pick.text)
                    pick = r_pick.json()["pick"]
                    self.assertEqual(pick["anchor"]["primary"]["worldPosition"], [10.0, 22.5, 5.2])
                    self.assertEqual(len(pick["anchor"]["containedParts"]), 2)
                    self.assertTrue(pick["cropUrl"].startswith("/api/snapshots/file/"))

                    # Verify prompt context builder includes narrowed child part & images
                    prompt_txt, imgs = build_spatial_context_prompt(
                        "把屋顶改矮一点",
                        [db.get_pick(pick["id"])],  # type: ignore[list-item]
                        focused_part_paths=["Workspace.SRDecoKit_v1.S3_Summit_WindmillLookoutTower.RoofPlanks"],
                    )
                    self.assertIn("RoofPlanks", prompt_txt)
                    self.assertIn("10.0", prompt_txt)
                    self.assertEqual(len(imgs), 2)

                    # 3. 3D Model pick API
                    b64 = "data:image/png;base64," + base64.b64encode(sample_png).decode("ascii")
                    r_m3d = await client.post(
                        "/api/models/pick",
                        json={
                            "project_id": "demo_game",
                            "model_rel_path": "assets/tower.glb",
                            "screenshot_data_url": b64,
                            "u": 0.48,
                            "v": 0.41,
                            "hit_mesh_name": "Windmill_Roof",
                            "local_point": [0.1, 2.1, -0.2],
                            "all_parts": [{"name": "Windmill_Roof", "material": "DreamTealMat"}],
                        },
                    )
                    self.assertEqual(r_m3d.status_code, 200, r_m3d.text)
                    self.assertEqual(r_m3d.json()["pick"]["anchor"]["hitMesh"]["name"], "Windmill_Roof")

                    # 4. Create session and verify Gemini multi-key failover + auto post-edit snapshot
                    s_res = await client.post("/api/sessions", json={"project_id": "demo_game"})
                    sid = s_res.json()["id"]

                    call_keys: list[str] = []
                    orig_post = httpx.AsyncClient.post

                    async def fake_post(self_client, url, *args, **kwargs):
                        if "generativelanguage.googleapis.com" not in str(url):
                            return await orig_post(self_client, url, *args, **kwargs)
                        key = (kwargs.get("params") or {}).get("key", "")
                        call_keys.append(key)
                        if key == "key-exhausted":
                            return httpx.Response(429, text='{"error": "RESOURCE_EXHAUSTED"}')
                        return httpx.Response(
                            200,
                            json={
                                "candidates": [
                                    {
                                        "content": {
                                            "role": "model",
                                            "parts": [
                                                {
                                                    "text": json.dumps(
                                                        {
                                                            "kind": "finish",
                                                            "message": "已按坐标 [10.0, 22.5, 5.2] 压低 RoofPlanks。",
                                                        },
                                                        ensure_ascii=False,
                                                    )
                                                }
                                            ],
                                        }
                                    }
                                ]
                            },
                        )

                    with patch.object(httpx.AsyncClient, "post", new=fake_post):
                        r_turn = await client.post(
                            "/api/chat/turn",
                            json={
                                "session_id": sid,
                                "message": "压低屋顶 2 stud",
                                "pick_ids": [pick["id"]],
                                "focused_part_paths": ["Workspace.SRDecoKit_v1.S3_Summit_WindmillLookoutTower.RoofPlanks"],
                            },
                        )
                    self.assertEqual(r_turn.status_code, 200, r_turn.text)
                    body = r_turn.json()
                    self.assertTrue(body["ok"], body)
                    self.assertEqual(call_keys, ["key-exhausted", "key-good"])
                    self.assertIn("RoofPlanks", body["assistantMessage"]["content"])
                    # Current runtime returns no fabricated post-edit snapshot when no mutation occurred
                    self.assertFalse(body["mutated"])
                    self.assertIsNone(body["snapshot"])

        asyncio.run(_run())

    def test_classifier_auto_decompose_and_map_director_workflow(self):
        # 1. Verify smart content classification matches user policy
        self.assertEqual(classify_visual_asset("docs/proof/sector2_meadow_map.jpg")["autoDecompose"], True)
        self.assertEqual(classify_visual_asset("docs/proof/sector2_meadow_map.jpg")["kind"], "terrain_map")
        self.assertEqual(classify_visual_asset("assets/00_chef_pot/cauldron_preview.png")["kind"], "modeling")
        self.assertEqual(classify_visual_asset("assets/00_chef_pot/cauldron_preview.png")["autoDecompose"], True)
        self.assertEqual(classify_visual_asset("docs/design/homestead-concept-v2.png")["kind"], "concept_art")
        self.assertEqual(classify_visual_asset("docs/design/homestead-concept-v2.png")["autoDecompose"], True)
        self.assertEqual(classify_visual_asset("docs/design/clay-01-hud-mobile-live.jpg")["kind"], "ui_hud")
        self.assertEqual(classify_visual_asset("docs/design/clay-01-hud-mobile-live.jpg")["autoDecompose"], False)
        self.assertEqual(classify_visual_asset("assets/exported/tree/tree_normal.png")["autoDecompose"], False)

        # 2. Verify smart camera anti-occlusion Luau & audit Luau
        for preset in ("hero_34", "eye_level", "overview_45", "closeup"):
            luau = build_smart_camera_luau(preset, "Workspace.Windmill")
            self.assertIn("CurrentCamera", luau)
            self.assertIn("Raycast", luau)
        self.assertIn("floatingModels", AUDIT_SCENE_LUAU)
        self.assertIn("primitiveGreyBlockCount", AUDIT_SCENE_LUAU)

        # 3. End-to-end API test for open-asset caching, map-director reference, camera lock, compare-sheet
        async def _run():
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                proj_dir = root / "demo_game"
                (proj_dir / "docs" / "design").mkdir(parents=True)
                (proj_dir / "docs" / "proof").mkdir(parents=True)
                concept_img = proj_dir / "docs" / "design" / "island_concept_v1.png"
                hud_img = proj_dir / "docs" / "design" / "clay-01-hud-pc-live.png"
                concept_img.write_bytes(_make_sample_png_bytes(480, 270))
                hud_img.write_bytes(_make_sample_png_bytes(320, 180))

                pal = extract_palette_summary(concept_img)
                self.assertTrue(len(pal["dominantColors"]) >= 1)
                regs = fallback_local_regions(concept_img, "concept_art")
                self.assertTrue(len(regs) >= 2)

                cfg = ConfigStore(root / "config.json")
                cfg.add_project(str(proj_dir), "demo_game", "roblox")
                db = StudioDB(root / "studio.db")
                bridge = MockStudioBridge(_make_sample_png_bytes())
                app = create_app(config_store=cfg, db=db, studio_bridge=bridge, frontend_dist=root / "no_dist")

                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    # Open concept art -> autoDecompose=True, reused on second open
                    r1 = await client.post(
                        "/api/snapshots/open-asset",
                        json={"project_id": "demo_game", "rel_path": "docs/design/island_concept_v1.png", "title": "island_concept_v1.png"},
                    )
                    self.assertEqual(r1.status_code, 200, r1.text)
                    self.assertTrue(r1.json()["needsAutoDecompose"])
                    snap_id = r1.json()["snapshot"]["id"]

                    r2 = await client.post(
                        "/api/snapshots/open-asset",
                        json={"project_id": "demo_game", "rel_path": "docs/design/island_concept_v1.png", "title": "island_concept_v1.png"},
                    )
                    self.assertEqual(r2.json()["snapshot"]["id"], snap_id)

                    # Open UI mockup -> autoDecompose=False
                    r_ui = await client.post(
                        "/api/snapshots/open-asset",
                        json={"project_id": "demo_game", "rel_path": "docs/design/clay-01-hud-pc-live.png", "title": "hud"},
                    )
                    self.assertEqual(r_ui.status_code, 200)
                    self.assertFalse(r_ui.json()["needsAutoDecompose"])

                    # Set target concept reference + palette extraction
                    r_ref = await client.post(
                        "/api/map-director/reference",
                        json={"project_id": "demo_game", "rel_path": "docs/design/island_concept_v1.png", "title": "主岛目标效果图"},
                    )
                    self.assertEqual(r_ref.status_code, 200, r_ref.text)
                    self.assertEqual(r_ref.json()["director"]["referenceTitle"], "主岛目标效果图")
                    self.assertTrue(len(r_ref.json()["director"]["referencePalette"]["dominantColors"]) >= 1)

                    # Lock reference camera from live Studio
                    r_cam = await client.post(
                        "/api/map-director/lock-camera",
                        json={"project_id": "demo_game", "snapshot_id": ""},
                    )
                    self.assertEqual(r_cam.status_code, 200, r_cam.text)
                    self.assertIsNotNone(r_cam.json()["director"]["referenceCamera"])

                    # Generate side-by-side comparison sheet
                    r_cmp = await client.post(
                        "/api/map-director/compare-sheet",
                        json={"project_id": "demo_game", "snapshot_id": snap_id},
                    )
                    self.assertEqual(r_cmp.status_code, 200, r_cmp.text)
                    self.assertTrue(Path(r_cmp.json()["snapshot"]["image_path"]).exists())

                    # Isolate-render selected Studio model (4 views + 4-view sheet + guaranteed cleanup + real sub-part pick)
                    r_iso = await client.post(
                        "/api/studio/isolate-render",
                        json={
                            "project_id": "demo_game",
                            "target_path": "Workspace.SRDecoKit_v1.S3_Summit_WindmillLookoutTower",
                            "source_snapshot_id": snap_id,
                        },
                    )
                    self.assertEqual(r_iso.status_code, 200, r_iso.text)
                    iso_body = r_iso.json()
                    self.assertEqual(iso_body["isolation"]["targetName"], "S3_Summit_WindmillLookoutTower")
                    self.assertEqual(len(iso_body["views"]), 4)
                    self.assertTrue(Path(iso_body["sheet"]["image_path"]).is_file())
                    self.assertTrue(any("cleaned = true" in s for s in bridge.executed_scripts))

                    # Click RoofPlanks inside isolated front_34 view -> maps back to REAL Workspace path with contour!
                    front_view_id = iso_body["views"][0]["id"]
                    r_pick_iso = await client.post(
                        f"/api/snapshots/{front_view_id}/pick",
                        json={"u": 0.5, "v": 0.34},
                    )
                    self.assertEqual(r_pick_iso.status_code, 200, r_pick_iso.text)
                    p_anc = r_pick_iso.json()["pick"]["anchor"]
                    self.assertEqual(
                        p_anc["primary"]["hitInstance"]["fullName"],
                        "Workspace.SRDecoKit_v1.S3_Summit_WindmillLookoutTower.RoofPlanks",
                    )
                    self.assertEqual(
                        p_anc["isolatedFrom"],
                        "Workspace.SRDecoKit_v1.S3_Summit_WindmillLookoutTower",
                    )

        asyncio.run(_run())

    def test_pixel_hugging_contours_not_boxes(self):
        """Verify OpenCV contour extraction hugs organic non-rectangular shapes tightly."""
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "windmill_render.png"
            im = Image.new("RGB", (400, 300), (26, 31, 43))
            dr = ImageDraw.Draw(im)
            # Draw an organic triangle roof + circular crown + body (non-rectangular!)
            dr.polygon([(200, 45), (275, 130), (125, 130)], fill=(198, 92, 68))
            dr.rectangle([155, 130, 245, 250], fill=(232, 224, 208))
            dr.ellipse([110, 175, 175, 255], fill=(64, 170, 140))
            im.save(p)

            regs = fallback_local_regions(p, content_kind="modeling")
            self.assertTrue(len(regs) >= 2)
            any_non_rect = False
            for r in regs:
                self.assertTrue(r.get("contourFitted"))
                self.assertTrue(isinstance(r.get("polygons"), list) and len(r["polygons"]) >= 1)
                poly = r["polygons"][0]
                self.assertTrue(len(poly) >= 3)
                if len(poly) != 4:
                    any_non_rect = True
            self.assertTrue(any_non_rect, "Expected non-rectangular contour shapes (triangle/ellipse)")

            sil = segment_object_at_point(p, 0.5, 0.35)
            self.assertTrue(len(sil["polygons"]) >= 1 and len(sil["polygons"][0]) >= 3)

    def test_cc_switch_auto_sync_and_responses_sse_parser(self):
        """Verify CC Switch SQLite auto-discovery, deduplication, masking, and Responses API SSE parsing."""
        import sqlite3

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cc_db = root / "cc-switch.db"
            conn = sqlite3.connect(str(cc_db))
            conn.execute(
                "CREATE TABLE providers (id TEXT, app_type TEXT, name TEXT, settings_config TEXT, meta TEXT, is_current INTEGER, sort_index INTEGER, created_at INTEGER)"
            )
            # 1. Active codex openai_responses relay without /v1 suffix
            conn.execute(
                "INSERT INTO providers VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "p1",
                    "codex",
                    "tokenfree",
                    json.dumps(
                        {
                            "auth": {"OPENAI_API_KEY": "sk-test-resp-key-123456"},
                            "config": 'model = "gpt-6.2-sol"\n[model_providers.custom]\nwire_api = "responses"\nbase_url = "https://api.tokenfree.dev"\n',
                            "modelCatalog": {"models": [{"model": "gpt-6.2-sol"}, {"model": "gpt-6.3-astra"}]},
                        }
                    ),
                    json.dumps({"apiFormat": "openai_responses"}),
                    1,
                    0,
                    100,
                ),
            )
            # 2. Duplicate Claude + Claude Desktop sharing same key -> should deduplicate into 1 entry
            for app_t in ("claude", "claude-desktop"):
                conn.execute(
                    "INSERT INTO providers VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        f"p_{app_t}",
                        app_t,
                        "code",
                        json.dumps(
                            {
                                "env": {
                                    "ANTHROPIC_AUTH_TOKEN": "sk-test-claude-key-999999",
                                    "ANTHROPIC_BASE_URL": "https://code28.ccwu.cc/v1",
                                    "ANTHROPIC_DEFAULT_OPUS_MODEL": "claude-opus-5-5[1M]",
                                }
                            }
                        ),
                        json.dumps({"apiFormat": "anthropic"}),
                        0,
                        1,
                        90,
                    ),
                )
            # 3. Official placeholder without key -> should be skipped
            conn.execute(
                "INSERT INTO providers VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                ("p_off", "claude", "Claude Official", "{}", "{}", 0, 2, 80),
            )
            conn.commit()
            conn.close()

            discovered = discover_cc_switch_providers(str(cc_db), include_secrets=False)
            self.assertEqual(len(discovered), 2)
            self.assertEqual(discovered[0]["protocol"], "openai_responses")
            self.assertEqual(discovered[0]["baseUrl"], "https://api.tokenfree.dev/v1")
            self.assertEqual(discovered[0]["apiKey"], "")  # masked when include_secrets=False
            self.assertTrue(discovered[0]["isCurrent"])
            self.assertEqual(discovered[1]["protocol"], "anthropic")
            self.assertEqual(discovered[1]["models"], ["claude-opus-5-5"])  # [1M] cleaned

            # Verify SSE /v1/responses parsing requires explicit terminal completion event
            sse_truncated = (
                'event: response.output_text.delta\n'
                'data: {"type":"response.output_text.delta","delta":"你好，"}\n\n'
                'event: response.output_text.delta\n'
                'data: {"type":"response.output_text.delta","delta":"GameCraft！"}\n\n'
                'data: [DONE]\n'
            )
            trunc_resp = httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse_truncated.encode("utf-8"))
            with self.assertRaisesRegex(RuntimeError, "缺少完成事件"):
                parse_openai_responses_body(trunc_resp)

            completed_event = {
                "type": "response.completed",
                "response": {
                    "id": "resp_ok_1",
                    "status": "completed",
                    "output": [
                        {
                            "type": "message",
                            "role": "assistant",
                            "content": [{"type": "output_text", "text": "你好，GameCraft！"}],
                        }
                    ],
                },
            }
            sse_raw = (
                'event: response.output_text.delta\n'
                'data: {"type":"response.output_text.delta","delta":"你好，"}\n\n'
                'event: response.output_text.delta\n'
                'data: {"type":"response.output_text.delta","delta":"GameCraft！"}\n\n'
                f'event: response.completed\ndata: {json.dumps(completed_event, ensure_ascii=False)}\n\n'
                'data: [DONE]\n'
            )
            fake_resp = httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse_raw.encode("utf-8"))
            parsed = parse_openai_responses_body(fake_resp)
            text, calls, _ = extract_responses_output(parsed)
            self.assertEqual(text, "你好，GameCraft！")
            self.assertEqual(calls, [])

            # Verify /api/cc-switch/status, /api/models/catalog, and /api/cc-switch/import
            async def _run():
                proj_dir = root / "demo_game"
                proj_dir.mkdir()
                cfg = ConfigStore(root / "config.json")
                cfg.add_project(str(proj_dir), "demo_game", "roblox")
                cfg.update({"engine": {"autoSyncCcSwitch": True, "ccSwitchDbPath": str(cc_db)}})
                db = StudioDB(root / "studio.sqlite3")
                app = create_app(config_store=cfg, db=db, frontend_dist=root / "no_dist")
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1", headers={"X-GameCraft-Token": get_local_auth_token()}) as client:
                    r_st = await client.get("/api/cc-switch/status")
                    self.assertEqual(r_st.status_code, 200)
                    self.assertEqual(r_st.json()["count"], 2)
                    self.assertEqual(r_st.json()["providers"][0]["apiKey"], "")

                    r_cat = await client.get("/api/models/catalog")
                    self.assertEqual(r_cat.status_code, 200)
                    cc_grps = [g for g in r_cat.json()["groups"] if g["provider"].startswith("ccswitch:")]
                    self.assertEqual(len(cc_grps), 2)

                    r_imp = await client.post("/api/cc-switch/import")
                    self.assertEqual(r_imp.status_code, 200)
                    self.assertEqual(r_imp.json()["imported"], 2)

            asyncio.run(_run())

    def test_permanent_experience_injection_and_knowledge_api(self):
        """Verify universal cross-game modeling + map-making experience, engine detection & topic routing."""
        kb = read_knowledge_bundle()
        # Universal 3D modeling & map rules (no single-game lock-in)
        self.assertIn("Cloth Sim", kb["modelingExperience"])
        self.assertIn("Texel Density", kb["modelingExperience"])
        self.assertIn("OpenGL", kb["modelingExperience"])
        self.assertIn("DirectX", kb["modelingExperience"])
        self.assertNotIn("史莱姆", kb["modelingExperience"])
        self.assertNotIn("梦幻蓝绿", kb["mapExperience"])
        self.assertIn("Leading Lines", kb["mapExperience"])
        self.assertIn("Raycast", kb["mapExperience"])

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proj = root / "game_demo"
            (proj / "docs" / "design").mkdir(parents=True)
            (proj / "docs" / "design" / ".genex-builds.json").write_text(
                json.dumps({"summary": "已完成核心 UI 阶段", "steps": [{"title": "地形精修", "status": "in_progress"}]}),
                encoding="utf-8",
            )
            # Engine auto-detection across engines
            godot_proj = root / "godot_demo"
            godot_proj.mkdir()
            (godot_proj / "project.godot").write_text("config_version=5", encoding="utf-8")
            self.assertEqual(detect_project_engine(godot_proj), "godot")

            # Modeling turn injects modeling rules, skips bloated map rules
            inj_model = build_experience_injection(proj, "用 Blender 重做角色布料和 UV 贴图", is_cli_provider=False, legacy_keyword_routing=True)
            self.assertIn("Texel Density", inj_model)
            self.assertIn("已完成核心 UI 阶段", inj_model)
            self.assertNotIn("通用 3D 地图与关卡制作实战经验库", inj_model)

            # Map turn injects map rules, skips cloth/rigging rules
            inj_map = build_experience_injection(proj, "按效果图优化场景光影、地形动线和植被分层", is_cli_provider=False, legacy_keyword_routing=True)
            self.assertIn("Leading Lines", inj_map)
            self.assertNotIn("通用 3D 建模实战经验库", inj_map)

            # Pure code/UI bugfix stays lean (does not inject full 3D cloth/terrain playbooks)
            inj_ui = build_experience_injection(proj, "修复背包界面按钮点击报错的脚本 bug", project_kind="roblox", is_cli_provider=False, legacy_keyword_routing=True)
            self.assertNotIn("通用 3D 建模实战经验库", inj_ui)
            self.assertNotIn("通用 3D 地图与关卡制作实战经验库", inj_ui)

            async def _run_api():
                cfg = ConfigStore(root / "config.json")
                cfg.add_project(str(proj), "game_demo", "roblox")
                db = StudioDB(root / "studio.sqlite3")
                app = create_app(config_store=cfg, db=db, frontend_dist=root / "no_dist")
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1", headers={"X-GameCraft-Token": get_local_auth_token()}) as client:
                    r_get = await client.get("/api/knowledge")
                    self.assertEqual(r_get.status_code, 200)
                    body = r_get.json()
                    self.assertTrue(body["ok"])
                    self.assertIn("Weighted Normal", body["modelingExperience"])
                    self.assertIn("studio_verify_gameplay", body["verificationRules"])
                    self.assertIn("studio_capture_motion_preview", body["verificationRules"])
            asyncio.run(_run_api())

    def test_verification_rules_motion_webp_and_gameplay_verify(self):
        """Verify animated WebP + contact sheet generation, Playtest console checking, and cleanup."""
        from PIL import Image, ImageDraw
        from gas.engines.visual_parser import render_motion_strip_and_animated_preview
        from gas.engines.spatial_studio import capture_studio_motion_preview, verify_studio_gameplay

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            frames = []
            for idx in range(6):
                fp = root / f"f_{idx}.png"
                im = Image.new("RGB", (320, 180), (18, 22, 32))
                dr = ImageDraw.Draw(im)
                dr.ellipse([30 + idx * 32, 60, 80 + idx * 32, 110], fill=(90, 220, 180))
                im.save(fp, format="PNG")
                frames.append((f"F{idx + 1}", fp))

            strip_p = root / "out_strip.png"
            anim_p = root / "out_anim.webp"
            render_motion_strip_and_animated_preview(
                frames,
                strip_p,
                anim_p,
                title="TEST MOTION",
                subtitle="6 frames",
                frame_duration_ms=140,
            )
            self.assertTrue(strip_p.is_file() and anim_p.is_file())
            with Image.open(anim_p) as aw:
                self.assertTrue(getattr(aw, "is_animated", False))
                self.assertEqual(getattr(aw, "n_frames", 1), 6)

            class PlaytestMockBridge(MockStudioBridge):
                def __init__(self, console_lines):
                    super().__init__(_make_sample_png_bytes())
                    self.playing = False
                    self.play_calls = []
                    self.console_lines = console_lines

                async def get_studio_state(self, studio_id=None):
                    return {"available_datamodel_types": ["Edit", "Client", "Server"] if self.playing else ["Edit"]}

                async def start_stop_play(self, is_start: bool, studio_id=None):
                    self.play_calls.append(is_start)
                    self.playing = bool(is_start)
                    return {"ok": True}

                async def get_console_output(self, studio_id=None):
                    return {"lines": self.console_lines if self.playing else []}

                async def execute_luau(self, script: str, studio_id=None, timeout: float = 25.0, *, datamodel_type: str = "Edit"):
                    return await super().execute_luau(script, studio_id=studio_id, timeout=timeout)

                async def character_navigation(self, **kwargs):
                    return {"ok": True}

                async def user_keyboard_input(self, actions, **kwargs):
                    return {"ok": True, "count": len(actions)}

            async def _run_verify():
                proj_dir = root / "proj"
                proj_dir.mkdir()
                ok_bridge = PlaytestMockBridge(["[Info] Gameplay initialized"])
                res_ok = await verify_studio_gameplay(
                    ok_bridge,
                    "demo_p",
                    proj_dir,
                    test_goal="采集与背包触发",
                    capture_motion=True,
                    stop_after=True,
                )
                self.assertTrue(res_ok["passed"])
                self.assertEqual(ok_bridge.play_calls, [True, False])
                self.assertTrue((proj_dir / "docs" / "proof" / "latest_playtest_verify.webp").is_file())

                err_bridge = PlaytestMockBridge(["ServerScriptService.Combat:12: attempt to index nil with 'Health'"])
                res_err = await verify_studio_gameplay(
                    err_bridge,
                    "demo_p",
                    proj_dir,
                    test_goal="战斗技能报错检测",
                    capture_motion=False,
                    stop_after=True,
                )
                self.assertFalse(res_err["passed"])
                self.assertEqual(len(res_err["errors"]), 1)
                self.assertEqual(err_bridge.play_calls, [True, False])

                mot_res = await capture_studio_motion_preview(
                    ok_bridge,
                    "demo_p",
                    proj_dir,
                    step_luau="print(phase)",
                    frame_count=4,
                    interval_sec=0.08,
                )
                self.assertEqual(mot_res["motion"]["frameCount"], 4)
                self.assertTrue(Path(mot_res["anim_payload"]["image_path"]).is_file())

            asyncio.run(_run_verify())

    def test_orca_ports_diff_usage_workers_cli_and_uia(self):
        """Verify line-anchored Git diff, Agy usage parser, WorkerFleet Needs-You loop, gamecraft CLI, and Windows UIA."""
        import subprocess
        from gas.cli import build_parser
        from gas.engines.desktop_uia import WindowsUiaController
        from gas.engines.git_diff import inspect_workspace_git_diff
        from gas.engines.usage_tracker import _parse_agy_usage_output
        from gas.agent.workers import WorkerManager

        # 1. Agy usage parser
        sample_usage = (
            "Gemini Models\tWeekly Limit Remaining\t15%\t2026-12-21T00:19:48Z\n"
            "Claude and GPT models\tFive Hour Limit Remaining\t100%\t\n"
        )
        rows = _parse_agy_usage_output(sample_usage)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["remainingPct"], 15)
        self.assertEqual(rows[0]["status"], "warn")
        self.assertEqual(rows[1]["remainingPct"], 100)

        # 2. gamecraft CLI subcommand parsing
        p = build_parser()
        a1 = p.parse_args(["worker", "spawn", "--role", "modeling", "--prompt", "build tower"])
        self.assertEqual((a1.cmd, a1.worker_cmd, a1.role), ("worker", "spawn", "modeling"))
        a2 = p.parse_args(["desktop", "tree", "--app", "RobloxStudioBeta"])
        self.assertEqual((a2.cmd, a2.desk_cmd, a2.app), ("desktop", "tree", "RobloxStudioBeta"))

        # 3. Git diff (modified + untracked .luau) + WorkerManager Needs-You + /api/diff + /api/workers
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "game_repo"
            repo.mkdir()
            subprocess.run(["git", "init"], cwd=str(repo), check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            subprocess.run(["git", "config", "user.email", "test@local"], cwd=str(repo), check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo), check=True)
            f1 = repo / "main.luau"
            f1.write_text("local speed = 16\nprint(speed)\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, stdout=subprocess.DEVNULL)
            f1.write_text("local speed = 24\nprint(speed)\n", encoding="utf-8")
            (repo / "new_skill.luau").write_text("return { name = 'Dash' }\n", encoding="utf-8")

            diff_res = inspect_workspace_git_diff(repo)
            self.assertTrue(diff_res["isGitRepo"])
            paths = {f["path"] for f in diff_res["files"]}
            self.assertIn("main.luau", paths)
            self.assertIn("new_skill.luau", paths)
            main_diff = next(f for f in diff_res["files"] if f["path"] == "main.luau")
            self.assertEqual(main_diff["additions"], 1)
            self.assertEqual(main_diff["deletions"], 1)

            class FakeOrch:
                def __init__(self, db):
                    self.db = db
                    self.calls = 0

                async def run_turn(self, *, session_id, user_text, **kwargs):
                    self.calls += 1
                    if "触发失败" in user_text and self.calls == 1:
                        msg = self.db.add_message(session_id, "assistant", "模型超时，未完成操作。")
                        return {"ok": False, "status": "blocked", "assistantMessage": msg, "snapshot": None}
                    if self.calls == 1:
                        msg = self.db.add_message(session_id, "assistant", "请告诉我你想选哪一种屋顶材质？")
                        return {"ok": False, "status": "waiting_user", "assistantMessage": msg, "snapshot": None}
                    msg = self.db.add_message(session_id, "assistant", "已按你确认的瓦片材质完成全部导出。")
                    return {"ok": True, "status": "done", "assistantMessage": msg, "snapshot": None}

            async def _run_workers_and_api():
                cfg = ConfigStore(root / "config.json")
                cfg.add_project(str(repo), "game_repo", "roblox")
                db = StudioDB(root / "studio.sqlite3")
                wm = WorkerManager(FakeOrch(db), db, cfg)
                wk = wm.spawn(project_id="game_repo", role="modeling", prompt="做一座风车塔")
                for _ in range(30):
                    await asyncio.sleep(0.05)
                    cur = wm.get_worker(wk["id"])
                    if cur and cur["status"] == "needs_you":
                        break
                cur = wm.get_worker(wk["id"])
                self.assertEqual(cur["status"], "needs_you")
                self.assertIn("屋顶材质", cur["question"])
                self.assertEqual(cur["error"], "")
                wm.reply(wk["id"], "选薄荷釉瓦")
                for _ in range(30):
                    await asyncio.sleep(0.05)
                    cur2 = wm.get_worker(wk["id"])
                    if cur2 and cur2["status"] == "done":
                        break
                cur2 = wm.get_worker(wk["id"])
                self.assertEqual(cur2["status"], "done")

                # Verify failed turn is clearly distinguished from needs_you, and recovers cleanly on reply
                wm_fail = WorkerManager(FakeOrch(db), db, cfg)
                wk_f = wm_fail.spawn(project_id="game_repo", role="modeling", prompt="触发失败的任务")
                for _ in range(30):
                    await asyncio.sleep(0.05)
                    cur_f = wm_fail.get_worker(wk_f["id"])
                    if cur_f and cur_f["status"] == "failed":
                        break
                cur_f = wm_fail.get_worker(wk_f["id"])
                self.assertEqual(cur_f["status"], "failed")
                self.assertEqual(cur_f["question"], "")
                self.assertIn("超时", cur_f["error"])
                wm_fail.reply(wk_f["id"], "重试一次")
                for _ in range(30):
                    await asyncio.sleep(0.05)
                    cur_rec = wm_fail.get_worker(wk_f["id"])
                    if cur_rec and cur_rec["status"] == "done":
                        break
                cur_rec = wm_fail.get_worker(wk_f["id"])
                self.assertEqual(cur_rec["status"], "done")
                self.assertEqual(cur_rec["error"], "")

                # Hook API & Diff API
                app = create_app(config_store=cfg, db=db, frontend_dist=root / "no_dist")
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1", headers={"X-GameCraft-Token": get_local_auth_token()}) as client:
                    rd = await client.get("/api/diff", params={"project_id": "game_repo"})
                    self.assertEqual(rd.status_code, 200)
                    self.assertEqual(rd.json()["totalFiles"], 2)
                    rh = await client.post(
                        "/api/hooks/agent-status",
                        json={"session_id": "s1", "state": "needs_you", "message": "等你确认"},
                    )
                    self.assertEqual(rh.status_code, 200)
                    self.assertEqual(rh.json()["hook"]["state"], "needs_you")

                # Live Windows UIA list_apps check (safe read-only)
                uia = WindowsUiaController()
                try:
                    if os.name == "nt":
                        apps_res = await uia.list_apps()
                        self.assertTrue(apps_res.get("ok"), apps_res)
                        self.assertIsInstance(apps_res.get("apps"), list)
                    else:
                        with self.assertRaisesRegex(RuntimeError, "only supported on Windows"):
                            await uia.list_apps()
                finally:
                    uia.close()

            asyncio.run(_run_workers_and_api())

    def test_delete_snapshot_removes_db_and_only_snapshots_dir_files(self):
        from gas.config import SNAPSHOTS_DIR

        async def _run():
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                repo = root / "proj"
                repo.mkdir()
                cfg = ConfigStore(root / "config.json")
                cfg.add_project(str(repo), "proj", "roblox")
                db = StudioDB(root / "studio.sqlite3")
                app = create_app(config_store=cfg, db=db, frontend_dist=root / "no_dist")

                # 1. File inside SNAPSHOTS_DIR should be deleted from DB & disk
                snap_dir = SNAPSHOTS_DIR / "_unit_test_delete"
                snap_dir.mkdir(parents=True, exist_ok=True)
                img_file = snap_dir / "snap_del_test.png"
                crop_file = snap_dir / "snap_del_crop.png"
                img_file.write_bytes(b"pngdata")
                crop_file.write_bytes(b"cropdata")
                outside_file = root / "keep_me.png"
                outside_file.write_bytes(b"precious")

                try:
                    s1 = db.create_snapshot(
                        snapshot_id="snap_del_1",
                        project_id="proj",
                        source="roblox_studio",
                        title="待删截图",
                        image_path=str(img_file),
                        meta={},
                        regions=[],
                    )
                    db.create_pick(
                        snapshot_id=s1["id"],
                        project_id="proj",
                        kind="roblox_studio",
                        u=0.5,
                        v=0.5,
                        box=None,
                        annotated_path=str(img_file),
                        crop_path=str(crop_file),
                        anchor={},
                    )
                    s2 = db.create_snapshot(
                        snapshot_id="snap_del_outside",
                        project_id="proj",
                        source="render_2d",
                        title="外部路径保护",
                        image_path=str(outside_file),
                        meta={},
                        regions=[],
                    )

                    transport = httpx.ASGITransport(app=app)
                    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1", headers={"X-GameCraft-Token": get_local_auth_token()}) as client:
                        r1 = await client.delete(f"/api/snapshots/{s1['id']}")
                        self.assertEqual(r1.status_code, 200)
                        self.assertTrue(r1.json()["ok"])
                        self.assertEqual(r1.json()["removedFiles"], 2)
                        self.assertFalse(img_file.exists())
                        self.assertFalse(crop_file.exists())
                        self.assertIsNone(db.get_snapshot(s1["id"]))
                        self.assertEqual(db.list_picks(s1["id"]), [])

                        # Second delete returns 404
                        r404 = await client.delete(f"/api/snapshots/{s1['id']}")
                        self.assertEqual(r404.status_code, 404)

                        # Outside SNAPSHOTS_DIR must NOT be unlinked
                        r2 = await client.delete(f"/api/snapshots/{s2['id']}")
                        self.assertEqual(r2.status_code, 200)
                        self.assertEqual(r2.json()["removedFiles"], 0)
                        self.assertTrue(outside_file.exists())
                finally:
                    for f in (img_file, crop_file):
                        if f.exists():
                            f.unlink()
                    try:
                        snap_dir.rmdir()
                    except OSError:
                        pass

        asyncio.run(_run())

    def test_agy_cli_add_dir_and_denied_action_never_leaks_raw_ndjson(self):
        import os
        import sys
        from gas.agent.models import _collect_extra_cli_dirs, _resolve_agy_model_and_effort, run_local_cli_turn
        from gas.config import SNAPSHOTS_DIR

        # Verify model-suffix vs --effort strict conflict checking (no silent downgrade)
        self.assertEqual(_resolve_agy_model_and_effort("gemini-4-neon-high", "high", micro_fast=True), ("gemini-4-neon-high", ""))
        self.assertEqual(_resolve_agy_model_and_effort("gemini-4-neon-high", "", micro_fast=False), ("gemini-4-neon-high", ""))
        self.assertEqual(_resolve_agy_model_and_effort("claude-opus-5-5-high", "high", micro_fast=True), ("claude-opus-5-5-high", ""))
        with self.assertRaisesRegex(ValueError, "冲突"):
            _resolve_agy_model_and_effort("gemini-4-neon-high", "low", micro_fast=True)
        with self.assertRaisesRegex(ValueError, "冲突"):
            _resolve_agy_model_and_effort("gemini-4-neon-high", "low", micro_fast=False)
        with self.assertRaisesRegex(ValueError, "冲突"):
            _resolve_agy_model_and_effort("claude-opus-5-5-high", "low", micro_fast=True)
        self.assertEqual(_resolve_agy_model_and_effort("gemini-pro-orchestrator", "high", micro_fast=False), ("gemini-pro-orchestrator", "high"))
        self.assertEqual(_resolve_agy_model_and_effort("gemini-pro-orchestrator", "high", micro_fast=True), ("gemini-pro-orchestrator", "high"))
        self.assertEqual(_resolve_agy_model_and_effort("gemini-3-pro", "high", micro_fast=True), ("gemini-3-pro", "high"))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proj = root / "game_proj"
            proj.mkdir()
            ext_dir = root / "external_refs"
            ext_dir.mkdir()
            ext_img = ext_dir / "ref.png"
            ext_img.write_bytes(b"png")
            in_proj_img = proj / "local.png"
            in_proj_img.write_bytes(b"png")

            extra = _collect_extra_cli_dirs(proj, [in_proj_img, ext_img])
            self.assertIn(str(SNAPSHOTS_DIR.resolve()), extra)
            self.assertIn(str(ext_dir.resolve()), extra)
            self.assertNotIn(str(proj.resolve()), extra)

            # Fake agy CLI wrapper verifying flags + denied_actions stream-json handling
            fake_py = root / "fake_agy.py"
            fake_py.write_text(
                "import json, sys\n"
                "assert '--add-dir' in sys.argv, f'missing --add-dir in {sys.argv}'\n"
                "if '--mode' in sys.argv and sys.argv[sys.argv.index('--mode') + 1] == 'plan':\n"
                "    assert '--dangerously-skip-permissions' not in sys.argv\n"
                "else:\n"
                "    assert '--dangerously-skip-permissions' in sys.argv\n"
                "events = [\n"
                "  {'event':'step_update','step_update':{'conversation_id':'c-test','step_index':2,'state':'ERROR','step_type':'tool','tool_name':'read_file','tool_info':{'name':'read_file','error':{'type':'TOOL_ERROR','message':'permission check failed for read_file'}}}},\n"
                "  {'event':'step_update','step_update':{'conversation_id':'c-test','step_index':3,'state':'DONE','step_type':'tool','tool_name':'read_file'}},\n"
                "  {'event':'result','result':{'conversation_id':'c-test','status':'SUCCESS','response':'','denied_actions':[{'action':'read_file','display_name':'ReadFile'}]}},\n"
                "]\n"
                "for e in events:\n"
                "    print(json.dumps(e), flush=True)\n",
                encoding="utf-8",
            )
            if os.name == "nt":
                fake_bin = root / "fake_agy.cmd"
                fake_bin.write_text(f'@echo off\r\n"{sys.executable}" "{fake_py}" %*\r\n', encoding="utf-8")
            else:
                fake_bin = root / "fake_agy.sh"
                fake_bin.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{fake_py}" "$@"\n', encoding="utf-8")
                fake_bin.chmod(0o755)

            emitted: list[dict] = []

            async def _emit(ev: dict):
                emitted.append(ev)

            res = asyncio.run(
                run_local_cli_turn(
                    "cli_agy",
                    "test prompt",
                    proj,
                    engine_cfg={"agyBin": str(fake_bin)},
                    attached_images=[ext_img],
                    emit=_emit,
                    timeout=15,
                )
            )
            self.assertFalse(res["ok"])
            self.assertNotIn('{"event":', res["text"])
            self.assertIn("被拒绝", res["text"])
            self.assertEqual(res["denied_actions"], [{"action": "read_file", "display_name": "ReadFile"}])
            self.assertEqual(len(res["tool_events"]), 2)
            self.assertEqual(res["tool_events"][0]["tool"], "read_file")
            self.assertFalse(res["tool_events"][0]["ok"])
            self.assertTrue(res["tool_events"][1]["ok"])
            self.assertTrue(any(e.get("type") == "tool_end" and e.get("tool") == "read_file" and e.get("ok") is False for e in emitted))


if __name__ == "__main__":
    unittest.main()
