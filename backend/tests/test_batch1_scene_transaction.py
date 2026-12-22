from __future__ import annotations

import asyncio
import copy
import json
import re
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from backend.gas.engines.scene_transaction import (
    SceneTransactionManager,
    build_three_lamps_fixture_luau,
    resolve_scene_target,
)
from backend.gas.engines.voice_adapter import VoiceAdapterEngine


def build_object_warm_lamp_options(target_snapshot: dict[str, Any], utterance: str = "") -> list[dict[str, Any]]:
    light = target_snapshot.get("light") if isinstance(target_snapshot.get("light"), dict) else {}
    base_br = float(light.get("brightness") if light.get("brightness") is not None else 2.0)
    base_rng = float(light.get("range") if light.get("range") is not None else 18.0)
    name = str(target_snapshot.get("name") or "目标灯具")
    return [
        {"key": "A", "title": "暖白柔光", "tagline": f"给「{name}」换成柔和暖白（3200K），自然提暖", "canLivePreview": True,
         "objectPatch": {"lightColor": "#ffe2bd", "lightBrightness": round(max(0.4, min(15.0, base_br * 1.05)), 2), "lightRange": round(max(6.0, min(60.0, base_rng)), 1), "lightEnabled": True}},
        {"key": "B", "title": "琥珀微醺", "tagline": f"给「{name}」调成吧台琥珀暖金（2700K），氛围更聚焦", "canLivePreview": True,
         "objectPatch": {"lightColor": "#ffb86c", "lightBrightness": round(max(0.4, min(15.0, base_br * 1.15)), 2), "lightRange": round(max(6.0, min(60.0, base_rng * 1.08)), 1), "lightEnabled": True}},
        {"key": "C", "title": "烛光暖橘", "tagline": f"给「{name}」调成浓郁烛光暖橘（2200K），明暗反差更强", "canLivePreview": True,
         "objectPatch": {"lightColor": "#ff9248", "lightBrightness": round(max(0.4, min(15.0, base_br * 1.25)), 2), "lightRange": round(max(6.0, min(60.0, base_rng * 0.92)), 1), "lightEnabled": True}},
    ]


class _FakeRobloxLampStudioBridge:
    """Stateful fake StudioBridge evaluating live_tuning Luau semantics for the 3-Lamps acceptance rig."""

    def __init__(self, studio_id: str = "studio-mac-1") -> None:
        self.studio_id = studio_id
        self.connected_studios: list[dict[str, str]] = [{"id": studio_id, "name": "ThreeLampsPlace"}]
        self.camera_flipped = False
        self.fail_next_apply = False
        self.corrupt_next_apply_color: str | None = None
        self.apply_count = 0
        self.objects: dict[str, dict] = {
            "gc_test_bar_lamp_1": {
                "name": "Lamp1",
                "path": "Workspace.__GAS_THREE_LAMPS_TEST__.Bar.Lamp1",
                "objectId": "gc_test_bar_lamp_1",
                "className": "Model",
                "pos": [-6.0, 9.0, 0.0],
                "size": [1.6, 1.2, 1.6],
                "scale": 1.0,
                "color": "#f5f5f5",
                "transparency": 0.0,
                "light": {
                    "className": "PointLight",
                    "path": "Workspace.__GAS_THREE_LAMPS_TEST__.Bar.Lamp1.Bulb.PointLight",
                    "color": "#d8e6ff",
                    "brightness": 2.0,
                    "range": 16.0,
                    "enabled": True,
                    "shadows": True,
                },
            },
            "gc_test_bar_lamp_2": {
                "name": "Lamp2",
                "path": "Workspace.__GAS_THREE_LAMPS_TEST__.Bar.Lamp2",
                "objectId": "gc_test_bar_lamp_2",
                "className": "Model",
                "pos": [0.0, 9.0, 0.0],
                "size": [1.6, 1.2, 1.6],
                "scale": 1.0,
                "color": "#f5f5f5",
                "transparency": 0.0,
                "light": {
                    "className": "PointLight",
                    "path": "Workspace.__GAS_THREE_LAMPS_TEST__.Bar.Lamp2.Bulb.PointLight",
                    "color": "#d8e6ff",
                    "brightness": 2.0,
                    "range": 16.0,
                    "enabled": True,
                    "shadows": True,
                },
            },
            "gc_test_bar_lamp_3": {
                "name": "Lamp3",
                "path": "Workspace.__GAS_THREE_LAMPS_TEST__.Bar.Lamp3",
                "objectId": "gc_test_bar_lamp_3",
                "className": "Model",
                "pos": [6.0, 9.0, 0.0],
                "size": [1.6, 1.2, 1.6],
                "scale": 1.0,
                "color": "#f5f5f5",
                "transparency": 0.0,
                "light": {
                    "className": "PointLight",
                    "path": "Workspace.__GAS_THREE_LAMPS_TEST__.Bar.Lamp3.Bulb.PointLight",
                    "color": "#d8e6ff",
                    "brightness": 2.0,
                    "range": 16.0,
                    "enabled": True,
                    "shadows": True,
                },
            },
            "gc_test_side_table": {
                "name": "SideTable",
                "path": "Workspace.__GAS_THREE_LAMPS_TEST__.SideTable",
                "objectId": "gc_test_side_table",
                "className": "Part",
                "pos": [12.0, 1.5, 4.0],
                "size": [3.0, 3.0, 3.0],
                "scale": 1.0,
                "color": "#8b6946",
                "transparency": 0.0,
                "light": None,
            },
        }

    def _with_viewport(self, obj: dict) -> dict:
        out = copy.deepcopy(obj)
        x = float(out["pos"][0])
        u = (0.5 - x / 30.0) if self.camera_flipped else (0.5 + x / 30.0)
        out["viewport"] = [round(u, 4), 0.42, True]
        return out

    async def list_studios(self, poll_attempts: int = 1, poll_delay: float = 0.06) -> list[dict[str, str]]:
        return list(self.connected_studios)

    async def execute_luau(self, luau: str, studio_id: str | None = None, timeout: float = 12.0) -> dict:
        if "local patch = HttpService:JSONDecode(" in luau:
            self.apply_count += 1
            if self.fail_next_apply:
                self.fail_next_apply = False
                return {"ok": False, "error": "Injected Studio write failure"}
            m_oid = re.search(r'local targetObjectId = ("(?:[^"\\]|\\.)*")', luau)
            m_path = re.search(r'local targetPath = ("(?:[^"\\]|\\.)*")', luau)
            m_patch = re.search(r'local patch = HttpService:JSONDecode\(("(?:[^"\\]|\\.)*")\)', luau)
            oid = json.loads(m_oid.group(1)) if m_oid else ""
            tpath = json.loads(m_path.group(1)) if m_path else ""
            patch = json.loads(json.loads(m_patch.group(1))) if m_patch else {}
            target = None
            if oid:
                target = self.objects.get(oid)
                if not target:
                    return {"ok": False, "error": f"ObjectId not found: {oid}"}
            else:
                for o in self.objects.values():
                    if o["path"] == tpath:
                        target = o
                        break
                if not target:
                    return {"ok": False, "error": f"Object not found: {tpath}"}
            if any(k.startswith("light") for k in patch):
                if not isinstance(target.get("light"), dict):
                    return {"ok": False, "error": f"No Light instance found on target: {target['path']}"}
                lt = target["light"]
                if "lightColor" in patch:
                    lt["color"] = self.corrupt_next_apply_color or str(patch["lightColor"]).lower()
                    self.corrupt_next_apply_color = None
                if "lightBrightness" in patch:
                    lt["brightness"] = float(patch["lightBrightness"])
                if "lightRange" in patch:
                    lt["range"] = float(patch["lightRange"])
                if "lightEnabled" in patch:
                    lt["enabled"] = bool(patch["lightEnabled"])
                if "lightShadows" in patch:
                    lt["shadows"] = bool(patch["lightShadows"])
            if "color" in patch:
                target["color"] = str(patch["color"]).lower()
            if "transparency" in patch:
                target["transparency"] = float(patch["transparency"])
            if "scale" in patch:
                target["scale"] = float(patch["scale"])
            return {"ok": True, "path": target["path"], "objectId": target["objectId"]}

        # List / Readback query
        m_oid = re.search(r'local targetObjectId = ("(?:[^"\\]|\\.)*")', luau)
        m_path = re.search(r'local targetPath = ("(?:[^"\\]|\\.)*")', luau)
        oid = json.loads(m_oid.group(1)) if m_oid else ""
        tpath = json.loads(m_path.group(1)) if m_path else ""
        focused = None
        if oid and oid in self.objects:
            focused = self._with_viewport(self.objects[oid])
        elif tpath:
            for o in self.objects.values():
                if o["path"] == tpath:
                    focused = self._with_viewport(o)
                    break
        objs = [] if oid else [self._with_viewport(o) for o in self.objects.values()]
        return {"ok": True, "focused": focused, "objects": objs}


class TestBatch1ThreeLampsAcceptance(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self.bridge = _FakeRobloxLampStudioBridge()
        self.mgr = SceneTransactionManager(self.data_dir)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _make_voice_adapter(self) -> VoiceAdapterEngine:
        adapter = VoiceAdapterEngine.__new__(VoiceAdapterEngine)
        adapter.studio_bridge = self.bridge
        adapter.config_store = None
        async def mock_planner(sid, prompt):
            target = json.loads(prompt.splitlines()[-1])["current"]
            options = build_object_warm_lamp_options(target)
            for opt in options:
                opt.update(specSummary=opt["tagline"], swatches=["#334455","#cc4400","#ffffff"])
            return json.dumps({"options":options})
        adapter.orchestrator = SimpleNamespace(plan_editor_task=AsyncMock(side_effect=mock_planner))
        adapter.db = SimpleNamespace(add_message=lambda *a, **k: None, list_messages=lambda *a, **k: [])
        adapter._proposals = {}
        adapter._active_proposal_id = ""
        adapter._tune_baselines = []
        adapter._last_tune_burst_at = 0.0
        adapter._tune_burst_notes = []
        adapter._scene_tx = self.mgr
        adapter._uses_roblox = lambda: True
        adapter._active_project_and_session = lambda: ({"id": "proj-1", "name": "BarDemo"}, "sess-1")
        adapter._emit_ui = AsyncMock()
        adapter._push_voice_event = AsyncMock()
        adapter.status = lambda: {"ok": True}
        return adapter

    def test_round01_target_lock_and_round06_zero_side_effects(self) -> None:
        objs = [self.bridge._with_viewport(o) for o in self.bridge.objects.values()]
        res = resolve_scene_target(objs, "吧台上方第二盏灯")
        self.assertTrue(res["ok"])
        self.assertEqual(res["target"]["objectId"], "gc_test_bar_lamp_2")
        lamp1_before = copy.deepcopy(self.bridge.objects["gc_test_bar_lamp_1"])
        lamp3_before = copy.deepcopy(self.bridge.objects["gc_test_bar_lamp_3"])
        table_before = copy.deepcopy(self.bridge.objects["gc_test_side_table"])
        applied = asyncio.run(self.mgr.apply_direct(
            self.bridge, studio_id="studio-mac-1", target_snapshot=res["target"],
            patch={"lightColor": "#ffb86c", "lightBrightness": 1.8}, label="Round01 warm lamp2",
        ))
        self.assertTrue(applied["ok"])
        self.assertEqual(self.bridge.objects["gc_test_bar_lamp_2"]["light"]["color"], "#ffb86c")
        self.assertEqual(self.bridge.objects["gc_test_bar_lamp_1"], lamp1_before)
        self.assertEqual(self.bridge.objects["gc_test_bar_lamp_3"], lamp3_before)
        self.assertEqual(self.bridge.objects["gc_test_side_table"], table_before)

    def test_round02_camera_rotation_and_rename_lock(self) -> None:
        self.bridge.camera_flipped = True
        objs = [self.bridge._with_viewport(o) for o in self.bridge.objects.values()]
        res = resolve_scene_target(objs, "吧台上方第二盏灯")
        self.assertTrue(res["ok"])
        self.assertEqual(res["target"]["objectId"], "gc_test_bar_lamp_2")
        opts = build_object_warm_lamp_options(res["target"])
        tx = self.mgr.begin_proposal(studio_id="studio-mac-1", target_snapshot=res["target"], options=opts)
        self.bridge.objects["gc_test_bar_lamp_2"]["name"] = "Lamp2_Renamed"
        self.bridge.objects["gc_test_bar_lamp_2"]["path"] = "Workspace.__GAS_THREE_LAMPS_TEST__.Moved.Lamp2_Renamed"
        self.assertTrue(asyncio.run(self.mgr.preview(self.bridge, tx["txId"], "B"))["ok"])
        self.assertTrue(asyncio.run(self.mgr.commit(self.bridge, tx["txId"], "B"))["ok"])
        self.assertEqual(self.bridge.objects["gc_test_bar_lamp_2"]["light"]["color"], "#ffb86c")

    def test_round03_04_05_07_three_options_tweak_commit_idempotent_and_cancel(self) -> None:
        lamp2 = self.bridge._with_viewport(self.bridge.objects["gc_test_bar_lamp_2"])
        opts = build_object_warm_lamp_options(lamp2)
        self.assertEqual([o["key"] for o in opts], ["A", "B", "C"])
        tx_c = self.mgr.begin_proposal(studio_id="studio-mac-1", target_snapshot=lamp2, options=opts)
        self.assertTrue(asyncio.run(self.mgr.preview(self.bridge, tx_c["txId"], "C"))["ok"])
        self.assertEqual(self.bridge.objects["gc_test_bar_lamp_2"]["light"]["color"], "#ff9248")
        self.assertTrue(asyncio.run(self.mgr.cancel(self.bridge, tx_c["txId"]))["ok"])
        self.assertEqual(self.bridge.objects["gc_test_bar_lamp_2"]["light"]["color"], "#d8e6ff")
        tx = self.mgr.begin_proposal(studio_id="studio-mac-1", target_snapshot=lamp2, options=opts)
        self.assertTrue(asyncio.run(self.mgr.preview(self.bridge, tx["txId"], "A"))["ok"])
        p_b = asyncio.run(self.mgr.preview(self.bridge, tx["txId"], "B", extra_tweaks="再暗一点"))
        self.assertTrue(p_b["ok"])
        self.assertLess(self.bridge.objects["gc_test_bar_lamp_2"]["light"]["brightness"], 1.8)
        c_b = asyncio.run(self.mgr.commit(self.bridge, tx["txId"], "B"))
        self.assertTrue(c_b["ok"] and not c_b.get("alreadyCommitted"))
        mgr_reloaded = SceneTransactionManager(self.data_dir)
        apply_before = self.bridge.apply_count
        c_again = asyncio.run(mgr_reloaded.commit(self.bridge, tx["txId"], "B"))
        self.assertTrue(c_again["ok"] and c_again.get("alreadyCommitted"))
        self.assertEqual(self.bridge.apply_count, apply_before)

    def test_round08_voice_adapter_end_to_end_explore_preview_commit_undo(self) -> None:
        adapter = self._make_voice_adapter()
        # Legacy direct voice executors are permanently removed.
        for legacy in ("_tool_explore_intent", "_tool_refine_or_commit", "_tool_tune_live", "_apply_lighting_live", "_revert_last_tune_baseline"):
            self.assertFalse(hasattr(adapter, legacy), f"legacy executor must stay removed: {legacy}")

        # Public forwarding path dispatches verbatim utterance through approval -> run_turn with 0 direct Studio writes.
        async def _check_dispatch() -> None:
            real_va = VoiceAdapterEngine(
                db=SimpleNamespace(list_sessions=lambda pid, limit=1: [{"id": "sess-1", "project_id": pid}],
                                   get_session=lambda sid: {"id": sid, "project_id": "proj-1"}),
                config_store=SimpleNamespace(load=lambda: {"voiceAgent": {"policy": "copilot_safe"}},
                                             get_project=lambda _pid=None: {"id": "proj-1", "name": "BarDemo", "root": str(self.data_dir)}),
                studio_bridge=self.bridge,
                orchestrator=SimpleNamespace(
                    checkpoints=SimpleNamespace(create=AsyncMock(return_value={"id": "cp-1"})),
                    run_turn=AsyncMock(return_value={"ok": True, "reply": "已提供三个方案", "workflow": {"changesRecorded": True}}),
                ),
                broadcast=AsyncMock(),
                get_active_session=lambda: "sess-1",
            )
            instruction = "把吧台上方第二盏灯调暖一点，给我三个方案"
            res = await real_va.call_tool("gamecraft_voice_dispatch", {"instruction": instruction})
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["mode"], "awaiting_approval")
            self.assertEqual(self.bridge.apply_count, 0)
            self.assertIn(instruction, res["data"]["approval"]["detail"])
            approved = await real_va.resolve_approval(approval_id=res["data"]["approval"]["id"], approved=True, via="ui")
            self.assertEqual(approved["mode"], "async_job")
            await real_va._job_tasks[approved["jobId"]]
            self.assertEqual(real_va.orchestrator.run_turn.await_args.kwargs["user_text"], instruction)
            self.assertEqual(self.bridge.apply_count, 0)

        asyncio.run(_check_dispatch())

        # Underlying SceneTransactionManager explore -> preview -> commit -> undo contract stays intact.
        lamp2 = self.bridge._with_viewport(self.bridge.objects["gc_test_bar_lamp_2"])
        opts = build_object_warm_lamp_options(lamp2)
        self.assertEqual(len(opts), 3)
        tx = self.mgr.begin_proposal(studio_id="studio-mac-1", target_snapshot=lamp2, options=opts)
        prev = asyncio.run(self.mgr.preview(self.bridge, tx["txId"], "B"))
        self.assertTrue(prev["ok"])
        self.assertEqual(self.bridge.objects["gc_test_bar_lamp_2"]["light"]["color"], "#ffb86c")
        comm = asyncio.run(self.mgr.commit(self.bridge, tx["txId"], "B"))
        self.assertTrue(comm["ok"])
        undone = asyncio.run(self.mgr.undo(self.bridge, tx["txId"]))
        self.assertTrue(undone["ok"])
        self.assertEqual(self.bridge.objects["gc_test_bar_lamp_2"]["light"]["color"], "#d8e6ff")
        self.assertEqual(self.bridge.objects["gc_test_bar_lamp_2"]["light"]["brightness"], 2.0)

    def test_round09_undo_protects_manual_user_edits(self) -> None:
        adapter = self._make_voice_adapter()
        self.assertFalse(hasattr(adapter, "_tool_tune_live"))
        self.assertFalse(hasattr(adapter, "_revert_last_tune_baseline"))

        # SceneTransactionManager enforces manual-edit conflict protection before undo.
        lamp2 = self.bridge._with_viewport(self.bridge.objects["gc_test_bar_lamp_2"])
        res = asyncio.run(self.mgr.apply_direct(
            self.bridge,
            studio_id="studio-mac-1",
            target_snapshot=lamp2,
            patch={"lightColor": "#ffb86c", "lightBrightness": 2.4},
            label="Round09 warm lamp2",
        ))
        self.assertTrue(res["ok"])
        tx_id = res["txId"]
        self.bridge.objects["gc_test_bar_lamp_2"]["light"]["color"] = "#00ff88"
        self.bridge.objects["gc_test_bar_lamp_2"]["light"]["brightness"] = 3.5
        blocked = asyncio.run(self.mgr.undo(self.bridge, tx_id))
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked.get("status"), "conflict")
        self.assertEqual(self.bridge.objects["gc_test_bar_lamp_2"]["light"]["color"], "#00ff88")
        forced = asyncio.run(self.mgr.undo(self.bridge, tx_id, force=True))
        self.assertTrue(forced["ok"])
        self.assertEqual(self.bridge.objects["gc_test_bar_lamp_2"]["light"]["color"], "#d8e6ff")

    def test_round10_errors_mismatches_cross_studio_and_ambiguity_never_fake_success(self) -> None:
        lamp2 = self.bridge._with_viewport(self.bridge.objects["gc_test_bar_lamp_2"])
        table = self.bridge._with_viewport(self.bridge.objects["gc_test_side_table"])
        self.bridge.fail_next_apply = True
        self.assertFalse(asyncio.run(self.mgr.apply_direct(
            self.bridge, studio_id="studio-mac-1", target_snapshot=lamp2, patch={"lightColor": "#ffb86c"},
        ))["ok"])
        self.bridge.corrupt_next_apply_color = "#112233"
        r_mis = asyncio.run(self.mgr.apply_direct(
            self.bridge, studio_id="studio-mac-1", target_snapshot=lamp2, patch={"lightColor": "#ffb86c"},
        ))
        self.assertFalse(r_mis["ok"])
        self.assertTrue(r_mis.get("mismatches"))
        self.assertFalse(asyncio.run(self.mgr.apply_direct(
            self.bridge, studio_id="studio-mac-1", target_snapshot=table, patch={"lightColor": "#ffb86c"},
        ))["ok"])
        self.bridge.objects["gc_test_bar_lamp_2"]["light"]["color"] = "#d8e6ff"
        ok_tx = asyncio.run(self.mgr.apply_direct(
            self.bridge, studio_id="studio-mac-1", target_snapshot=lamp2, patch={"lightColor": "#ffb86c"},
        ))
        self.assertTrue(ok_tx["ok"])
        self.bridge.connected_studios = [{"id": "studio-other-2", "name": "OtherPlace"}]
        self.assertFalse(asyncio.run(self.mgr.undo(self.bridge, ok_tx["txId"]))["ok"])
        objs = [self.bridge._with_viewport(o) for o in self.bridge.objects.values()]
        r_amb = resolve_scene_target(objs, "灯")
        self.assertFalse(r_amb["ok"] or not r_amb.get("ambiguous"))

    def test_three_lamps_fixture_luau_has_stable_ids(self) -> None:
        luau = build_three_lamps_fixture_luau()
        for token in ("__GAS_THREE_LAMPS_TEST__", "gc_test_bar_lamp_", "gc_test_side_table", "PointLight"):
            self.assertIn(token, luau)


if __name__ == "__main__":
    unittest.main()
