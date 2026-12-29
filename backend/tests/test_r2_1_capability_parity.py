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

        # The live manifest stays complete when a legacy domain label is present
        gp = build_capability_manifest(studio_connected=True, workflow_domain="gameplay_system")
        self.assertEqual(gp["toolCount"], gp["globalToolCount"])
        self.assertTrue(gp["modelDecides"])
        self.assertFalse(gp["keywordRouting"])
        self.assertIn("map_editor_action", {t["name"] for t in gp["availableInCurrentTurn"]})

        # Historical exact counts remain available only through the explicit compatibility switch
        gp_legacy = build_capability_manifest(
            studio_connected=True,
            workflow_domain="gameplay_system",
            legacy_domain_filter=True,
        )
        lt = build_capability_manifest(
            studio_connected=True,
            workflow_domain="lighting_atmosphere",
            legacy_domain_filter=True,
        )
        gl = build_capability_manifest(studio_connected=True)
        self.assertEqual(gl["toolCount"], 47)
        self.assertEqual(gp_legacy["toolCount"], 35)
        self.assertEqual(lt["toolCount"], 42)
        map_unavail = next(u for u in gp_legacy["unavailableInCurrentTurn"] if u["name"] == "map_editor_action")
        self.assertEqual(map_unavail["reason"], "requires_scope_expansion")

    @patch.dict("os.environ", {"GAMECRAFT_DEFERRED_TOOLS": "0"})
    def test_four_protocol_loops_deliver_exact_manifest_and_support_live_expansion(self) -> None:
        from gas.agent import models as mdl
        from gas.agent import orchestrator as orch_mod
        from gas.agent.runtime import tools as rt_tools

        # Legacy per-protocol loops & re-exported adapter must stay removed on orchestrator.
        self.assertFalse(hasattr(orch_mod, "GeminiAPIAdapter"))
        for removed in ("_run_gemini_loop", "_run_openai_loop", "_run_openai_responses_loop", "_run_anthropic_loop"):
            self.assertFalse(hasattr(AgentOrchestrator, removed), f"legacy {removed} must stay removed")

        with tempfile.TemporaryDirectory() as td:
            cfg = ConfigStore(Path(td) / "config.json")
            cfg.save(
                {
                    "activeProjectId": "p1",
                    "projects": [{"id": "p1", "name": "P1", "root": td, "kind": "roblox"}],
                    "engine": {
                        "provider": "openai_compat",
                        "geminiApiKeys": ["gk"],
                        "geminiModel": "gemini-2.5-pro",
                        "openaiApiKey": "ok",
                        "openaiBaseUrl": "http://127.0.0.1:9/v1",
                        "openaiModel": "gpt-5",
                        "customProviders": [
                            {"id": "resp1", "protocol": "openai_responses", "apiKey": "rk", "baseUrl": "http://127.0.0.1:9/v1", "models": ["gpt-5"]},
                            {"id": "ant1", "protocol": "anthropic", "apiKey": "ak", "baseUrl": "https://api.anthropic.com", "models": ["claude"]},
                        ],
                    },
                    "ui": {"theme": "dark", "splitRatio": 0.34},
                }
            )
            db = StudioDB(Path(td) / "studio.db")
            bridge = _OnlineHouseBridge()
            orch = AgentOrchestrator(cfg, db, bridge)

            # Live scope expansion via LocalToolExecutor remains intact in non-read-only mode.
            ex = LocalToolExecutor(project_id="p1", project_root=Path(td), studio_bridge=bridge, allow_studio=True)
            ex.set_turn_tool_context(workflow_domain="gameplay_system")
            before_names = {
                t["name"]
                for t in get_tool_schemas(
                    read_only=False,
                    allow_studio=True,
                    workflow_domain="gameplay_system",
                    legacy_domain_filter=True,
                )
            }
            self.assertNotIn("map_editor_action", before_names)
            disc = asyncio.run(ex.execute("discover_capabilities", {"request_tools": ["map_editor_action"]}))
            self.assertTrue(disc["ok"])
            self.assertIn("map_editor_action", disc["scopeExpansion"]["approved"])
            self.assertIn("map_editor_action", {t["name"] for t in disc["availableInCurrentTurn"]})

            expected_ro_tools = set(rt_tools.registry({"worker": False, "allowStudio": False, "mode": "ask", "instruction": "只看"}).keys())
            self.assertTrue(expected_ro_tools.issubset(rt_tools.READS))
            expected_rw_tools = set(rt_tools.registry({"worker": False, "allowStudio": False, "mode": "agent", "instruction": "创建"}).keys())
            self.assertIn("model.create", expected_rw_tools)
            self.assertFalse(any(t.startswith("scene.") for t in expected_rw_tools))

            # Verify all 4 protocols deliver exact runtime tool manifest on step 1,
            # execute skills.search observe call, receive its result on step 2, and finish cleanly.
            async def _verify_protocol(proto: str, prov_id: str, model_id: str, mode: str, expected_tools: set[str]) -> None:
                sess = db.create_session("p1", f"proto-{proto}-{mode}")
                seen_payloads: list[dict[str, Any]] = []
                step = {"n": 0}

                def _next_json(raw_prompt: str) -> str:
                    payload = json.loads(raw_prompt.split("\n", 1)[1]) if "\n" in raw_prompt else json.loads(raw_prompt)
                    seen_payloads.append(payload)
                    step["n"] += 1
                    if step["n"] == 1:
                        return json.dumps({"kind": "observe", "tool": "skills.search", "args": {"query": "lighting"}})
                    return json.dumps({"kind": "finish", "message": f"{proto} ok"})

                if proto == "gemini":
                    async def _gen(*, contents=None, **_kw):
                        txt = contents[0]["parts"][-1]["text"]
                        return {"candidates": [{"content": {"role": "model", "parts": [{"text": _next_json(txt)}]}}]}
                    ctx_mgr = patch.object(mdl.GeminiAPIAdapter, "generate", new=AsyncMock(side_effect=_gen))
                elif proto == "openai":
                    async def _chat(*, messages=None, **_kw):
                        txt = messages[-1]["content"]
                        return {"choices": [{"message": {"content": _next_json(txt)}}]}
                    ctx_mgr = patch.object(mdl.OpenAICompatAdapter, "chat", new=AsyncMock(side_effect=_chat))
                elif proto == "responses":
                    async def _resp(*, input_items=None, **_kw):
                        txt = input_items[-1]["content"][-1]["text"]
                        return {"output": [{"type": "message", "content": [{"type": "output_text", "text": _next_json(txt)}]}]}
                    ctx_mgr = patch.object(mdl.OpenAIResponsesAdapter, "respond", new=AsyncMock(side_effect=_resp))
                else:
                    async def _msg(*, messages=None, **_kw):
                        txt = messages[-1]["content"][-1]["text"]
                        return {"model": model_id, "content": [{"type": "text", "text": _next_json(txt)}]}
                    ctx_mgr = patch.object(mdl.AnthropicAPIAdapter, "messages", new=AsyncMock(side_effect=_msg))

                with ctx_mgr:
                    res = await orch.run_turn(
                        session_id=sess["id"],
                        user_text="只读检查灯光知识" if mode == "ask" else "查询灯光知识并总结",
                        mode=mode,
                        provider_override=prov_id,
                        model_override=model_id,
                        request_id=f"req_{proto}_{mode}",
                        allow_studio=False,
                    )
                self.assertTrue(res["ok"], f"{proto}/{mode} failed: {res}")
                self.assertEqual(len(seen_payloads), 2, f"{proto}/{mode} expected 2 steps")
                self.assertEqual(set(seen_payloads[0]["tools"].keys()), expected_tools, f"{proto}/{mode} step 1 tool manifest mismatch")
                self.assertEqual(seen_payloads[1]["results"][0]["tool"], "skills.search")
                self.assertTrue(seen_payloads[1]["results"][0]["ok"])

            for proto, prov_id, model_id in (
                ("gemini", "gemini_api", "gemini-2.5-pro"),
                ("openai", "openai_compat", "gpt-5"),
                ("responses", "custom:resp1", "gpt-5"),
                ("anthropic", "custom:ant1", "claude"),
            ):
                asyncio.run(_verify_protocol(proto, prov_id, model_id, "ask", expected_ro_tools))
                asyncio.run(_verify_protocol(proto, prov_id, model_id, "agent", expected_rw_tools))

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
            self.assertEqual(body_gp["toolCount"], body_gp["globalToolCount"])
            self.assertEqual(len(body_gp["availableInCurrentTurn"]), body_gp["globalToolCount"])
            self.assertIn("map_editor_action", {t["name"] for t in body_gp["availableInCurrentTurn"]})

            r_gl = client.get("/api/capabilities", headers=hdr_auth)
            self.assertEqual(r_gl.json()["toolCount"], 47)


if __name__ == "__main__":
    unittest.main()
