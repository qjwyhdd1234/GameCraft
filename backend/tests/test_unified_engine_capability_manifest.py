"""W4 Unified Engine Capability Manifest tests across Roblox, Web, Godot, WeChat Mini, and Douyin Mini."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from gas.agent.runtime.tools import catalog as runtime_tool_catalog, runtime_capabilities_snapshot
from gas.app import create_app
from gas.engines.adapters.registry import EngineRegistry
from gas.engines.multi_engine_adapter import MultiEngineCommandRouter


REQUIRED_MANIFEST_KEYS = {
    "manifestVersion",
    "engineId",
    "displayName",
    "adapterKind",
    "configured",
    "connected",
    "ready",
    "mode",
    "verificationLevel",
    "liveEngineVerified",
    "capabilities",
    "writeGuards",
    "limitations",
    "sourceRevision",
}

REQUIRED_CAP_KEYS = {
    "projectCreate",
    "sceneRead",
    "sceneWrite",
    "viewport",
    "interactionVerify",
    "scriptEdit",
    "playtest",
    "export",
    "deviceDebug",
}


class TestW4UnifiedEngineCapabilityManifest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.web_root = self.root / "web_proj"
        self.web_root.mkdir()
        (self.web_root / "index.html").write_text("<html><body>web</body></html>", encoding="utf-8")
        self.godot_scene = self.root / "godot_proj" / "camp.tscn"
        self.godot_scene.parent.mkdir()
        self.godot_scene.write_text('[gd_scene format=3]\n[node name="Root" type="Node3D"]\n', encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_01_all_five_platforms_return_unified_manifest_structure_and_honest_bounds(self) -> None:
        from gas.engines.adapters.capability_manifest import build_all_engine_manifests

        manifests = build_all_engine_manifests(
            active_engine="web",
            project_root=self.web_root,
            roblox_connected=False,
            roblox_mode="Disconnected",
            web_verified_level="browser_loaded",
            godot_scene_path=self.godot_scene,
        )
        for eid in ("roblox", "web", "godot", "mini_wx", "mini_tt"):
            self.assertIn(eid, manifests)
            m = manifests[eid]
            self.assertTrue(REQUIRED_MANIFEST_KEYS.issubset(m.keys()), f"{eid} missing keys: {REQUIRED_MANIFEST_KEYS - set(m.keys())}")
            self.assertTrue(REQUIRED_CAP_KEYS.issubset(m["capabilities"].keys()), f"{eid} missing cap keys")
            for v in m["capabilities"].values():
                self.assertIn(v, ("supported", "partial", "unsupported"))

        # Godot local file exists -> sceneRead supported, connected MUST be False, liveEngineVerified MUST be False
        g = manifests["godot"]
        self.assertEqual(g["adapterKind"], "godot_tscn_file")
        self.assertEqual(g["capabilities"]["sceneRead"], "supported")
        self.assertEqual(g["capabilities"]["viewport"], "unsupported")
        self.assertFalse(g["connected"])
        self.assertFalse(g["liveEngineVerified"])

        # Web without real interaction_verified CANNOT claim interactionVerify=supported + liveEngineVerified=True
        w = manifests["web"]
        self.assertEqual(w["adapterKind"], "web_runtime")
        self.assertNotEqual(w["capabilities"]["interactionVerify"], "supported")
        self.assertFalse(w["liveEngineVerified"])

        # Mini games: export supported != real-device debug supported
        for mini_id, expected_kind in (("mini_wx", "mini_wx_runtime"), ("mini_tt", "mini_tt_runtime")):
            mm = manifests[mini_id]
            self.assertEqual(mm["adapterKind"], expected_kind)
            self.assertEqual(mm["capabilities"]["export"], "supported")
            self.assertEqual(mm["capabilities"]["deviceDebug"], "unsupported")
            self.assertFalse(mm["liveEngineVerified"])

    def test_02_roblox_edit_vs_play_vs_disconnected_matches_tools_catalog(self) -> None:
        # 1. Disconnected Roblox -> write tools hidden AND manifest shows disconnected
        ctx_off = {
            "mode": "agent",
            "allowStudio": True,
            "studioBound": False,
            "studioMode": "Disconnected",
            "studioEditBound": False,
            "projectId": "p_rbx",
            "projectRoot": str(self.root),
            "engineKind": "roblox",
        }
        snap_off = runtime_capabilities_snapshot(ctx_off, include_unavailable=True)
        self.assertIn("engineManifest", snap_off)
        self.assertIn("engineManifests", snap_off)
        m_off = snap_off["engineManifest"]
        self.assertEqual(m_off["engineId"], "roblox")
        self.assertFalse(m_off["connected"])
        self.assertFalse(m_off["liveEngineVerified"])
        avail_off = {t["name"] for t in runtime_tool_catalog(ctx_off)}
        self.assertNotIn("scene.patch", avail_off)
        self.assertNotIn("script.sync", avail_off)

        # 2. Play mode Roblox -> sceneWrite unsupported, playtest read-only, differs from Edit mode
        ctx_play = {
            **ctx_off,
            "studioBound": True,
            "studioId": "st_1",
            "studioMode": "Play",
            "studioEditBound": False,
            "playtestCrossTurn": True,
        }
        snap_play = runtime_capabilities_snapshot(ctx_play, include_unavailable=True)
        m_play = snap_play["engineManifest"]
        self.assertTrue(m_play["connected"])
        self.assertEqual(m_play["mode"], "Play")
        self.assertEqual(m_play["capabilities"]["sceneWrite"], "unsupported")
        avail_play = {t["name"] for t in runtime_tool_catalog(ctx_play)}
        self.assertNotIn("scene.patch", avail_play)

        # 3. Edit mode Roblox -> connected, ready, liveEngineVerified, scene.patch exposed
        ctx_edit = {
            **ctx_off,
            "studioBound": True,
            "studioId": "st_1",
            "studioMode": "Edit",
            "studioEditBound": True,
            "playtestCrossTurn": False,
        }
        snap_edit = runtime_capabilities_snapshot(ctx_edit, include_unavailable=True)
        m_edit = snap_edit["engineManifest"]
        self.assertTrue(m_edit["connected"])
        self.assertTrue(m_edit["liveEngineVerified"])
        self.assertEqual(m_edit["capabilities"]["sceneWrite"], "supported")
        avail_edit = {t["name"] for t in runtime_tool_catalog(ctx_edit)}
        self.assertIn("scene.patch", avail_edit)

    def test_active_manifest_cannot_outrank_authorized_catalog(self) -> None:
        for engine, flags in (("web", {"mode": "ask"}), ("web", {"worker": True}),
                              ("mini_wx", {"previewOnly": True}), ("mini_tt", {"mode": "ask"})):
            with self.subTest(engine=engine, flags=flags):
                snapshot = runtime_capabilities_snapshot({"engineKind": engine, **flags})
                names = {row["name"] for row in snapshot["tools"] if row["available"]}
                self.assertFalse(names & {"web.export", "mini.export"})
                active = snapshot["engineManifest"]
                self.assertEqual(active, snapshot["engineManifests"][engine])
                self.assertEqual(active["capabilities"]["export"], "unsupported")
                if engine == "web":
                    self.assertEqual(active["capabilities"]["playtest"], "unsupported")
        for flags in ({"studioId": "qa", "playtestCrossTurn": True}, {"studioId": ""}):
            with self.subTest(flags=flags):
                snapshot = runtime_capabilities_snapshot(dict(
                    engineKind="roblox", allowStudio=True, studioBound=True, studioMode="Edit", **flags))
                names = {row["name"] for row in snapshot["tools"] if row["available"]}
                self.assertFalse(names & {"script.sync", "scene.patch"})
                active = snapshot["engineManifest"]
                self.assertFalse(active["liveEngineVerified"])
                self.assertEqual(active["capabilities"]["sceneWrite"], "unsupported")

    def test_03_switching_project_updates_manifest_and_blocks_old_engine_tools(self) -> None:
        ctx_web = {
            "mode": "agent",
            "allowStudio": False,
            "studioBound": False,
            "projectId": "p_web",
            "projectRoot": str(self.web_root),
            "engineKind": "web",
            "webEnabled": True,
        }
        snap_web = runtime_capabilities_snapshot(ctx_web, include_unavailable=True)
        self.assertEqual(snap_web["engineManifest"]["engineId"], "web")
        web_tools = {t["name"] for t in runtime_tool_catalog(ctx_web)}
        self.assertIn("web.build", web_tools)
        self.assertNotIn("scene.patch", web_tools)
        self.assertNotIn("script.sync", web_tools)

        ctx_mini = {
            "mode": "agent",
            "allowStudio": False,
            "studioBound": False,
            "projectId": "p_wx",
            "projectRoot": str(self.web_root),
            "engineKind": "mini_wx",
            "miniEnabled": True,
            "miniExportEnabled": True,
        }
        snap_mini = runtime_capabilities_snapshot(ctx_mini, include_unavailable=True)
        self.assertEqual(snap_mini["engineManifest"]["engineId"], "mini_wx")
        self.assertEqual(snap_mini["engineManifest"]["capabilities"]["deviceDebug"], "unsupported")
        mini_tools = {t["name"] for t in runtime_tool_catalog(ctx_mini)}
        self.assertIn("mini.export", mini_tools)
        self.assertNotIn("scene.patch", mini_tools)

    async def test_04_registry_multi_engine_router_and_http_endpoints_share_same_manifest(self) -> None:
        reg = EngineRegistry(auto_discover=False)
        vc = reg.voice_capabilities_catalog()
        self.assertEqual(vc["activeEngine"], "roblox")
        self.assertIn("activeManifest", vc)
        self.assertIn("manifests", vc)
        self.assertEqual(vc["activeManifest"]["engineId"], "roblox")
        self.assertTrue({"roblox", "web", "godot", "mini_wx", "mini_tt"}.issubset(vc["manifests"].keys()))

        router = MultiEngineCommandRouter(self.root / "me_data", godot_scene_path=self.godot_scene)
        probe = await router.probe_adapters()
        self.assertIn("manifests", probe)
        self.assertEqual(probe["manifests"]["godot"]["adapterKind"], "godot_tscn_file")
        self.assertFalse(probe["manifests"]["godot"]["connected"])
        self.assertEqual(probe["manifests"]["godot"]["capabilities"]["sceneRead"], "supported")
        self.assertFalse(probe["manifests"]["roblox"]["connected"])

        app = create_app()
        client = TestClient(app)
        r_rt = client.get("/api/agent/runtime/capabilities")
        self.assertEqual(r_rt.status_code, 200)
        j_rt = r_rt.json()
        self.assertIn("engineManifest", j_rt)
        self.assertIn("engineManifests", j_rt)

        r_me = client.get("/api/multi-engine/capabilities")
        self.assertEqual(r_me.status_code, 200)
        j_me = r_me.json()
        self.assertIn("manifests", j_me)
        self.assertEqual(
            j_rt["engineManifests"]["godot"]["adapterKind"],
            j_me["manifests"]["godot"]["adapterKind"],
        )


if __name__ == "__main__":
    unittest.main()
