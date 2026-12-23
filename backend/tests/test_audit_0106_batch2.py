"""Batch 2 (v0.10.6) audit remediation regression suite.

Covers:
1. Four-editor unified preserve-constraint enforcement before apply (workbench, vfx, entity, map).
2. Voice navigation vs. deterministic backend job handoff for content-modifying modeling actions.
3. /api/health version mismatch diagnostic against disk version.json / macOS Info.plist.
4. VFX ParticleEmitter intensity persistence/readback + separated preview/mount/readback states.
5. Editor/task-aware knowledge routing for VFX and entity parameter prompts.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.gas.agent.domain_workflows import (
    classify_workflow_domain,
    select_turn_subtopic_skills,
)
from backend.gas.agent.editor_tasks import (
    _validate_values_constraints_before_apply,
    edit_stage,
)
from backend.gas.agent.knowledge import GENERAL_SKILL_ROUTES
from backend.gas.engines.asset_vfx_workbench import (
    VfxWorkbenchManager,
    build_attach_vfx_luau,
)
from backend.gas.engines.intent_resolution import extract_constraints
from backend.gas.engines.voice_adapter import VoiceAdapterEngine
from backend.gas.engines.voice_navigation import (
    VOICE_CONTENT_PREVIEW_ACTIONS,
    VOICE_VIEW_ACTIONS,
)


class _DummyOrchestrator:
    def __init__(self, reply: str):
        self.reply = reply
        self.config_store = type("Cfg", (), {"load": lambda self: {}})()

    async def quick_chat(self, *_args, **_kwargs):
        return self.reply

    async def plan_editor_task(self, *_args, **_kwargs):
        return self.reply


class _DummyControl:
    def __init__(self):
        self.apply_calls = 0

    async def stage_apply(self, *_args, **_kwargs):
        self.apply_calls += 1
        return {"ok": True, "revision": 2, "state": {}}


class _DummyBridge:
    def __init__(self, readback_payload: dict):
        self.readback_payload = readback_payload
        self.last_luau = ""

    async def list_studios(self, **_kwargs):
        return [{"id": "studio_1", "connected": True}]

    async def execute_luau(self, luau: str, studio_id: str = ""):
        self.last_luau = luau
        return {"ok": True, "output": json.dumps(self.readback_payload, ensure_ascii=False)}


class FourEditorPreserveConstraintTests(unittest.IsolatedAsyncioTestCase):
    async def _run_runtime_stage_edit(self, snapshot: dict, instruction: str, editor: str, patch_payload: dict, *, locked_part_paths: list[str] | None = None):
        from unittest.mock import AsyncMock
        from backend.gas.agent.orchestrator import AgentOrchestrator
        from backend.gas.agent.runtime.providers import Provider
        from backend.gas.config import ConfigStore
        from backend.gas.db import StudioDB

        with tempfile.TemporaryDirectory() as td:
            data = Path(td)
            root = data / "proj"
            root.mkdir()
            cfg = ConfigStore(data / "config.json")
            cfg.save({
                "activeProjectId": "proj1",
                "projects": [{"id": "proj1", "name": "P1", "root": str(root), "kind": "roblox"}],
                "engine": {"provider": "openai_compat", "model": "gpt-test", "effort": "high"},
            })
            db = StudioDB(data / "db.sqlite")
            sid = db.create_session("proj1")["id"]
            live_snap = {**snapshot, "ok": True, "session": sid, "revision": str(snapshot["revision"])}
            ctrl = _DummyControl()
            ctrl.dispatch_command = AsyncMock(return_value={"ok": True, "result": live_snap})
            agent = AgentOrchestrator(cfg, db, AsyncMock())
            agent.control_plane = ctrl
            bad_decision = json.dumps({
                "kind": "call",
                "tool": "stage.edit",
                "args": {"editor": editor, "baseRevision": live_snap["revision"], "patch": patch_payload},
                "final": True,
            })
            finish_decision = json.dumps({"kind": "finish", "message": "已拦截"})
            with patch.object(Provider, "ask", new=AsyncMock(side_effect=[{"text": bad_decision}, {"text": finish_decision}])):
                res = await agent.run_turn(
                    session_id=sid,
                    user_text=instruction,
                    model_context=live_snap,
                    locked_part_paths=list(locked_part_paths or []),
                    allow_studio=False,
                )
            applied = [c for c in ctrl.dispatch_command.await_args_list if c.args and c.args[0] == "agent.stage_apply"]
            return res, applied

    async def test_vfx_preserve_smoke_blocks_bad_plan_before_apply(self):
        snapshot = {
            "editor": "vfx",
            "project": "proj1",
            "session": "sess1",
            "revision": 1,
            "values": {
                "core.color": "#ff8800",
                "sparks.rate": 24,
                "smoke.opacity": 0.35,
                "smoke.color": "#555555",
            },
        }
        bad_plan = json.dumps({
            "steps": [{"patch": {"sparks.rate": 64, "core.color": "#38bdf8", "smoke.opacity": 0.9}}],
        })
        ctrl = _DummyControl()

        async def _progress(_e):
            return None

        # Legacy edit_stage entrypoint must remain disabled with zero apply calls
        with self.assertRaisesRegex(RuntimeError, "旧执行入口已停用"):
            await edit_stage(
                _DummyOrchestrator(bad_plan),
                ctrl,
                snapshot,
                "把火星发射率调到64，核心改蓝色，烟雾不变",
                ["proj1", "sess1"],
                progress=_progress,
                steering={"notes": []},
                map_editor=None,
            )
        self.assertEqual(ctrl.apply_calls, 0)

        # Batch 4 (N04): explicit typed locked_part_paths blocks smoke.opacity before agent.stage_apply
        res, applied = await self._run_runtime_stage_edit(
            snapshot,
            "把火星发射率调到64，核心改蓝色，烟雾不变",
            "vfx",
            {"sparks.rate": 64, "core.color": "#38bdf8", "smoke.opacity": 0.9},
            locked_part_paths=["smoke.opacity"],
        )
        self.assertFalse(res["mutated"])
        self.assertEqual(applied, [])
        self.assertTrue(any(not ev["ok"] and "smoke.opacity" in ev.get("summary", "") for ev in res["assistantMessage"]["tool_events"]))

    async def test_entity_preserve_jump_height_blocks_bad_plan_before_apply(self):
        snapshot = {
            "editor": "entity",
            "project": "proj1",
            "session": "sess1",
            "revision": 1,
            "values": {"WalkSpeed": 16, "JumpHeight": 7.2, "MaxHealth": 100},
            "fields": {
                "WalkSpeed": {"min": 4, "max": 60},
                "JumpHeight": {"min": 2, "max": 30},
                "MaxHealth": {"min": 10, "max": 1000},
            },
        }
        bad_plan = json.dumps({
            "steps": [{"patch": {"WalkSpeed": 24, "JumpHeight": 12.0}}],
        })
        ctrl = _DummyControl()

        async def _progress(_e):
            return None

        # Legacy edit_stage entrypoint must remain disabled with zero apply calls
        with self.assertRaisesRegex(RuntimeError, "旧执行入口已停用"):
            await edit_stage(
                _DummyOrchestrator(bad_plan),
                ctrl,
                snapshot,
                "把移速改成24，跳跃高度不变",
                ["proj1", "sess1"],
                progress=_progress,
                steering={"notes": []},
                map_editor=None,
            )
        self.assertEqual(ctrl.apply_calls, 0)

        # Batch 4 (N04): explicit typed locked_part_paths blocks JumpHeight before agent.stage_apply
        res, applied = await self._run_runtime_stage_edit(
            snapshot,
            "把移速改成24，跳跃高度不变",
            "entity",
            {"WalkSpeed": 24, "JumpHeight": 12.0},
            locked_part_paths=["JumpHeight"],
        )
        self.assertFalse(res["mutated"])
        self.assertEqual(applied, [])
        self.assertTrue(any(not ev["ok"] and "JumpHeight" in ev.get("summary", "") for ev in res["assistantMessage"]["tool_events"]))

    def test_map_preserve_seed_blocks_seed_change(self):
        constraints = extract_constraints("把树木数量调到30，随机种子不变")
        violation = _validate_values_constraints_before_apply(
            "map",
            {"seed": 42, "maxItems": 18, "minSpacing": 6},
            {"seed": 99, "maxItems": 30, "minSpacing": 6},
            constraints,
        )
        self.assertIsNotNone(violation)
        self.assertIn("seed", violation or "")


class VoiceDeterministicJobHandoffTests(unittest.IsolatedAsyncioTestCase):
    async def test_content_modeling_shortcut_creates_deterministic_job(self):
        from unittest.mock import AsyncMock
        from backend.gas.engines.voice_navigation import match_navigation

        # Content-modifying actions must NOT remain in the pure voice view allowlist
        self.assertTrue(VOICE_CONTENT_PREVIEW_ACTIONS.isdisjoint(VOICE_VIEW_ACTIONS))
        self.assertNotIn("camera", VOICE_CONTENT_PREVIEW_ACTIONS)
        self.assertNotIn("model_undo", VOICE_CONTENT_PREVIEW_ACTIONS)
        self.assertIsNone(match_navigation("镜像部件"))

        adapter = VoiceAdapterEngine.__new__(VoiceAdapterEngine)
        adapter._jobs = {}
        adapter._job_tasks = {}
        adapter._editor_steering = {}
        adapter._approvals = {}
        adapter._human_actions = {}
        adapter._clients = {}
        adapter._active_proposal_id = ""
        adapter._proposals = {}
        adapter._requests = {}
        adapter._stop_epoch = 0
        import asyncio as _asyncio
        adapter._submit_lock = _asyncio.Lock()
        adapter.control_plane = AsyncMock()
        adapter.control_plane.dispatch_command = AsyncMock(return_value={
            "ok": True,
            "result": {
                "ok": True,
                "editor": "workbench",
                "project": "proj_1",
                "session": "sess_1",
                "revision": "rev1",
                "selectedPartName": "Trunk",
                "parts": [{"name": "Trunk", "shape": "block", "pos": [0, 1, 0], "size": [1, 1, 1], "color": "#888888"}],
            },
        })
        adapter.timeline_notes = []
        adapter.emitted_ui = []
        adapter.pushed_events = []
        adapter.ui_calls = []
        adapter.orchestrator = type("Orch", (), {
            "run_turn": AsyncMock(return_value={"ok": True, "status": "completed", "reply": "已处理"}),
            "steer_broker": type("SB", (), {"push": lambda *_: None})(),
        })()

        adapter._collect_intent_context = lambda: ({"open": True, "editor": "workbench", "selectedPart": "Trunk"}, [], [])
        adapter._active_project_and_session = lambda: ({"id": "proj_1"}, "sess_1")
        adapter._scene_context = lambda: ["proj_1", "sess_1"]
        adapter._visible_context = lambda: ["proj_1", "sess_1"]
        adapter._visible_editor = lambda: "workbench"
        adapter.get_policy = lambda: "copilot_auto"
        adapter._create_auto_checkpoint = AsyncMock(return_value="cp_test")
        adapter.status = lambda: {
            "activeJobs": [j for j in adapter._jobs.values() if j.get("status") == "running"],
            "activeProposal": None,
        }
        adapter._emit_ui = lambda ev: _async_append(adapter.emitted_ui, ev)
        adapter._push_voice_event = lambda name, payload: _async_append(adapter.pushed_events, (name, payload))
        adapter._append_voice_timeline_note = lambda sid, note: adapter.timeline_notes.append((sid, note))

        async def _fake_ui(req):
            adapter.ui_calls.append(req)
            return {"ok": True, "mode": "sync", "spokenSummary": "已切换线框", "data": {"ack": True}}

        adapter._tool_control_ui = _fake_ui

        # Content-modifying utterance must hand off to backend Agent async job (never direct UI mutation)
        res = await adapter._tool_dispatch({"instruction": "镜像部件"}, caller="builtin")
        for t in list(adapter._job_tasks.values()):
            await t
        self.assertTrue(res.get("ok"))
        self.assertEqual(res.get("mode"), "async_job")
        self.assertTrue(res.get("jobId"))
        self.assertEqual(adapter.ui_calls, [])
        adapter.orchestrator.run_turn.assert_awaited_once()
        self.assertEqual(adapter.orchestrator.run_turn.await_args.kwargs["user_text"], "镜像部件")
        self.assertTrue(any(ev[0] == "job_started" for ev in adapter.pushed_events))
        self.assertTrue(any(ev[0] == "job_done" for ev in adapter.pushed_events))

        # Batch 4 (N16): voice utterances no longer bypass Agent via local navigation shortcuts.
        view_res = await adapter._tool_dispatch({"instruction": "打开线框"}, caller="builtin")
        for t in list(adapter._job_tasks.values()):
            await t
        self.assertTrue(view_res.get("ok"))
        self.assertEqual(view_res.get("mode"), "async_job")
        self.assertTrue(view_res.get("jobId"))
        self.assertEqual(adapter.ui_calls, [])


async def _async_return(val):
    return val


async def _async_append(lst, item):
    lst.append(item)


class VfxIntensityAndStatusSeparationTests(unittest.IsolatedAsyncioTestCase):
    async def test_particle_intensity_luau_and_separated_mount_statuses(self):
        luau = build_attach_vfx_luau(
            target_object_id="obj_1",
            socket_name="lantern_flame",
            vfx_id="vfx_flame",
            vfx_name="Lantern Flame",
            layers=[{
                "layerId": "sparks",
                "name": "Sparks",
                "type": "particle",
                "enabled": True,
                "params": {"rate": 64, "color": "#38bdf8", "opacity": 0.9, "intensity": 1.6},
            }],
        )
        self.assertIn('SetAttribute("GameCraftVfxIntensity"', luau)
        self.assertIn('GetAttribute("GameCraftVfxIntensity")', luau)

        with tempfile.TemporaryDirectory() as tmp:
            mgr = VfxWorkbenchManager(Path(tmp) / "vfx.json")
            preset_id = mgr.list_presets()[0]["vfxId"]
            bridge = _DummyBridge({
                "ok": True,
                "targetObjectId": "obj_1",
                "socketName": "lantern_flame",
                "socketPath": "Workspace.Lantern.lantern_flame",
                "vfxId": preset_id,
                "mountedLayers": [
                    {"layerId": "layer_core", "rate": 24, "color": "#38bdf8", "opacity": 0.9, "intensity": 1.5},
                ],
            })
            res = await mgr.attach_vfx_to_socket(
                bridge,
                vfx_id=preset_id,
                target_object_id="obj_1",
                socket_name="lantern_flame",
                layers={
                    "backdrop": "night",
                    "playbackSpeed": 1.5,
                    "core": {"enabled": True, "rate": 24, "color": "#38bdf8", "opacity": 0.9, "intensity": 1.5},
                },
            )
            self.assertTrue(res.get("ok"), res)
            self.assertEqual(res.get("previewStatus"), "approximate_preview")
            self.assertEqual(res.get("mountStatus"), "mounted")
            self.assertEqual(res.get("readbackStatus"), "verified")
            self.assertEqual(res.get("previewFidelity"), "live_engine_verified")
            self.assertEqual(res.get("verifiedScope"), "mounted_layers")
            self.assertIs(res.get("renderVerified"), False)
            self.assertIn("backdrop", res.get("previewOnlyFields") or [])


class KnowledgeRoutingTests(unittest.TestCase):
    def test_vfx_and_entity_prompts_route_to_matching_domains_and_subtopics(self):
        vfx_prompt = "把火星发射率调到64，核心改蓝色"
        vfx_wf = classify_workflow_domain(vfx_prompt)
        self.assertEqual(vfx_wf["domain"], "animation_vfx")
        self.assertEqual(vfx_wf["subTrack"], "vfx_juice")
        vfx_selected = select_turn_subtopic_skills(vfx_wf["domain"], vfx_wf["subTrack"], vfx_prompt)
        vfx_sub_ids = [s["id"] for items in vfx_selected.values() for s in items]
        self.assertIn("vfx_particles_flipbooks_trails_beams", vfx_sub_ids)
        self.assertTrue(any("火星" in kws and "shader-programming" in skills for kws, skills in GENERAL_SKILL_ROUTES))

        ent_prompt = "把移速改成24，跳跃高度不变"
        ent_wf = classify_workflow_domain(ent_prompt)
        self.assertEqual(ent_wf["domain"], "gameplay_system")
        ent_selected = select_turn_subtopic_skills(ent_wf["domain"], ent_wf["subTrack"], ent_prompt)
        ent_sub_ids = [s["id"] for items in ent_selected.values() for s in items]
        self.assertIn("character_movement_camera_3c_feel", ent_sub_ids)
        self.assertTrue(any("移速" in kws and "game-feel" in skills for kws, skills in GENERAL_SKILL_ROUTES))


class HealthVersionMismatchTests(unittest.TestCase):
    def test_health_detects_version_mismatch_when_disk_differs(self):
        from fastapi.testclient import TestClient
        from backend.gas import app as app_mod

        with tempfile.TemporaryDirectory() as tmp:
            fake_root = Path(tmp)
            (fake_root / "version.json").write_text(json.dumps({"version": "9.9.9"}), encoding="utf-8")
            with patch.object(app_mod, "bundle_root", return_value=fake_root):
                client = TestClient(app_mod.create_app())
                resp = client.get("/api/health")
                self.assertEqual(resp.status_code, 200)
                data = resp.json()
                self.assertTrue(data["versionMismatch"])
                self.assertTrue(data["restartRecommended"])
                self.assertEqual(data["diskVersion"], "9.9.9")
                self.assertTrue(data["versionDiagnostic"])


if __name__ == "__main__":
    unittest.main()
