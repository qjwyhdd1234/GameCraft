"""v0.10.12 Track E verification suite:
- E01: Cross-project & same-name/same-ID different-root dual-key isolation + cross-session sanitization
- E02: Explicit provenance/version/freshness/invalidation metadata, disk edit/delete invalidation,
       disabled-memory zero-bypass, user forget, restart durability
- E03: Preference/decision superseding across restart (latest decision inherited, old never resurrected)
       + compact bounded retrieval interface for B/G integration
"""

from __future__ import annotations

import asyncio
from contextlib import closing
import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from gas.agent.runtime import memory_tools
from gas.engines.web import initialize_web_project
from gas.memory import (
    DEFAULT_FRAGMENT_MAX_CHARS,
    DEFAULT_FRAGMENT_MAX_TOKENS,
    ProjectIndex,
    ProjectMemoryStore,
    build_auto_memory_projection,
    estimate_tokens,
    project_fragment,
    resolve_revision,
    summarize_project_continuity,
)
from gas.memory.index import normalize_project_root


def _sha16(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def _jlen(obj: object) -> int:
    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))


class TrackEMemoryIsolationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="gc_e_mem_")
        self.base = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _make_web_proj(self, rel: str, *, project_id: str, title: str) -> Path:
        root = self.base / rel
        root.mkdir(parents=True, exist_ok=True)
        initialize_web_project(root, project_id=project_id, title=title)
        return root

    def test_e01_dual_key_same_name_and_same_id_different_root_isolation(self) -> None:
        # Case 1: Two projects with identical display name, different IDs, different roots, opposite prefs.
        root_a = self._make_web_proj("ws_a/星际避航者", project_id="proj_a", title="星际避航者")
        root_b = self._make_web_proj("ws_b/星际避航者", project_id="proj_b", title="星际避航者")
        shared_db = self.base / "shared_mem.sqlite3"
        store = ProjectMemoryStore(shared_db)

        ctx_a = {
            "projectId": "proj_a",
            "projectRoot": str(root_a),
            "engineKind": "web",
            "memoryStore": store,
            "memoryEnabled": True,
            "mode": "agent",
            "sessionId": "sess_a1",
            "runId": "run_a1",
        }
        ctx_b = {
            "projectId": "proj_b",
            "projectRoot": str(root_b),
            "engineKind": "web",
            "memoryStore": store,
            "memoryEnabled": True,
            "mode": "agent",
            "sessionId": "sess_b1",
            "runId": "run_b1",
            "previousProjectId": "proj_a",
            "previousProjectRoot": str(root_a),
        }

        ra = asyncio.run(
            memory_tools.invoke(
                None,
                "memory.remember",
                {
                    "category": "preference",
                    "subjectRef": "visual_style",
                    "title": "画风：暗黑赛博霓虹",
                    "content": "PREF_A_DARK_NEON",
                },
                ctx_a,
            )
        )
        rb = asyncio.run(
            memory_tools.invoke(
                None,
                "memory.remember",
                {
                    "category": "preference",
                    "subjectRef": "visual_style",
                    "title": "画风：明亮水彩童话",
                    "content": "PREF_B_BRIGHT_WATERCOLOR",
                },
                ctx_b,
            )
        )
        self.assertTrue(ra["ok"] and rb["ok"])

        # Switch to B in a brand new session -> MUST only see B, never A.
        qa = asyncio.run(memory_tools.invoke(None, "memory.query", {}, {**ctx_a, "sessionId": "sess_a2"}))
        qb = asyncio.run(memory_tools.invoke(None, "memory.query", {}, {**ctx_b, "sessionId": "sess_b2"}))
        self.assertEqual(qa["data"]["count"], 1)
        self.assertEqual(qb["data"]["count"], 1)
        self.assertIn("PREF_A_DARK_NEON", json.dumps(qa, ensure_ascii=False))
        self.assertNotIn("PREF_B_BRIGHT_WATERCOLOR", json.dumps(qa, ensure_ascii=False))
        self.assertIn("PREF_B_BRIGHT_WATERCOLOR", json.dumps(qb, ensure_ascii=False))
        self.assertNotIn("PREF_A_DARK_NEON", json.dumps(qb, ensure_ascii=False))
        self.assertTrue(qb["data"]["projectSwitched"])

        # Case 2: EXACT SAME projectId colliding across two different normalizedProjectRoots!
        collide_a = self._make_web_proj("dup_a/MyGame", project_id="same_id", title="MyGame")
        collide_b = self._make_web_proj("dup_b/MyGame", project_id="same_id", title="MyGame")
        mem_ca = store.remember(
            project_id="same_id",
            project_root=collide_a,
            category="preference",
            subject_ref="theme",
            title="主题：像素复古",
            content="ONLY_ROOT_A_PIXEL",
            source_revision="rev_1",
        )
        self.assertTrue(mem_ca["ok"])
        self.assertEqual(mem_ca["normalizedProjectRoot"], normalize_project_root(collide_a))

        # Query from root B with identical projectId -> MUST see 0 entries and cannot mutate A.
        q_cb = store.query(project_id="same_id", project_root=collide_b, current_revision="rev_1")
        self.assertTrue(q_cb["ok"])
        self.assertEqual(q_cb["count"], 0)
        self.assertEqual(q_cb["items"], [])
        self.assertNotIn("ONLY_ROOT_A_PIXEL", json.dumps(q_cb, ensure_ascii=False))

        cont_cb = summarize_project_continuity(store, project_id="same_id", project_root=collide_b, current_revision="rev_1")
        self.assertTrue(cont_cb["ok"])
        self.assertEqual(cont_cb["memoryCount"], 0)
        self.assertEqual(cont_cb["entries"], [])
        self.assertNotIn("ONLY_ROOT_A_PIXEL", json.dumps(cont_cb, ensure_ascii=False))

        # Root B cannot overwrite, update, or forget Root A's memoryId.
        fg_cross = store.forget(project_id="same_id", memory_id=mem_ca["memoryId"], project_root=collide_b)
        self.assertFalse(fg_cross["ok"])
        self.assertEqual(fg_cross["code"], "SCOPE_CHANGED")
        self.assertEqual(fg_cross["safeDetails"]["invalidationReason"], "project_switched")

        upd_cross = store.update_memory(
            project_id="same_id",
            memory_id=mem_ca["memoryId"],
            patch={"title": "Hijacked"},
            expected_revision=1,
            project_root=collide_b,
        )
        self.assertFalse(upd_cross["ok"])
        self.assertEqual(upd_cross["code"], "SCOPE_CHANGED")

        rem_cross = store.remember(
            project_id="same_id",
            memory_id=mem_ca["memoryId"],
            project_root=collide_b,
            category="preference",
            title="Hijacked",
            content="Nope",
        )
        self.assertFalse(rem_cross["ok"])
        self.assertEqual(rem_cross["code"], "SCOPE_CHANGED")

        # Cross-root cursor rejection even with identical projectId.
        for i in range(6):
            store.remember(
                project_id="same_id",
                project_root=collide_a,
                category="decision",
                title=f"Decision {i}",
                content="X" * 180,
                source_revision="rev_1",
            )
        p1 = store.query(project_id="same_id", project_root=collide_a, current_revision="rev_1", limit=2)
        self.assertTrue(p1["nextCursor"])
        bad_cur = store.query(project_id="same_id", project_root=collide_b, current_revision="rev_1", cursor=p1["nextCursor"])
        self.assertFalse(bad_cur["ok"])
        self.assertEqual(bad_cur["code"], "STALE_REVISION")

        # ProjectIndex dual-key isolation when two roots share projectId.
        idx = ProjectIndex(self.base / "idx.sqlite3")
        reb = idx.rebuild("same_id", collide_a)
        self.assertTrue(reb["ok"])
        self.assertGreater(idx.query_nodes("same_id", project_root=collide_a)["count"], 0)
        sw_nodes = idx.query_nodes("same_id", project_root=collide_b)
        self.assertEqual(sw_nodes["count"], 0)
        self.assertTrue(sw_nodes["projectSwitched"])
        self.assertEqual(sw_nodes["invalidationReason"], "project_switched")
        sw_edges = idx.query_edges("same_id", project_root=collide_b)
        self.assertEqual(sw_edges["count"], 0)
        self.assertTrue(sw_edges["projectSwitched"])

    def test_e01_cross_session_sanitization_strips_op_ids_tokens_and_raw_source(self) -> None:
        root = self._make_web_proj("san_proj", project_id="proj_san", title="SanTest")
        store = ProjectMemoryStore(self.base / "san.sqlite3")
        saved = store.remember(
            project_id="proj_san",
            project_root=root,
            category="decision",
            title="保留跳跃 sessionId=sess_secret_99 undoToken=utok_abc123",
            content=(
                "使用空格键跳跃 taskId=task_777 runId=run_888 callId=call_999 "
                "approvalToken=ap_1 grantToken=gt_2 leaseToken=lt_3\n"
                "```js\nconst SECRET_RAW_SOURCE = 42;\n```"
            ),
            source_revision="rev_s1",
            evidence_refs=[
                "src/player.js",
                "undoToken=utok_ev_999",
                {"path": "src/game.js", "undoToken": "utok_nested", "sessionId": "sess_nested"},
            ],
            authority="confirmed",
            authority_source="user_ui",
        )
        self.assertTrue(saved["ok"])

        q = store.query(project_id="proj_san", project_root=root, current_revision="rev_s1")
        raw_q = json.dumps(q, ensure_ascii=False)
        for forbidden in (
            "sess_secret_99",
            "utok_abc123",
            "task_777",
            "run_888",
            "call_999",
            "ap_1",
            "gt_2",
            "lt_3",
            "utok_ev_999",
            "utok_nested",
            "sess_nested",
            "SECRET_RAW_SOURCE",
        ):
            self.assertNotIn(forbidden, raw_q, f"Leaked forbidden token/source: {forbidden}")
        self.assertFalse(q["inheritsApprovals"])
        self.assertIn("[source_omitted]", q["items"][0]["content"])
        self.assertIn("src/player.js", q["items"][0]["evidenceRefs"])

        # Same guarantee on continuity summary and prompt fragment.
        cont = summarize_project_continuity(store, project_id="proj_san", project_root=root, current_revision="rev_s1")
        raw_cont = json.dumps(cont, ensure_ascii=False)
        self.assertNotIn("utok_abc123", raw_cont)
        self.assertNotIn("SECRET_RAW_SOURCE", raw_cont)
        self.assertFalse(cont["inheritsApprovals"])

        frag = project_fragment(
            {"projectId": "proj_san", "projectRoot": str(root), "sourceRevision": "rev_s1"},
            store=store,
            memory_enabled=True,
        )
        raw_frag = json.dumps(frag, ensure_ascii=False)
        self.assertNotIn("sess_secret_99", raw_frag)
        self.assertNotIn("SECRET_RAW_SOURCE", raw_frag)

    def test_e02_freshness_metadata_disk_edit_file_deleted_forget_and_restart(self) -> None:
        root = self._make_web_proj("fresh_proj", project_id="proj_f", title="FreshTest")
        player_file = root / "src" / "player.js"
        player_file.parent.mkdir(parents=True, exist_ok=True)
        player_file.write_text("export const speed = 660;\n", encoding="utf-8")
        initial_hash = _sha16(player_file.read_bytes())

        db_path = root / ".gamecraft" / "memory.sqlite3"
        store = ProjectMemoryStore(db_path)

        rev0 = resolve_revision({"engineKind": "web", "projectRoot": str(root)})["revision"]
        saved = store.remember(
            project_id="proj_f",
            project_root=root,
            category="decision",
            title="角色速度 660",
            content="player speed set to 660",
            source_revision=rev0,
            dependencies=[
                {
                    "sourceKind": "file",
                    "sourceRef": "src/player.js",
                    "sourceVersion": initial_hash,
                    "dependencyMode": "hard",
                }
            ],
        )
        self.assertTrue(saved["ok"])
        mid = saved["memoryId"]

        # Cold/fresh check: all required E02 metadata fields present and valid.
        q_fresh = store.query(project_id="proj_f", project_root=root, current_revision=rev0)
        self.assertEqual(q_fresh["count"], 1)
        it = q_fresh["items"][0]
        self.assertEqual(it["source"], "model")
        self.assertEqual(it["scope"], "project")
        self.assertEqual(it["version"], 1)
        self.assertEqual(it["sourceRevision"], rev0)
        self.assertEqual(it["freshness"], "fresh")
        self.assertTrue(it["canTreatAsFact"])
        self.assertEqual(it["invalidationReason"], "")

        # Parallel external disk edit -> hash mismatch -> stale + external_disk_edit!
        player_file.write_text("export const speed = 795; // external edit\n", encoding="utf-8")
        rev1 = resolve_revision({"engineKind": "web", "projectRoot": str(root)})["revision"]
        q_edit = store.query(project_id="proj_f", project_root=root, current_revision=rev1)
        it_edit = q_edit["items"][0]
        self.assertEqual(it_edit["freshness"], "stale")
        self.assertFalse(it_edit["canTreatAsFact"])
        self.assertEqual(it_edit["invalidationReason"], "external_disk_edit")

        # Also test via memory_tools.invoke (simulated live runtime call after external edit).
        ctx = {"projectId": "proj_f", "projectRoot": str(root), "engineKind": "web", "memoryEnabled": True, "mode": "agent"}
        t_cont = asyncio.run(memory_tools.invoke(None, "memory.continuity", {}, ctx))
        self.assertTrue(t_cont["ok"])
        self.assertEqual(t_cont["data"]["freshCount"], 0)
        self.assertEqual(t_cont["data"]["staleCount"], 1)
        self.assertEqual(t_cont["data"]["entries"], [])
        self.assertEqual(t_cont["data"]["keyDecisions"], [])

        # Delete the bound file from disk + simulate restart (new store instance).
        player_file.unlink()
        rev_info_del = resolve_revision(
            {"engineKind": "web", "projectRoot": str(root)},
            dependencies=[{"sourceKind": "file", "sourceRef": "src/player.js"}],
        )
        self.assertIn("src/player.js", rev_info_del["deletedRefs"])

        restarted_store = ProjectMemoryStore(db_path)
        q_del = restarted_store.query(
            project_id="proj_f",
            project_root=root,
            current_revision=rev1,
            deleted_refs=rev_info_del["deletedRefs"],
        )
        it_del = q_del["items"][0]
        self.assertEqual(it_del["freshness"], "stale")
        self.assertFalse(it_del["canTreatAsFact"])
        self.assertEqual(it_del["invalidationReason"], "file_deleted")

        # Even WITHOUT passing deleted_refs explicitly, passing project_root detects deletion on disk!
        q_del_auto = restarted_store.query(project_id="proj_f", project_root=root, current_revision=rev0)
        self.assertEqual(q_del_auto["items"][0]["freshness"], "stale")
        self.assertFalse(q_del_auto["items"][0]["canTreatAsFact"])
        self.assertEqual(q_del_auto["items"][0]["invalidationReason"], "file_deleted")

        # User forgets -> forgotten, scrubbed, cannot resurrect after restart.
        fg = restarted_store.forget(project_id="proj_f", memory_id=mid, project_root=root)
        self.assertTrue(fg["ok"])
        self.assertEqual(fg["freshness"], "forgotten")
        self.assertFalse(fg["canTreatAsFact"])
        self.assertEqual(fg["invalidationReason"], "user_forgotten")

        restarted_store_2 = ProjectMemoryStore(db_path)
        q_fg = restarted_store_2.query(project_id="proj_f", project_root=root, state="forgotten", current_revision=rev0)
        self.assertEqual(q_fg["count"], 1)
        self.assertEqual(q_fg["items"][0]["freshness"], "forgotten")
        self.assertFalse(q_fg["items"][0]["canTreatAsFact"])
        self.assertEqual(q_fg["items"][0]["invalidationReason"], "user_forgotten")
        self.assertEqual(q_fg["items"][0]["content"], "")

        revive = restarted_store_2.remember(
            project_id="proj_f",
            memory_id=mid,
            project_root=root,
            category="decision",
            title="Resurrect",
            content="Should fail",
        )
        self.assertFalse(revive["ok"])
        self.assertEqual(revive["code"], "STAGING_CONFLICT")

    def test_e02_disabled_memory_zero_bypass(self) -> None:
        root = self._make_web_proj("dis_proj", project_id="proj_dis", title="DisTest")
        db_path = root / ".gamecraft" / "memory.sqlite3"
        store = ProjectMemoryStore(db_path)
        store.remember(
            project_id="proj_dis",
            project_root=root,
            category="preference",
            title="旧偏好不应旁路回填",
            content="DO_NOT_LEAK_WHEN_DISABLED",
            source_revision="rev_1",
            authority="confirmed",
            authority_source="user_ui",
        )
        # Create a note file in project root to verify no file-note bypass happens either.
        (root / "NOTES.md").write_text("FILE_NOTE_SECRET", encoding="utf-8")

        # 1) Direct ProjectMemoryStore.query(memory_enabled=False) -> empty + disabled=True, zero DB connect.
        with mock.patch.object(store, "_connect", side_effect=AssertionError("must not query DB when disabled")):
            q_off = store.query(project_id="proj_dis", project_root=root, memory_enabled=False)
            c_off = summarize_project_continuity(store, project_id="proj_dis", project_root=root, memory_enabled=False)
        self.assertTrue(q_off["disabled"])
        self.assertEqual(q_off["invalidationReason"], "memory_disabled")
        self.assertEqual(q_off["items"], [])
        self.assertEqual(q_off["count"], 0)
        self.assertNotIn("DO_NOT_LEAK_WHEN_DISABLED", json.dumps(q_off, ensure_ascii=False))
        self.assertNotIn("FILE_NOTE_SECRET", json.dumps(q_off, ensure_ascii=False))

        self.assertTrue(c_off["disabled"])
        self.assertEqual(c_off["invalidationReason"], "memory_disabled")
        self.assertEqual(c_off["entries"], [])
        self.assertEqual(c_off["keyDecisions"], [])
        self.assertEqual(c_off["memoryCount"], 0)
        self.assertNotIn("DO_NOT_LEAK_WHEN_DISABLED", json.dumps(c_off, ensure_ascii=False))

        # 2) project_fragment(memory_enabled=False) -> off + disabled=True + empty.
        f_off = project_fragment(
            {"projectId": "proj_dis", "projectRoot": str(root), "sourceRevision": "rev_1"},
            store=store,
            memory_enabled=False,
        )
        self.assertEqual(f_off["state"], "off")
        self.assertTrue(f_off["disabled"])
        self.assertEqual(f_off["invalidationReason"], "memory_disabled")
        self.assertEqual(f_off["entries"], [])

        # 3) memory_tools.invoke with memoryEnabled=False -> MEMORY_DISABLED + disabled=True + empty lists.
        for tool in ("memory.query", "memory.continuity"):
            res = asyncio.run(
                memory_tools.invoke(
                    None,
                    tool,
                    {},
                    {
                        "projectId": "proj_dis",
                        "projectRoot": str(root),
                        "memoryStore": store,
                        "memoryEnabled": False,
                        "mode": "agent",
                    },
                )
            )
            self.assertFalse(res["ok"])
            self.assertEqual(res["code"], "MEMORY_DISABLED")
            self.assertTrue(res["disabled"])
            self.assertTrue(res["data"]["disabled"])
            self.assertEqual(res["data"]["invalidationReason"], "memory_disabled")
            self.assertNotIn("DO_NOT_LEAK_WHEN_DISABLED", json.dumps(res, ensure_ascii=False))

        # 4) build_auto_memory_projection when disabled -> zero DB reads, fragment=None.
        with mock.patch("gas.memory.store._resolve_store_readonly", side_effect=AssertionError("must not read DB")):
            proj_off = build_auto_memory_projection(
                {"projectId": "proj_dis", "projectRoot": str(root), "memoryEnabled": False},
                session_summary="legacy summary",
            )
        self.assertFalse(proj_off["enabled"])
        self.assertIsNone(proj_off["fragment"])

    def test_e03_superseding_preference_across_restart_and_compact_budget(self) -> None:
        root = self._make_web_proj("e03_proj", project_id="proj_e03", title="E03Style")
        db_path = root / ".gamecraft" / "memory.sqlite3"
        ctx = {
            "projectId": "proj_e03",
            "projectRoot": str(root),
            "engineKind": "web",
            "memoryEnabled": True,
            "mode": "agent",
        }

        # Round 1: establish initial art style preference via memory.remember (cold start -> creates DB).
        r1 = asyncio.run(
            memory_tools.invoke(
                None,
                "memory.remember",
                {
                    "category": "preference",
                    "subjectRef": "art_style",
                    "title": "画风决定：像素复古",
                    "content": "STYLE_OLD_PIXEL_ART",
                },
                ctx,
            )
        )
        self.assertTrue(r1["ok"])
        old_id = r1["data"]["memoryId"]

        # Round 2: user explicitly changes art style -> auto-supersedes via same subjectRef!
        r2 = asyncio.run(
            memory_tools.invoke(
                None,
                "memory.remember",
                {
                    "category": "preference",
                    "subjectRef": "art_style",
                    "title": "画风决定：水彩手绘",
                    "content": "STYLE_NEW_WATERCOLOR",
                },
                ctx,
            )
        )
        self.assertTrue(r2["ok"])
        new_id = r2["data"]["memoryId"]
        self.assertEqual(r2["data"]["supersedes"], old_id)
        self.assertIn(old_id, r2["data"]["supersededIds"])

        # Round 3: explicit supersedes across a different subjectRef too.
        r3_old = asyncio.run(
            memory_tools.invoke(
                None,
                "memory.remember",
                {"category": "preference", "title": "音效：8bit芯片音", "content": "SFX_OLD_CHIPTUNE"},
                ctx,
            )
        )
        r3_new = asyncio.run(
            memory_tools.invoke(
                None,
                "memory.remember",
                {
                    "category": "preference",
                    "title": "音效：原声木吉他",
                    "content": "SFX_NEW_ACOUSTIC",
                    "supersedes": r3_old["data"]["memoryId"],
                },
                ctx,
            )
        )
        self.assertTrue(r3_old["ok"] and r3_new["ok"])

        # Simulate full process restart: open fresh read-only store handle.
        ro = ProjectMemoryStore.open_readonly(db_path)
        self.assertIsNotNone(ro)

        cont = summarize_project_continuity(
            ro,
            project_id="proj_e03",
            project_root=root,
            max_chars=DEFAULT_FRAGMENT_MAX_CHARS,
            max_tokens=DEFAULT_FRAGMENT_MAX_TOKENS,
        )
        self.assertTrue(cont["ok"])
        self.assertLessEqual(_jlen(cont), DEFAULT_FRAGMENT_MAX_CHARS)
        self.assertLessEqual(estimate_tokens(json.dumps(cont, ensure_ascii=False, separators=(",", ":"))), DEFAULT_FRAGMENT_MAX_TOKENS)
        self.assertEqual(cont["freshCount"], 2)
        self.assertEqual(cont["supersededCount"], 2)
        raw_cont = json.dumps(cont, ensure_ascii=False)
        self.assertIn("STYLE_NEW_WATERCOLOR", raw_cont)
        self.assertIn("SFX_NEW_ACOUSTIC", raw_cont)
        self.assertNotIn("STYLE_OLD_PIXEL_ART", raw_cont)
        self.assertNotIn("SFX_OLD_CHIPTUNE", raw_cont)
        for entry in cont["entries"]:
            self.assertEqual(entry["freshness"], "fresh")
            self.assertTrue(entry["canTreatAsFact"])
            self.assertEqual(entry.get("invalidationReason", ""), "")
            self.assertIn("source", entry)
            self.assertIn("scope", entry)
            self.assertIn("version", entry)

        # Inspect retired memories directly -> explicitly superseded, never treatable as fact.
        q_sup = ro.query(project_id="proj_e03", project_root=root, state="superseded")
        self.assertEqual(q_sup["count"], 2)
        for item in q_sup["items"]:
            self.assertEqual(item["freshness"], "superseded")
            self.assertFalse(item["canTreatAsFact"])
            self.assertEqual(item["invalidationReason"], "superseded_by_newer_decision")

        # Verify new decision does NOT supersede a different project's same subjectRef.
        other_root = self._make_web_proj("e03_other", project_id="proj_e03", title="OtherRoot")
        w_store = ProjectMemoryStore(db_path)
        other_pref = w_store.remember(
            project_id="proj_e03",
            project_root=other_root,
            category="preference",
            subject_ref="art_style",
            title="另一根目录画风：低多边形",
            content="STYLE_OTHER_LOWPOLY",
        )
        self.assertTrue(other_pref["ok"])
        self.assertNotIn(new_id, other_pref["supersededIds"])
        check_orig = w_store.query(project_id="proj_e03", project_root=root, category="preference")
        self.assertIn("STYLE_NEW_WATERCOLOR", json.dumps(check_orig, ensure_ascii=False))
        self.assertNotIn("STYLE_OTHER_LOWPOLY", json.dumps(check_orig, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
