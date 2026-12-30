"""Unit tests for turn telemetry/pricing, custom rules API, micro-fast lane, DB meta migration, and desktop taskbar style."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

import httpx

from gas.agent.orchestrator import _build_destroy_fx_items
from gas.agent.rules import RulesStore
from gas.agent.telemetry import TurnMetricsAccumulator, estimate_cost_usd, normalize_usage
from gas.agent.workflow import is_micro_fast_task, resolve_execution_speed
from gas.app import create_app
from gas.config import ConfigStore
from gas.db import StudioDB
from gas.desktop import _ensure_taskbar_minimize_style


class TelemetryRulesAndFastLaneTests(unittest.TestCase):
    def test_usage_normalization_and_cost_estimation(self):
        # Antigravity CLI format: input_tokens is uncached, cache_read_tokens is separate
        agy_u = normalize_usage(
            {"input_tokens": 2158, "cache_read_tokens": 26504, "output_tokens": 500, "thinking_tokens": 120},
            source="cli_agy",
        )
        self.assertEqual(agy_u["uncachedInputTokens"], 2158)
        self.assertEqual(agy_u["cacheReadTokens"], 26504)
        self.assertEqual(agy_u["inputTokens"], 28662)
        self.assertEqual(agy_u["outputTokens"], 500)
        self.assertEqual(agy_u["thinkingTokens"], 120)

        cost = estimate_cost_usd("gemini-4-carbon-low", agy_u)
        self.assertTrue(cost["pricingMatched"])
        self.assertGreater(cost["costUsd"], 0.0)
        self.assertGreater(cost["cacheSavedUsd"], 0.05)

        # Codex CLI format: cached_input_tokens is a subset of input_tokens
        codex_u = normalize_usage(
            {"input_tokens": 10000, "cached_input_tokens": 8000, "output_tokens": 300},
            source="cli_codex",
        )
        self.assertEqual(codex_u["uncachedInputTokens"], 2000)
        self.assertEqual(codex_u["cacheReadTokens"], 8000)
        self.assertEqual(codex_u["inputTokens"], 10000)

        # TurnMetricsAccumulator produces Powertools-grade summary
        acc = TurnMetricsAccumulator(provider="cli_agy", model="gemini-4-carbon-low", effort="low", lane="micro_fast")
        acc.record_ttft(0.82)
        acc.add_usage({"input_tokens": 2000, "cache_read_tokens": 18000, "output_tokens": 400, "thinking_tokens": 100}, source="cli_agy")
        m = acc.finalize(duration_sec=3.45)
        self.assertEqual(m["durationSec"], 3.45)
        self.assertEqual(m["ttftSec"], 0.82)
        self.assertEqual(m["cacheHitPct"], 90.0)
        self.assertGreater(m["costUsd"], 0.0)

        # Unmetered turn (no provider usage report) must report None, NOT fake 0
        acc_dir = TurnMetricsAccumulator(provider="studio_direct", model="极速直达 (Studio)", lane="micro_direct")
        m_dir = acc_dir.finalize(duration_sec=0.35)
        self.assertIsNone(m_dir["costUsd"])
        self.assertIsNone(m_dir["totalTokens"])
        self.assertIsNone(m_dir["usage"])
        self.assertFalse(m_dir["pricingMatched"])

        # Explicit true-zero usage from a priced provider reports exact 0 tokens and $0.0
        acc_zero = TurnMetricsAccumulator(provider="cli_agy", model="gemini-4-carbon-low", effort="low", lane="micro_fast")
        acc_zero.add_usage({"input_tokens": 0, "output_tokens": 0}, source="cli_agy", model="gemini-4-carbon-low")
        m_zero = acc_zero.finalize(duration_sec=0.35)
        self.assertEqual(m_zero["costUsd"], 0.0)
        self.assertEqual(m_zero["totalTokens"], 0)
        self.assertTrue(m_zero["pricingMatched"])

    def test_micro_fast_detection_and_selection_forwarding(self):
        # Simple atomic edits enter micro-fast lane
        self.assertTrue(is_micro_fast_task("删掉这个屋顶部件", has_picks=True))
        self.assertTrue(is_micro_fast_task("把这个模型往左移 3 格", has_picks=True))
        r = resolve_execution_speed("auto", "把选中的树往右挪 5 格", has_picks=True)
        self.assertEqual(r["resolved"], "fast")
        self.assertTrue(r["microFast"])

        # Complex/continuous tasks must NEVER be downgraded to micro-fast
        self.assertFalse(is_micro_fast_task("按效果图完整建整张地图并做光影和植被"))
        self.assertFalse(is_micro_fast_task("删掉这个部件", requested_speed="continuous", has_picks=True))
        self.assertFalse(is_micro_fast_task("写一套完整的背包 UI 系统并做 Playtest 检验"))

        sample_picks = [
            {
                "id": "pick_1",
                "anchor": {
                    "kind": "roblox_studio",
                    "primary": {
                        "hitInstance": {
                            "name": "RoofPlanks",
                            "fullName": "Workspace.Village.Windmill.RoofPlanks",
                            "className": "MeshPart",
                        },
                        "ownerModel": {
                            "name": "Windmill",
                            "fullName": "Workspace.Village.Windmill",
                        },
                    },
                },
            }
        ]
        # Map the former part/model/move/compound parser assertions to the
        # externally visible first model request, with no pre-call execution.
        from unittest.mock import AsyncMock, patch
        from gas.agent.orchestrator import AgentOrchestrator
        from gas.agent.runtime.providers import Provider
        from gas.engines.studio_bridge import StudioBridge

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "project"
            root.mkdir()
            cfg = ConfigStore(Path(td) / "config.json")
            cfg.update({"engine": {"provider": "openai_compat", "openaiModel": "gpt-test",
                                   "openaiApiKey": "offline-test", "openaiBaseUrl": "http://127.0.0.1:9"}})
            pid = cfg.add_project(str(root), name="Windmill", kind="roblox")["activeProjectId"]
            db = StudioDB(Path(td) / "db.sqlite")
            snapshot = db.create_snapshot(project_id=pid, source="roblox_studio", image_path="", meta={})
            pick = db.create_pick(snapshot_id=snapshot["id"], project_id=pid, kind="point", u=0.5, v=0.5,
                                  box=None, annotated_path="", crop_path="", anchor=sample_picks[0]["anchor"])
            bridge = StudioBridge()
            agent = AgentOrchestrator(cfg, db, bridge)
            payloads = []

            async def capture(system, prompt, images=(), **kwargs):
                payloads.append(json.loads(prompt))
                return {"text": json.dumps({"kind": "finish", "message": "ok", "outcome": "answer"}),
                        "usage": {}, "resolved_model": "gpt-test"}

            with (patch.object(Provider, "ask", new=AsyncMock(side_effect=capture)),
                  patch.object(bridge, "execute_luau", new_callable=AsyncMock) as execute):
                for text in ("删掉这个部件", "删掉整个模型", "往右移 4 格往上移 2 格", "删掉这个部件并且顺便把旁边草地优化一下"):
                    sid = db.create_session(pid)["id"]
                    result = asyncio.run(agent.run_turn(
                        session_id=sid, user_text=text, pick_ids=[pick["id"]], allow_studio=False,
                        mode="agent", provider_override="openai_compat", model_override="gpt-test",
                    ))
                    self.assertTrue(result["ok"], result)
                    self.assertEqual(payloads[-1]["user"], text)
                    self.assertEqual(payloads[-1]["selections"][0]["anchor"], pick["anchor"])
                    for field in ("tools", "readOnly", "mode", "selections"):
                        self.assertEqual(payloads[-1][field], payloads[0][field])
                self.assertEqual(len(payloads), 4)
                execute.assert_not_awaited()
                self.assertEqual(list(root.iterdir()), [])

        # Destroy VFX payload builder extracts contour/box/centroid/label
        fx_picks = [
            {
                "id": "pick_fx",
                "snapshot_id": "snap_99",
                "u": 0.5,
                "v": 0.4,
                "anchor": {
                    "kind": "roblox_studio",
                    "silhouette": {
                        "polygons": [[[0.4, 0.3], [0.6, 0.3], [0.6, 0.5], [0.4, 0.5]]],
                        "box": [0.4, 0.3, 0.6, 0.5],
                        "centroid": [0.5, 0.4],
                    },
                    "primary": sample_picks[0]["anchor"]["primary"],
                },
            }
        ]
        fx_items = _build_destroy_fx_items(fx_picks, ["Workspace.Village.Windmill.RoofPlanks"])
        self.assertEqual(len(fx_items), 1)
        self.assertEqual(fx_items[0]["snapshotId"], "snap_99")
        self.assertEqual(fx_items[0]["label"], "RoofPlanks")
        self.assertEqual(len(fx_items[0]["polygons"]), 1)
        self.assertEqual(fx_items[0]["centroid"], [0.5, 0.4])

    def test_custom_rules_store_and_api_and_db_meta_migration(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 1. Test legacy DB without meta_json migrates cleanly
            db_path = root / "legacy.sqlite3"
            con = sqlite3.connect(str(db_path))
            con.executescript(
                """
                CREATE TABLE sessions (id TEXT PRIMARY KEY, project_id TEXT NOT NULL, title TEXT NOT NULL, provider TEXT NOT NULL DEFAULT 'cli_agy', cli_conversation_id TEXT DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
                CREATE TABLE messages (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL, tool_events_json TEXT NOT NULL DEFAULT '[]', snapshot_id TEXT DEFAULT '', pick_ids_json TEXT NOT NULL DEFAULT '[]', created_at TEXT NOT NULL);
                """
            )
            con.commit()
            con.close()

            db = StudioDB(db_path)
            s = db.create_session("p1", "test")
            msg = db.add_message(
                s["id"],
                "assistant",
                "完成",
                meta={"metrics": {"model": "gemini-4-carbon-low", "durationSec": 2.1, "costUsd": 0.012}},
            )
            self.assertEqual(msg["meta"]["metrics"]["model"], "gemini-4-carbon-low")

            # 2. RulesStore CRUD & scope filtering
            rs = RulesStore(root / "custom_rules.json")
            defaults = rs.list_rules()
            self.assertGreaterEqual(len(defaults), 3)
            created = rs.create_rule(title="不许碰主城塔", content="绝对不要移动主城风车塔", scope="map")
            # Batch 4 (N15): mentioning "地图" in free text does NOT implicitly inject domain rules.
            block_plain, titles_plain = rs.build_prompt_block(lane="fast", user_text="优化地图草地")
            self.assertNotIn("不许碰主城塔", block_plain)
            self.assertNotIn("不许碰主城塔", titles_plain)
            block_map, titles_map = rs.build_prompt_block(lane="fast", user_text="", workflow_domain="map")
            self.assertIn("不许碰主城塔", block_map)
            self.assertIn("不许碰主城塔", titles_map)
            _, titles_code = rs.build_prompt_block(lane="fast", user_text="", workflow_domain="scripting")
            self.assertNotIn("不许碰主城塔", titles_code)
            rs.update_rule(created["id"], {"enabled": False})
            _, titles_after = rs.build_prompt_block(lane="fast", user_text="", workflow_domain="map")
            self.assertNotIn("不许碰主城塔", titles_after)
            self.assertTrue(rs.delete_rule(created["id"]))

            # 3. FastAPI /api/rules endpoint check
            repo = root / "repo"
            repo.mkdir()
            cfg = ConfigStore(root / "config.json")
            cfg.add_project(str(repo), "repo", "roblox")
            app = create_app(config_store=cfg, db=db, frontend_dist=root / "no_dist")

            async def _check_api():
                from gas.app import get_local_auth_token
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(
                    transport=transport,
                    base_url="http://127.0.0.1",
                    headers={"X-GameCraft-Token": get_local_auth_token()},
                ) as client:
                    r = await client.get("/api/rules")
                    self.assertEqual(r.status_code, 200)
                    self.assertTrue(r.json()["ok"])

            asyncio.run(_check_api())

            # 4. Desktop taskbar helper safe no-op with hwnd=0
            _ensure_taskbar_minimize_style(0)


if __name__ == "__main__":
    unittest.main()
