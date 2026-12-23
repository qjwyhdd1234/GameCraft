"""Regression unit tests for Wave 2: 3-role models, worker sandbox merge/discard, multi-screen UI QA & Studio companion."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import sys
import tempfile
import unittest

from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from gas.agent.workers import WorkerManager, _compute_sandbox_diff, _create_sandbox_copy
from gas.agent.workflow import _pick_critic_channel
from gas.app import create_app
from gas.config import ConfigStore, resolve_role_model
from gas.db import StudioDB
from gas.engines.platforms.roblox import run_roblox_ui_audit
from gas.engines.roblox_companion import (
    get_companion_status,
    get_human_activity_status,
    install_companion_plugin,
    record_human_heartbeat,
    uninstall_companion_plugin,
)


class _DummyOrchestrator:
    def __init__(self, write_filename: str, content: str) -> None:
        self.write_filename = write_filename
        self.content = content
        self.last_project_root: Path | None = None
        self.last_provider: str = ""
        self.last_model: str = ""
        self.last_speed: str | None = None
        self.last_allow_studio: bool | None = None
        self.last_is_worker: bool | None = None
        self.last_system_prompt_extra: str = ""

    async def run_turn(
        self,
        *,
        session_id: str,
        user_text: str,
        provider_override: str | None = None,
        model_override: str | None = None,
        effort_override: str | None = None,
        mode: str = "agent",
        speed: str | None = None,
        project_root_override: Path | None = None,
        system_prompt_extra: str = "",
        allow_studio: bool = True,
        is_worker: bool = False,
        emit=None,
    ):
        self.last_project_root = project_root_override
        self.last_provider = str(provider_override or "")
        self.last_model = str(model_override or "")
        self.last_speed = speed
        self.last_allow_studio = allow_studio
        self.last_is_worker = is_worker
        self.last_system_prompt_extra = system_prompt_extra
        if project_root_override is not None:
            target = project_root_override / self.write_filename
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(self.content, encoding="utf-8")
        return {"assistantMessage": {"content": "沙盒内已完成修改并通过自检。"}, "snapshot": None}


class _FakeUiBridge:
    async def list_studios(self, **_kwargs):
        return [{"id": "mock_ui_studio", "name": "MockUI"}]

    async def execute_luau(self, code: str, **_kwargs):
        return {
            "ok": True,
            "screenGuiCount": 1,
            "devices": [
                {
                    "id": "desktop",
                    "name": "Desktop 16:9",
                    "width": 1280,
                    "height": 720,
                    "insetTop": 36,
                    "insetSide": 0,
                    "insetBottom": 0,
                    "rectCount": 1,
                    "issueCount": 0,
                    "rects": [{"name": "ShopBtn", "x": 20, "y": 50, "w": 120, "h": 44, "severity": "ok"}],
                    "issues": [],
                },
                {
                    "id": "phone_land",
                    "name": "iPhone 横屏",
                    "width": 844,
                    "height": 390,
                    "insetTop": 36,
                    "insetSide": 44,
                    "insetBottom": 21,
                    "rectCount": 1,
                    "issueCount": 1,
                    "rects": [{"name": "ShopBtn", "x": 800, "y": 40, "w": 120, "h": 30, "severity": "high"}],
                    "issues": [
                        {
                            "severity": "high",
                            "code": "ui_clipped_out_of_screen",
                            "target": "StarterGui.HUD.ShopBtn",
                            "message": "`ShopBtn` 超出屏幕边界",
                        }
                    ],
                },
                {
                    "id": "phone_port",
                    "name": "iPhone 竖屏",
                    "width": 390,
                    "height": 844,
                    "insetTop": 48,
                    "insetSide": 12,
                    "insetBottom": 28,
                    "rectCount": 1,
                    "issueCount": 0,
                    "rects": [{"name": "ShopBtn", "x": 20, "y": 60, "w": 120, "h": 44, "severity": "ok"}],
                    "issues": [],
                },
                {
                    "id": "tablet",
                    "name": "iPad 平板",
                    "width": 1024,
                    "height": 768,
                    "insetTop": 36,
                    "insetSide": 16,
                    "insetBottom": 16,
                    "rectCount": 1,
                    "issueCount": 0,
                    "rects": [{"name": "ShopBtn", "x": 20, "y": 60, "w": 120, "h": 44, "severity": "ok"}],
                    "issues": [],
                },
            ],
        }


class _OfflineBridge:
    async def list_studios(self, **_kwargs):
        return []


class TestWave2Features(unittest.TestCase):
    def test_three_role_model_resolution_and_critic_cli_routing(self) -> None:
        eng = {
            "provider": "cli_agy",
            "model": "gemini-4-neon-high",
            "effort": "high",
            "roleModels": {
                "lead": {"provider": "", "model": "", "effort": ""},
                "worker": {"provider": "openai_compat", "model": "deepseek-chat", "effort": "medium"},
                "critic": {"provider": "cli_codex", "model": "gpt-6.2-codex", "effort": "medium"},
            },
            "workflow": {"criticProvider": "", "criticModel": ""},
        }
        self.assertEqual(resolve_role_model(eng, "lead"), ("cli_agy", "gemini-4-neon-high", "high"))
        self.assertEqual(resolve_role_model(eng, "worker"), ("openai_compat", "deepseek-chat", "medium"))
        self.assertEqual(resolve_role_model(eng, "critic"), ("cli_codex", "gpt-6.2-codex", "medium"))

        picked = _pick_critic_channel(eng, active_provider="cli_agy", active_model="gemini-4-neon-high")
        self.assertIsNotNone(picked)
        assert picked is not None
        self.assertEqual(picked[0], "cli")
        self.assertEqual(picked[1]["provider"], "cli_codex")
        self.assertEqual(picked[1]["model"], "gpt-6.2-codex")

    def test_worker_sandbox_isolation_discard_and_merge(self) -> None:
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            proj_root = td_p / "proj"
            (proj_root / "src").mkdir(parents=True)
            (proj_root / "src" / "Main.luau").write_text("local M = {}\nreturn M\n", encoding="utf-8")
            sb_tmp = td_p / "sandboxes"
            sb_tmp.mkdir(parents=True)

            cfg_store = ConfigStore(td_p / "config.json")
            cfg_store.save(
                {
                    "activeProjectId": "p_iso",
                    "projects": [{"id": "p_iso", "name": "TestProj", "root": str(proj_root), "kind": "roblox"}],
                    "engine": {
                        "provider": "cli_agy",
                        "model": "gemini-4-neon-high",
                        "roleModels": {
                            "worker": {"provider": "openai_compat", "model": "gpt-4.1", "effort": "medium"},
                        },
                    },
                }
            )
            db = StudioDB(td_p / "studio.sqlite3")

            async def _run_scenario():
                # 1) Worker creates a file in sandbox -> main project untouched -> discard leaves main project clean
                orch1 = _DummyOrchestrator("src/SandboxOnly.luau", "local X = {}\nreturn X\n")
                wm = WorkerManager(orch1, db, cfg_store)
                w1 = wm.spawn(project_id="p_iso", role="scripting", prompt="写一个新模块", isolated=True)
                await wm._tasks[w1["id"]]
                self.assertEqual(orch1.last_provider, "openai_compat")
                self.assertEqual(orch1.last_model, "gpt-4.1")
                self.assertEqual(orch1.last_speed, "fast")
                self.assertFalse(orch1.last_allow_studio)
                self.assertTrue(orch1.last_is_worker)
                self.assertIn("并行分工角色", orch1.last_system_prompt_extra)
                self.assertFalse((proj_root / "src" / "SandboxOnly.luau").exists())

                diff1 = wm.get_sandbox_diff(w1["id"])
                self.assertEqual(diff1["totalChanged"], 1)
                self.assertIn("src/SandboxOnly.luau", diff1["added"])

                wm.discard_sandbox(w1["id"])
                self.assertFalse((proj_root / "src" / "SandboxOnly.luau").exists())
                self.assertEqual(wm.get_worker(w1["id"])["sandboxState"], "discarded")

                # 2) Second worker modifies Main.luau & adds Feature.luau -> merge atomically copies to real project + backs up old Main.luau
                orch2 = _DummyOrchestrator("src/Main.luau", "local M = { version = 2 }\nreturn M\n")
                wm2 = WorkerManager(orch2, db, cfg_store)
                w2 = wm2.spawn(project_id="p_iso", role="scripting", prompt="升级 Main", isolated=True)
                await wm2._tasks[w2["id"]]
                self.assertIn("local M = {}", (proj_root / "src" / "Main.luau").read_text(encoding="utf-8"))

                merge_res = wm2.merge_sandbox(w2["id"])
                self.assertTrue(merge_res["ok"])
                self.assertEqual(merge_res["mergedCount"], 1)
                self.assertIn("version = 2", (proj_root / "src" / "Main.luau").read_text(encoding="utf-8"))
                self.assertTrue(Path(merge_res["backupDir"]).is_dir())
                wm2.delete(w2["id"])

            with patch("gas.agent.workers.SANDBOXES_DIR", sb_tmp):
                asyncio.run(_run_scenario())

    def test_multi_screen_ui_audit_static_and_live_wireframe(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "src").mkdir()
            (root / "src" / "Hud.client.luau").write_text(
                "local sg = Instance.new('ScreenGui')\n"
                "local btn = Instance.new('TextButton')\n"
                "btn.Size = UDim2.fromOffset(480, 24)\n",
                encoding="utf-8",
            )

            # Static offline mode
            s_rep = asyncio.run(run_roblox_ui_audit(_OfflineBridge(), root, project_id="test_ui"))
            self.assertEqual(s_rep["mode"], "static_only")
            self.assertFalse(s_rep["passed"])
            codes = {f["code"] for f in s_rep["staticFindings"]}
            self.assertIn("fixed_pixel_ui_overflow", codes)
            self.assertIn("tiny_touch_target", codes)
            self.assertIn("screengui_reset_on_spawn_unspecified", codes)

            # Live 4-device mock mode with PNG wireframe rendering
            l_rep = asyncio.run(run_roblox_ui_audit(_FakeUiBridge(), root, project_id="test_ui_live"))
            self.assertEqual(l_rep["mode"], "live+static")
            self.assertFalse(l_rep["passed"])
            self.assertEqual(len(l_rep["devices"]), 4)
            sp = l_rep.get("snapshotPayload")
            self.assertIsNotNone(sp)
            assert sp is not None
            img_p = Path(sp["image_path"])
            self.assertTrue(img_p.is_file())
            self.assertGreater(img_p.stat().st_size, 1000)
            img_p.unlink(missing_ok=True)

    def test_studio_companion_plugin_install_heartbeat_uninstall(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            prev = os.environ.get("GAMECRAFT_ROBLOX_PLUGINS_DIR")
            os.environ["GAMECRAFT_ROBLOX_PLUGINS_DIR"] = td
            try:
                st0 = get_companion_status(47890)
                self.assertFalse(st0["installed"])

                st1 = install_companion_plugin(47890)
                self.assertTrue(st1["installed"])
                self.assertTrue(st1["upToDate"])
                self.assertTrue(Path(st1["pluginPath"]).is_file())

                record_human_heartbeat(action="selection", studio_place="DemoPlace")
                act = get_human_activity_status(active_window_sec=10.0)
                self.assertTrue(act["humanBusy"])
                self.assertEqual(act["lastAction"], "selection")

                st2 = uninstall_companion_plugin(47890)
                self.assertFalse(st2["installed"])
                self.assertTrue(st2["removed"])
            finally:
                if prev is None:
                    os.environ.pop("GAMECRAFT_ROBLOX_PLUGINS_DIR", None)
                else:
                    os.environ["GAMECRAFT_ROBLOX_PLUGINS_DIR"] = prev

    def test_wave2_api_endpoints_smoke(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            cfg_store = ConfigStore(td_p / "config.json")
            db = StudioDB(td_p / "studio.sqlite3")
            app = create_app(config_store=cfg_store, db=db)
            client = TestClient(app)

            r_comp = client.get("/api/studio/companion/status")
            self.assertEqual(r_comp.status_code, 200)
            self.assertTrue(r_comp.json()["ok"])

            r_hb = client.post("/api/studio/companion/heartbeat", json={"action": "selection", "studio_place": "Smoke"})
            self.assertEqual(r_hb.status_code, 200)
            self.assertTrue(r_hb.json()["ok"])


if __name__ == "__main__":
    unittest.main()
