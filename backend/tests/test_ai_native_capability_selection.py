"""AI-native capability selection contract.

These tests protect the product rule that the model owns interpretation,
capability selection, and sequencing.  The host owns authorization, scope,
transactions, readback, and recovery.
"""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from gas.agent.domain_workflows import (
    build_model_decides_context,
    build_model_decides_prompt,
)
from gas.agent.knowledge import build_split_experience_injection
from gas.agent.orchestrator import AgentOrchestrator
from gas.agent.tools import build_capability_manifest, get_tool_schemas
from gas.agent.feature_builder import upsert_feature_plan
from gas.engines.voice_intent_engine import compile_proposal_to_spec
from gas.agent.runtime.providers import Provider
from gas.agent.workflow import build_model_decides_stage_plan, build_stage_plan
from gas.config import ConfigStore
from gas.db import StudioDB


class AiNativeCapabilitySelectionTests(unittest.IsolatedAsyncioTestCase):
    def test_neutral_context_does_not_classify_or_lock_a_domain(self) -> None:
        ctx = build_model_decides_context()
        self.assertTrue(ctx["modelDecides"])
        self.assertFalse(ctx["keywordRouting"])
        self.assertFalse(ctx["fixedWorkflow"])
        self.assertEqual(ctx["domain"], "model_decides")
        self.assertEqual(ctx["preferredTools"], [])
        self.assertEqual(build_model_decides_stage_plan(), [{
            "id": "model_decides",
            "title": "模型自主规划",
            "description": "由模型根据用户目标、实时观察和工具回执决定能力组合与执行顺序。",
            "owner": "model",
            "status": "available",
            "verification": "每个写入后由宿主回读验证，冲突和撤销由宿主保护。",
        }])
        self.assertEqual(build_stage_plan("做地图和角色", has_reference=True), build_model_decides_stage_plan())

    def test_default_knowledge_injection_is_neutral(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            stable, dynamic = build_split_experience_injection(
                Path(td),
                "做一片森林，再把中央的石头改成可交互道具",
                project_kind="roblox",
            )
        self.assertTrue(stable)
        self.assertIn("AI 原生能力选择", dynamic)
        self.assertIn("宿主不会根据关键词替模型选择工种", dynamic)
        self.assertNotIn("路由说明", dynamic)
        self.assertNotIn("已匹配专属工作流", dynamic)

        compact = __import__("gas.agent.knowledge", fromlist=["build_experience_injection"]).build_experience_injection(
            Path(td), "做一片森林和一个角色", project_kind="roblox"
        )
        self.assertNotIn("本轮按任务动态挂载的本地 Skills", compact)

        from gas.agent.domain_workflows import classify_workflow_domain
        _, legacy_info = build_split_experience_injection(
            Path(td), "做一个角色", domain_info=classify_workflow_domain("做一个角色")
        )
        self.assertIn("AI 原生能力选择", legacy_info)
        self.assertNotIn("路由说明", legacy_info)

    def test_explicit_domain_is_only_a_hint(self) -> None:
        ctx = build_model_decides_context(requested_domain="map_level")
        self.assertEqual(ctx["requestedDomain"], "map_level")
        self.assertEqual(ctx["userHint"], "map_level")
        self.assertTrue(ctx["modelDecides"])
        self.assertFalse(ctx["domainLocked"])
        self.assertEqual(ctx["preferredTools"], [])
        self.assertIn("用户额外提示的能力方向", build_model_decides_prompt(user_hint="map_level") or "")

    def test_domain_label_does_not_hide_tools_in_live_capability_manifest(self) -> None:
        names = {item["name"] for item in get_tool_schemas(workflow_domain="ui_hud")}
        self.assertIn("model_part_sculpt", names)
        self.assertIn("map_editor_action", names)

        manifest = build_capability_manifest(workflow_domain="ui_hud", studio_connected=True)
        self.assertEqual(manifest["routingMode"], "model_decides")
        self.assertTrue(manifest["modelDecides"])
        self.assertFalse(manifest["keywordRouting"])
        self.assertEqual(manifest["toolCount"], manifest["globalToolCount"])

    def test_build_plan_without_model_steps_does_not_keyword_decompose(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            result = upsert_feature_plan(Path(td), goal="做一棵树和一片森林")
            steps = result["builds"]["steps"]
            self.assertEqual(len(steps), 1)
            self.assertTrue(steps[0]["id"].startswith("feat-"))
            self.assertIn("模型自主规划", steps[0]["title"])

    def test_voice_proposal_compilation_preserves_model_steps_without_host_decomposition(self) -> None:
        proposal = {
            "id": "vp_test",
            "utterance": "做一棵树",
            "domainId": "model_decides",
            "options": [{
                "key": "A",
                "title": "模型方案",
                "tagline": "按模型判断执行",
                "specSummary": "由模型继续决定实现方式",
                "swatches": ["#111111", "#222222", "#333333"],
            }],
        }
        spec = compile_proposal_to_spec(proposal, "A")
        self.assertEqual(spec["steps"], [])
        self.assertEqual(spec["planningMode"], "model_decides")

    async def test_live_turn_prompt_contains_model_owned_selection_and_domain_discovery(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = ConfigStore(root / "config.json")
            Path(root / "project").mkdir()
            pid = cfg.add_project(str(root / "project"), "QA", "roblox")["activeProjectId"]
            cfg.save({**cfg.load(), "engine": {"provider": "openai_compat", "model": "gpt-test", "effort": "high"}})
            db = StudioDB(root / "db.sqlite")
            sid = db.create_session(pid)["id"]
            bridge = MagicMock()
            orch = AgentOrchestrator(cfg, db, bridge)
            prompts: list[dict] = []

            async def ask(system, prompt, images=()):
                payload = json.loads(prompt.split("\n", 1)[1]) if "\n" in prompt else json.loads(prompt)
                prompts.append(payload)
                return {
                    "text": json.dumps({"kind": "finish", "message": "已根据目标自主选择能力并完成判断。"}),
                    "reported_model": "gpt-test",
                }

            with patch.object(Provider, "ask", new=AsyncMock(side_effect=ask)):
                result = await orch.run_turn(
                    session_id=sid,
                    user_text="把地图中的树改成可交互的发光道具",
                    request_id="req_ai_native_selection",
                    allow_studio=False,
                    provider_override="openai_compat",
                    model_override="gpt-test",
                    workflow_domain="auto",
                )

            self.assertEqual(result["status"], "answered")
            self.assertTrue(prompts)
            selection = prompts[0]["capabilitySelection"]
            self.assertTrue(selection["modelDecides"])
            self.assertFalse(selection["keywordRouting"])
            self.assertEqual(selection["domain"], "model_decides")
            self.assertEqual(selection["preferredTools"], [])
            self.assertIn("先用必要的只读观察", prompts[0]["capabilitySelectionPrompt"])
            self.assertIn("model=", prompts[0]["toolDomains"])
            self.assertIn("tools.describe", prompts[0]["tools"])
            self.assertNotIn("model.create", prompts[0]["tools"])
            self.assertIn("project.patch", prompts[0]["tools"])


if __name__ == "__main__":
    unittest.main()
