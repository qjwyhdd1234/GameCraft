"""Regression unit tests covering all 12 runtime audit fixes & preventive guards."""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from PIL import Image

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from gas.agent.diagnostics import (
    analyze_turn_diagnostics,
    get_diagnostic_for_message,
    load_latest_diagnostic,
    record_turn_diagnostic,
)
from gas.agent.models import _encode_image_b64
from gas.agent.orchestrator import AgentOrchestrator, _prune_tool_vision_images, _resolve_reference_image_fallback
from gas.agent.telemetry import resolve_model_rate
from gas.agent.tools import (
    LocalToolExecutor,
    READ_ONLY_TOOL_NAMES,
    STUDIO_TOOL_NAMES,
    _detect_luau_error,
    _is_mutating_luau,
    get_tool_schemas,
)
from gas.agent.workers import WorkerManager, _create_sandbox_copy
from gas.agent.workflow import _pick_critic_candidates, evaluate_hard_finish_gate
from gas.app import create_app
from gas.config import ConfigStore
from gas.db import StudioDB
from gas.engines.ai_native import (
    GEOMETRY_ASSERTIONS_LUAU,
    build_scene_graph_luau,
    compile_scene_patch_luau,
)
from gas.engines.op_registry import OperationCancelledError
from gas.engines.proxy import format_network_error
from gas.engines.spatial_studio import _diff_console_lines, verify_studio_gameplay
from gas.engines.visual_parser import render_motion_strip_and_animated_preview


class _MockStudioBridge:
    def __init__(self, luau_response="ok"):
        self.luau_response = luau_response
        self.list_called = 0
        self.luau_calls: list[str] = []

    async def list_studios(self, **_kwargs):
        self.list_called += 1
        return [{"id": "s1", "name": "MockStudio"}]

    async def execute_luau(self, script: str, **_kwargs):
        self.luau_calls.append(script)
        return self.luau_response


class TestRuntimeAuditFixes(unittest.TestCase):
    def test_1_ai_native_luau_scripts_return_tagged_json(self) -> None:
        sg = build_scene_graph_luau()
        sp = compile_scene_patch_luau({"label": "test", "ops": []})
        ga = GEOMETRY_ASSERTIONS_LUAU
        self.assertIn("return _payload", sg)
        self.assertIn("return _payload", sp)
        self.assertIn("return _payload", ga)
        self.assertNotIn('print("DREAMCRAFT_SCENE_GRAPH:', sg)
        self.assertNotIn('print("DREAMCRAFT_SCENE_PATCH:', sp)
        self.assertNotIn('print("DREAMCRAFT_GEOM_ASSERT:', ga)

    def test_2_proxy_format_network_error_no_proxy_does_not_crash(self) -> None:
        exc = httpx.ConnectError("Connection refused")
        msg = format_network_error(
            exc,
            "http://127.0.0.1:4000/v1",
            network_cfg={"proxyMode": "system", "noProxy": "127.0.0.1,localhost,::1"},
        )
        self.assertIsInstance(msg, str)
        self.assertIn("直连白名单", msg)
        self.assertIn("Connection refused", msg)

    def test_3_read_only_and_studio_isolation_tool_filtering(self) -> None:
        ro_local = get_tool_schemas(read_only=True, allow_studio=False)
        ro_names = {t["name"] for t in ro_local}
        self.assertIn("list_files", ro_names)
        self.assertIn("read_file", ro_names)
        self.assertIn("read_image", ro_names)
        self.assertIn("qa_check_scripts", ro_names)
        self.assertIn("qa_check_model", ro_names)
        self.assertNotIn("write_file", ro_names)
        self.assertNotIn("edit_file", ro_names)
        self.assertEqual(ro_names & STUDIO_TOOL_NAMES, set())

        ro_with_studio = get_tool_schemas(read_only=True, allow_studio=True)
        self.assertTrue({t["name"] for t in ro_with_studio}.issubset(READ_ONLY_TOOL_NAMES))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "hello.txt").write_text("line1\nline2\n", encoding="utf-8")
            img_p = root / "snap.png"
            Image.new("RGB", (32, 32), (80, 140, 200)).save(img_p)

            bridge = _MockStudioBridge()
            ex_ro = LocalToolExecutor("p1", root, bridge, read_only=True, allow_studio=False)
            res_read = asyncio.run(ex_ro.execute("read_file", {"path": "hello.txt"}))
            self.assertTrue(res_read["ok"])
            self.assertIn("line1", res_read["content"])

            res_img = asyncio.run(ex_ro.execute("read_image", {"path": "snap.png", "label": "测试截图"}))
            self.assertTrue(res_img["ok"])
            self.assertTrue(res_img["visionAttached"])
            queued = ex_ro.pop_pending_vision_images()
            self.assertEqual(len(queued), 1)
            self.assertEqual(queued[0][0], img_p.resolve())

            res_write = asyncio.run(ex_ro.execute("write_file", {"path": "x.txt", "content": "nope"}))
            self.assertFalse(res_write["ok"])
            self.assertIn("只读", res_write["error"])

            ex_iso = LocalToolExecutor("p1", root, bridge, read_only=False, allow_studio=False)
            res_st = asyncio.run(ex_iso.execute("studio_execute_luau", {"script": "return 1"}))
            self.assertFalse(res_st["ok"])
            self.assertIn("禁止操作 Roblox Studio", res_st["error"])
            self.assertEqual(len(bridge.luau_calls), 0)

    def test_4_luau_error_detection_and_mutation_tracking(self) -> None:
        self.assertIsNotNone(
            _detect_luau_error("sabuiltin_Assistant.rbxm...ExecuteLuauTool:101: attempt to index nil with 'Name'")
        )
        self.assertIsNotNone(_detect_luau_error("[Luau Error] Syntax error"))
        self.assertIsNone(_detect_luau_error("ok"))
        self.assertIsNone(_detect_luau_error("520, 76.3, 86"))

        self.assertFalse(_is_mutating_luau("local c = workspace.CurrentCamera\nc.CFrame = CFrame.new(0,10,0)\nreturn 'ok'"))
        self.assertFalse(_is_mutating_luau("local rp = RaycastParams.new()\nrp.FilterType = Enum.RaycastFilterType.Include\nreturn 42"))
        self.assertTrue(_is_mutating_luau("local L = game:GetService('Lighting')\nL.Brightness = 2.0"))
        self.assertTrue(_is_mutating_luau("workspace.Terrain:FillBlock(CFrame.new(), Vector3.new(4,4,4), Enum.Material.Sand)"))
        self.assertTrue(_is_mutating_luau("local p = Instance.new('Part')\np.Parent = workspace"))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 1) Read-only query should NOT set studio_mutated or invalidate visual_verified
            ex = LocalToolExecutor("p1", root, _MockStudioBridge("520, 76, 86"))
            ex.visual_verified = True
            r1 = asyncio.run(ex.execute("studio_execute_luau", {"script": "return workspace.Name"}))
            self.assertTrue(r1["ok"])
            self.assertFalse(r1["mutated"])
            self.assertFalse(ex.studio_mutated)
            self.assertTrue(ex.visual_verified)

            # 2) Mutating Luau sets studio_mutated AND invalidates pre-edit visual_verified
            r2 = asyncio.run(ex.execute("studio_execute_luau", {"script": "game.Lighting.Brightness = 2.2"}))
            self.assertTrue(r2["ok"])
            self.assertTrue(r2["mutated"])
            self.assertTrue(ex.studio_mutated)
            self.assertFalse(ex.visual_verified)

            # 3) Failed Luau returns ok=False and does NOT mark mutated
            ex_err = LocalToolExecutor(
                "p1", root, _MockStudioBridge("ExecuteLuauTool:101: attempt to index nil with 'Parent'")
            )
            r3 = asyncio.run(ex_err.execute("studio_execute_luau", {"script": "game.Lighting.Brightness = 2.2"}))
            self.assertFalse(r3["ok"])
            self.assertFalse(ex_err.studio_mutated)

    def test_5_hard_finish_gate_blocks_empty_mutation_and_failed_gameplay_without_errors(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bridge = _MockStudioBridge()

            # A) Empty-mutation continuous stage MUST fail even when pre-edit visual_verified=True
            ex_empty = LocalToolExecutor("p1", root, bridge)
            ex_empty.visual_verified = True
            ex_empty.studio_mutated = False
            ex_empty.loop_exhausted = True
            gate1 = asyncio.run(
                evaluate_hard_finish_gate(
                    contract={"required": "visual", "reason": "阶段视觉验收"},
                    studio_bridge=bridge,
                    project_id="p1",
                    project_root=root,
                    executor=ex_empty,
                    user_text="改地形",
                    picks=[],
                    reference_camera=None,
                    require_mutation=True,
                    stage_title="阶段 2 · 地形起伏",
                )
            )
            self.assertFalse(gate1["passed"])
            self.assertTrue(any("未对 Studio 场景或项目文件执行任何实际修改" in d for d in gate1["defects"]))

            # B) Gameplay gate MUST fail when gameplay_passed=False even with empty errors list
            ex_gp = LocalToolExecutor("p1", root, bridge)
            ex_gp.gameplay_verified = True
            ex_gp.gameplay_passed = False
            ex_gp.gameplay_errors = []
            ex_gp.latest_gameplay_result = {"probeResults": {"clientReady": False}}
            gate2 = asyncio.run(
                evaluate_hard_finish_gate(
                    contract={"required": "gameplay", "reason": "Playtest 验收"},
                    studio_bridge=bridge,
                    project_id="p1",
                    project_root=root,
                    executor=ex_gp,
                    user_text="测试玩法",
                    picks=[],
                    reference_camera=None,
                )
            )
            self.assertFalse(gate2["passed"])
            self.assertTrue(any("Playtest 实机运行未通过" in d for d in gate2["defects"]))

            # C) Offline/isolated worker (allow_studio=False) NEVER touches studio_bridge
            bridge_iso = _MockStudioBridge()
            ex_iso = LocalToolExecutor("p1", root, bridge_iso, allow_studio=False)
            gate3 = asyncio.run(
                evaluate_hard_finish_gate(
                    contract={"required": "gameplay", "reason": "测试"},
                    studio_bridge=bridge_iso,
                    project_id="p1",
                    project_root=root,
                    executor=ex_iso,
                    user_text="只读核查",
                    picks=[],
                    reference_camera=None,
                    allow_studio=False,
                )
            )
            self.assertTrue(gate3["passed"])
            self.assertEqual(bridge_iso.list_called, 0)

    def test_6_critic_skips_dead_local_port_and_supports_ccswitch_fallback(self) -> None:
        eng = {
            "provider": "ccswitch:cc_demo",
            "model": "gpt-6.3-astra",
            "customProviders": [
                {"id": "dead_local", "protocol": "openai", "baseUrl": "http://127.0.0.1:49999/v1", "apiKey": "", "enabled": True}
            ],
            "workflow": {},
        }
        fake_cc = {
            "id": "cc_demo",
            "protocol": "openai_responses",
            "baseUrl": "https://api.example.com/v1",
            "apiKey": "sk-test",
            "models": ["gpt-6.3-astra"],
        }
        with patch("gas.agent.workflow.discover_cc_switch_providers", return_value=[fake_cc]), patch(
            "gas.agent.workflow.resolve_cc_switch_provider", return_value=fake_cc
        ):
            cands = _pick_critic_candidates(eng, active_provider="ccswitch:cc_demo", active_model="gpt-6.3-astra")
            self.assertEqual(len(cands), 1)
            self.assertEqual(cands[0][0], "openai_responses")
            self.assertIn("ccswitch:cc_demo", cands[0][1]["label"])

    def test_7_worker_sandbox_skips_heavy_dirs_and_readonly_prompt_skips_copy(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            proj = td_p / "proj"
            (proj / "src").mkdir(parents=True)
            (proj / "src" / "App.luau").write_text("return 1\n", encoding="utf-8")
            (proj / "docs" / "proof").mkdir(parents=True)
            (proj / "docs" / "proof" / "huge.png").write_bytes(b"0" * 4096)
            (proj / "assets" / "exported").mkdir(parents=True)
            (proj / "assets" / "exported" / "model.glb").write_bytes(b"1" * 4096)
            (proj / ".genex").mkdir(parents=True)
            (proj / ".genex" / "cache.bin").write_bytes(b"2" * 4096)

            sb_tmp = td_p / "sbs"
            with patch("gas.agent.workers.SANDBOXES_DIR", sb_tmp):
                sb_root, baseline = _create_sandbox_copy(proj, "wk_slim")
                self.assertIn("src/App.luau", baseline)
                self.assertNotIn("docs/proof/huge.png", baseline)
                self.assertNotIn("assets/exported/model.glb", baseline)
                self.assertNotIn(".genex/cache.bin", baseline)
                self.assertFalse((sb_root / "docs" / "proof" / "huge.png").exists())

                cfg_store = ConfigStore(td_p / "config.json")
                cfg_store.save(
                    {
                        "activeProjectId": "p1",
                        "projects": [{"id": "p1", "name": "P", "root": str(proj), "kind": "roblox"}],
                    }
                )
                db = StudioDB(td_p / "studio.sqlite3")

                class _NoopOrch:
                    async def run_turn(self, **_kwargs):
                        return {"assistantMessage": {"content": "ok"}, "snapshot": None}

                async def _check_ro_spawn():
                    wm = WorkerManager(_NoopOrch(), db, cfg_store)
                    wk = wm.spawn(project_id="p1", role="modeling", prompt="仅只读查项目植被复用核查清单")
                    self.assertFalse(wk["isolated"])
                    await wm._tasks[wk["id"]]

                asyncio.run(_check_ro_spawn())

    def test_8_pure_asgi_cancel_middleware_and_gpt6_pricing(self) -> None:
        rate = resolve_model_rate("gpt-6.3-astra")
        self.assertIsNotNone(rate)
        assert rate is not None
        self.assertGreater(rate["input"], 0)

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            app = create_app(config_store=ConfigStore(td_p / "config.json"), db=StudioDB(td_p / "studio.sqlite3"))

            @app.get("/api/_test_cancel_raise")
            async def _raise_cancel():
                raise OperationCancelledError("操作已手动停止")

            client = TestClient(app)
            resp = client.get("/api/_test_cancel_raise", headers={"X-Dreamcraft-Op-Id": "op_test_499"})
            self.assertEqual(resp.status_code, 499)
            self.assertTrue(resp.json()["cancelled"])

    def test_9_image_b64_downscales_and_compresses_large_png(self) -> None:
        import base64
        import io
        import numpy as np

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            # Large textured 1600x900 PNG (> 90KB) should downscale <= 1024px and encode as JPEG
            rng = np.random.default_rng(42)
            arr = rng.integers(0, 255, size=(900, 1600, 3), dtype=np.uint8)
            big_png = td_p / "big_studio.png"
            Image.fromarray(arr, mode="RGB").save(big_png, format="PNG")
            raw_sz = big_png.stat().st_size
            self.assertGreater(raw_sz, 100_000)

            mime, b64 = _encode_image_b64(big_png, max_side=1024, jpeg_quality=80)
            self.assertEqual(mime, "image/jpeg")
            comp_bytes = base64.b64decode(b64)
            self.assertLess(len(comp_bytes), raw_sz)
            with Image.open(io.BytesIO(comp_bytes)) as out_im:
                self.assertLessEqual(max(out_im.size), 1024)

            # Tiny PNG (< 75KB) stays untouched PNG
            tiny_png = td_p / "tiny.png"
            Image.new("RGB", (64, 64), (40, 120, 200)).save(tiny_png, format="PNG")
            mime_tiny, _ = _encode_image_b64(tiny_png)
            self.assertEqual(mime_tiny, "image/png")

    def test_10_prune_tool_vision_images_preserves_reference_and_keeps_latest_2(self) -> None:
        # OpenAI Responses protocol
        resp_items = [
            {"role": "user", "content": [{"type": "input_text", "text": "ref"}, {"type": "input_image", "image_url": "ref0"}]},
            {"role": "user", "content": [{"type": "input_text", "text": "t1"}, {"type": "input_image", "image_url": "img1"}]},
            {"role": "user", "content": [{"type": "input_text", "text": "t2"}, {"type": "input_image", "image_url": "img2"}]},
            {"role": "user", "content": [{"type": "input_text", "text": "t3"}, {"type": "input_image", "image_url": "img3"}]},
            {"role": "user", "content": [{"type": "input_text", "text": "t4"}, {"type": "input_image", "image_url": "img4"}]},
        ]
        folded = _prune_tool_vision_images(resp_items, protocol="openai_responses", start_idx=1, keep_latest=2)
        self.assertEqual(folded, 2)
        # Initial reference image untouched
        self.assertEqual(resp_items[0]["content"][1]["type"], "input_image")
        # img1 & img2 folded; img3 & img4 preserved
        self.assertEqual(resp_items[1]["content"][1]["type"], "input_text")
        self.assertEqual(resp_items[2]["content"][1]["type"], "input_text")
        self.assertEqual(resp_items[3]["content"][1]["type"], "input_image")
        self.assertEqual(resp_items[4]["content"][1]["type"], "input_image")

        # Anthropic protocol
        ant_items = [
            {"role": "user", "content": [{"type": "image", "source": {"data": "ref"}}]},
            {"role": "user", "content": [{"type": "image", "source": {"data": "1"}}]},
            {"role": "user", "content": [{"type": "image", "source": {"data": "2"}}]},
            {"role": "user", "content": [{"type": "image", "source": {"data": "3"}}]},
        ]
        self.assertEqual(_prune_tool_vision_images(ant_items, protocol="anthropic", start_idx=1, keep_latest=2), 1)
        self.assertEqual(ant_items[0]["content"][0]["type"], "image")
        self.assertEqual(ant_items[1]["content"][0]["type"], "text")
        self.assertEqual(ant_items[2]["content"][0]["type"], "image")
        self.assertEqual(ant_items[3]["content"][0]["type"], "image")

        # Gemini protocol
        gem_items = [
            {"role": "user", "parts": [{"inlineData": {"data": "ref"}}]},
            {"role": "user", "parts": [{"inlineData": {"data": "1"}}, {"inlineData": {"data": "2"}}, {"inlineData": {"data": "3"}}]},
        ]
        self.assertEqual(_prune_tool_vision_images(gem_items, protocol="gemini", start_idx=1, keep_latest=2), 1)
        self.assertIn("inlineData", gem_items[0]["parts"][0])
        self.assertIn("text", gem_items[1]["parts"][0])
        self.assertIn("inlineData", gem_items[1]["parts"][1])
        self.assertIn("inlineData", gem_items[1]["parts"][2])

    def test_11_playtest_console_diff_and_client_ready_guard(self) -> None:
        pre = ["TexturePack error: stale edit-mode error 1", "TexturePack error: stale edit-mode error 2"]
        after_clean = [*pre, "Client initialized ok"]
        self.assertEqual(_diff_console_lines(pre, after_clean), ["Client initialized ok"])

        class _PlaytestBridge:
            def __init__(self, *, client_ready: bool, new_error: bool = False):
                self.client_ready = client_ready
                self.new_error = new_error
                self.playing = False
                self.luau_calls: list[tuple[str, str]] = []

            async def get_console_output(self, **_kwargs):
                if not self.playing:
                    return {"lines": list(pre)}
                out = list(pre) + (["Script error: attempt to index nil"] if self.new_error else ["Playtest booted ok"])
                return {"lines": out}

            async def get_studio_state(self, **_kwargs):
                if self.playing and self.client_ready:
                    return {"available_datamodel_types": ["Edit", "Client", "Server"]}
                return {"available_datamodel_types": ["Edit"]}

            async def start_stop_play(self, is_start: bool, **_kwargs):
                self.playing = bool(is_start)
                return {"ok": True, "started": is_start}

            async def capture_image(self, save_to: Path, **_kwargs):
                Image.new("RGB", (120, 80), (60, 120, 180)).save(save_to, format="PNG")
                return save_to

            async def execute_luau(self, script: str, *, datamodel_type: str = "Edit", **_kwargs):
                self.luau_calls.append((datamodel_type, script))
                return "ok"

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            snaps = td_p / "snapshots"
            with patch("gas.engines.spatial_studio.SNAPSHOTS_DIR", snaps), patch(
                "gas.engines.spatial_studio.asyncio.sleep", return_value=None
            ):
                # 1) Pre-existing Edit-mode errors do NOT fail a clean Playtest
                b_ok = _PlaytestBridge(client_ready=True, new_error=False)
                res_ok = asyncio.run(
                    verify_studio_gameplay(b_ok, "p1", td_p, test_goal="测试中文标题", server_test_luau="return 1", capture_motion=False)
                )
                self.assertTrue(res_ok["passed"])
                self.assertEqual(res_ok["errors"], [])
                self.assertEqual(len(b_ok.luau_calls), 1)
                # Temp snapplay_*.png files cleaned up
                self.assertEqual(list((snaps / "p1").glob("snapplay_*.png")), [])

                # 2) When clientReady=False, skip Server/Client Luau probes instead of crashing in Edit mode
                b_not_ready = _PlaytestBridge(client_ready=False, new_error=False)
                res_nr = asyncio.run(
                    verify_studio_gameplay(
                        b_not_ready,
                        "p1",
                        td_p,
                        test_goal="未进运行态",
                        server_test_luau="return 1",
                        client_test_luau="return 2",
                        capture_motion=False,
                    )
                )
                self.assertFalse(res_nr["passed"])
                self.assertEqual(b_not_ready.luau_calls, [])
                self.assertIn("clientError", res_nr["probeResults"])

    def test_12_studio_disconnect_fast_stop_and_luau_hot_backup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            snaps = td_p / "snapshots"
            proj = td_p / "proj"
            proj.mkdir()

            with patch("gas.agent.tools.SNAPSHOTS_DIR", snaps):
                # 1) Disconnect error triggers studio_disconnected=True and hard-gate fatalDisconnect
                bridge_disc = _MockStudioBridge("[Luau Error] Target is not reachable (DMN_ID_EDIT failed)")
                ex = LocalToolExecutor("p1", proj, bridge_disc)
                r_disc = asyncio.run(ex.execute("studio_execute_luau", {"script": "return 1"}))
                self.assertFalse(r_disc["ok"])
                self.assertTrue(r_disc.get("studioDisconnected"))
                self.assertTrue(ex.studio_disconnected)

                gate = asyncio.run(
                    evaluate_hard_finish_gate(
                        contract={"required": "visual", "reason": "视觉验收"},
                        studio_bridge=bridge_disc,
                        project_id="p1",
                        project_root=proj,
                        executor=ex,
                        user_text="改地图",
                        picks=[],
                        reference_camera=None,
                    )
                )
                self.assertFalse(gate["passed"])
                self.assertTrue(gate.get("fatalDisconnect"))

                # 2) Substantial mutating Luau script is archived in app-data stage_scripts, never in proj/src
                bridge_ok = _MockStudioBridge("ok")
                ex2 = LocalToolExecutor("p1", proj, bridge_ok)
                big_script = "local L = game:GetService('Lighting')\nL.Brightness = 2.5\n" + ("-- pad\n" * 40)
                r_ok = asyncio.run(ex2.execute("studio_execute_luau", {"script": big_script}))
                self.assertTrue(r_ok["ok"])
                self.assertTrue(r_ok["mutated"])
                self.assertTrue(r_ok.get("archivedScript"))
                self.assertTrue(Path(r_ok["archivedScript"]).is_file())
                self.assertFalse((proj / "src").exists())

    def test_13_chronological_visual_selection_and_reference_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            proj = td_p / "proj"
            proj.mkdir()
            db = StudioDB(td_p / "studio.sqlite3")
            cfg = ConfigStore(td_p / "config.json")
            orch = AgentOrchestrator(cfg, db, _MockStudioBridge())

            gp_strip = td_p / "gp_strip.png"
            gp_anim = td_p / "gp_anim.webp"
            fresh_snap = td_p / "fresh_snap.png"
            concept_img = td_p / "concept.png"
            crop_img = td_p / "concept_crop.png"
            for p, col in (
                (gp_strip, (200, 40, 40)),
                (fresh_snap, (40, 200, 80)),
                (concept_img, (40, 80, 200)),
                (crop_img, (180, 120, 40)),
            ):
                Image.new("RGB", (96, 64), col).save(p, format="PNG")
            Image.new("RGB", (96, 64), (200, 40, 40)).save(gp_anim, format="WEBP")

            ex = LocalToolExecutor("p1", proj, _MockStudioBridge())
            # Gameplay ran earlier, then a fresh studio_capture_snapshot ran later
            ex.latest_gameplay_result = {
                "sheet_payload": {"snapshot_id": "s_gp_sheet", "title": "旧Playtest", "image_path": str(gp_strip), "meta": {}, "regions": []},
                "anim_payload": {"snapshot_id": "s_gp_anim", "title": "旧Playtest动图", "image_path": str(gp_anim), "meta": {}, "regions": []},
            }
            ex.latest_snapshot_payload = {
                "snapshot_id": "s_fresh",
                "title": "改后最新实机图",
                "image_path": str(fresh_snap),
                "meta": {},
                "regions": [],
            }
            ex.latest_visual_kind = "snapshot"

            self.assertEqual(orch._latest_visual_image_path(ex), fresh_snap)
            sid, snap = orch._persist_executor_snapshot(executor=ex, project_id="p1", session_id="sess1", parent_snap_id="")
            self.assertEqual(sid, "s_fresh")
            self.assertIsNotNone(snap)
            assert snap is not None
            self.assertEqual(snap["image_path"], str(fresh_snap))

            # Reference fallback resolves render_2d concept pick crop when MapDirector has no locked ref
            db.create_snapshot(
                snapshot_id="snap_ref2d",
                project_id="p1",
                session_id="",
                source="render_2d",
                title="目标效果图",
                image_path=str(concept_img),
                meta={"sourcePath": "docs/concept.png"},
                regions=[],
            )
            fake_pick = {
                "snapshot_id": "snap_ref2d",
                "crop_path": str(crop_img),
                "anchor": {"kind": "render_2d", "box": [0.1, 0.1, 0.4, 0.4]},
            }
            ref_p, _ = _resolve_reference_image_fallback(db=db, project_root=proj, picks=[fake_pick], mentioned_files=[])
            self.assertEqual(ref_p, crop_img)

    def test_14_cjk_contact_sheet_and_stream_wrapup_contract(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            f1 = td_p / "f1.png"
            f2 = td_p / "f2.png"
            Image.new("RGB", (160, 100), (60, 140, 90)).save(f1, format="PNG")
            Image.new("RGB", (160, 100), (80, 120, 170)).save(f2, format="PNG")
            out_png = td_p / "sheet.png"
            out_webp = td_p / "anim.webp"
            render_motion_strip_and_animated_preview(
                [("首屏状态", f1), ("交互帧 1", f2)],
                out_png,
                out_webp,
                title="PLAYTEST VERIFY: 中文标题渲染测试",
                subtitle="PASS (0 Errors)",
            )
            self.assertTrue(out_png.is_file() and out_png.stat().st_size > 1000)
            self.assertTrue(out_webp.is_file() and out_webp.stat().st_size > 500)

        # Ensure exhaustion wrap-up in orchestrator uses stream=True for Responses & Anthropic relays
        orch_src = (BACKEND_DIR / "gas" / "agent" / "orchestrator.py").read_text(encoding="utf-8")
        self.assertNotIn("stream=False", orch_src)

    def test_15_turn_diagnostic_logging_anomaly_analysis_and_api(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            logs_dir = td_p / "logs"
            with patch("gas.agent.diagnostics.LOGS_DIR", logs_dir):
                rec = record_turn_diagnostic(
                    session_id="sess_d1",
                    project_id="p_demo",
                    message_id="msg_abc",
                    user_text="按效果图优化主岛瀑布",
                    provider="ccswitch:cc1",
                    model="gpt-6.3-astra",
                    mode="agent",
                    speed="continuous",
                    lane="continuous",
                    status="disconnected",
                    metrics={
                        "durationSec": 680.0,
                        "ttftSec": 4.2,
                        "totalTokens": 120_000,
                        "inputTokens": 110_000,
                        "outputTokens": 10_000,
                        "cacheHitPct": 12.5,
                        "costUsd": 2.4,
                        "llmCalls": 18,
                    },
                    tool_events=[
                        {
                            "tool": "studio_execute_luau",
                            "ok": False,
                            "detail": "build waterfall",
                            "duration_sec": 22.5,
                            "summary": "err",
                            "error": "Target is not reachable (DMN_ID_EDIT failed) full detail trace",
                        }
                    ],
                    studio_disconnected=True,
                    studio_disconnect_error="Target is not reachable",
                    loop_exhausted=True,
                )
                codes = {f["code"] for f in rec["findings"]}
                self.assertIn("studio_disconnect", codes)
                self.assertIn("tool_failures", codes)
                self.assertIn("slow_turn", codes)
                self.assertIn("slow_tools", codes)
                self.assertIn("low_cache_hit", codes)
                self.assertIn("loop_exhausted", codes)
                self.assertTrue((logs_dir / "turns.jsonl").is_file())
                self.assertTrue((logs_dir / "latest_turn_report.md").is_file())

                found = get_diagnostic_for_message("msg_abc")
                self.assertIsNotNone(found)
                assert found is not None
                self.assertIn("full detail trace", found["reportMarkdown"])

                app = create_app(config_store=ConfigStore(td_p / "config.json"), db=StudioDB(td_p / "studio.sqlite3"))
                client = TestClient(app)
                r1 = client.get("/api/diagnostics/latest")
                self.assertEqual(r1.status_code, 200)
                self.assertTrue(r1.json()["hasLog"])
                r2 = client.get("/api/diagnostics/message/msg_abc")
                self.assertEqual(r2.status_code, 200)
                self.assertTrue(r2.json()["found"])
                r3 = client.get("/api/diagnostics/turns?limit=5")
                self.assertEqual(r3.status_code, 200)
                self.assertEqual(len(r3.json()["turns"]), 1)

    def test_16_cache_prefix_stability_and_camera_changehistory_readonly(self) -> None:
        from gas.agent.knowledge import build_split_experience_injection

        # Camera-only Luau wrapped in ChangeHistoryService must NOT be flagged as scene mutation
        cam_script = (
            "local h=game:GetService('ChangeHistoryService') local cam=workspace.CurrentCamera "
            "local id=h:TryBeginRecording('View') cam.CFrame=CFrame.lookAt(Vector3.new(1,2,3), Vector3.new(0,0,0)) "
            "cam.FieldOfView=44 if id then h:FinishRecording(id, Enum.FinishRecordingOperation.Commit) end return 'ok'"
        )
        self.assertFalse(_is_mutating_luau(cam_script))

        # Split experience injection keeps stable_system_block byte-identical across wildly different user prompts
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            stable_a, _dyn_a = build_split_experience_injection(proj, "按效果图重构整个海湾瀑布和地图光影", project_kind="roblox")
            stable_b, _dyn_b = build_split_experience_injection(proj, "继续", project_kind="roblox")
            self.assertTrue(len(stable_a) > 100)
            self.assertEqual(stable_a, stable_b)


if __name__ == "__main__":
    unittest.main()
