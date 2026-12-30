"""Unit tests for vendor classification, per-model reasoning effort discovery, catalog API, and HTTP effort forwarding."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gas.agent import models as m
from gas.agent.runtime.providers import Provider
from gas.app import create_app
from gas.config import ConfigStore
from gas.db import StudioDB


def _write_codex_fixture(codex_dir: Path) -> None:
    codex_dir.mkdir(parents=True, exist_ok=True)
    (codex_dir / "config.toml").write_text('model = "gpt-6.3-astra"\n', encoding="utf-8")
    (codex_dir / "models_cache.json").write_text(
        json.dumps(
            {
                "models": [
                    {
                        "slug": "gpt-6.3-astra",
                        "display_name": "GPT-6.3-Astra",
                        "visibility": "list",
                        "default_reasoning_level": "low",
                        "supported_reasoning_levels": [
                            {"effort": "low", "description": "Fast responses"},
                            {"effort": "medium", "description": "Balanced depth"},
                            {"effort": "high", "description": "Deeper reasoning"},
                            {"effort": "xhigh", "description": "Extra high"},
                            {"effort": "max", "description": "Maximum depth"},
                            {"effort": "ultra", "description": "Auto delegation"},
                            {"effort": "persistent", "description": "Long running"},
                        ],
                    },
                    {
                        "slug": "gpt-6-luna",
                        "display_name": "GPT-6-Luna",
                        "visibility": "list",
                        "default_reasoning_level": "medium",
                        "supported_reasoning_levels": [
                            {"effort": "low", "description": "Fast"},
                            {"effort": "medium", "description": "Balanced"},
                            {"effort": "high", "description": "Deep"},
                            {"effort": "xhigh", "description": "Extra"},
                            {"effort": "max", "description": "Max"},
                        ],
                    },
                    {
                        "slug": "gpt-6.1-sol",
                        "display_name": "GPT-6.1-Sol",
                        "visibility": "list",
                        "default_reasoning_level": "medium",
                        "supported_reasoning_levels": [
                            {"effort": "low", "description": "Fast"},
                            {"effort": "medium", "description": "Balanced"},
                            {"effort": "high", "description": "Deep"},
                            {"effort": "xhigh", "description": "Extra"},
                            {"effort": "max", "description": "Max"},
                            {"effort": "ultra", "description": "Ultra"},
                        ],
                    },
                    {
                        "slug": "gpt-reserve",
                        "display_name": "GPT-Reserve",
                        "visibility": "hide",
                        "default_reasoning_level": "medium",
                        "supported_reasoning_levels": [
                            {"effort": "low", "description": "Fast"},
                            {"effort": "medium", "description": "Balanced"},
                        ],
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    (codex_dir / "cc-switch-model-catalog.json").write_text(
        json.dumps(
            {
                "models": [
                    {
                        "slug": "gpt-6.1-sol",
                        "display_name": "GPT-6.1-Sol (CC override ignored)",
                        "visibility": "list",
                        "default_reasoning_level": "low",
                        "supported_reasoning_levels": [{"effort": "low", "description": "Only low"}],
                    },
                    {
                        "slug": "ccs-tokenfree2/gpt-6.2-sol",
                        "display_name": "gpt-6.2-sol（tokenfree2）",
                        "visibility": "list",
                        "default_reasoning_level": "high",
                        "supported_reasoning_levels": [
                            {"effort": "low", "description": "Fast"},
                            {"effort": "medium", "description": "Balanced"},
                            {"effort": "high", "description": "Deep"},
                            {"effort": "xhigh", "description": "Extra"},
                            {"effort": "max", "description": "Max"},
                        ],
                    },
                ]
            }
        ),
        encoding="utf-8",
    )


class TestVendorClassification(unittest.TestCase):
    def test_infer_model_vendor_all_known_families_and_fallbacks(self) -> None:
        cases = [
            ("gpt-4o", "", "", ("openai", "OpenAI")),
            ("o3-mini", "", "", ("openai", "OpenAI")),
            ("o1-preview", "", "", ("openai", "OpenAI")),
            ("o4-mini", "", "", ("openai", "OpenAI")),
            ("codex-auto-review", "", "", ("openai", "OpenAI")),
            ("chatgpt-4o-latest", "", "", ("openai", "OpenAI")),
            ("ccs-tokenfree2/gpt-6.1-sol", "ccswitch:tf2", "openai_responses", ("openai", "OpenAI")),
            ("gemini-4-neon-high", "cli_agy", "", ("google", "Google")),
            ("gemma-3-27b", "", "", ("google", "Google")),
            ("palm-2", "", "", ("google", "Google")),
            ("claude-opus-5-5-high", "cli_agy", "", ("anthropic", "Anthropic")),
            ("deepseek-r1", "custom:ds", "openai", ("deepseek", "DeepSeek")),
            ("qwen3-coder", "custom:ali", "openai", ("qwen", "通义千问")),
            ("qwq-32b", "", "", ("qwen", "通义千问")),
            ("grok-4", "", "", ("xai", "xAI")),
            ("llama-3.3-70b", "", "", ("meta", "Meta")),
            ("mistral-large", "", "", ("mistral", "Mistral")),
            ("mixtral-8x22b", "", "", ("mistral", "Mistral")),
            ("codestral-latest", "", "", ("mistral", "Mistral")),
            ("pixtral-12b", "", "", ("mistral", "Mistral")),
            ("glm-4.5", "", "", ("zhipu", "智谱 GLM")),
            ("chatglm3-6b", "", "", ("zhipu", "智谱 GLM")),
            ("kimi-k2", "", "", ("moonshot", "月之暗面 Kimi")),
            ("moonshot-v1-8k", "", "", ("moonshot", "月之暗面 Kimi")),
            ("MiniMax-M1", "", "", ("minimax", "MiniMax")),
            ("abab6.5-chat", "", "", ("minimax", "MiniMax")),
            # Provider / protocol fallbacks
            ("my-internal-slug", "cli_codex", "", ("openai", "OpenAI")),
            ("my-internal-slug", "openai_compat", "openai", ("openai", "OpenAI")),
            ("my-internal-slug", "gemini_api", "gemini", ("google", "Google")),
            ("my-internal-slug", "cli_gemini", "", ("google", "Google")),
            ("my-internal-slug", "cli_claude", "", ("anthropic", "Anthropic")),
            # Unknown model on generic custom openai-compat channel stays "other"
            ("local-custom-llm", "custom:local", "openai", ("other", "其他")),
        ]
        for model_id, provider, protocol, expected in cases:
            with self.subTest(model_id=model_id, provider=provider, protocol=protocol):
                self.assertEqual(m.infer_model_vendor(model_id, provider, protocol), expected)


class TestCodexMetadataAndArgs(unittest.TestCase):
    def test_discover_codex_models_reads_cache_and_preserves_default_first(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            codex_dir = Path(td)
            _write_codex_fixture(codex_dir)
            with patch.dict(os.environ, {"CODEX_HOME": str(codex_dir)}):
                meta = m._codex_model_metadata_map()
                self.assertIn("gpt-reserve", meta)
                # models_cache.json takes precedence over cc-switch-model-catalog.json on duplicate slug
                self.assertEqual(meta["gpt-6.1-sol"]["default_reasoning_level"], "medium")
                self.assertEqual(
                    [row["effort"] for row in meta["gpt-6.1-sol"]["supported_reasoning_levels"]],
                    ["low", "medium", "high", "xhigh", "max", "ultra"],
                )

                discovered = m.discover_codex_models()
                self.assertTrue(discovered)
                self.assertEqual(discovered[0]["id"], "gpt-6.3-astra")
                ids = [item["id"] for item in discovered]
                self.assertNotIn("gpt-reserve", ids)
                self.assertIn("ccs-tokenfree2/gpt-6.2-sol", ids)

                by_id = {item["id"]: item for item in discovered}
                astra = by_id["gpt-6.3-astra"]
                self.assertEqual(astra["defaultEffort"], "low")
                self.assertEqual(
                    [lv["value"] for lv in astra["effortLevels"]],
                    ["low", "medium", "high", "xhigh", "max", "ultra", "persistent"],
                )
                self.assertEqual(astra["effortLevels"][0]["description"], "Fast responses")
                self.assertTrue(astra["effortLevels"][0]["label"])

                luna = by_id["gpt-6-luna"]
                self.assertEqual(luna["defaultEffort"], "medium")
                self.assertEqual(
                    [lv["value"] for lv in luna["effortLevels"]],
                    ["low", "medium", "high", "xhigh", "max"],
                )

    def test_missing_codex_cache_degrades_gracefully(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with patch.dict(os.environ, {"CODEX_HOME": str(Path(td) / "missing")}):
                self.assertEqual(m._codex_model_metadata_map(), {})
                self.assertEqual(m.discover_codex_models(), [])

    def test_codex_exec_args_accepts_extended_efforts_and_rejects_invalid(self) -> None:
        for effort in ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra", "persistent"):
            with self.subTest(effort=effort):
                args = m.codex_exec_args("codex", "gpt-6.3-astra", effort, "agent")
                self.assertIn(f'model_reasoning_effort="{effort}"', args)
        for bad in ("turbo", "superhigh", "invalid"):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ValueError, "Codex 推理强度无效。"):
                    m.codex_exec_args("codex", "gpt-6.3-astra", bad, "agent")


class TestEnrichCatalogModels(unittest.TestCase):
    def test_cli_agy_suffix_families_and_standalone_model(self) -> None:
        raw = [
            {"id": "gemini-4-neon-xhigh", "label": "Gemini Neon (XHigh)"},
            {"id": "gemini-4-neon-low", "label": "Gemini Neon (Low)"},
            {"id": "gemini-4-neon-high", "label": "Gemini Neon (High)"},
            {"id": "gemini-4-neon-medium", "label": "Gemini Neon (Medium)"},
            {"id": "claude-opus-5-5-low", "label": "Claude Opus 5.5 (Low)"},
            {"id": "claude-opus-5-5-high", "label": "Claude Opus 5.5 (High)"},
            {"id": "claude-opus-5-5-medium", "label": "Claude Opus 5.5 (Medium)"},
            {"id": "gemini-pro-orchestrator", "label": "Orchestrator (Carbon)"},
        ]
        out = m.enrich_catalog_models("cli_agy", raw)
        by_id = {x["id"]: x for x in out}

        neon = by_id["gemini-4-neon-low"]
        self.assertEqual(neon["vendor"], "google")
        self.assertEqual(neon["vendorLabel"], "Google")
        self.assertTrue(neon["supportsEffort"])
        self.assertEqual(neon["effortFamilyId"], "gemini-4-neon")
        self.assertEqual(neon["familyLabel"], "Gemini Neon")
        self.assertEqual(neon["fixedEffort"], "low")
        self.assertEqual(
            list(neon["effortModelMap"].items()),
            [
                ("low", "gemini-4-neon-low"),
                ("medium", "gemini-4-neon-medium"),
                ("high", "gemini-4-neon-high"),
                ("xhigh", "gemini-4-neon-xhigh"),
            ],
        )
        self.assertEqual([lv["value"] for lv in neon["effortLevels"]], ["low", "medium", "high", "xhigh"])
        self.assertEqual(neon["defaultEffort"], "high")

        opus = by_id["claude-opus-5-5-medium"]
        self.assertEqual(opus["vendor"], "anthropic")
        self.assertEqual(opus["effortFamilyId"], "claude-opus-5-5")
        self.assertEqual(opus["familyLabel"], "Claude Opus 5.5")
        self.assertEqual(opus["fixedEffort"], "medium")
        self.assertEqual([lv["value"] for lv in opus["effortLevels"]], ["low", "medium", "high"])
        self.assertEqual(opus["defaultEffort"], "high")

        orch = by_id["gemini-pro-orchestrator"]
        self.assertTrue(orch["supportsEffort"])
        self.assertNotIn("effortFamilyId", orch)
        self.assertEqual([lv["value"] for lv in orch["effortLevels"]], ["low", "medium", "high"])
        self.assertEqual(orch["defaultEffort"], "high")

        # Existing _resolve_agy_model_and_effort conflict check must remain intact
        with self.assertRaises(ValueError):
            m._resolve_agy_model_and_effort("gemini-4-neon-high", "low")

    def test_cli_claude_and_cli_gemini_honestly_disable_effort(self) -> None:
        for provider, model_id in (("cli_claude", "claude-opus-4-1"), ("cli_gemini", "gemini-2.5-pro")):
            out = m.enrich_catalog_models(provider, [{"id": model_id, "label": model_id}])
            self.assertFalse(out[0]["supportsEffort"])
            self.assertEqual(out[0]["effortLevels"], [])
            self.assertEqual(out[0]["defaultEffort"], "")

    def test_api_models_effort_capabilities_and_cli_only_filtering(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            codex_dir = Path(td)
            _write_codex_fixture(codex_dir)
            with patch.dict(os.environ, {"CODEX_HOME": str(codex_dir)}):
                # cli_codex keeps ultra & persistent
                codex_out = m.enrich_catalog_models("cli_codex", [{"id": "gpt-6.3-astra", "label": "GPT-6.3-Astra"}])
                self.assertEqual(
                    [lv["value"] for lv in codex_out[0]["effortLevels"]],
                    ["low", "medium", "high", "xhigh", "max", "ultra", "persistent"],
                )

                # HTTP API strips ultra & persistent
                api_out = m.enrich_catalog_models(
                    "ccswitch:tf2",
                    [
                        {"id": "gpt-6.3-astra", "label": "gpt-6.3-astra"},
                        {"id": "ccs-tokenfree2/gpt-6.2-sol", "label": "gpt-6.2-sol"},
                        {"id": "gpt-4o", "label": "gpt-4o"},
                        {"id": "gpt-4.1", "label": "gpt-4.1"},
                        {"id": "o3-mini", "label": "o3-mini"},
                        {"id": "gpt-5.2", "label": "gpt-5.2"},
                    ],
                    protocol="openai_responses",
                )
                by_id = {x["id"]: x for x in api_out}
                self.assertEqual(
                    [lv["value"] for lv in by_id["gpt-6.3-astra"]["effortLevels"]],
                    ["low", "medium", "high", "xhigh", "max"],
                )
                self.assertEqual(by_id["ccs-tokenfree2/gpt-6.2-sol"]["defaultEffort"], "high")
                self.assertFalse(by_id["gpt-4o"]["supportsEffort"])
                self.assertEqual(by_id["gpt-4o"]["effortLevels"], [])
                self.assertFalse(by_id["gpt-4.1"]["supportsEffort"])
                self.assertTrue(by_id["o3-mini"]["supportsEffort"])
                self.assertEqual([lv["value"] for lv in by_id["o3-mini"]["effortLevels"]], ["low", "medium", "high"])
                self.assertEqual(by_id["o3-mini"]["defaultEffort"], "medium")
                self.assertEqual(
                    [lv["value"] for lv in by_id["gpt-5.2"]["effortLevels"]],
                    ["low", "medium", "high", "xhigh"],
                )
                self.assertEqual(by_id["gpt-5.2"]["defaultEffort"], "high")

                # Anthropic HTTP API vs non-reasoning models
                ant_out = m.enrich_catalog_models(
                    "ccswitch:ant",
                    [
                        {"id": "claude-opus-4-6", "label": "claude-opus-4-6"},
                        {"id": "claude-haiku-4-5", "label": "claude-haiku-4-5"},
                    ],
                    protocol="anthropic",
                )
                self.assertTrue(ant_out[0]["supportsEffort"])
                self.assertFalse(ant_out[1]["supportsEffort"])

                # DeepSeek / Qwen / Grok / Gemini / unknown
                misc = m.enrich_catalog_models(
                    "custom:misc",
                    [
                        {"id": "deepseek-r1", "label": "deepseek-r1"},
                        {"id": "deepseek-chat", "label": "deepseek-chat"},
                        {"id": "qwen3-coder", "label": "qwen3-coder"},
                        {"id": "grok-4", "label": "grok-4"},
                        {"id": "gemini-4-pro", "label": "gemini-4-pro"},
                        {"id": "gemini-2.0-flash", "label": "gemini-2.0-flash"},
                        {"id": "unknown-model-x", "label": "unknown-model-x"},
                    ],
                    protocol="openai",
                )
                m_map = {x["id"]: x for x in misc}
                self.assertTrue(m_map["deepseek-r1"]["supportsEffort"])
                self.assertFalse(m_map["deepseek-chat"]["supportsEffort"])
                self.assertTrue(m_map["qwen3-coder"]["supportsEffort"])
                self.assertTrue(m_map["grok-4"]["supportsEffort"])
                self.assertEqual([lv["value"] for lv in m_map["gemini-4-pro"]["effortLevels"]], ["low", "medium", "high", "xhigh"])
                self.assertFalse(m_map["gemini-2.0-flash"]["supportsEffort"])
                self.assertFalse(m_map["unknown-model-x"]["supportsEffort"])


class TestCatalogEndpointAndProviderEffort(unittest.TestCase):
    def test_catalog_endpoint_enriches_groups_and_computes_supports_effort(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                codex_dir = root / "codex_home"
                _write_codex_fixture(codex_dir)
                cfg = ConfigStore(root / "config.json")
                cfg.update(
                    {
                        "engine": {
                            "autoSyncCcSwitch": False,
                            "geminiApiKeys": ["AIzaTest"],
                            "geminiModel": "gemini-2.5-pro",
                            "openaiApiKey": "sk-test",
                            "openaiModel": "gpt-4o",
                            "customProviders": [
                                {
                                    "id": "ds-reason",
                                    "name": "DeepSeek R1",
                                    "protocol": "openai",
                                    "baseUrl": "https://api.deepseek.com/v1",
                                    "apiKey": "sk-ds",
                                    "models": ["deepseek-r1", "deepseek-chat"],
                                    "enabled": True,
                                },
                                {
                                    "id": "legacy-only",
                                    "name": "Legacy GPT-4o",
                                    "protocol": "openai",
                                    "baseUrl": "https://api.openai.com/v1",
                                    "apiKey": "sk-old",
                                    "models": ["gpt-4o", "gpt-4.1"],
                                    "enabled": True,
                                },
                            ],
                        }
                    }
                )
                db = StudioDB(root / "studio.sqlite3")
                with patch.dict(os.environ, {"CODEX_HOME": str(codex_dir)}), patch(
                    "gas.app.discover_agy_models",
                    new=AsyncMock(
                        return_value=[
                            {"id": "gemini-4-neon-low", "label": "Gemini Neon (Low)"},
                            {"id": "gemini-4-neon-high", "label": "Gemini Neon (High)"},
                        ]
                    ),
                ):
                    from gas.app import get_local_auth_token
                    app = create_app(config_store=cfg, db=db, frontend_dist=root / "no_dist")
                    transport = httpx.ASGITransport(app=app)
                    async with httpx.AsyncClient(
                        transport=transport,
                        base_url="http://127.0.0.1",
                        headers={"X-GameCraft-Token": get_local_auth_token()},
                    ) as client:
                        resp = await client.get("/api/models/catalog")
                        self.assertEqual(resp.status_code, 200)
                        groups = {g["provider"]: g for g in resp.json()["groups"]}

                self.assertTrue(groups["cli_agy"]["supportsEffort"])
                self.assertTrue(groups["cli_codex"]["supportsEffort"])
                self.assertFalse(groups["cli_claude"]["supportsEffort"])
                self.assertFalse(groups["cli_gemini"]["supportsEffort"])
                self.assertTrue(groups["gemini_api"]["supportsEffort"])
                self.assertTrue(groups["openai_compat"]["supportsEffort"])
                oa_models = {x["id"]: x for x in groups["openai_compat"]["models"]}
                self.assertFalse(oa_models["gpt-4o"]["supportsEffort"])
                self.assertFalse(oa_models["gpt-4.1"]["supportsEffort"])
                self.assertTrue(oa_models["o3-mini"]["supportsEffort"])

                self.assertTrue(groups["custom:ds-reason"]["supportsEffort"])
                self.assertFalse(groups["custom:legacy-only"]["supportsEffort"])
                for grp in groups.values():
                    for model_item in grp["models"]:
                        self.assertIn("vendor", model_item)
                        self.assertIn("vendorLabel", model_item)
                        self.assertIn("supportsEffort", model_item)
                        self.assertIn("effortLevels", model_item)
                        self.assertIn("defaultEffort", model_item)

        asyncio.run(_run())

    def test_provider_api_forwards_or_suppresses_effort_across_all_4_protocols(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as td:
                codex_dir = Path(td)
                _write_codex_fixture(codex_dir)
                with patch.dict(os.environ, {"CODEX_HOME": str(codex_dir)}):
                    # 1. Gemini API supports thinking -> forwards effort
                    gem_mock = AsyncMock(return_value={"candidates": [{"content": {"parts": [{"text": "ok"}]}}]})
                    p_gem = Provider({"geminiApiKeys": ["k"], "geminiModel": "gemini-2.5-pro"}, "gemini_api", "gemini-2.5-pro", "medium")
                    with patch.object(m.GeminiAPIAdapter, "generate", gem_mock):
                        res = await p_gem._api("sys", "hi", ())
                    self.assertEqual(gem_mock.call_args.kwargs["effort"], "medium")
                    self.assertEqual(res["effective_effort"], "medium")
                    self.assertEqual(res["requested_effort"], "medium")

                    # Gemini 2.5 Pro with xhigh -> not in gemini protocol-legal set -> suppressed
                    gem_mock.reset_mock()
                    p_gem_x = Provider({"geminiApiKeys": ["k"], "geminiModel": "gemini-2.5-pro"}, "gemini_api", "gemini-2.5-pro", "xhigh")
                    with patch.object(m.GeminiAPIAdapter, "generate", gem_mock):
                        res = await p_gem_x._api("sys", "hi", ())
                    self.assertEqual(gem_mock.call_args.kwargs["effort"], "")
                    self.assertIsNone(res["effective_effort"])
                    self.assertEqual(res["requested_effort"], "xhigh")

                    # 2. Anthropic API: opus supports effort, haiku suppresses it
                    ant_mock = AsyncMock(return_value={"content": [{"type": "text", "text": "ok"}]})
                    eng_ant = {
                        "customProviders": [
                            {"id": "ant", "protocol": "anthropic", "baseUrl": "https://api.anthropic.com", "apiKey": "k", "models": ["claude-opus-4-5", "claude-haiku-4-5"]}
                        ]
                    }
                    p_opus = Provider(eng_ant, "custom:ant", "claude-opus-4-5", "high")
                    with patch.object(m.AnthropicAPIAdapter, "messages", ant_mock):
                        res = await p_opus._api("sys", "hi", ())
                    self.assertEqual(ant_mock.call_args.kwargs["effort"], "high")
                    self.assertEqual(res["effective_effort"], "high")

                    ant_mock.reset_mock()
                    p_haiku = Provider(eng_ant, "custom:ant", "claude-haiku-4-5", "high")
                    with patch.object(m.AnthropicAPIAdapter, "messages", ant_mock):
                        res = await p_haiku._api("sys", "hi", ())
                    self.assertEqual(ant_mock.call_args.kwargs["effort"], "")
                    self.assertIsNone(res["effective_effort"])
                    self.assertEqual(res["requested_effort"], "high")

                    # 3. OpenAI Responses API: xhigh forwarded, CLI-only ultra suppressed
                    resp_mock = AsyncMock(return_value={"output": [{"type": "message", "content": [{"type": "output_text", "text": "ok"}]}]})
                    eng_resp = {
                        "customProviders": [
                            {"id": "resp", "protocol": "openai_responses", "baseUrl": "https://api.openai.com/v1", "apiKey": "k", "models": ["gpt-6.3-astra"]}
                        ]
                    }
                    p_astra = Provider(eng_resp, "custom:resp", "gpt-6.3-astra", "xhigh")
                    with patch.object(m.OpenAIResponsesAdapter, "respond", resp_mock):
                        res = await p_astra._api("sys", "hi", ())
                    self.assertEqual(resp_mock.call_args.kwargs["effort"], "xhigh")
                    self.assertEqual(res["effective_effort"], "xhigh")

                    resp_mock.reset_mock()
                    p_astra_ultra = Provider(eng_resp, "custom:resp", "gpt-6.3-astra", "ultra")
                    with patch.object(m.OpenAIResponsesAdapter, "respond", resp_mock):
                        res = await p_astra_ultra._api("sys", "hi", ())
                    self.assertEqual(resp_mock.call_args.kwargs["effort"], "")
                    self.assertIsNone(res["effective_effort"])
                    self.assertEqual(res["requested_effort"], "ultra")

                    # 4. OpenAI Chat Compat: o3-mini forwards high (and legal xhigh), gpt-4o suppresses high
                    chat_mock = AsyncMock(return_value={"choices": [{"message": {"content": "ok"}}]})
                    p_o3 = Provider({"openaiApiKey": "k", "openaiModel": "o3-mini"}, "openai_compat", "o3-mini", "high")
                    with patch.object(m.OpenAICompatAdapter, "chat", chat_mock):
                        res = await p_o3._api("sys", "hi", ())
                    self.assertEqual(chat_mock.call_args.kwargs["effort"], "high")
                    self.assertEqual(res["effective_effort"], "high")

                    chat_mock.reset_mock()
                    p_o3_x = Provider({"openaiApiKey": "k", "openaiModel": "o3-mini"}, "openai_compat", "o3-mini", "xhigh")
                    with patch.object(m.OpenAICompatAdapter, "chat", chat_mock):
                        res = await p_o3_x._api("sys", "hi", ())
                    self.assertEqual(chat_mock.call_args.kwargs["effort"], "xhigh")
                    self.assertEqual(res["effective_effort"], "xhigh")

                    chat_mock.reset_mock()
                    p_4o = Provider({"openaiApiKey": "k", "openaiModel": "gpt-4o"}, "openai_compat", "gpt-4o", "high")
                    with patch.object(m.OpenAICompatAdapter, "chat", chat_mock):
                        res = await p_4o._api("sys", "hi", ())
                    self.assertEqual(chat_mock.call_args.kwargs["effort"], "")
                    self.assertIsNone(res["effective_effort"])
                    self.assertEqual(res["requested_effort"], "high")

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
