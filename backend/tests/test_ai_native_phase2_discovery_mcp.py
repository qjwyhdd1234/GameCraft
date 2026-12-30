"""Phase 2 Batch 1 tests: dynamic capability discovery + safe external MCP gateway parity."""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from gas.agent.tools import LocalToolExecutor, build_capability_manifest
from gas.app import create_app
from gas.config import ConfigStore, get_local_auth_token
from gas.db import StudioDB
from gas.engines.mcp_gateway import GameCraftMcpGateway
from gas.engines.studio_bridge import StudioBridge


class _OfflineBridge(StudioBridge):
    async def list_studios(self, *args, **kwargs):
        return []


class _OnlineBridge(StudioBridge):
    async def list_studios(self, *args, **kwargs):
        return [{"studioId": "st_demo", "name": "TestPlace", "placeId": 12345}]


class TestPhase2CapabilityDiscoveryAndMcp(unittest.TestCase):
    def test_capability_manifest_and_agent_tool_dynamic_truthfulness(self) -> None:
        m_off = build_capability_manifest(engine="roblox", studio_connected=False, query="vfx")
        self.assertTrue(m_off["ok"])
        self.assertEqual(m_off["engine"], "roblox")
        self.assertFalse(m_off["connected"])
        self.assertEqual(m_off["availableSkills"], 54)
        self.assertEqual(sum(m_off["skillClusters"].values()), 54)
        self.assertEqual(m_off["engineCapabilities"]["vfx_socket_attach"]["status"], "requires_studio_connection")
        self.assertTrue(any(t["name"] == "vfx_workbench_action" for t in m_off["matched"]["tools"]))

        m_godot = build_capability_manifest(engine="godot", studio_connected=False)
        self.assertEqual(m_godot["engineCapabilities"]["vfx_socket_attach"]["status"], "unsupported")
        self.assertEqual(m_godot["engineCapabilities"]["open_cloud_upload"]["status"], "unsupported")

        # Never expose new external subagent delegation tools via capability discovery
        all_tool_names = {t["name"] for items in m_off["capabilities"].values() for t in items}
        self.assertNotIn("delegate_subagent", all_tool_names)
        self.assertIn("discover_capabilities", all_tool_names)

        with tempfile.TemporaryDirectory() as td:
            ex = LocalToolExecutor(project_id="p1", project_root=Path(td), studio_bridge=_OnlineBridge())
            res = asyncio.run(ex.execute("discover_capabilities", {"query": "隔壁还像在耳边"}))
            self.assertTrue(res["ok"])
            self.assertTrue(res["connected"])
            self.assertIn(
                "spatial_3d_audio_attenuation_occlusion_reverb",
                [s["id"] for s in res["matched"]["skills"]],
            )

    def test_http_capabilities_auth_enforcement(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = ConfigStore(Path(td) / "config.json")
            cfg.save(
                {
                    "activeProjectId": "p1",
                    "projects": [{"id": "p1", "name": "P1", "root": td, "kind": "roblox"}],
                    "engine": {"provider": "cli_agy"},
                    "ui": {"theme": "dark", "splitRatio": 0.34},
                }
            )
            db = StudioDB(Path(td) / "studio.db")
            app = create_app(config_store=cfg, db=db, studio_bridge=_OfflineBridge())
            client = TestClient(app, client=("127.0.0.1", 50000))

            r_unauth = client.get("/api/capabilities", headers={"Host": "127.0.0.1:47890"})
            self.assertEqual(r_unauth.status_code, 403)

            r_ok = client.get(
                "/api/capabilities",
                headers={"Host": "127.0.0.1:47890", "X-GameCraft-Token": get_local_auth_token()},
                params={"query": "vehicles"},
            )
            self.assertEqual(r_ok.status_code, 200)
            body = r_ok.json()
            self.assertTrue(body["ok"])
            self.assertEqual(body["availableSkills"], 54)
            self.assertIn("vehicles_mechs", [s["id"] for s in body["matched"]["skills"]])

    def test_mcp_gateway_new_ai_native_tools_and_permission_gating(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proj_dir = root / "game"
            proj_dir.mkdir(parents=True, exist_ok=True)
            cfg = ConfigStore(root / "config.json")
            cfg.add_project(str(proj_dir), name="Game", kind="roblox")
            cfg.update({"mcpGateway": {"permissionMode": "confirm_write"}})
            db = StudioDB(root / "studio.sqlite3")
            sess = db.create_session("Game", title="MCP P2", provider="cli_agy")

            gw = GameCraftMcpGateway(
                db=db,
                config_store=cfg,
                studio_bridge=_OfflineBridge(),
            )
            gw.set_active_session(sess["id"])
            client = TestClient(gw._build_asgi_app())
            ep = f"/mcp/{gw._secret}"

            r_list = client.post(ep, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            self.assertEqual(r_list.status_code, 200)
            tools = r_list.json()["result"]["tools"]
            by_name = {t["name"]: t for t in tools}

            for name in (
                "gamecraft_discover_capabilities",
                "gamecraft_world_state",
                "gamecraft_skills_catalog",
                "gamecraft_workbench_action",
            ):
                self.assertIn(name, by_name, f"missing MCP tool: {name}")

            # Ensure no subagent delegation tool exposed via MCP
            for bad in ("spawn_worker", "delegate_subagent", "gamecraft_spawn_worker"):
                self.assertNotIn(bad, by_name)

            # Read-only annotations verified
            for ro in ("gamecraft_discover_capabilities", "gamecraft_world_state", "gamecraft_skills_catalog"):
                self.assertTrue(by_name[ro]["annotations"]["readOnlyHint"])
                self.assertFalse(by_name[ro]["annotations"]["destructiveHint"])
            self.assertFalse(by_name["gamecraft_workbench_action"]["annotations"]["readOnlyHint"])

            # Read-only calls work even under confirm_write without blocking on approval
            r_cap = client.post(
                ep,
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "gamecraft_discover_capabilities", "arguments": {"query": "map"}},
                },
            )
            self.assertFalse(r_cap.json()["result"]["isError"])
            cap_data = json.loads(r_cap.json()["result"]["content"][0]["text"])
            self.assertEqual(cap_data["availableSkills"], 54)

            r_sk = client.post(
                ep,
                json={
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "gamecraft_skills_catalog", "arguments": {"mode": "search", "query": "给我做一辆车"}},
                },
            )
            self.assertFalse(r_sk.json()["result"]["isError"])
            sk_data = json.loads(r_sk.json()["result"]["content"][0]["text"])
            self.assertEqual(sk_data["skills"][0]["id"], "vehicles_mechs")

            # Read-only workbench action passes without approval modal
            r_wb_ro = client.post(
                ep,
                json={
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "gamecraft_workbench_action",
                        "arguments": {"tool": "asset_workbench_action", "args": {"action": "list_drafts"}},
                    },
                },
            )
            self.assertFalse(r_wb_ro.json()["result"]["isError"])

            # Mutating workbench action under confirm_write triggers approval gate (never executes silently)
            orig_req = gw._request_approval

            async def _deny(*_a, **_kw):
                return False

            gw._request_approval = _deny  # type: ignore[method-assign]
            try:
                r_wb_wr = client.post(
                    ep,
                    json={
                        "jsonrpc": "2.0",
                        "id": 5,
                        "method": "tools/call",
                        "params": {
                            "name": "gamecraft_workbench_action",
                            "arguments": {"tool": "asset_workbench_action", "args": {"action": "create_draft", "name": "Nope"}},
                        },
                    },
                )
                self.assertTrue(r_wb_wr.json()["result"]["isError"])
                self.assertIn("拒绝", r_wb_wr.json()["result"]["content"][0]["text"])
            finally:
                gw._request_approval = orig_req  # type: ignore[method-assign]


if __name__ == "__main__":
    unittest.main()
