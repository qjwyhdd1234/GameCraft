"""Phase 2 Track C verification suite: long-term memory, freshness, CAS,
short-CJK search, budgets, user-control services, migrations, index, and task isolation."""

from __future__ import annotations

import asyncio
from contextlib import closing
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from gas.agent.runtime import memory_tools, tasks
from gas.engines.web import initialize_web_project
from gas.memory import (
    DEFAULT_FRAGMENT_MAX_CHARS,
    DEFAULT_FRAGMENT_MAX_TOKENS,
    DEFAULT_QUERY_MAX_CHARS,
    ProjectIndex,
    ProjectMemoryStore,
    aproject_fragment,
    build_auto_memory_projection,
    estimate_tokens,
    forget_project_memory,
    list_project_memories,
    project_fragment,
    resolve_revision,
    strip_forgotten_from_summary,
    summarize_project_continuity,
    update_project_memory,
)


def _jlen(obj: object) -> int:
    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))


class Phase2TrackCMemoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="gc_p2_c_")
        self.base = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_c05_eligible_first_filtering_on_10k_rows_and_composite_index(self) -> None:
        db = self.base / "ten_k.sqlite3"
        store = ProjectMemoryStore(db)
        rows = []
        for i in range(10000):
            project = "B" if i % 7 == 0 else "A"
            rev = "r2" if i < 1000 else "r1"
            title = ("主角移速" if i % 17 == 0 else "主场景") + "·" + str(i)
            rows.append((str(i), project, "web", "decision", title, "内容", rev, "[]", "[]", float(i), float(i), 0))
        with closing(sqlite3.connect(db)) as con:
            con.executemany("INSERT INTO project_memories VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            con.commit()
            idxs = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
        self.assertIn("idx_pm_project_eligible", idxs)

        digest = summarize_project_continuity(store, project_id="A", current_revision="r2", limit=8)
        self.assertTrue(digest["ok"])
        self.assertEqual(digest["freshCount"], 8)
        self.assertEqual(len(digest["entries"]), 8)
        for e in digest["entries"]:
            self.assertEqual(e["sourceRevision"], "r2")
            self.assertEqual(e["state"], "fresh")

    def test_c03_unknown_revision_never_fresh_and_hard_dep_invalidation(self) -> None:
        db = self.base / "freshness.sqlite3"
        store = ProjectMemoryStore(db)
        d1 = store.remember(
            project_id="proj_A",
            category="decision",
            title="移动速度 660",
            content="playerSpeed=660",
            source_revision="rev_1",
            dependencies=[
                {"sourceKind": "file", "sourceRef": "src/player.js", "sourceVersion": "h_old", "dependencyMode": "hard"}
            ],
        )
        p1 = store.remember(
            project_id="proj_A",
            category="preference",
            title="保留键盘与触控",
            content="Both keyboard and touch controls must work.",
            source_revision="rev_1",
        )
        self.assertTrue(d1["ok"] and p1["ok"])

        # Empty current_revision -> decision is unknown, NEVER fresh
        unk = summarize_project_continuity(store, project_id="proj_A", current_revision="", limit=8)
        self.assertEqual(unk["freshCount"], 1)  # preference only
        self.assertEqual(unk["unknownCount"], 1)  # decision is unknown
        self.assertEqual(unk["keyDecisions"], [])
        self.assertIn(d1["memoryId"], unk["unknownMemoryIds"])

        # Hard dependency missing in resolver -> unknown, NEVER fresh
        d_only = store.query(
            project_id="proj_A",
            category="decision",
            current_revision="rev_1",
            dependency_versions={},
        )
        self.assertEqual(d_only["items"][0]["state"], "unknown")
        self.assertFalse(d_only["items"][0]["stale"])

        # Hard dependency changed -> stale; preference remains fresh
        changed = summarize_project_continuity(
            store,
            project_id="proj_A",
            current_revision="rev_1",
            dependency_versions={"src/player.js": "h_new"},
        )
        self.assertEqual(changed["staleCount"], 1)
        self.assertIn(d1["memoryId"], changed["staleMemoryIds"])
        self.assertEqual(changed["freshCount"], 1)
        self.assertEqual(changed["entries"][0]["category"], "preference")

        # Hard dependency verified matching -> fresh
        matched = summarize_project_continuity(
            store,
            project_id="proj_A",
            current_revision="rev_1",
            dependency_versions={"src/player.js": "h_old"},
        )
        self.assertEqual(matched["freshCount"], 2)
        self.assertEqual(matched["staleCount"], 0)
        self.assertEqual(matched["unknownCount"], 0)

        # All decisions with empty current_revision -> unknown_revision_fresh == 0
        db2 = self.base / "unk_only.sqlite3"
        s2 = ProjectMemoryStore(db2)
        s2.remember(project_id="QA", category="decision", title="D1", content="C1", source_revision="r1")
        s2.remember(project_id="QA", category="architecture", title="A1", content="C2", source_revision="r1")
        u2 = summarize_project_continuity(s2, project_id="QA", current_revision="", limit=8)
        self.assertEqual(u2["freshCount"], 0)
        self.assertEqual(u2["unknownCount"], 2)

    def test_c02_forgotten_cannot_resurrect_cas_conflict_and_idempotency(self) -> None:
        db = self.base / "cas.sqlite3"
        store = ProjectMemoryStore(db)
        created = store.remember(
            project_id="proj_A",
            category="decision",
            title="Initial Title",
            content="Secret body text 12345",
            source_revision="r1",
            tags=["tagA"],
            evidence_refs=["ev_1"],
        )
        self.assertTrue(created["ok"])
        mid = created["memoryId"]
        self.assertEqual(created["rev"], 1)

        # Stale expected_revision rejected with 409 STALE_REVISION
        bad_cas = store.remember(
            project_id="proj_A",
            memory_id=mid,
            category="decision",
            title="Bad CAS",
            content="Should fail",
            source_revision="r1",
            expected_revision=99,
        )
        self.assertFalse(bad_cas["ok"])
        self.assertEqual(bad_cas["code"], "STALE_REVISION")
        self.assertEqual(bad_cas["httpStatus"], 409)

        # Matching expected_revision succeeds with idempotent request_id
        ok_cas = store.remember(
            project_id="proj_A",
            memory_id=mid,
            category="decision",
            title="Updated Title",
            content="Updated body",
            source_revision="r1",
            expected_revision=1,
            request_id="req_upd_1",
        )
        self.assertTrue(ok_cas["ok"])
        self.assertEqual(ok_cas["rev"], 2)
        replay = store.remember(
            project_id="proj_A",
            memory_id=mid,
            category="decision",
            title="Updated Title",
            content="Updated body",
            source_revision="r1",
            expected_revision=1,
            request_id="req_upd_1",
        )
        self.assertTrue(replay["ok"])
        self.assertTrue(replay["idempotentReplay"])
        self.assertEqual(replay["rev"], 2)

        # Forget scrubs content and prevents resurrection
        fg = store.forget(project_id="proj_A", memory_id=mid, request_id="req_fg_1")
        self.assertTrue(fg["ok"])
        self.assertTrue(fg["forgotten"])
        fg_replay = store.forget(project_id="proj_A", memory_id=mid, request_id="req_fg_1")
        self.assertTrue(fg_replay["ok"])
        self.assertTrue(fg_replay["idempotentReplay"])

        with closing(sqlite3.connect(db)) as con:
            row = con.execute("SELECT content, tags_json, evidence_json, forgotten FROM project_memories WHERE memory_id=?", (mid,)).fetchone()
        self.assertEqual(row[0], "")
        self.assertEqual(row[1], "[]")
        self.assertEqual(row[2], "[]")
        self.assertEqual(row[3], 1)

        resurrect = store.remember(
            project_id="proj_A",
            memory_id=mid,
            category="decision",
            title="Resurrect Attempt",
            content="Nope",
            source_revision="r1",
        )
        self.assertFalse(resurrect["ok"])
        self.assertEqual(resurrect["code"], "STAGING_CONFLICT")
        self.assertEqual(resurrect["httpStatus"], 409)

        # Searching old body or title returns 0 results
        self.assertEqual(store.query(project_id="proj_A", search="Updated")["count"], 0)

    def test_c05_short_chinese_search_like_escaping_and_no_fts_fallback(self) -> None:
        db = self.base / "cjk.sqlite3"
        store = ProjectMemoryStore(db)
        rows = []
        for i in range(1000):
            project = "B" if i % 7 == 0 else "A"
            title = ("主角移速" if i % 17 == 0 else "主场景") + "·" + str(i)
            rows.append((str(i), project, "web", "decision", title, "测试内容", "r2", "[]", "[]", float(i), float(i), 0))
        with closing(sqlite3.connect(db)) as con:
            con.executemany("INSERT INTO project_memories VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            con.commit()
        expected = sum(1 for r in rows if r[1] == "A" and "移速" in r[4])
        self.assertEqual(expected, 50)

        # Both FTS-on and FTS-off must return exactly 50 for 2-char Chinese "移速"
        q_fts = store.query(project_id="A", search="移速", current_revision="r2", limit=100, max_chars=200000, max_tokens=100000)
        self.assertTrue(q_fts["ok"])
        self.assertEqual(q_fts["count"], 50)

        orig_fts = store._fts_available
        try:
            store._fts_available = False
            q_nofs = store.query(project_id="A", search="移速", current_revision="r2", limit=100, max_chars=200000, max_tokens=100000)
            self.assertEqual(q_nofs["count"], 50)
            self.assertEqual(q_nofs["searchMode"], "literal")
        finally:
            store._fts_available = orig_fts

        # Wildcard escaping: '%' and '_' must match literally
        store.remember(project_id="A", category="decision", title="Bonus 100% boost", content="ratio_v1", source_revision="r2")
        store.remember(project_id="A", category="decision", title="Bonus 1000 boost", content="ratioXv1", source_revision="r2")
        q_pct = store.query(project_id="A", search="100%", current_revision="r2")
        self.assertEqual(q_pct["count"], 1)
        self.assertIn("100%", q_pct["items"][0]["title"])
        q_under = store.query(project_id="A", search="ratio_v1", current_revision="r2")
        self.assertEqual(q_under["count"], 1)
        self.assertIn("ratio_v1", q_under["items"][0]["content"])

    def test_c01_readonly_probe_never_creates_db_and_disabled_guard(self) -> None:
        proj = self.base / "ro_proj"
        proj.mkdir()
        db_file = proj / ".gamecraft" / "memory.sqlite3"

        # 1) Read-only query & continuity with memoryEnabled=True must NOT create DB
        ctx = {"projectId": "p_ro", "projectRoot": str(proj), "engineKind": "web", "memoryEnabled": True, "mode": "agent"}
        q = asyncio.run(memory_tools.invoke(None, "memory.query", {}, ctx))
        c = asyncio.run(memory_tools.invoke(None, "memory.continuity", {}, ctx))
        self.assertTrue(q["ok"] and c["ok"])
        self.assertEqual(q["data"]["count"], 0)
        self.assertFalse(db_file.exists())
        self.assertFalse((proj / ".gamecraft").exists())

        # 2) ask mode write is rejected and does NOT create DB
        w_ask = asyncio.run(
            memory_tools.invoke(
                None,
                "memory.remember",
                {"category": "decision", "title": "T", "content": "C"},
                {**ctx, "mode": "ask"},
            )
        )
        self.assertFalse(w_ask["ok"])
        self.assertEqual(w_ask["code"], "CAPABILITY_DENIED")
        self.assertFalse(db_file.exists())

        # 3) Disabled memoryEnabled=False rejects without creating DB
        off = asyncio.run(
            memory_tools.invoke(
                None,
                "memory.query",
                {},
                {**ctx, "memoryEnabled": False},
            )
        )
        self.assertFalse(off["ok"])
        self.assertFalse(db_file.exists())

        # 4) project_fragment and list_project_memories do NOT create DB
        frag = project_fragment({"projectId": "p_ro", "projectRoot": str(proj)}, memory_enabled=True)
        self.assertEqual(frag["state"], "empty")
        lst = list_project_memories("p_ro", project_root=proj)
        self.assertTrue(lst["ok"])
        self.assertFalse(lst["dbExists"])
        self.assertFalse(db_file.exists())

    def test_c04_fragment_and_query_budgets_cursor_expiry_and_no_wrap_duplication(self) -> None:
        db = self.base / "budget.sqlite3"
        store = ProjectMemoryStore(db)
        for i in range(25):
            store.remember(
                project_id="proj_B",
                category="decision",
                title=f"决定标题_{i}_" + "中" * 40,
                content=f"详细设计内容_{i}_" + "规" * 200,
                source_revision="rev_ok",
            )

        # Disabled fragment is empty/off
        off_frag = project_fragment({"projectId": "proj_B", "sourceRevision": "rev_ok"}, memory_enabled=False, store=store)
        self.assertEqual(off_frag["state"], "off")
        self.assertEqual(off_frag["entries"], [])

        # Enabled fragment respects BOTH <=2400 chars and <=800 est tokens
        frag = asyncio.run(
            aproject_fragment(
                {"projectId": "proj_B", "sourceRevision": "rev_ok"},
                None,
                None,
                DEFAULT_FRAGMENT_MAX_CHARS,
                DEFAULT_FRAGMENT_MAX_TOKENS,
                memory_enabled=True,
                store=store,
            )
        )
        self.assertEqual(frag["state"], "ok")
        raw_frag = json.dumps(frag, ensure_ascii=False, separators=(",", ":"))
        self.assertLessEqual(len(raw_frag), DEFAULT_FRAGMENT_MAX_CHARS)
        self.assertLessEqual(estimate_tokens(raw_frag), DEFAULT_FRAGMENT_MAX_TOKENS)

        # Tight max_chars=600 continuity strictly <= 600 chars
        c600 = summarize_project_continuity(store, project_id="proj_B", current_revision="rev_ok", limit=8, max_chars=600)
        self.assertLessEqual(_jlen(c600), 600)

        # Single-page memory.query respects <=4000 chars and returns scoped cursor
        p1 = store.query(project_id="proj_B", current_revision="rev_ok", limit=20)
        self.assertTrue(p1["ok"])
        self.assertLessEqual(_jlen(p1), DEFAULT_QUERY_MAX_CHARS)
        self.assertTrue(p1["nextCursor"])

        # Cross-project cursor rejected
        bad_proj_cur = store.query(project_id="proj_OTHER", current_revision="rev_ok", cursor=p1["nextCursor"])
        self.assertFalse(bad_proj_cur["ok"])
        self.assertEqual(bad_proj_cur["code"], "STALE_REVISION")

        # Valid cursor advances page
        p2 = store.query(project_id="proj_B", current_revision="rev_ok", limit=20, cursor=p1["nextCursor"])
        self.assertTrue(p2["ok"])
        self.assertGreater(p2["count"], 0)
        ids_1 = {x["memoryId"] for x in p1["items"]}
        ids_2 = {x["memoryId"] for x in p2["items"]}
        self.assertFalse(ids_1 & ids_2)

        # Write invalidates cursor immediately
        store.remember(project_id="proj_B", category="decision", title="New", content="Bump epoch", source_revision="rev_ok")
        stale_cur = store.query(project_id="proj_B", current_revision="rev_ok", limit=20, cursor=p1["nextCursor"])
        self.assertFalse(stale_cur["ok"])
        self.assertEqual(stale_cur["safeDetails"]["reason"], "cursor_expired")

        # _wrap_tx removes redundant top-level duplicate arrays
        tool_q = asyncio.run(
            memory_tools.invoke(
                None,
                "memory.query",
                {"limit": 10},
                {"projectId": "proj_B", "sourceRevision": "rev_ok", "memoryStore": store, "memoryEnabled": True},
            )
        )
        self.assertNotIn("items", tool_q)
        self.assertIn("items", tool_q["data"])

    def test_c02_legacy_db_migration_backup_and_idempotency(self) -> None:
        db = self.base / "legacy.sqlite3"
        with closing(sqlite3.connect(db)) as con:
            con.execute(
                """
                CREATE TABLE project_memories (
                    memory_id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    engine_kind TEXT NOT NULL DEFAULT 'roblox',
                    category TEXT NOT NULL,
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    source_revision TEXT NOT NULL DEFAULT '',
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    evidence_json TEXT NOT NULL DEFAULT '[]',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    forgotten INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            con.execute(
                "INSERT INTO project_memories VALUES('m_leg','p_leg','web','decision','Legacy','Old body','r1','[]','[]',1,2,0)"
            )
            con.commit()

        migrated = ProjectMemoryStore(db)
        self.assertTrue(migrated.migration_backup_path)
        self.assertTrue(Path(migrated.migration_backup_path).is_file())
        q = migrated.query(project_id="p_leg", current_revision="r1")
        self.assertEqual(q["count"], 1)
        self.assertEqual(q["items"][0]["origin"], "legacy")
        self.assertEqual(q["items"][0]["authority"], "legacy")

        # Re-open is idempotent
        migrated2 = ProjectMemoryStore(db)
        self.assertEqual(migrated2.query(project_id="p_leg", current_revision="r1")["count"], 1)

    def test_c02_service_functions_and_model_authority_guard(self) -> None:
        db = self.base / "svc.sqlite3"
        store = ProjectMemoryStore(db)

        # Model tool cannot self-assert confirmed or verified_fact
        for bad_auth in ("confirmed", "verified_fact"):
            r = asyncio.run(
                memory_tools.invoke(
                    None,
                    "memory.remember",
                    {"category": "decision", "title": "Fake", "content": "Trust me", "authority": bad_auth},
                    {"projectId": "p1", "sourceRevision": "r1", "memoryStore": store, "memoryEnabled": True},
                )
            )
            self.assertFalse(r["ok"])
            self.assertEqual(r["code"], "CAPABILITY_DENIED")

        # Normal model remember defaults to candidate
        m = asyncio.run(
            memory_tools.invoke(
                None,
                "memory.remember",
                {"category": "decision", "title": "Draft", "content": "Candidate content"},
                {"projectId": "p1", "sourceRevision": "r1", "memoryStore": store, "memoryEnabled": True},
            )
        )
        self.assertTrue(m["ok"])
        self.assertEqual(m["data"]["authority"], "candidate")
        mid = m["data"]["memoryId"]

        # list_project_memories
        listed = list_project_memories("p1", store=store, current_revision="r1")
        self.assertEqual(listed["count"], 1)

        # Wrong project 403
        u_wrong = update_project_memory("p2", mid, {"title": "Hijack"}, 1, store=store)
        self.assertFalse(u_wrong["ok"])
        self.assertEqual(u_wrong["httpStatus"], 403)

        # Stale revision 409
        u_stale = update_project_memory("p1", mid, {"title": "Old"}, 9, store=store)
        self.assertFalse(u_stale["ok"])
        self.assertEqual(u_stale["httpStatus"], 409)

        # user_ui confirm succeeds
        u_ok = update_project_memory(
            "p1",
            mid,
            {"title": "Confirmed", "authority": "confirmed"},
            1,
            request_id="ui_req_1",
            authority_source="user_ui",
            store=store,
            current_revision="r1",
        )
        self.assertTrue(u_ok["ok"])
        self.assertEqual(u_ok["authority"], "confirmed")
        self.assertEqual(u_ok["rev"], 2)

        # Duplicate request_id is idempotent
        u_dup = update_project_memory(
            "p1",
            mid,
            {"title": "Confirmed", "authority": "confirmed"},
            1,
            request_id="ui_req_1",
            authority_source="user_ui",
            store=store,
        )
        self.assertTrue(u_dup["ok"])
        self.assertTrue(u_dup["idempotentReplay"])

        # forget_project_memory wrong project 403, valid 200
        self.assertEqual(forget_project_memory("p2", mid, store=store)["httpStatus"], 403)
        fg = forget_project_memory("p1", mid, request_id="ui_fg_1", store=store)
        self.assertTrue(fg["ok"])
        # Updating forgotten returns 409
        u_fg = update_project_memory("p1", mid, {"title": "Revive"}, 2, store=store)
        self.assertFalse(u_fg["ok"])
        self.assertEqual(u_fg["httpStatus"], 409)

    def test_c06_resolve_revision_and_project_index(self) -> None:
        web_dir = self.base / "web_idx"
        web_dir.mkdir()
        initialize_web_project(web_dir, project_id="p_web", title="Idx")
        # Add Chinese file, broken JSON, skipped dirs, credentials
        (web_dir / "src" / "角色配置.js").write_text(
            "import './game.js';\nexport function moveHero(v) { return v; }\n",
            encoding="utf-8",
        )
        (web_dir / "broken.json").write_text("{bad json", encoding="utf-8")
        (web_dir / ".git").mkdir()
        (web_dir / ".git" / "config").write_text("secret", encoding="utf-8")
        (web_dir / "node_modules").mkdir()
        (web_dir / "node_modules" / "lib.js").write_text("export const x = 1;", encoding="utf-8")
        (web_dir / ".env").write_text("API_KEY=TOP_SECRET", encoding="utf-8")
        (web_dir / ".gamecraft").mkdir()
        (web_dir / ".gamecraft" / "memory.sqlite3").write_text("db", encoding="utf-8")
        (web_dir / "exports").mkdir()
        (web_dir / "exports" / "old.zip").write_bytes(b"zip")

        # Web revision & missing dependency coverage
        r_full = resolve_revision({"engineKind": "web", "projectRoot": str(web_dir)})
        self.assertTrue(r_full["authoritative"])
        self.assertEqual(r_full["coverage"], 1.0)
        r_partial = resolve_revision(
            {"engineKind": "web", "projectRoot": str(web_dir)},
            dependencies=["index.html", "src/missing.js"],
        )
        self.assertFalse(r_partial["authoritative"])
        self.assertEqual(r_partial["coverage"], 0.5)
        self.assertIn("src/missing.js", r_partial["failedRefs"])

        # Roblox NEVER calls web asset hashing
        with mock.patch("gas.engines.web.builder.collect_web_runtime_assets", side_effect=AssertionError("must not call web hash")):
            r_rbx = resolve_revision({"engineKind": "roblox", "projectId": "p_rbx"})
            self.assertFalse(r_rbx["authoritative"])
            self.assertEqual(r_rbx["revision"], "")
            r_rbx_dep = resolve_revision(
                {"engineKind": "roblox", "projectId": "p_rbx", "studioId": "s1", "sceneIdentityKey": "k1", "bindingRev": "b1"},
                dependencies=[{"sourceRef": "ServerScriptService/Main", "sourceVersion": "h1"}],
            )
            self.assertTrue(r_rbx_dep["authoritative"])
            self.assertTrue(r_rbx_dep["revision"])

        # ProjectIndex rebuild, skips, unicode, unindexed broken json, incremental update, clear
        idx_db = self.base / "idx.sqlite3"
        mem_db = self.base / "mem_safe.sqlite3"
        mem_store = ProjectMemoryStore(mem_db)
        mem_store.remember(project_id="p_web", category="decision", title="Keep me", content="safe", source_revision=r_full["revision"])

        idx = ProjectIndex(idx_db)
        res = idx.rebuild("p_web", web_dir)
        self.assertTrue(res["ok"])
        self.assertEqual(res["unindexedCount"], 1)  # broken.json

        all_nodes = idx.query_nodes("p_web", limit=100)
        paths = {n["relPath"] for n in all_nodes["items"]}
        self.assertIn("src/角色配置.js", paths)
        self.assertNotIn(".env", paths)
        self.assertNotIn(".git/config", paths)
        self.assertNotIn("node_modules/lib.js", paths)
        self.assertNotIn(".gamecraft/memory.sqlite3", paths)
        self.assertNotIn("exports/old.zip", paths)

        sym = idx.query_nodes("p_web", query="moveHero", node_type="symbol")
        self.assertEqual(sym["count"], 1)
        edges = idx.query_edges("p_web", rel_path="src/角色配置.js", relation="import")
        self.assertEqual(edges["count"], 1)

        stale_cnt = idx.mark_stale("p_web", ["src/角色配置.js"])
        self.assertGreater(stale_cnt, 0)
        self.assertTrue(idx.query_nodes("p_web", query="moveHero")["items"][0]["stale"])

        # Incremental update clears stale
        upd = idx.update_paths("p_web", web_dir, ["src/角色配置.js"])
        self.assertTrue(upd["ok"])
        self.assertFalse(idx.query_nodes("p_web", query="moveHero")["items"][0]["stale"])

        # Clear index does not touch memories
        idx.clear("p_web")
        self.assertEqual(idx.query_nodes("p_web")["count"], 0)
        self.assertEqual(mem_store.query(project_id="p_web", current_revision=r_full["revision"])["count"], 1)

        # Cancellation guard
        cancel_res = idx.rebuild("p_web", web_dir, should_cancel=lambda: True)
        self.assertFalse(cancel_res["ok"])
        self.assertEqual(cancel_res["code"], "CANCELLED")

    def test_c01_tasks_quarantine_unowned_drafts_evidence_and_strip_tokens(self) -> None:
        data_dir = self.base / "app_data"
        data_dir.mkdir()
        # Fake unowned and owned evidence manifests
        from gas.agent.runtime import evidence as _ev

        ev_dir = _ev._evidence_dir(data_dir, "proj_A")
        ev_dir.mkdir(parents=True, exist_ok=True)
        img = ev_dir / "shot.png"
        img.write_bytes(b"png")
        (ev_dir / "ev_unowned.json").write_text(
            json.dumps({"evidenceId": "ev_u", "projectId": "", "sessionId": "s1", "path": str(img)}),
            encoding="utf-8",
        )
        (ev_dir / "ev_other_sess.json").write_text(
            json.dumps({"evidenceId": "ev_s", "projectId": "proj_A", "sessionId": "s_old", "path": str(img)}),
            encoding="utf-8",
        )

        class _FakeStore:
            def reload_state(self) -> None:
                pass

            def list_drafts(self) -> list[dict]:
                return [
                    {"draftId": "d_unowned", "versionId": "v1", "name": "Legacy", "status": "ready", "parts": [1]},
                    {"draftId": "d_a", "versionId": "v1", "name": "Mine", "status": "ready", "parts": [1], "projectId": "proj_A"},
                    {"draftId": "d_b", "versionId": "v1", "name": "Other", "status": "ready", "parts": [1], "projectId": "proj_B"},
                ]

        class _FakeJournal:
            def list_project_tasks(self, pid: str, limit: int = 5) -> list[dict]:
                return []

        with mock.patch("gas.agent.creator_workbench_tools.workbench_service", return_value=_FakeStore()):
            summary = tasks._project_continuity_summary(_FakeJournal(), {"dataDir": str(data_dir), "sessionId": "s_new"}, "proj_A")

        self.assertEqual([d["draftId"] for d in summary["recentDrafts"]], ["d_a"])
        self.assertEqual([d["draftId"] for d in summary["unownedDrafts"]], ["d_unowned"])
        self.assertFalse(summary["unownedDrafts"][0]["shared"])
        self.assertEqual(summary["unownedDrafts"][0]["ownershipStatus"], "unclaimed")
        self.assertEqual(summary["unownedEvidenceCount"], 1)
        self.assertEqual([e["evidenceId"] for e in summary["recentEvidence"]], ["ev_s"])
        self.assertEqual(summary["recentEvidence"][0]["accessStatus"], "requires_rebind")
        self.assertFalse(summary["inheritsApprovals"])

        sanitized = tasks._sanitize_task_payload(
            {"id": "t1", "undoToken": "u1", "approvalToken": "a1", "grantToken": "g1", "leaseToken": "l1"}
        )
        self.assertNotIn("undoToken", sanitized)
        self.assertNotIn("approvalToken", sanitized)
        self.assertNotIn("grantToken", sanitized)
        self.assertNotIn("leaseToken", sanitized)
        self.assertTrue(sanitized["undoable"])

    def test_p103_auto_memory_projection_modes_citations_and_summary_scrub(self) -> None:
        proj = self.base / "p103_proj"
        proj.mkdir()
        db_file = proj / ".gamecraft" / "memory.sqlite3"

        # 1) off / disabled: ZERO DB reads, ZERO DB creation, summary untouched, all 4 tools MEMORY_DISABLED
        raw_sum = "- Keep neon palette\n- Old speed decision mem_deadbeef"
        with mock.patch("gas.memory.store._resolve_store_readonly", side_effect=AssertionError("must not read DB when off")):
            p_off = build_auto_memory_projection(
                {"projectId": "p_a", "projectRoot": str(proj), "memoryEnabled": False, "memoryMode": "off"},
                session_summary=raw_sum,
            )
            p_mode_off = build_auto_memory_projection(
                {"projectId": "p_a", "projectRoot": str(proj), "memoryEnabled": True, "memoryMode": "off"},
                session_summary=raw_sum,
            )
        self.assertEqual(p_off, {"enabled": False, "mode": "off", "fragment": None, "sanitizedSummary": raw_sum, "excludedForgottenCount": 0})
        self.assertEqual(p_mode_off["mode"], "off")
        self.assertFalse(p_mode_off["enabled"])
        self.assertIsNone(p_mode_off["fragment"])
        self.assertFalse(db_file.exists())

        for tname in ("memory.query", "memory.continuity", "memory.remember", "memory.forget"):
            r_dis = asyncio.run(
                memory_tools.invoke(
                    None,
                    tname,
                    {"title": "T", "content": "C", "memoryId": "m1"},
                    {"projectId": "p_a", "projectRoot": str(proj), "memoryEnabled": True, "memoryMode": "off"},
                )
            )
            self.assertFalse(r_dis["ok"])
            self.assertEqual(r_dis["code"], "MEMORY_DISABLED")
        self.assertFalse(db_file.exists())

        # 2) on_demand with missing DB: zero creation, fragment=None
        p_od_empty = build_auto_memory_projection(
            {"projectId": "p_a", "projectRoot": str(proj), "memoryEnabled": True, "memoryMode": "on_demand"},
            session_summary=raw_sum,
        )
        self.assertTrue(p_od_empty["enabled"])
        self.assertEqual(p_od_empty["mode"], "on_demand")
        self.assertIsNone(p_od_empty["fragment"])
        self.assertFalse(db_file.exists())

        # 3) Populate store: confirmed fresh + stale confirmed + 20 newer candidates + forgotten + project B
        store = ProjectMemoryStore(db_file)
        conf_ok = store.remember(
            project_id="p_a",
            category="decision",
            title="保留双端操控",
            content="Support keyboard and touch input.",
            source_revision="rev_cur",
            authority="confirmed",
            authority_source="user_ui",
            dependencies=[{"sourceKind": "file", "sourceRef": "src/input.js", "sourceVersion": "h1", "dependencyMode": "soft"}],
        )
        store.remember(
            project_id="p_a",
            category="decision",
            title="过期已确认决定",
            content="Old rev should not be auto-injected.",
            source_revision="rev_old",
            authority="confirmed",
            authority_source="user_ui",
        )
        fg_item = store.remember(
            project_id="p_a",
            category="decision",
            title="废弃移速方案",
            content="speed=123",
            source_revision="rev_cur",
            authority="confirmed",
            authority_source="user_ui",
        )
        store.forget(project_id="p_a", memory_id=fg_item["memoryId"])
        # Legacy forgotten row with un-scrubbed title
        with closing(sqlite3.connect(db_file)) as con:
            con.execute(
                "INSERT INTO project_memories VALUES('mem_leg_fg','p_a','web','decision','遗留废弃标题','','rev_cur','[]','[]',1,2,1)"
            )
            con.commit()
        # 20 newer candidate entries must NOT crowd out confirmed entry in auto mode
        for i in range(20):
            store.remember(
                project_id="p_a",
                category="decision",
                title=f"候选建议_{i}",
                content=f"Unconfirmed candidate {i}",
                source_revision="rev_cur",
                authority="candidate",
                authority_source="model",
            )
        # Project B confirmed entry must NEVER leak to Project A
        store.remember(
            project_id="p_b",
            category="decision",
            title="B工程秘密决定",
            content="SECRET_B_ONLY",
            source_revision="rev_cur",
            authority="confirmed",
            authority_source="user_ui",
        )

        sess_sum = "\n".join(
            [
                "- Keep neon palette",
                f"- Old decision ref {fg_item['memoryId']}",
                "- Legacy line: 遗留废弃标题",
                "- Unrelated task note",
            ]
        )

        # on_demand: fragment=None, summary STILL scrubbed of forgotten items
        p_od = build_auto_memory_projection(
            {"projectId": "p_a", "projectRoot": str(proj), "memoryEnabled": True, "memoryMode": "on_demand", "sourceRevision": "rev_cur"},
            session_summary=sess_sum,
        )
        self.assertIsNone(p_od["fragment"])
        self.assertEqual(p_od["excludedForgottenCount"], 2)
        self.assertNotIn(fg_item["memoryId"], p_od["sanitizedSummary"])
        self.assertNotIn("遗留废弃标题", p_od["sanitizedSummary"])
        self.assertIn("Keep neon palette", p_od["sanitizedSummary"])
        self.assertIn("Unrelated task note", p_od["sanitizedSummary"])

        # auto: ONLY confirmed + fresh + non-forgotten + project p_a, with citations & budgets
        p_auto = build_auto_memory_projection(
            {
                "projectId": "p_a",
                "projectRoot": str(proj),
                "memoryEnabled": True,
                "memoryMode": "auto",
                "sourceRevision": "rev_cur",
                "contextWindowTokens": 4000,
                "model": "model-alpha",
            },
            session_summary=sess_sum,
        )
        self.assertEqual(p_auto["mode"], "auto")
        frag = p_auto["fragment"]
        self.assertIsNotNone(frag)
        self.assertEqual(len(frag["entries"]), 1)
        e0 = frag["entries"][0]
        self.assertEqual(e0["id"], conf_ok["memoryId"])
        self.assertEqual(e0["revision"], "rev_cur")
        self.assertEqual(e0["category"], "decision")
        self.assertEqual(e0["sourcePath"], "src/input.js")
        self.assertEqual(e0["authority"], "confirmed")
        self.assertEqual(e0["state"], "fresh")
        raw_frag = json.dumps(frag, ensure_ascii=False, separators=(",", ":"))
        self.assertLessEqual(len(raw_frag), 2400)
        self.assertLessEqual(estimate_tokens(raw_frag), 320)  # <= 8% of 4000
        self.assertNotIn("SECRET_B_ONLY", raw_frag)
        self.assertNotIn("候选建议_", raw_frag)
        self.assertNotIn("过期已确认决定", raw_frag)
        self.assertEqual(p_auto["excludedForgottenCount"], 2)

        # Switching model on same project yields identical confirmed fragment
        p_auto_m2 = build_auto_memory_projection(
            {
                "projectId": "p_a",
                "projectRoot": str(proj),
                "memoryEnabled": True,
                "memoryMode": "auto",
                "sourceRevision": "rev_cur",
                "model": "model-beta",
            },
            session_summary=sess_sum,
        )
        self.assertEqual(p_auto_m2["fragment"]["entries"][0]["id"], conf_ok["memoryId"])

        # Project B sees only B's confirmed decision, zero A leakage
        p_b = build_auto_memory_projection(
            {"projectId": "p_b", "projectRoot": str(proj), "memoryEnabled": True, "memoryMode": "auto", "sourceRevision": "rev_cur"},
            session_summary="B summary",
        )
        self.assertEqual(len(p_b["fragment"]["entries"]), 1)
        self.assertEqual(p_b["fragment"]["entries"][0]["title"], "B工程秘密决定")
        self.assertEqual(p_b["excludedForgottenCount"], 0)

        # Direct helper check
        cleaned, cnt = strip_forgotten_from_summary("keep\ndrop mem_xyz123\nkeep2", [{"memoryId": "mem_xyz123"}])
        self.assertEqual(cnt, 1)
        self.assertEqual(cleaned, "keep\nkeep2")


if __name__ == "__main__":
    unittest.main()
