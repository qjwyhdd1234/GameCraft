"""End-to-end tests for Modeling Closed Loop (Map -> Modeling -> In-Place Writeback & Rollback)
and the 4 fixed CreatorWorkbenchPane routes.
"""
from __future__ import annotations

import copy
import json
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List

from gas.agent.editor_tasks import check_unsupported_workbench_request, edit_stage
from gas.engines.asset_vfx_workbench import (
    AssetWorkbenchManager,
    build_studio_mesh_snapshot_luau,
)
from gas.engines.map_editor import AssetLibraryStore
from gas.engines.voice_navigation import VOICE_GUARDED_WORKBENCH_ACTIONS, VOICE_VIEW_ACTIONS


class _FakeStudioRoundtripBridge:
    """Mock Studio bridge that executes snapshot, scene-list, pin, and stage_parts apply/rollback."""

    def __init__(self) -> None:
        self.studio_id = "studio-camp-1"
        self.models: Dict[str, Dict[str, Any]] = {
            "lamp_center": {
                "objectId": "lamp_center",
                "name": "CampLampCenter",
                "path": "Workspace.Camp.CampLampCenter",
                "className": "Model",
                "pivot": [0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0],
                "pos": [0.0, 0.0, 0.0],
                "locked": False,
                "parts": [
                    {"name": "Base", "className": "Part", "shape": "cylinder", "pos": [0.0, 0.25, 0.0], "rot": [0.0, 0.0, 0.0], "size": [1.4, 0.5, 1.4], "color": "#2f3542", "transparency": 0.0},
                    {"name": "Pole", "className": "Part", "shape": "cylinder", "pos": [0.0, 2.5, 0.0], "rot": [0.0, 0.0, 0.0], "size": [0.35, 4.0, 0.35], "color": "#2f3542", "transparency": 0.0},
                    {"name": "LampShade", "className": "Part", "shape": "cylinder", "pos": [0.0, 4.8, 0.0], "rot": [0.0, 0.0, 0.0], "size": [1.2, 0.9, 1.2], "color": "#f4c95d", "transparency": 0.15},
                ],
                "sockets": [{"name": "lantern_flame", "offset": [0.0, 4.6, 0.0]}],
            },
            "lamp_left": {
                "objectId": "lamp_left",
                "name": "CampLampLeft",
                "path": "Workspace.Camp.CampLampLeft",
                "className": "Model",
                "pivot": [-12.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0],
                "pos": [-12.0, 0.0, 0.0],
                "locked": False,
                "parts": [
                    {"name": "Base", "className": "Part", "shape": "cylinder", "pos": [0.0, 0.25, 0.0], "rot": [0.0, 0.0, 0.0], "size": [1.4, 0.5, 1.4], "color": "#2f3542", "transparency": 0.0},
                    {"name": "LampShade", "className": "Part", "shape": "cylinder", "pos": [0.0, 4.8, 0.0], "rot": [0.0, 0.0, 0.0], "size": [1.2, 0.9, 1.2], "color": "#f4c95d", "transparency": 0.15},
                ],
                "sockets": [{"name": "lantern_flame", "offset": [0.0, 4.6, 0.0]}],
            },
            "hero_mesh": {
                "objectId": "hero_mesh",
                "name": "CarvedStatueMesh",
                "path": "Workspace.Camp.CarvedStatueMesh",
                "className": "MeshPart",
                "pivot": [8.0, 0.0, 4.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0],
                "pos": [8.0, 0.0, 4.0],
                "locked": False,
                "parts": [
                    {"name": "CarvedStatueMesh", "className": "MeshPart", "shape": "block", "pos": [0.0, 2.0, 0.0], "rot": [0.0, 0.0, 0.0], "size": [2.0, 4.0, 2.0], "color": "#8c96a5", "transparency": 0.0},
                ],
                "sockets": [],
            },
        }
        self.force_readback_color_mismatch = False

    @staticmethod
    def _extract_edit(code: str) -> Dict[str, Any]:
        m = re.search(r"local edit = HttpService:JSONDecode\((.+)\)", code)
        assert m, "edit payload not found in Luau script"
        return json.loads(json.loads(m.group(1)))

    def _find_model(self, oid: str = "", path: str = "") -> Dict[str, Any] | None:
        if oid and oid in self.models:
            return self.models[oid]
        if path:
            for m in self.models.values():
                if m["path"] == path:
                    return m
        return None

    async def list_studios(self, **kwargs) -> List[Dict[str, Any]]:
        return [{"id": self.studio_id}]

    async def execute_luau(self, code: str, studio_id: str | None = None, timeout: float = 8.0) -> Dict[str, Any]:
        if "single_mesh_split_unsupported" in code:
            edit = self._extract_edit(code)
            target = self._find_model(edit.get("objectId", ""), edit.get("path", ""))
            if not target:
                return {"ok": True, "output": f"@@GAS_JSON@@{json.dumps({'ok': False, 'error': 'target_not_found'})}@@END_GAS_JSON@@"}
            if target.get("locked"):
                return {"ok": True, "output": f"@@GAS_JSON@@{json.dumps({'ok': False, 'error': 'locked'})}@@END_GAS_JSON@@"}
            prev = {
                "objectId": target["objectId"],
                "name": target["name"],
                "path": target["path"],
                "className": target["className"],
                "pivot": copy.deepcopy(target["pivot"]),
                "parts": copy.deepcopy(target["parts"]),
                "sockets": copy.deepcopy(target["sockets"]),
            }
            if edit.get("expected"):
                exp = edit["expected"]
                if exp.get("pivot") != prev["pivot"] or len(exp.get("parts", [])) != len(prev["parts"]):
                    return {"ok": True, "output": f"@@GAS_JSON@@{json.dumps({'ok': False, 'error': 'conflict'})}@@END_GAS_JSON@@"}
                by_name = {p["name"]: p for p in prev["parts"]}
                for ep in exp["parts"]:
                    cp = by_name.get(ep["name"])
                    if not cp or cp["size"] != ep["size"] or cp["color"].lower() != ep["color"].lower():
                        return {"ok": True, "output": f"@@GAS_JSON@@{json.dumps({'ok': False, 'error': 'conflict'})}@@END_GAS_JSON@@"}
            is_single_mesh = target["className"] == "MeshPart" or (
                len(target["parts"]) == 1 and target["parts"][0].get("className") == "MeshPart"
            )
            if is_single_mesh and len(edit.get("parts") or []) > 1:
                return {"ok": True, "output": f"@@GAS_JSON@@{json.dumps({'ok': False, 'error': 'single_mesh_split_unsupported'})}@@END_GAS_JSON@@"}
            old_by_name = {p["name"]: p for p in target["parts"]}
            new_parts = copy.deepcopy(edit.get("parts") or [])
            for np in new_parts:
                np.setdefault("className", old_by_name.get(np["name"], {}).get("className", "Part"))
            if self.force_readback_color_mismatch and new_parts:
                new_parts[0]["color"] = "#000000"
            target["parts"] = new_parts
            if isinstance(edit.get("sockets"), list):
                target["sockets"] = copy.deepcopy(edit["sockets"])
            after = {
                "objectId": target["objectId"],
                "name": target["name"],
                "path": target["path"],
                "className": target["className"],
                "pivot": copy.deepcopy(target["pivot"]),
                "parts": copy.deepcopy(target["parts"]),
                "sockets": copy.deepcopy(target["sockets"]),
            }
            payload = {"ok": True, "previous": prev, "after": after, "pivotPreserved": prev["pivot"] == after["pivot"]}
            return {"ok": True, "output": f"@@GAS_JSON@@{json.dumps(payload)}@@END_GAS_JSON@@"}

        # Studio mesh snapshot
        if "editableCapability" in code:
            m = re.search(r"local reqPath, reqOid, assignId = (\".*?\"), (\".*?\"), (true|false)", code)
            req_path = json.loads(m.group(1)) if m else ""
            req_oid = json.loads(m.group(2)) if m else ""
            target = self._find_model(req_oid, req_path) or self.models["lamp_center"]
            is_single_mesh = target["className"] == "MeshPart"
            payload = {
                "ok": True,
                "name": target["name"],
                "path": target["path"],
                "className": target["className"],
                "objectId": target["objectId"],
                "hasObjectId": True,
                "pivot": target["pivot"],
                "partCount": len(target["parts"]),
                "isSingleMesh": is_single_mesh,
                "meshPartNames": [p["name"] for p in target["parts"] if p.get("className") == "MeshPart"],
                "editableCapability": "single_mesh" if is_single_mesh else "multi_part",
                "parts": copy.deepcopy(target["parts"]),
                "sockets": copy.deepcopy(target["sockets"]),
            }
            return {"ok": True, "output": f"@@GAS_JSON@@{json.dumps(payload)}@@END_GAS_JSON@@"}

        return {"ok": False, "error": "unexpected_luau"}


class TestModelingClosedLoopAndWorkbenchRoutes(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self.bridge = _FakeStudioRoundtripBridge()
        self.assets = AssetWorkbenchManager(self.data_dir)
        self.library = AssetLibraryStore(self.data_dir)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    async def test_01_unsupported_workbench_requests_refused_explicitly(self) -> None:
        multi_snap = {"isSingleMesh": False, "title": "CampLampCenter"}
        single_snap = {"isSingleMesh": True, "title": "CarvedStatueMesh"}

        uv_err = check_unsupported_workbench_request(multi_snap, "给这个灯罩展UV并烘焙法线贴图")
        self.assertIsNotNone(uv_err)
        self.assertIn("UV", uv_err)

        split_err = check_unsupported_workbench_request(single_snap, "把雕像拆成头部和底座，单独改底座")
        self.assertIsNotNone(split_err)
        self.assertIn("MeshPart", split_err)

        ok_multi = check_unsupported_workbench_request(multi_snap, "把灯罩改宽一点，换成暖金色")
        self.assertIsNone(ok_multi)

        ok_whole_single = check_unsupported_workbench_request(single_snap, "整体放大一点并染成青铜色")
        self.assertIsNone(ok_whole_single)

    async def test_02_single_part_refine_apply_in_place_preserve_pivot_siblings_and_rollback(self) -> None:
        sibling_before = copy.deepcopy(self.bridge.models["lamp_left"])
        center_before = copy.deepcopy(self.bridge.models["lamp_center"])

        # Simulate refined lamp shade in 3D preview (only LampShade widened & warmed; Base/Pole intact)
        refined_parts = copy.deepcopy(center_before["parts"])
        refined_parts[2]["size"] = [1.8, 0.75, 1.8]
        refined_parts[2]["color"] = "#ff9f43"

        # Disallow non-instance_only scope for multi-part refinement
        bad_scope = await self.assets.apply_stage_parts_in_place(
            self.bridge,
            target_object_id="lamp_center",
            target_path="Workspace.Camp.CampLampCenter",
            parts=refined_parts,
            sockets=center_before["sockets"],
            scope="selected_references",
        )
        self.assertFalse(bad_scope["ok"])

        # Apply in-place to CampLampCenter only
        res = await self.assets.apply_stage_parts_in_place(
            self.bridge,
            target_object_id="lamp_center",
            target_path="Workspace.Camp.CampLampCenter",
            parts=refined_parts,
            sockets=center_before["sockets"],
            scope="instance_only",
            register_to_library=True,
            asset_name="CampLampCenter",
            library=self.library,
        )
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["pivotPreserved"])
        self.assertEqual(self.bridge.models["lamp_center"]["pivot"], center_before["pivot"])
        self.assertEqual(self.bridge.models["lamp_center"]["parts"][2]["size"], [1.8, 0.75, 1.8])
        self.assertEqual(self.bridge.models["lamp_center"]["parts"][2]["color"], "#ff9f43")
        # Unedited parts preserved
        self.assertEqual(self.bridge.models["lamp_center"]["parts"][0], center_before["parts"][0])
        self.assertEqual(self.bridge.models["lamp_center"]["parts"][1], center_before["parts"][1])
        # Sibling lamp untouched
        self.assertEqual(self.bridge.models["lamp_left"], sibling_before)
        self.assertIsNotNone(res["libraryEntry"])

        # Manual edit in Studio after apply -> rollback must refuse with conflict and preserve manual edit
        self.bridge.models["lamp_center"]["parts"][2]["color"] = "#00d2d3"
        conflict_rb = await self.assets.rollback_replacement(self.bridge, replacement_id=res["replacementId"])
        self.assertFalse(conflict_rb["ok"])
        self.assertEqual(conflict_rb["error"], "conflict")
        self.assertEqual(self.bridge.models["lamp_center"]["parts"][2]["color"], "#00d2d3")

        # Restore expected state -> rollback succeeds and restores original lamp shade & pivot
        self.bridge.models["lamp_center"]["parts"][2]["color"] = "#ff9f43"
        ok_rb = await self.assets.rollback_replacement(self.bridge, replacement_id=res["replacementId"])
        self.assertTrue(ok_rb["ok"], ok_rb)
        self.assertTrue(ok_rb["pivotPreserved"])
        self.assertEqual(self.bridge.models["lamp_center"]["parts"][2]["size"], [1.2, 0.9, 1.2])
        self.assertEqual(self.bridge.models["lamp_center"]["parts"][2]["color"], "#f4c95d")
        self.assertEqual(self.bridge.models["lamp_center"]["pivot"], center_before["pivot"])

    async def test_03_single_mesh_split_and_readback_mismatch_rejected(self) -> None:
        split_parts = [
            {"name": "Head", "size": [1.0, 1.0, 1.0], "pos": [0.0, 3.0, 0.0], "rot": [0.0, 0.0, 0.0], "color": "#8c96a5"},
            {"name": "Base", "size": [2.0, 1.0, 2.0], "pos": [0.0, 0.5, 0.0], "rot": [0.0, 0.0, 0.0], "color": "#8c96a5"},
        ]
        res = await self.assets.apply_stage_parts_in_place(
            self.bridge,
            target_object_id="hero_mesh",
            target_path="Workspace.Camp.CarvedStatueMesh",
            parts=split_parts,
            scope="instance_only",
        )
        self.assertFalse(res["ok"])
        self.assertIn("MeshPart", res["error"])

        # Readback mismatch detection
        self.bridge.force_readback_color_mismatch = True
        bad_rb = await self.assets.apply_stage_parts_in_place(
            self.bridge,
            target_object_id="lamp_center",
            target_path="Workspace.Camp.CampLampCenter",
            parts=self.bridge.models["lamp_center"]["parts"],
            scope="instance_only",
        )
        self.assertFalse(bad_rb["ok"])
        self.assertIn("回读校验失败", bad_rb["error"])

    def test_04_snapshot_luau_voice_action_and_fixed_app_routes(self) -> None:
        # load_studio_target must remain guarded (not in direct voice view allowlist).
        self.assertNotIn("load_studio_target", VOICE_VIEW_ACTIONS)
        self.assertIn("load_studio_target", VOICE_GUARDED_WORKBENCH_ACTIONS)
        luau = build_studio_mesh_snapshot_luau(path="Workspace.Camp.CampLampCenter", object_id="lamp_center", assign_id=True)
        self.assertIn("@@GAS_JSON@@", luau)
        self.assertIn("isSingleMesh", luau)
        self.assertIn("editableCapability", luau)
        self.assertIn("pivot={pivot:GetComponents()}", luau)

        from gas.app import app
        routes = {getattr(r, "path", "") for r in app.routes}
        self.assertIn("/api/workbench/assets/apply-stage-parts", routes)
        self.assertIn("/api/workbench/studio-mesh-snapshot", routes)
        self.assertIn("/api/multi-engine/execute", routes)
        self.assertIn("/api/m4/creative-card", routes)
        self.assertIn("/api/m4/creative-card/{project_id}/evaluate", routes)

        # Verify CreatorWorkbenchPane.tsx no longer calls the 4 old 404 endpoints
        pane_src = (Path(__file__).resolve().parents[2] / "frontend/src/components/CreatorWorkbenchPane.tsx").read_text(encoding="utf-8")
        self.assertNotIn("/api/multi-engine/command", pane_src)
        self.assertNotIn("/api/multi-engine/undo", pane_src)
        self.assertNotIn("/check-conflict", pane_src)
        self.assertIn("/api/multi-engine/execute", pane_src)
        self.assertIn("/api/workbench/assets/apply-stage-parts", pane_src)
        self.assertIn("/evaluate", pane_src)

    async def test_05_voice_transfer_map_target_to_modeling_editor(self) -> None:
        from gas.engines.voice_adapter import VoiceAdapterEngine

        class _FakeControlPlane:
            def __init__(self) -> None:
                self.commands: List[tuple[str, Dict[str, Any]]] = []
                self.ui_state: Dict[str, Any] = {"openPanels": ["creator_workbench", "creator_workbench:map"]}

            async def dispatch_command(self, action: str, payload: Dict[str, Any], wait_ack: bool = True, source: str = "voice", **kwargs: Any) -> Dict[str, Any]:
                self.commands.append((action, dict(payload)))
                if action == "ui.toggle_panel" and payload.get("panel") == "creator_workbench":
                    tab = payload.get("tab") or "workbench"
                    self.ui_state["openPanels"] = ["creator_workbench", f"creator_workbench:{tab}"]
                    return {"ok": True, "result": {"ok": True, "tab": tab}}
                if action == "ui.workbench_action" and payload.get("action") == "load_studio_target":
                    return {"ok": True, "result": {"ok": True, "action": "load_studio_target"}}
                if action == "agent.stage_snapshot":
                    ed = payload.get("editor", "workbench")
                    base = {
                        "ok": True,
                        "editor": ed,
                        "revision": "rev-lamp-1",
                        "project": "p1",
                        "session": "s1",
                        "title": "CampLampCenter (3 部件)",
                    }
                    if ed == "workbench":
                        base.update({
                            "objectId": "lamp_center",
                            "path": "Workspace.Camp.CampLampCenter",
                            "className": "Model",
                            "isSingleMesh": False,
                            "parts": copy.deepcopy(bridge.models["lamp_center"]["parts"]),
                            "selectedPartName": "",
                            "scaleXYZ": [1, 1, 1],
                            "sockets": copy.deepcopy(bridge.models["lamp_center"]["sockets"]),
                        })
                    else:
                        base["values"] = {"maxItems": 10}
                    return {"ok": True, "result": base}
                return {"ok": True, "result": {"ok": True}}

        class _VoiceSceneBridge(_FakeStudioRoundtripBridge):
            async def execute_luau(self, code: str, studio_id: str | None = None, timeout: float = 8.0) -> Dict[str, Any]:
                if "single_mesh_split_unsupported" not in code and "editableCapability" not in code:
                    return {
                        "ok": True,
                        "objects": [
                            {"objectId": "lamp_left", "name": "CampLampLeft", "path": "Workspace.Camp.CampLampLeft", "className": "Model", "pos": [-12.0, 0.0, 0.0]},
                            {"objectId": "lamp_center", "name": "CampLampCenter", "path": "Workspace.Camp.CampLampCenter", "className": "Model", "pos": [0.0, 0.0, 0.0]},
                            {"objectId": "lamp_right", "name": "CampLampRight", "path": "Workspace.Camp.CampLampRight", "className": "Model", "pos": [12.0, 0.0, 0.0]},
                        ],
                    }
                return await super().execute_luau(code, studio_id=studio_id, timeout=timeout)

        class _DummyConfig:
            def __init__(self, root: Path) -> None:
                self._root = root

            def load(self) -> Dict[str, Any]:
                return {"voiceAgent": {"policy": "copilot_safe"}}

            def get_project(self, _pid: Any = None) -> Dict[str, Any]:
                return {"id": "p1", "name": "Camp", "root": str(self._root)}

        class _DummyDB:
            def get_session(self, sid: str) -> Dict[str, Any]:
                return {"id": sid, "project_id": "p1"}

            def list_sessions(self, pid: str, limit: int = 1) -> List[Dict[str, Any]]:
                return [{"id": "s1", "project_id": pid}]

        bridge = _VoiceSceneBridge()
        cp = _FakeControlPlane()
        async def _noop_broadcast(_ev: Dict[str, Any]) -> None:
            return None

        adapter = VoiceAdapterEngine(
            db=_DummyDB(),
            config_store=_DummyConfig(self.data_dir),
            studio_bridge=bridge,
            orchestrator=None,
            broadcast=_noop_broadcast,
            get_active_session=lambda: "s1",
        )
        adapter.control_plane = cp

        # 1) Transfer only: voice forwards verbatim instruction through awaiting_approval
        # without directly calling ui.workbench_action: load_studio_target or scanning Studio.
        from unittest.mock import AsyncMock
        from types import SimpleNamespace
        bridge.execute_luau = AsyncMock(wraps=bridge.execute_luau)
        adapter.orchestrator = SimpleNamespace(
            checkpoints=SimpleNamespace(create=AsyncMock(return_value={"id": "cp-transfer"})),
            run_turn=AsyncMock(return_value={"ok": True, "reply": "已加载目标", "workflow": {"changesRecorded": True}}),
        )
        res_transfer = await adapter._tool_dispatch({"instruction": "把中间那盏灯带到建模编辑器"}, caller="test")
        self.assertTrue(res_transfer["ok"], res_transfer)
        self.assertEqual(res_transfer["mode"], "awaiting_approval")
        self.assertIn("把中间那盏灯带到建模编辑器", res_transfer["data"]["approval"]["detail"])
        bridge.execute_luau.assert_not_awaited()
        self.assertFalse(any(a == "ui.workbench_action" and p.get("action") == "load_studio_target" for a, p in cp.commands))

        # 2) Transfer + edit: enters awaiting_approval with loaded stage snapshot, zero direct writes,
        # and approval forwards verbatim utterance to AgentOrchestrator.run_turn.
        cp.commands.clear()
        res_edit = await adapter._tool_dispatch({"instruction": "把中间那盏灯带到建模编辑器把灯罩改宽一点"}, caller="test")
        self.assertTrue(res_edit["ok"], res_edit)
        self.assertEqual(res_edit["mode"], "awaiting_approval")
        self.assertTrue(any(a == "agent.stage_snapshot" for a, _ in cp.commands))
        self.assertFalse(any(a == "ui.workbench_action" and p.get("action") == "load_studio_target" for a, p in cp.commands))
        approved = await adapter.resolve_approval(approval_id=res_edit["data"]["approval"]["id"], approved=True, via="ui")
        self.assertEqual(approved["mode"], "async_job")
        await adapter._job_tasks[approved["jobId"]]
        self.assertEqual(adapter.orchestrator.run_turn.await_args.kwargs["user_text"], "把中间那盏灯带到建模编辑器把灯罩改宽一点")


if __name__ == "__main__":
    unittest.main()
