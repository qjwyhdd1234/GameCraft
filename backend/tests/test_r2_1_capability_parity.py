"""R2.1 tests: exact single-source capability manifest parity, 4-protocol wiring, scope expansion & N01–N04 read-only J05."""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from gas.agent.orchestrator import AgentOrchestrator
from gas.agent.tools import (
    READ_ONLY_TOOL_NAMES,
    TOOL_SCHEMAS,
    LocalToolExecutor,
    build_capability_manifest,
    get_tool_schemas,
)
from gas.app import create_app
from gas.config import ConfigStore, get_local_auth_token
from gas.db import StudioDB
from gas.engines.studio_bridge import StudioBridge


class _OnlineHouseBridge(StudioBridge):
    """Minimal Studio stub exposing two houses A/B (same assetVersionId) + VFX mount."""

    def __init__(self) -> None:
        self.writes = 0
        self.models: dict[str, dict[str, Any]] = {
            "gc_house_a": {
                "objectId": "gc_house_a",
                "name": "HouseA",
                "assetVersionId": "av_house_v1",
                "pos": [0, 3, 0],
                "parts": {
                    "RoofFront": {"color": "#2563eb"},
                    "WindowLeft": {"color": "#fef08a"},
                },
                "vfx": ["wind_lantern_flame"],
            },
            "gc_house_b": {
                "objectId": "gc_house_b",
                "name": "HouseB",
                "assetVersionId": "av_house_v1",
                "pos": [24, 3, 0],
                "parts": {
                    "RoofFront": {"color": "#2563eb"},
                    "WindowLeft": {"color": "#fef08a"},
                },
                "vfx": [],
            },
        }

    async def list_studios(self, *args, **kwargs):
        return [{"id": "st_j05", "name": "TestPlace", "placeId": 12345, "mode": "Edit"}]

    async def execute_luau(self, script: str, **kwargs):
        # Refuse / count any mutating call
        if "Instance.new" in script or ":Destroy(" in script or ".Color =" in script or "PivotTo(" in script:
            self.writes += 1
        return {
            "ok": True,
            "output": "@@GAS_JSON@@"
            + json.dumps({"ok": True, "objects": list(self.models.values())})
            + "@@END_GAS_JSON@@",
        }


class TestR21CapabilityParity(unittest.TestCase):
    def test_exact_single_source_parity_across_domains_modes_and_strengths(self) -> None:
        matrix = [
            dict(read_only=False, allow_studio=True, workflow_domain="", micro_fast=False, strength_profile=None, task_stage=""),
            dict(read_only=False, allow_studio=True, workflow_domain="gameplay_system", micro_fast=False, strength_profile=None, task_stage=""),
            dict(read_only=False, allow_studio=True, workflow_domain="lighting_atmosphere", micro_fast=False, strength_profile=None, task_stage=""),
            dict(read_only=False, allow_studio=True, workflow_domain="map_level", micro_fast=False, strength_profile=None, task_stage=""),
            dict(read_only=False, allow_studio=True, workflow_domain="scene_prop_foliage", micro_fast=False, strength_profile=None, task_stage=""),
            dict(read_only=False, allow_studio=True, workflow_domain="", micro_fast=True, strength_profile=None, task_stage=""),
            dict(read_only=True, allow_studio=True, workflow_domain="gameplay_system", micro_fast=False, strength_profile=None, task_stage=""),
            dict(read_only=False, allow_studio=False, workflow_domain="", micro_fast=False, strength_profile=None, task_stage=""),
            dict(read_only=False, allow_studio=True, workflow_domain="", micro_fast=False, strength_profile={"allowBatchMutations": False}, task_stage=""),
            dict(read_only=False, allow_studio=True, workflow_domain="", micro_fast=False, strength_profile=None, task_stage="verify"),
        ]
        all_names = {t["name"] for t in TOOL_SCHEMAS}
        for kw in matrix:
            expected = {t["name"] for t in get_tool_schemas(**kw)}
            manifest = build_capability_manifest(studio_connected=kw["allow_studio"], studio_count=1 if kw["allow_studio"] else 0, **kw)
            avail = {t["name"] for t in manifest["availableInCurrentTurn"]}
            unavail = {t["name"] for t in manifest["unavailableInCurrentTurn"]}
            self.assertEqual(avail, expected, f"Parity mismatch for {kw}: diff={avail ^ expected}")
            self.assertEqual(manifest["toolCount"], len(expected))
            self.assertEqual(manifest["globalToolCount"], len(TOOL_SCHEMAS))
            self.assertEqual(avail | unavail, all_names, f"Partition mismatch for {kw}")
            self.assertEqual(avail & unavail, set(), f"Overlap between available and unavailable for {kw}")
            for u in manifest["unavailableInCurrentTurn"]:
                self.assertTrue(u.get("reason"), f"Missing reason on {u['name']}")
                self.assertTrue(u.get("howToEnable"), f"Missing howToEnable on {u['name']}")

        # Verify exact counts noted in v0.10.9 review (global=47, gameplay=35, lighting=42)
        gp = build_capability_manifest(studio_connected=True, workflow_domain="gameplay_system")
        lt = build_capability_manifest(studio_connected=True, workflow_domain="lighting_atmosphere")
        gl = build_capability_manifest(studio_connected=True)
        self.assertEqual(gl["toolCount"], 47)
        self.assertEqual(gp["toolCount"], 35)
        self.assertEqual(lt["toolCount"], 42)
        map_unavail = next(u for u in gp["unavailableInCurrentTurn"] if u["name"] == "map_editor_action")
        self.assertEqual(map_unavail["reason"], "requires_scope_expansion")

    def test_four_protocol_loops_deliver_exact_manifest_and_support_live_expansion(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = ConfigStore(Path(td) / "config.json")
            cfg.save(
                {
                    "activeProjectId": "p1",
                    "projects": [{"id": "p1", "name": "P1", "root": td, "kind": "roblox"}],
                    "engine": {"provider": "openai"},
                    "ui": {"theme": "dark", "splitRatio": 0.34},
                }
            )
            db = StudioDB(Path(td) / "studio.db")
            bridge = _OnlineHouseBridge()
            orch = AgentOrchestrator(cfg, db, bridge)

            async def _noop_emit(_ev: dict[str, Any]) -> None:
                return None

            # Check all 4 protocols deliver exact gameplay_system manifest set (35), and
            # expand to include map_editor_action on step 2 after discover_capabilities(request_tools=["map_editor_action"])
            expected_step1 = {t["name"] for t in get_tool_schemas(read_only=False, allow_studio=True, workflow_domain="gameplay_system")}
            self.assertNotIn("map_editor_action", expected_step1)

            async def _verify_protocol(proto: str) -> None:
                seen_tools: list[set[str]] = []
                ex = LocalToolExecutor(project_id="p1", project_root=Path(td), studio_bridge=bridge, allow_studio=True)

                def _record_and_expand(tools_arg: list[dict[str, Any]] | None) -> None:
                    seen_tools.append({t["name"] for t in (tools_arg or [])})

                if proto == "gemini":
                    step = {"n": 0}

                    async def _gen(*, tools=None, **_kw):
                        _record_and_expand(tools)
                        step["n"] += 1
                        if step["n"] == 1:
                            return {
                                "candidates": [
                                    {
                                        "content": {
                                            "role": "model",
                                            "parts": [{"functionCall": {"name": "discover_capabilities", "args": {"request_tools": ["map_editor_action"]}}}],
                                        }
                                    }
                                ]
                            }
                        return {"candidates": [{"content": {"role": "model", "parts": [{"text": "ok"}]}}]}

                    with patch("gas.agent.orchestrator.GeminiAPIAdapter.generate", new=AsyncMock(side_effect=_gen)):
                        await orch._run_gemini_loop(
                            api_keys=["k"], model="gemini-2.5-pro", base_url="http://x",
                            history=[], enriched_prompt="hi", attached_images=[],
                            executor=ex, tool_events=[], emit=_noop_emit, read_only=False,
                            system_prompt="sys", workflow_domain="gameplay_system",
                        )
                elif proto == "openai":
                    step = {"n": 0}

                    async def _chat(*, tools=None, **_kw):
                        _record_and_expand(tools)
                        step["n"] += 1
                        if step["n"] == 1:
                            return {
                                "choices": [
                                    {
                                        "message": {
                                            "content": "",
                                            "tool_calls": [
                                                {"id": "c1", "function": {"name": "discover_capabilities", "arguments": json.dumps({"request_tools": ["map_editor_action"]})}}
                                            ],
                                        }
                                    }
                                ]
                            }
                        return {"choices": [{"message": {"content": "ok"}}]}

                    with patch("gas.agent.orchestrator.OpenAICompatAdapter.chat", new=AsyncMock(side_effect=_chat)):
                        await orch._run_openai_loop(
                            api_key="k", base_url="http://x", model="gpt-5",
                            history=[], enriched_prompt="hi", attached_images=[],
                            executor=ex, tool_events=[], emit=_noop_emit, read_only=False,
                            system_prompt="sys", workflow_domain="gameplay_system",
                        )
                elif proto == "responses":
                    step = {"n": 0}

                    async def _resp(*, tools=None, **_kw):
                        _record_and_expand(tools)
                        step["n"] += 1
                        if step["n"] == 1:
                            return {
                                "output": [
                                    {"type": "function_call", "call_id": "r1", "name": "discover_capabilities", "arguments": json.dumps({"request_tools": ["map_editor_action"]})}
                                ]
                            }
                        return {"output": [{"type": "message", "content": [{"type": "output_text", "text": "ok"}]}]}

                    with patch("gas.agent.orchestrator.OpenAIResponsesAdapter.respond", new=AsyncMock(side_effect=_resp)):
                        await orch._run_openai_responses_loop(
                            api_key="k", base_url="http://x", model="gpt-5",
                            history=[], enriched_prompt="hi", attached_images=[],
                            executor=ex, tool_events=[], emit=_noop_emit, read_only=False,
                            system_prompt="sys", workflow_domain="gameplay_system",
                        )
                elif proto == "anthropic":
                    step = {"n": 0}

                    async def _msg(*, tools=None, **_kw):
                        _record_and_expand(tools)
                        step["n"] += 1
                        if step["n"] == 1:
                            return {
                                "content": [
                                    {"type": "tool_use", "id": "a1", "name": "discover_capabilities", "input": {"request_tools": ["map_editor_action"]}}
                                ]
                            }
                        return {"content": [{"type": "text", "text": "ok"}]}

                    with patch("gas.agent.orchestrator.AnthropicAPIAdapter.messages", new=AsyncMock(side_effect=_msg)):
                        await orch._run_anthropic_loop(
                            api_key="k", base_url="http://x", model="claude",
                            history=[], enriched_prompt="hi", attached_images=[],
                            executor=ex, tool_events=[], emit=_noop_emit, read_only=False,
                            system_prompt="sys", workflow_domain="gameplay_system",
                        )

                self.assertEqual(len(seen_tools), 2, f"{proto} expected 2 steps")
                self.assertEqual(seen_tools[0], expected_step1, f"{proto} step 1 mismatch")
                self.assertIn("map_editor_action", seen_tools[1], f"{proto} step 2 missing expanded map_editor_action")

            for p in ("gemini", "openai", "responses", "anthropic"):
                asyncio.run(_verify_protocol(p))

    def test_n01_n04_readonly_discovery_denies_writes_and_http_query_params(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bridge = _OnlineHouseBridge()
            # N01–N04: read_only=True executor with zero UI mounted
            ex = LocalToolExecutor(
                project_id="p1",
                project_root=Path(td),
                studio_bridge=bridge,
                read_only=True,
                allow_studio=True,
            )
            ex.set_turn_tool_context(workflow_domain="gameplay_system")

            # Discovery reflects exact read-only set and refuses expanding mutating / subagent / unknown tools
            disc = asyncio.run(
                ex.execute(
                    "discover_capabilities",
                    {"request_tools": ["map_editor_action", "spawn_worker", "nonexistent_tool", "studio_scene_graph"]},
                )
            )
            self.assertTrue(disc["ok"])
            avail = {t["name"] for t in disc["availableInCurrentTurn"]}
            self.assertTrue(avail.issubset(READ_ONLY_TOOL_NAMES))
            self.assertNotIn("map_editor_action", avail)
            denied = {d["tool"]: d["reason"] for d in disc["scopeExpansion"]["denied"]}
            self.assertEqual(denied["map_editor_action"], "denied_read_only_mode")
            self.assertEqual(denied["spawn_worker"], "denied_disabled_by_policy")
            self.assertEqual(denied["nonexistent_tool"], "denied_unknown_tool")
            self.assertIn("studio_scene_graph", disc["scopeExpansion"]["approved"])

            # Executor independently refuses any write operation even after discovery
            for bad_tool, bad_args in (
                ("map_editor_action", {"action": "place", "assetId": "x"}),
                ("creation_flow_action", {"action": "writeback_to_map", "draftId": "d"}),
                ("write_file", {"path": "hack.txt", "content": "nope"}),
                ("studio_execute_luau", {"script": "Instance.new('Part', workspace)"}),
            ):
                r_bad = asyncio.run(ex.execute(bad_tool, bad_args))
                self.assertFalse(r_bad["ok"], f"read_only must reject {bad_tool}")
            self.assertEqual(bridge.writes, 0)

            # HTTP GET /api/capabilities honors workflow_domain / read_only / micro_fast / strength_allow_batch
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
            app = create_app(config_store=cfg, db=db, studio_bridge=bridge)
            client = TestClient(app, client=("127.0.0.1", 50000))
            hdr_auth = {"Host": "127.0.0.1:47890", "X-GameCraft-Token": get_local_auth_token()}

            self.assertEqual(client.get("/api/capabilities", headers={"Host": "127.0.0.1:47890"}).status_code, 403)
            r_gp = client.get("/api/capabilities", headers=hdr_auth, params={"workflow_domain": "gameplay_system"})
            self.assertEqual(r_gp.status_code, 200)
            body_gp = r_gp.json()
            self.assertEqual(body_gp["toolCount"], 35)
            self.assertEqual(len(body_gp["availableInCurrentTurn"]), 35)
            self.assertTrue(any(u["name"] == "map_editor_action" and u["reason"] == "requires_scope_expansion" for u in body_gp["unavailableInCurrentTurn"]))

            r_gl = client.get("/api/capabilities", headers=hdr_auth)
            self.assertEqual(r_gl.json()["toolCount"], 47)


if __name__ == "__main__":
    unittest.main()
