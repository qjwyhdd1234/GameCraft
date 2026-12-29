"""W3 Controlled project long-term memory enablement, precedence, scrubbing, and degradation tests."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from gas.agent.orchestrator import AgentOrchestrator
from gas.agent.runtime import intake, memory_tools
from gas.agent.runtime.g0_contracts import resolve_engine_feature_flags
from gas.agent.runtime.tools import runtime_capabilities_snapshot
from gas.config import ConfigStore
from gas.db import StudioDB
from gas.memory import (
    DEFAULT_FRAGMENT_MAX_CHARS,
    DEFAULT_FRAGMENT_MAX_TOKENS,
    ProjectMemoryStore,
    resolve_revision,
)
from gas.memory.store import build_auto_memory_projection


class TestW3MemoryRuntimeEnablement(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.data_dir = self.base / "data"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.proj_a = self.base / "proj_a"
        self.proj_b = self.base / "proj_b"
        self.proj_a.mkdir()
        self.proj_b.mkdir()
        (self.proj_a / "index.html").write_text("<html><body>A</body></html>", encoding="utf-8")
        (self.proj_b / "index.html").write_text("<html><body>B</body></html>", encoding="utf-8")
        self.cfg_store = ConfigStore(self.data_dir / "config.json")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_01_precedence_project_over_global_over_default_off_across_config_and_intake(self) -> None:
        # 1. Default without config -> off
        f_def = resolve_engine_feature_flags("web", {}, project_id="p_a")
        self.assertFalse(f_def["memoryEnabled"])
        self.assertEqual(f_def["memoryMode"], "off")

        # 2. Global memoryMode="on_demand" (without explicit memoryEnabled) enables projects via ConfigStore AND flags
        cfg = self.cfg_store.load()
        cfg["memoryMode"] = "on_demand"
        cfg.pop("memoryEnabled", None)
        self.cfg_store.save(cfg)

        s_global = self.cfg_store.get_project_memory_settings("p_a")
        self.assertTrue(s_global["enabled"], f"ConfigStore must respect global memoryMode=on_demand: {s_global}")
        self.assertEqual(s_global["mode"], "on_demand")

        f_global = resolve_engine_feature_flags("web", self.cfg_store.load(), project_id="p_a")
        self.assertTrue(f_global["memoryEnabled"])
        self.assertEqual(f_global["memoryMode"], "on_demand")

        # 3. Project override beats global off (and intake must NOT mark memoryExplicitlyDisabled=True!)
        cfg2 = self.cfg_store.load()
        cfg2["memoryMode"] = "off"
        cfg2["memoryEnabled"] = False
        cfg2["projects"] = [
            {"id": "p_a", "name": "ProjA", "root": str(self.proj_a), "engineKind": "web"},
            {"id": "p_b", "name": "ProjB", "root": str(self.proj_b), "engineKind": "web"},
        ]
        cfg2["activeProjectId"] = "p_a"
        cfg2["projectMemorySettings"] = {
            "p_a": {"enabled": True, "mode": "on_demand"},
            "p_b": {"enabled": False, "mode": "off"},
        }
        self.cfg_store.save(cfg2)

        self.assertEqual(self.cfg_store.get_project_memory_settings("p_a"), {"enabled": True, "mode": "on_demand"})
        self.assertEqual(self.cfg_store.get_project_memory_settings("p_b"), {"enabled": False, "mode": "off"})

        db = StudioDB(self.data_dir / "db.sqlite")
        sid_a = db.create_session("p_a")["id"]
        sid_b = db.create_session("p_b")["id"]
        agent = AgentOrchestrator(self.cfg_store, db, None)
        ctx_a = intake.resolve(
            agent,
            {"session_id": sid_a, "project_id": "p_a", "mode": "agent", "user_text": "继续开发", "read_only_probe": True},
        )[0]
        self.assertTrue(ctx_a["memoryEnabled"])
        self.assertEqual(ctx_a["memoryMode"], "on_demand")
        self.assertFalse(
            ctx_a["memoryExplicitlyDisabled"],
            "Project-level on_demand override must clear global off memoryExplicitlyDisabled",
        )

        # Capabilities snapshot matches mode honestly
        cap_a = runtime_capabilities_snapshot(ctx_a, include_unavailable=True)
        tools_a = {t["name"]: t for t in cap_a["tools"]}
        for tname in ("memory.query", "memory.continuity", "memory.remember", "memory.forget"):
            self.assertTrue(tools_a[tname]["available"], f"{tname} should be available in on_demand mode")

        ctx_b = intake.resolve(
            agent,
            {"session_id": sid_b, "project_id": "p_b", "mode": "agent", "user_text": "继续开发", "read_only_probe": True},
        )[0]
        self.assertFalse(ctx_b["memoryEnabled"])
        self.assertEqual(ctx_b["memoryMode"], "off")
        cap_b = runtime_capabilities_snapshot(ctx_b, include_unavailable=True)
        tools_b = {t["name"]: t for t in cap_b["tools"]}
        for tname in ("memory.query", "memory.continuity", "memory.remember", "memory.forget"):
            self.assertFalse(tools_b[tname]["available"])
            self.assertEqual(tools_b[tname].get("reason"), "feature_disabled")
        self.assertFalse((self.proj_b / ".gamecraft" / "memory.sqlite3").exists())

    async def test_02_on_demand_vs_auto_prompt_injection_and_5pct_budget_under_1000_entries(self) -> None:
        db_a = self.proj_a / ".gamecraft" / "memory.sqlite3"
        store = ProjectMemoryStore(db_a)
        rev = resolve_revision({"projectId": "p_a", "engineKind": "web", "projectRoot": str(self.proj_a)})["revision"]
        for i in range(250):
            store.remember(
                project_id="p_a",
                category="decision" if i % 2 == 0 else "journal",
                title=f"Decision #{i}: camera and physics layout",
                content=f"Project A settled on fixed timestep 60Hz and camera bounds #{i} " + ("x" * 120),
                engine_kind="web",
                source_revision=rev,
                authority="confirmed",
                authority_source="user_ui",
                project_root=str(self.proj_a),
            )

        ctx_on_demand = {
            "projectId": "p_a",
            "projectRoot": str(self.proj_a),
            "engineKind": "web",
            "sourceRevision": rev,
            "memoryEnabled": True,
            "memoryMode": "on_demand",
            "contextBudgetTokens": 12000,
        }
        proj_od = build_auto_memory_projection(ctx_on_demand)
        self.assertTrue(proj_od["enabled"])
        self.assertEqual(proj_od["mode"], "on_demand")
        self.assertIsNone(proj_od["fragment"])

        # Model can still query on demand and continuity stays bounded
        cont = await memory_tools.invoke(None, "memory.continuity", {"limit": 8}, ctx_on_demand)
        self.assertTrue(cont["ok"])
        self.assertLessEqual(len(cont["data"].get("entries") or []), 8)
        self.assertLessEqual(len(json.dumps(cont["data"], ensure_ascii=False)), DEFAULT_FRAGMENT_MAX_CHARS + 1600)

        # Auto mode respects 5% context budget cap (<= min(5% of 8000 = 400, DEFAULT_FRAGMENT_MAX_TOKENS))
        ctx_auto = {**ctx_on_demand, "memoryMode": "auto", "contextBudgetTokens": 8000}
        proj_auto = build_auto_memory_projection(ctx_auto)
        self.assertEqual(proj_auto["mode"], "auto")
        self.assertIsNotNone(proj_auto["fragment"])
        frag = proj_auto["fragment"]
        self.assertLessEqual(int(frag.get("estimatedTokens") or 0), min(400, DEFAULT_FRAGMENT_MAX_TOKENS))
        self.assertLessEqual(int(frag.get("usedChars") or 0), DEFAULT_FRAGMENT_MAX_CHARS)

    async def test_quoted_credentials_and_small_window(self) -> None:
        from gas.memory.store import _sanitize_memory_text
        raw = 'Keep this. {"access_token": "example123", "client_secret":"example456"}'
        self.assertNotIn("example", _sanitize_memory_text(raw))
        ctx = dict(projectId="p_a", projectRoot=str(self.proj_a), memoryMode="auto",
                   memoryEnabled=True, contextWindowTokens=1000)
        result = build_auto_memory_projection(ctx, session_summary=raw)
        self.assertNotIn("example", result["sanitizedSummary"])
        self.assertIn("Keep this.", result["sanitizedSummary"])

    async def test_03_secret_and_token_scrubbing_and_model_authority_guard(self) -> None:
        rev = resolve_revision({"projectId": "p_a", "engineKind": "web", "projectRoot": str(self.proj_a)})["revision"]
        ctx = {
            "projectId": "p_a",
            "projectRoot": str(self.proj_a),
            "engineKind": "web",
            "sourceRevision": rev,
            "memoryEnabled": True,
            "memoryMode": "on_demand",
            "mode": "agent",
        }
        # Model cannot self-elevate to confirmed or verified_fact
        for forbidden_auth in ("confirmed", "verified_fact"):
            denied = await memory_tools.invoke(
                None,
                "memory.remember",
                {"category": "decision", "title": "Fake auth", "content": "x", "authority": forbidden_auth},
                ctx,
            )
            self.assertFalse(denied["ok"])
            self.assertEqual(denied.get("code"), "CAPABILITY_DENIED")

        # Sensitive tokens, API keys, Authorization headers, and raw base64 must be scrubbed!
        secret_payload = (
            "undoToken=ut_secret_9999 "
            "access_token=oauth_tok_abc123 "
            "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.secret.sig "
            "openaiKey=sk-proj-1234567890abcdefghijklmnop "
            "geminiKey=AIzaSyD1234567890abcdefghijklmno "
            "img=data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8"
        )
        saved = await memory_tools.invoke(
            None,
            "memory.remember",
            {"category": "decision", "title": "Auth scrub check", "content": secret_payload},
            ctx,
        )
        self.assertTrue(saved["ok"], saved)
        queried = await memory_tools.invoke(None, "memory.query", {"search": "Auth scrub"}, ctx)
        self.assertTrue(queried["ok"])
        blob = json.dumps(queried["data"], ensure_ascii=False)
        for leak in (
            "ut_secret_9999",
            "oauth_tok_abc123",
            "eyJhbGciOiJIUzI1NiJ9",
            "sk-proj-1234567890",
            "AIzaSyD1234567890",
            "iVBORw0KGgoAAAANSUhEUg",
        ):
            self.assertNotIn(leak, blob, f"Sensitive secret leaked into memory query: {leak}")

    async def test_04_project_isolation_cursor_invalidation_supersedes_forget_and_restart(self) -> None:
        rev_a = resolve_revision({"projectId": "p_a", "engineKind": "web", "projectRoot": str(self.proj_a)})["revision"]
        rev_b = resolve_revision({"projectId": "p_b", "engineKind": "web", "projectRoot": str(self.proj_b)})["revision"]
        ctx_a = {
            "projectId": "p_a",
            "projectRoot": str(self.proj_a),
            "engineKind": "web",
            "sourceRevision": rev_a,
            "memoryEnabled": True,
            "memoryMode": "on_demand",
            "mode": "agent",
        }
        ctx_b = {
            "projectId": "p_b",
            "projectRoot": str(self.proj_b),
            "engineKind": "web",
            "sourceRevision": rev_b,
            "memoryEnabled": True,
            "memoryMode": "on_demand",
            "mode": "agent",
        }
        m1 = await memory_tools.invoke(
            None,
            "memory.remember",
            {"category": "decision", "title": "Use 2D tile grid", "content": "Grid size 32px"},
            ctx_a,
        )
        m2 = await memory_tools.invoke(
            None,
            "memory.remember",
            {
                "category": "decision",
                "title": "Upgrade to 64px tile grid",
                "content": "Grid size 64px",
                "supersedes": m1["data"]["memoryId"],
            },
            ctx_a,
        )
        m3 = await memory_tools.invoke(
            None,
            "memory.remember",
            {"category": "decision", "title": "Enable fixed timestep", "content": "Physics at 60Hz"},
            ctx_a,
        )
        self.assertTrue(m1["ok"] and m2["ok"] and m3["ok"])

        # Project B cannot read or forget Project A's memory
        qb = await memory_tools.invoke(None, "memory.query", {"search": "tile grid"}, ctx_b)
        self.assertTrue(qb["ok"])
        self.assertEqual(qb["data"]["count"], 0)

        fb = await memory_tools.invoke(None, "memory.forget", {"memoryId": m2["data"]["memoryId"]}, ctx_b)
        self.assertFalse(fb["ok"])

        # Cursor from A becomes CURSOR_STALE after epoch bump (forget m2)
        qa1 = await memory_tools.invoke(None, "memory.query", {"limit": 1}, ctx_a)
        cursor_a = str(qa1["data"].get("nextCursor") or "")
        self.assertTrue(cursor_a, "expected pagination cursor with 2 active memories and limit=1")
        fa = await memory_tools.invoke(None, "memory.forget", {"memoryId": m2["data"]["memoryId"]}, ctx_a)
        self.assertTrue(fa["ok"])
        stale_q = await memory_tools.invoke(None, "memory.query", {"limit": 1, "cursor": cursor_a}, ctx_a)
        self.assertFalse(stale_q["ok"])
        self.assertIn(stale_q.get("code"), ("STALE_REVISION", "CURSOR_STALE"))
        self.assertEqual((stale_q.get("data", {}).get("safeDetails") or {}).get("subcode"), "CURSOR_STALE")

        # Restart persistence: fresh store read matches persisted state
        reopened = ProjectMemoryStore(self.proj_a / ".gamecraft" / "memory.sqlite3")
        q_after = reopened.query(project_id="p_a", current_revision=rev_a, project_root=str(self.proj_a), memory_enabled=True)
        self.assertTrue(q_after["ok"])
        ids = {item["memoryId"] for item in q_after["items"]}
        self.assertNotIn(m2["data"]["memoryId"], ids)

    async def test_05_corrupt_memory_db_degrades_gracefully_without_blocking_agent(self) -> None:
        bad_db = self.proj_a / ".gamecraft" / "memory.sqlite3"
        bad_db.parent.mkdir(parents=True, exist_ok=True)
        bad_db.write_bytes(b"NOT_A_VALID_SQLITE_DATABASE_HEADER_" * 32)

        ctx = {
            "projectId": "p_a",
            "projectRoot": str(self.proj_a),
            "engineKind": "web",
            "sourceRevision": "rev_1",
            "memoryEnabled": True,
            "memoryMode": "auto",
            "mode": "agent",
        }
        # Auto projection MUST NOT raise sqlite3.DatabaseError!
        proj = build_auto_memory_projection(ctx, session_summary="keep existing summary")
        self.assertTrue(proj.get("degraded"))
        self.assertIsNone(proj.get("fragment"))
        self.assertEqual(proj.get("sanitizedSummary"), "keep existing summary")

        # Tool calls degrade cleanly with structured error code
        q_res = await memory_tools.invoke(None, "memory.query", {"search": "anything"}, ctx)
        self.assertFalse(q_res["ok"])
        self.assertEqual(q_res.get("code"), "MEMORY_DB_CORRUPT")

        c_res = await memory_tools.invoke(None, "memory.continuity", {}, ctx)
        self.assertFalse(c_res["ok"])
        self.assertEqual(c_res.get("code"), "MEMORY_DB_CORRUPT")

    def test_06_revision_isolation_across_web_mini_and_roblox(self) -> None:
        rev_web = resolve_revision({"projectId": "p_a", "engineKind": "web", "projectRoot": str(self.proj_a)})
        rev_mini = resolve_revision({"projectId": "p_a", "engineKind": "mini_wx", "projectRoot": str(self.proj_a)})
        rev_rbx = resolve_revision(
            {"projectId": "p_a", "engineKind": "roblox", "projectRoot": str(self.proj_a), "studioId": "st_1", "bindingRev": "b_1"}
        )
        self.assertTrue(rev_web["revision"])
        self.assertTrue(rev_mini["revision"])
        self.assertNotEqual(rev_rbx["revision"], rev_web["revision"])


if __name__ == "__main__":
    unittest.main()
