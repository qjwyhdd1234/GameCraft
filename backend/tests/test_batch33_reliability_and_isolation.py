"""Batch 3.3 regression tests: P0-01/02/03 & P1-01/02 reliability and project isolation."""

from __future__ import annotations

import asyncio
import copy
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from fastapi.testclient import TestClient  # noqa: E402

import gas.app as app_mod  # noqa: E402
import gas.config as config_mod  # noqa: E402
import gas.engines.spatial_studio as spatial_studio  # noqa: E402
from gas.agent.creator_workbench_tools import workbench_service  # noqa: E402
from gas.agent.runtime import vfx_entities  # noqa: E402
from gas.config import ConfigStore  # noqa: E402
from gas.db import StudioDB  # noqa: E402
from gas.engines.asset_vfx_workbench import AssetWorkbenchManager  # noqa: E402
from gas.engines.map_editor import MapEditorEngine, build_apply_atmosphere_luau  # noqa: E402


class _FakeLightingBridge:
    def __init__(self, initial: dict[str, Any]) -> None:
        self.studio_id = "studio_atmo"
        self.lighting = copy.deepcopy(initial)
        self.read_mode = "ok"
        self.write_count = 0

    async def list_studios(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return [{"id": self.studio_id, "mode": "Edit", "name": "QA"}]

    async def execute_luau(self, code: str, *, studio_id: str = "", timeout: float = 10.0) -> dict[str, Any]:
        if "Lighting.ClockTime =" in code:
            self.write_count += 1
            for line in code.splitlines():
                if line.startswith("Lighting.ClockTime ="):
                    self.lighting["clockTime"] = float(line.split("=", 1)[1].strip())
                elif line.startswith("Lighting.Brightness ="):
                    self.lighting["brightness"] = float(line.split("=", 1)[1].strip())
                elif line.startswith("Lighting.ExposureCompensation ="):
                    self.lighting["exposureCompensation"] = float(line.split("=", 1)[1].strip())
                elif line.startswith("Lighting.GlobalShadows ="):
                    self.lighting["globalShadows"] = line.split("=", 1)[1].strip() == "true"
                elif line.startswith("atmo.Density ="):
                    self.lighting["fogDensity"] = float(line.split("=", 1)[1].strip())
                    self.lighting["hasAtmosphere"] = True
                elif "atmo:Destroy()" in line:
                    self.lighting["hasAtmosphere"] = False
                    self.lighting["fogDensity"] = 0.0
                    self.lighting["fogColor"] = [196, 218, 240]
            return {"ok": True}
        if self.read_mode == "timeout":
            raise TimeoutError("Lighting readback timed out")
        if self.read_mode == "fail":
            return {"ok": False, "error": "bridge_disconnected"}
        if self.read_mode == "partial":
            partial = copy.deepcopy(self.lighting)
            partial.pop("brightness", None)
            return {"ok": True, "atmosphere": partial}
        return {"ok": True, "atmosphere": copy.deepcopy(self.lighting)}


class _FakePlaytestBridge:
    def __init__(self, *, server_res: Any = None, client_res: Any = None) -> None:
        self.server_res = server_res
        self.client_res = client_res
        self.console_calls = 0
        self.playing = False
        self.printed_lines: list[str] = []

    async def list_studios(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return [{"id": "studio_play", "mode": "Play" if self.playing else "Edit", "name": "QA"}]

    async def get_studio_state(self, *, studio_id: str | None = None) -> dict[str, Any]:
        if self.playing:
            return {
                "ok": True,
                "mode": "Play",
                "isPlaying": True,
                "datamodels": ["Server", "Client"],
                "text": "- Current Studio Mode: Play\n- Available DataModels: Server, Client",
            }
        return {
            "ok": True,
            "mode": "Edit",
            "isPlaying": False,
            "datamodels": ["Edit"],
            "text": "- Current Studio Mode: Edit\n- Available DataModels: Edit",
        }

    async def get_console_output(self, *, studio_id: str | None = None) -> dict[str, Any]:
        self.console_calls += 1
        if self.console_calls == 1:
            return {"ok": True, "lines": ["[Error] OldError before run"]}
        return {"ok": True, "lines": ["[Server] Fresh clean boot", *self.printed_lines]}

    async def start_stop_play(self, start: bool, *, studio_id: str | None = None) -> dict[str, Any]:
        self.playing = bool(start)
        return {"ok": True, "running": self.playing}

    async def execute_luau(
        self,
        code: str,
        *,
        studio_id: str | None = None,
        datamodel_type: str = "Edit",
        timeout: float = 20.0,
    ) -> Any:
        for m in re.finditer(r'print\("([^"]+)"\)', code):
            self.printed_lines.append(m.group(1))
        if "game.Players.LocalPlayer" in code or "RunService:IsRunning()" in code or "WaitForChild" in code:
            return {"ok": True, "ready": True, "text": "READY"}
        if datamodel_type == "Server":
            return self.server_res
        if datamodel_type == "Client":
            return self.client_res
        return {"ok": True}

    async def capture_image(self, path: Path, *, studio_id: str | None = None) -> dict[str, Any]:
        from PIL import Image
        Image.new("RGB", (64, 64), (30, 40, 50)).save(path)
        return {"ok": True, "path": str(path)}


class _FakeVfxBridge:
    def __init__(self) -> None:
        self.nodes: list[dict[str, Any]] = []
        self.sockets: dict[str, bool] = {"Socket_User": True}
        self.write_calls = 0

    async def execute_luau(self, code: str, *, studio_id: str = "", timeout: float = 10.0) -> dict[str, Any]:
        if "local checkNodes =" in code:
            self.write_calls += 1
            m_bid = re.search(r'local reqBindingId = "([^"]*)"', code)
            req_bid = m_bid.group(1) if m_bid else ""
            m_nodes = re.search(r'local expectedNodes = HttpService:JSONDecode\("((?:\\.|[^"\\])*)"\)', code)
            expected_nodes = []
            if m_nodes:
                expected_nodes = json.loads(json.loads('"' + m_nodes.group(1) + '"'))
            owned = [n for n in self.nodes if (not req_bid or n["bindingId"] == req_bid)]
            if req_bid and not owned:
                return {"ok": False, "error": "binding_not_found", "status": "binding_not_found"}
            for snap in expected_nodes:
                lid = str(snap.get("layerId") or "")
                found = next((n for n in owned if n["layerId"] == lid), None)
                if not found:
                    return {"ok": False, "error": "manual_edit_conflict", "status": "manual_edit_conflict", "reason": "missing_layer"}
                if snap.get("name") is not None and found["name"] != snap["name"]:
                    return {"ok": False, "error": "manual_edit_conflict", "status": "manual_edit_conflict", "reason": "renamed"}
                if snap.get("childCount") is not None and found.get("childCount", 0) != int(snap["childCount"]):
                    return {"ok": False, "error": "manual_edit_conflict", "status": "manual_edit_conflict", "reason": "children_modified"}
            self.nodes = [n for n in self.nodes if n not in owned]
            return {
                "ok": True,
                "removed": len(owned),
                "remainingOwnedNodes": 0,
                "removedAttachment": False,
                "preservedOtherChildren": 0,
                "hostPreserved": True,
            }
        if "GameCraftVfxId" in code and "Instance.new" in code:
            self.write_calls += 1
            m_bid = re.search(r'"(vbind_[0-9a-f]+)"', code) or re.search(r'local bindingId = "([^"]*)"', code)
            bid = m_bid.group(1) if m_bid else "vbind_test"
            self.nodes.append({
                "layerId": "flame_main",
                "name": "FlameMain",
                "className": "ParticleEmitter",
                "bindingId": bid,
                "childCount": 0,
            })
            return {
                "ok": True,
                "created": 1,
                "createdAttachment": False,
                "targetObjectId": "Workspace.Brazier",
                "targetPath": "Workspace.Brazier",
                "parentPart": "Workspace.Brazier.Base",
                "parentPartName": "Base",
                "parentPath": "Workspace.Brazier.Base",
                "socketName": "Socket_User",
                "socketPath": "Workspace.Brazier.Base.Socket_User",
                "vfxId": "vfx_ember",
                "bindingId": bid,
                "layerIds": ["flame_main"],
                "mountedLayers": [{"layerId": "flame_main", "name": "FlameMain", "className": "ParticleEmitter", "rate": 10}],
                "nodeSnapshots": [{
                    "layerId": "flame_main",
                    "name": "FlameMain",
                    "className": "ParticleEmitter",
                    "childCount": 0,
                }],
            }
        return {"ok": True, "exists": True, "path": "Workspace.Brazier", "className": "Model"}


class _FakeAgent:
    def __init__(self, bridge: Any) -> None:
        self.studio_bridge = bridge


class _FakeMapPlaceBridge:
    def __init__(self) -> None:
        self.write_calls = 0

    async def list_studios(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return [{"id": "studio_map", "mode": "Edit", "name": "QA"}]

    async def execute_luau(self, code: str, *, studio_id: str = "", timeout: float = 10.0) -> dict[str, Any]:
        self.write_calls += 1
        return {"ok": True, "placed": [], "removed": 0}


class TestBatch33ReliabilityAndIsolation(unittest.TestCase):
    def test_p0_01_atmosphere_undo_fail_closed_and_has_atmosphere_restore(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            engine = MapEditorEngine(Path(td))
            initial = {
                "hasAtmosphere": False,
                "clockTime": 14.0,
                "brightness": 2.0,
                "ambient": [110, 125, 145],
                "outdoorAmbient": [135, 150, 170],
                "exposureCompensation": 0.0,
                "globalShadows": True,
                "fogDensity": 0.0,
                "fogColor": [196, 218, 240],
            }
            bridge = _FakeLightingBridge(initial)
            applied = asyncio.run(engine.apply_atmosphere_preset(bridge, "rainy_night", project_id="proj_a"))
            self.assertTrue(applied["ok"])
            self.assertEqual(bridge.write_count, 1)

            # Simulate user manual tweak
            bridge.lighting["brightness"] = 7.5
            for mode, expected_status in (
                ("timeout", "unverified"),
                ("fail", "unverified"),
                ("partial", "unverified"),
                ("ok", "conflict"),
            ):
                bridge.read_mode = mode
                before_writes = bridge.write_count
                res = asyncio.run(engine.undo_atmosphere_op(bridge, applied["opId"], project_id="proj_a"))
                self.assertFalse(res["ok"], f"mode={mode} must reject")
                self.assertEqual(res["status"], expected_status, f"mode={mode}")
                self.assertEqual(bridge.write_count, before_writes, f"mode={mode} must do 0 writes")
                self.assertEqual(bridge.lighting["brightness"], 7.5)

            # Restore expected brightness and verify clean undo + hasAtmosphere=False destruction
            bridge.read_mode = "ok"
            bridge.lighting["brightness"] = applied["atmosphere"]["brightness"]
            ok_undo = asyncio.run(engine.undo_atmosphere_op(bridge, applied["opId"], project_id="proj_a"))
            self.assertTrue(ok_undo["ok"], ok_undo)
            self.assertEqual(ok_undo["status"], "undone")
            self.assertFalse(bridge.lighting["hasAtmosphere"])
            luau_no_atmo = build_apply_atmosphere_luau(initial)
            self.assertIn("atmo:Destroy()", luau_no_atmo)

    def test_p0_02_and_p1_01_workbench_project_isolation_and_promote_undo(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            data_dir = root / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            cfg = ConfigStore(data_dir / "config.json")
            db = StudioDB(data_dir / "gas.db")
            fake_bridge = _FakeMapPlaceBridge()
            with (
                patch.object(app_mod, "StudioBridge", return_value=fake_bridge),
                patch.object(config_mod, "APP_DATA_DIR", data_dir),
            ):
                app = app_mod.create_app(config_store=cfg, db=db, frontend_dist=root / "no_dist")
                client = TestClient(app)
                p_a = "proj_alpha_33"
                p_b = "proj_beta_33"
                cfg.update({"activeProjectId": p_a})

                parts = [{"name": "Base", "shape": "block", "pos": [0, 1, 0], "size": [2, 2, 2], "color": "#8899aa"}]
                r_create_a = client.post("/api/workbench/assets/draft", json={"name": "BrazierA", "parts": parts})
                self.assertEqual(r_create_a.status_code, 200, r_create_a.text)
                draft_a = r_create_a.json()["draft"]
                self.assertEqual(draft_a.get("projectId"), p_a)

                # Legacy unowned draft must not leak into active project
                aw = workbench_service(AssetWorkbenchManager, data_dir)
                legacy = aw.create_asset_draft(name="LegacyUnowned", dimensions=[2, 2, 2], parts=parts)
                shared = aw.create_asset_draft(name="SharedProp", dimensions=[2, 2, 2], parts=parts, project_id="shared")

                # Switch to ProjB
                cfg.update({"activeProjectId": p_b})
                r_list_b = client.get("/api/workbench/assets")
                self.assertEqual(r_list_b.status_code, 200)
                ids_b = {d["draftId"] for d in r_list_b.json()["drafts"]}
                self.assertNotIn(draft_a["draftId"], ids_b)
                self.assertNotIn(legacy["draftId"], ids_b)
                self.assertNotIn(shared["draftId"], ids_b)

                r_list_b_shared = client.get("/api/workbench/assets?include_shared=true")
                ids_b_shared = {d["draftId"] for d in r_list_b_shared.json()["drafts"]}
                self.assertIn(shared["draftId"], ids_b_shared)
                self.assertNotIn(legacy["draftId"], ids_b_shared)
                self.assertNotIn(draft_a["draftId"], ids_b_shared)

                # Cross-project overlay/version/promote/writeback must return 403 wrong_project with 0 writes
                r_ov = client.put(f"/api/workbench/assets/{draft_a['draftId']}/manual-overlay", json={"tintHex": "#ff0000"})
                self.assertEqual(r_ov.status_code, 403)
                self.assertEqual(r_ov.json()["error"], "wrong_project")

                r_ver = client.post(f"/api/workbench/assets/{draft_a['draftId']}/versions/save", json={"label": "hijack"})
                self.assertEqual(r_ver.status_code, 403)

                before_writes = fake_bridge.write_calls
                r_prom = client.post("/api/workbench/flow/promote-to-map", json={"draftId": draft_a["draftId"], "mode": "place", "position": [0, 0, 0]})
                self.assertEqual(r_prom.status_code, 403)
                self.assertEqual(r_prom.json()["error"], "wrong_project")
                self.assertEqual(fake_bridge.write_calls, before_writes)

                r_wb = client.post("/api/workbench/flow/writeback", json={"draftId": draft_a["draftId"], "scope": "single"})
                self.assertEqual(r_wb.status_code, 403)

                # Creating draft with foreign projectId must return 403
                r_bad_create = client.post("/api/workbench/assets/draft", json={"name": "Bad", "parts": parts, "projectId": p_a})
                self.assertEqual(r_bad_create.status_code, 403)

    def test_p0_03_vfx_direct_remove_shares_manual_edit_protection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bridge = _FakeVfxBridge()
            agent = _FakeAgent(bridge)
            ctx = {
                "dataDir": td,
                "projectId": "proj_vfx",
                "sessionId": "sess_vfx",
                "studioId": "studio_vfx",
                "mode": "agent",
                "allowStudio": True,
            }
            with patch.object(vfx_entities, "validate_studio_target_refs", return_value={"ok": True}):
                att = asyncio.run(vfx_entities.invoke(agent, "vfx.attach", {
                    "targetObjectId": "Workspace.Brazier",
                    "socketName": "Socket_User",
                    "vfxId": "vfx_ember",
                    "layers": [{"layerId": "flame_main", "type": "particle", "enabled": True, "params": {"rate": 10}}],
                }, ctx))
                self.assertTrue(att["ok"], att)
                self.assertEqual(len(bridge.nodes), 1)

                # Manual rename + child edit in Studio
                bridge.nodes[0]["name"] = "ArtistCustomFlame"
                bridge.nodes[0]["childCount"] = 1

                # Direct vfx.remove without undoToken must reject & preserve manual edits
                rm_blocked = asyncio.run(vfx_entities.invoke(agent, "vfx.remove", {
                    "targetObjectId": "Workspace.Brazier",
                    "socketName": "Socket_User",
                    "vfxId": "vfx_ember",
                }, ctx))
                self.assertFalse(rm_blocked["ok"])
                self.assertEqual(rm_blocked["status"], "manual_edit_conflict")
                self.assertEqual(len(bridge.nodes), 1)

                # Restore unmodified state -> direct vfx.remove succeeds and marks host record undone
                bridge.nodes[0]["name"] = "FlameMain"
                bridge.nodes[0]["childCount"] = 0
                rm_ok = asyncio.run(vfx_entities.invoke(agent, "vfx.remove", {
                    "targetObjectId": "Workspace.Brazier",
                    "socketName": "Socket_User",
                    "vfxId": "vfx_ember",
                }, ctx))
                self.assertTrue(rm_ok["ok"], rm_ok)
                self.assertEqual(len(bridge.nodes), 0)

                # Second remove with no active host binding must reject with 0 writes
                before_writes = bridge.write_calls
                rm_again = asyncio.run(vfx_entities.invoke(agent, "vfx.remove", {
                    "targetObjectId": "Workspace.Brazier",
                    "socketName": "Socket_User",
                    "vfxId": "vfx_ember",
                }, ctx))
                self.assertFalse(rm_again["ok"])
                self.assertEqual(rm_again["code"], "vfx_binding_record_not_found")
                self.assertEqual(bridge.write_calls, before_writes)

    def test_p1_02_playtest_probe_failure_vetoes_passed_and_verification_complete(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with (
                patch.object(spatial_studio, "SNAPSHOTS_DIR", Path(td)),
                patch.object(spatial_studio.asyncio, "sleep", new=AsyncMock(return_value=None)),
            ):
                # Failing server probe
                b_srv = _FakePlaytestBridge(server_res={"ok": False, "isError": True, "error": "luau error"})
                r_srv = asyncio.run(spatial_studio.verify_studio_gameplay(
                    b_srv,
                    "proj_play",
                    studio_id="studio_play",
                    test_goal="check reward",
                    server_test_luau="return 1",
                    capture_motion=False,
                ))
                self.assertFalse(r_srv["passed"])
                self.assertFalse(r_srv["probeResults"]["verificationComplete"])
                self.assertFalse(r_srv["probeResults"]["serverProbePassed"])
                self.assertFalse(r_srv["probeResults"]["requestedProbesPassed"])

                # Failing client probe (None)
                b_cli = _FakePlaytestBridge(client_res=None)
                r_cli = asyncio.run(spatial_studio.verify_studio_gameplay(
                    b_cli,
                    "proj_play",
                    studio_id="studio_play",
                    test_goal="check ui",
                    client_test_luau="return 1",
                    capture_motion=False,
                ))
                self.assertFalse(r_cli["passed"])
                self.assertFalse(r_cli["probeResults"]["verificationComplete"])
                self.assertFalse(r_cli["probeResults"]["clientProbePassed"])
                self.assertFalse(r_cli["probeResults"]["requestedProbesPassed"])

                # Passing server probe
                b_ok = _FakePlaytestBridge(server_res={"ok": True, "text": "REWARD_OK:360"})
                r_ok = asyncio.run(spatial_studio.verify_studio_gameplay(
                    b_ok,
                    "proj_play",
                    studio_id="studio_play",
                    test_goal="check reward pass",
                    server_test_luau="return 360",
                    capture_motion=False,
                ))
                self.assertTrue(r_ok["passed"])
                self.assertTrue(r_ok["probeResults"]["verificationComplete"])
                self.assertTrue(r_ok["probeResults"]["serverProbePassed"])
                self.assertTrue(r_ok["probeResults"]["requestedProbesPassed"])

    def test_batch331_lighting_snapshot_integrity_and_empty_active_project_isolation(self) -> None:
        # 1. Partial pre-apply / post-apply lighting snapshot must fail closed on undo with 0 writes
        with tempfile.TemporaryDirectory() as td:
            engine = MapEditorEngine(Path(td))
            initial = {
                "hasAtmosphere": True,
                "clockTime": 14.0,
                "brightness": 6.5,
                "ambient": [110, 125, 145],
                "outdoorAmbient": [135, 150, 170],
                "exposureCompensation": 0.0,
                "globalShadows": True,
                "fogDensity": 0.1,
                "fogColor": [196, 218, 240],
            }
            bridge = _FakeLightingBridge(initial)
            bridge.read_mode = "partial"
            op = asyncio.run(engine.apply_atmosphere_preset(bridge, "rainy_night", project_id="proj_a"))
            self.assertEqual(op["status"], "unverified")
            self.assertFalse(op["reversible"])
            before_writes = bridge.write_count
            bridge.read_mode = "ok"
            undo = asyncio.run(engine.undo_atmosphere_op(bridge, op["opId"], project_id="proj_a"))
            self.assertFalse(undo["ok"])
            self.assertEqual(undo["status"], "unverified")
            self.assertEqual(bridge.write_count, before_writes)

        # 2. Missing activeProjectId must block private draft listing & overlay mutation
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            data_dir = root / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            cfg = ConfigStore(data_dir / "config.json")
            db = StudioDB(data_dir / "gas.db")
            fake_bridge = _FakeMapPlaceBridge()
            with (
                patch("gas.config.APP_DATA_DIR", data_dir),
                patch.object(app_mod, "StudioBridge", return_value=fake_bridge),
                patch.object(app_mod, "APP_DATA_DIR", data_dir, create=True),
            ):
                app = app_mod.create_app(config_store=cfg, db=db, frontend_dist=root / "no_dist")
                client = TestClient(app)
                aw = workbench_service(AssetWorkbenchManager, data_dir)
                other = aw.create_asset_draft(
                    name="foreign",
                    dimensions=[2, 2, 2],
                    parts=[{"name": "base", "shape": "block", "pos": [0, 1, 0], "size": [2, 2, 2], "color": "#4488CC"}],
                    project_id="proj_other",
                )
                did = other["draftId"]
                cfg.update({"activeProjectId": "proj_active"})
                # Stale project_id query param must be rejected (403)
                r_stale = client.get("/api/workbench/assets", params={"project_id": "proj_other"})
                self.assertEqual(r_stale.status_code, 403)
                self.assertEqual(r_stale.json().get("drafts"), [])
                # Empty activeProjectId must hide private drafts and block overlay write
                cfg.update({"activeProjectId": ""})
                r_empty = client.get("/api/workbench/assets")
                self.assertEqual(r_empty.status_code, 200)
                self.assertEqual(r_empty.json().get("drafts"), [])
                r_ov = client.put(
                    f"/api/workbench/assets/{did}/manual-overlay",
                    json={"overlay": {"overrides": {"base": {"color": "#16A34A"}}}},
                )
                self.assertEqual(r_ov.status_code, 403)
                self.assertEqual(aw.get_draft(did)["parts"][0]["color"], "#4488CC")
                client.close()


if __name__ == "__main__":
    unittest.main()
