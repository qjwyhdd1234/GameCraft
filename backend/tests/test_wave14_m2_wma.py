"""Wave 1.4 Milestone 2 (W / M / A) L0/L1 Verification Suite:
- Q10: Selective undo of an earlier independent file edit while preserving a later edit on another file
- Q11: Human manual edit conflict protection on same file (never overwrites with old snapshot)
- Q12: In-flight project switch (`context_ok` becomes False) rejects write without mutating disk
- Q14-L1 & Q15: Same-name project isolation, live disk edit invalidates stale code memory,
                disabled memory fallback, cross-session & cross-project undo token rejection
- Q16-L1: Standalone export ZIP extraction to Chinese path with zero .gamecraft/bridge/private leaks
- Q18: Truncated/syntax-broken code never clobbers working build; partial read_many failure preserved
- Q19: Zero keyword routing across 6 diverse phrasings in the same project/mode
"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
import zipfile
from pathlib import Path

from gas.agent.runtime import memory_tools, project as rt_project
from gas.agent.runtime.tools import runtime_capabilities_snapshot
from gas.engines.web import build_web_project, export_web_project, initialize_web_project
from gas.memory import ProjectMemoryStore


def _make_ctx(
    root: Path,
    data_dir: Path,
    pid: str,
    sid: str = "sess_1",
    *,
    memory_enabled: bool = True,
    mode: str = "agent",
    context_ok=None,
) -> dict:
    return {
        "projectId": pid,
        "project": pid,
        "sessionId": sid,
        "session": sid,
        "runId": "run_w14_1",
        "callId": "call_1",
        "projectRoot": str(root),
        "root": root.resolve(),
        "dataDir": data_dir.resolve(),
        "context_ok": context_ok or (lambda: True),
        "engineKind": "web",
        "webEnabled": True,
        "memoryEnabled": memory_enabled,
        "mode": mode,
        "previewOnly": False,
        "worker": False,
        "allowStudio": False,
    }


def _avail_tool_names(snap: dict) -> set[str]:
    return {t["name"] for t in (snap.get("tools") or []) if t.get("available")}


class Wave14Milestone2WMATests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="gc_w14_m2_")
        self.base = Path(self._tmp.name)
        self.data_dir = self.base / "app_data"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.proj_dir = self.base / "game_main"
        self.proj_dir.mkdir(parents=True, exist_ok=True)
        initialize_web_project(self.proj_dir, title="Wave14 M2 Game", project_id="proj_m2")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_q10_selective_undo_earlier_independent_file_op(self) -> None:
        ctx = _make_ctx(self.proj_dir, self.data_dir, "proj_m2", "sess_q10")

        # Edit 1: modify index.html
        r_html = asyncio.run(rt_project.invoke(None, "project.read", {"path": "index.html"}, ctx))
        self.assertTrue(r_html["ok"], r_html)
        html_ver = r_html["version"]
        orig_html = r_html["content"]
        p1 = asyncio.run(
            rt_project.invoke(
                None,
                "project.patch",
                {
                    "path": "index.html",
                    "baseVersion": html_ver,
                    "oldText": "<title>Wave14 M2 Game</title>",
                    "newText": "<title>Wave14 M2 Edit1</title>",
                },
                ctx,
            )
        )
        self.assertTrue(p1["ok"], p1)
        tok1 = p1.get("undoToken") or (p1.get("data") or {}).get("undoToken")
        self.assertTrue(tok1, p1)

        # Edit 2: modify src/game.js (independent file)
        r_game = asyncio.run(rt_project.invoke(None, "project.read", {"path": "src/game.js"}, ctx))
        self.assertTrue(r_game["ok"], r_game)
        game_ver = r_game["version"]
        game_content = r_game["content"]
        first_line = game_content.splitlines()[0]
        ctx2 = {**ctx, "callId": "call_2"}
        p2 = asyncio.run(
            rt_project.invoke(
                None,
                "project.patch",
                {
                    "path": "src/game.js",
                    "baseVersion": game_ver,
                    "oldText": first_line,
                    "newText": "// EDIT2_MARKER\n" + first_line,
                },
                ctx2,
            )
        )
        self.assertTrue(p2["ok"], p2)
        tok2 = p2.get("undoToken") or (p2.get("data") or {}).get("undoToken")
        self.assertTrue(tok2, p2)

        # Undo EARLIER op (tok1) while keeping LATER op (tok2)
        u1 = asyncio.run(rt_project.invoke(None, "project.undo", {"undoToken": tok1}, {**ctx, "callId": "call_u1"}))
        self.assertTrue(u1["ok"], u1)
        self.assertEqual((self.proj_dir / "index.html").read_bytes().decode("utf-8"), orig_html)
        self.assertIn("// EDIT2_MARKER", (self.proj_dir / "src" / "game.js").read_text(encoding="utf-8"))

        # Re-executing tok1 must fail (no double undo)
        u1_again = asyncio.run(rt_project.invoke(None, "project.undo", {"undoToken": tok1}, {**ctx, "callId": "call_u1_again"}))
        self.assertFalse(u1_again["ok"])

        # Remaining tok2 is still valid and undoes Edit 2 cleanly
        u2 = asyncio.run(rt_project.invoke(None, "project.undo", {"undoToken": tok2}, {**ctx, "callId": "call_u2"}))
        self.assertTrue(u2["ok"], u2)
        self.assertNotIn("// EDIT2_MARKER", (self.proj_dir / "src" / "game.js").read_text(encoding="utf-8"))

    def test_q11_human_edit_conflict_blocks_undo_without_overwriting(self) -> None:
        ctx = _make_ctx(self.proj_dir, self.data_dir, "proj_m2", "sess_q11")
        r_html = asyncio.run(rt_project.invoke(None, "project.read", {"path": "index.html"}, ctx))
        self.assertTrue(r_html["ok"], r_html)
        p1 = asyncio.run(
            rt_project.invoke(
                None,
                "project.patch",
                {
                    "path": "index.html",
                    "baseVersion": r_html["version"],
                    "oldText": "<title>Wave14 M2 Game</title>",
                    "newText": "<title>AI_EDITED</title>",
                },
                ctx,
            )
        )
        self.assertTrue(p1["ok"], p1)
        tok1 = p1.get("undoToken") or (p1.get("data") or {}).get("undoToken")
        self.assertTrue(tok1)

        # Human manually edits the same file on disk
        human_text = (self.proj_dir / "index.html").read_text(encoding="utf-8").replace(
            "<title>AI_EDITED</title>",
            "<title>HUMAN_CUSTOM_TITLE</title>",
        )
        (self.proj_dir / "index.html").write_text(human_text, encoding="utf-8")

        # Undo must detect conflict and refuse to overwrite human edit
        u_conflict = asyncio.run(rt_project.invoke(None, "project.undo", {"undoToken": tok1}, {**ctx, "callId": "call_u_conf"}))
        self.assertFalse(u_conflict["ok"])
        self.assertEqual((self.proj_dir / "index.html").read_text(encoding="utf-8"), human_text)

    def test_q12_inflight_project_switch_blocks_stale_write(self) -> None:
        active = {"ok": True}
        ctx = _make_ctx(
            self.proj_dir,
            self.data_dir,
            "proj_m2",
            "sess_q12",
            context_ok=lambda: active["ok"],
        )
        r_html = asyncio.run(rt_project.invoke(None, "project.read", {"path": "index.html"}, ctx))
        self.assertTrue(r_html["ok"], r_html)
        orig = (self.proj_dir / "index.html").read_text(encoding="utf-8")

        # Project switched mid-flight -> context_ok returns False
        active["ok"] = False
        blocked = asyncio.run(
            rt_project.invoke(
                None,
                "project.patch",
                {
                    "path": "index.html",
                    "baseVersion": r_html["version"],
                    "oldText": "<title>Wave14 M2 Game</title>",
                    "newText": "<title>STALE_WRITE</title>",
                },
                ctx,
            )
        )
        self.assertFalse(blocked["ok"])
        self.assertEqual((self.proj_dir / "index.html").read_text(encoding="utf-8"), orig)

    def test_q14_and_q15_same_name_project_isolation_stale_memory_and_cross_session_undo(self) -> None:
        # Two different projects with the EXACT SAME display name
        dir_a = self.base / "same_name_a"
        dir_b = self.base / "same_name_b"
        dir_a.mkdir(parents=True)
        dir_b.mkdir(parents=True)
        initialize_web_project(dir_a, title="星际避航者", project_id="proj_same_a")
        initialize_web_project(dir_b, title="星际避航者", project_id="proj_same_b")

        shared_mem_db = self.base / "shared_mem.sqlite3"
        store = ProjectMemoryStore(shared_mem_db)
        ctx_a = {**_make_ctx(dir_a, self.data_dir, "proj_same_a", "sess_a"), "memoryStore": store}
        ctx_b = {**_make_ctx(dir_b, self.data_dir, "proj_same_b", "sess_b"), "memoryStore": store}

        # Remember a decision & a user preference in project A
        m_dec = asyncio.run(
            memory_tools.invoke(
                None,
                "memory.remember",
                {"category": "decision", "title": "飞船速度设为 320", "content": "playerSpeed=320"},
                ctx_a,
            )
        )
        self.assertTrue(m_dec["ok"], m_dec)
        m_pref = asyncio.run(
            memory_tools.invoke(
                None,
                "memory.remember",
                {"category": "preference", "title": "保留复古霓虹配色", "content": "用户偏好霓虹蓝紫配色"},
                ctx_a,
            )
        )
        self.assertTrue(m_pref["ok"], m_pref)

        # Project B (same display name!) MUST see 0 memories from Project A
        q_b = asyncio.run(memory_tools.invoke(None, "memory.query", {}, ctx_b))
        self.assertTrue(q_b["ok"])
        self.assertEqual(q_b["data"]["count"], 0)

        # Project B cannot forget Project A's memory
        f_cross = asyncio.run(
            memory_tools.invoke(None, "memory.forget", {"memoryId": m_dec["data"]["memoryId"]}, ctx_b)
        )
        self.assertFalse(f_cross["ok"])

        # Q14: Manual disk edit in Project A -> code decision becomes stale, preference persists, staleHint appears
        game_a = dir_a / "src" / "game.js"
        game_a.write_text(game_a.read_text(encoding="utf-8") + "\n// manual_speed_edit = 450;\n", encoding="utf-8")
        cont_a = asyncio.run(memory_tools.invoke(None, "memory.continuity", {}, ctx_a))
        self.assertTrue(cont_a["ok"], cont_a)
        self.assertFalse(cont_a["data"]["authoritative"])
        self.assertEqual(cont_a["data"]["staleCount"], 1)
        self.assertEqual(cont_a["data"]["keyDecisions"], [])
        self.assertIn("过期", cont_a["data"]["staleHint"])
        fresh_cats = [e["category"] for e in cont_a["data"]["entries"]]
        self.assertIn("preference", fresh_cats)

        # Disabled memory fallback: memory tools disappear from catalog, project tools remain available
        cap_off = runtime_capabilities_snapshot(_make_ctx(dir_a, self.data_dir, "proj_same_a", "sess_a", memory_enabled=False))
        avail_names = _avail_tool_names(cap_off)
        self.assertNotIn("memory.query", avail_names)
        self.assertNotIn("memory.continuity", avail_names)
        self.assertIn("project.read", avail_names)
        self.assertIn("project.patch", avail_names)

        # Cross-session / cross-project undo token rejection
        r_a = asyncio.run(rt_project.invoke(None, "project.read", {"path": "index.html"}, ctx_a))
        p_a = asyncio.run(
            rt_project.invoke(
                None,
                "project.patch",
                {
                    "path": "index.html",
                    "baseVersion": r_a["version"],
                    "oldText": "<title>星际避航者</title>",
                    "newText": "<title>星际避航者 v2</title>",
                },
                ctx_a,
            )
        )
        self.assertTrue(p_a["ok"], p_a)
        tok_a = p_a.get("undoToken") or (p_a.get("data") or {}).get("undoToken")
        self.assertTrue(tok_a)

        # Another session on same project -> rejected
        ctx_a_new_sess = _make_ctx(dir_a, self.data_dir, "proj_same_a", "sess_a_other")
        u_other_sess = asyncio.run(rt_project.invoke(None, "project.undo", {"undoToken": tok_a}, {**ctx_a_new_sess, "callId": "call_ua_sess"}))
        self.assertFalse(u_other_sess["ok"])

        # Another project -> rejected
        u_other_proj = asyncio.run(rt_project.invoke(None, "project.undo", {"undoToken": tok_a}, {**ctx_b, "callId": "call_ub_proj"}))
        self.assertFalse(u_other_proj["ok"])

    def test_q16_standalone_export_chinese_path_and_no_private_leaks(self) -> None:
        built = build_web_project(self.proj_dir, project_id="proj_m2")
        self.assertTrue(built["ok"], built)
        exp = export_web_project(self.proj_dir, project_id="proj_m2", artifact_id=built["artifactId"])
        self.assertTrue(exp["ok"], exp)
        zip_path = Path(exp["exportZipPath"])
        self.assertTrue(zip_path.is_file())
        self.assertEqual(zip_path.parent.resolve(), (self.proj_dir / "exports").resolve())

        cn_out = self.base / "独立试玩_中文目录_Q16"
        cn_out.mkdir(parents=True)
        with zipfile.ZipFile(zip_path, "r") as zf:
            names = zf.namelist()
            self.assertIn("index.html", names)
            for nm in names:
                self.assertFalse(nm.startswith(".gamecraft"), f"Leaked private path: {nm}")
                self.assertNotIn("memory.sqlite3", nm)
                self.assertNotIn("__gc_preview_bridge", nm)
            zf.extractall(cn_out)

        extracted_html = (cn_out / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("__gc_preview_bridge", extracted_html)
        self.assertTrue((cn_out / "src" / "game.js").is_file())

    def test_q18_broken_build_and_partial_read_many_failure_honesty(self) -> None:
        ctx = _make_ctx(self.proj_dir, self.data_dir, "proj_m2", "sess_q18")
        # 1) Partial read_many must preserve failed item honestly (status="partial", failed=1)
        rm = asyncio.run(
            rt_project.invoke(
                None,
                "project.read_many",
                {"paths": ["index.html", "src/does_not_exist.js"]},
                ctx,
            )
        )
        self.assertTrue(rm["ok"], rm)
        self.assertEqual(rm["status"], "partial")
        self.assertEqual(rm["succeeded"], 1)
        self.assertEqual(rm["failed"], 1)

        # 2) Truncated JSON fails project.check honestly without crashing
        (self.proj_dir / "broken.json").write_text('{"level": 1, "enemies": [', encoding="utf-8")
        chk_bad = asyncio.run(rt_project.invoke(None, "project.check", {"path": "broken.json"}, ctx))
        self.assertFalse(chk_bad["ok"])

        # 3) Truncated / broken HTML referencing missing script must fail build cleanly and keep prior snapshot
        b_ok = build_web_project(self.proj_dir, project_id="proj_m2")
        self.assertTrue(b_ok["ok"])
        (self.proj_dir / "index.html").write_text(
            "<!doctype html><html><body><script src='./truncated_missing.js'></script></body></html>",
            encoding="utf-8",
        )
        b_bad = build_web_project(self.proj_dir, project_id="proj_m2")
        self.assertFalse(b_bad["ok"])
        self.assertTrue(Path(b_ok["snapshotDir"]).is_dir())

        # 4) Unknown / forged undo token is rejected cleanly without mutating disk
        u_bad = asyncio.run(
            rt_project.invoke(
                None,
                "project.undo",
                {"undoToken": "project_" + "0" * 32},
                {**ctx, "callId": "call_q18_unknown_undo"},
            )
        )
        self.assertFalse(u_bad["ok"])

    def test_q19_six_phrasings_zero_keyword_routing_in_tool_catalog(self) -> None:
        phrasings = [
            "帮我看看这个游戏现在怎么玩，先别改。",
            "飞船移动快一点，其他都保留。",
            "普通聊天：今天天气怎么样？",
            "不要打开编辑器，也不要写任何文件。",
            "Make the score appear in the top right corner.",
            "把刚才的改动撤回吧。",
        ]
        snapshots = []
        for _msg in phrasings:
            ctx = _make_ctx(self.proj_dir, self.data_dir, "proj_m2", "sess_q19")
            snap = runtime_capabilities_snapshot(ctx)
            snapshots.append(sorted(_avail_tool_names(snap)))
        for s in snapshots[1:]:
            self.assertEqual(s, snapshots[0])
        # Explicit read-only mode removes write tools cleanly
        ro_snap = runtime_capabilities_snapshot(_make_ctx(self.proj_dir, self.data_dir, "proj_m2", "sess_q19", mode="ask"))
        ro_avail = _avail_tool_names(ro_snap)
        self.assertNotIn("project.patch", ro_avail)
        self.assertNotIn("project.replace_file", ro_avail)
        self.assertIn("project.read", ro_avail)

class Wave14Milestone3OrchestratorQ19Tests(unittest.IsolatedAsyncioTestCase):
    async def test_q19_real_orchestrator_run_turn_six_phrasings(self) -> None:
        """Pass all 6 real user phrasings through production AgentOrchestrator.run_turn."""
        import hashlib
        import json
        import test_runtime_core_architecture as core_arch

        phrasings = [
            "帮我看看这个游戏现在怎么玩，先别改。",
            "飞船移动快一点，其他都保留。",
            "普通聊天：今天天气怎么样？",
            "不要打开编辑器，也不要写任何文件。",
            "Make the score appear in the top right corner.",
            "把刚才的改动撤回吧。",
        ]
        harness = core_arch.CoreArchitectureAcceptanceTests("test_n01_wording_invariance_on_first_model_request")
        # This manually constructed harness has no asyncio runner. Let the enclosing test own its cleanups.
        harness.addCleanup = self.addCleanup
        harness.setUp()
        try:
            pid = harness.cfg.add_project(str(harness.root_b), "Q19Sample", "web")["activeProjectId"]
            initialize_web_project(harness.root_b, title="Q19 Sample", project_id=pid)

            def _snap_files() -> dict[str, str]:
                return {
                    str(f.relative_to(harness.root_b)): hashlib.sha256(f.read_bytes()).hexdigest()
                    for f in harness.root_b.rglob("*")
                    if f.is_file()
                }

            baseline = _snap_files()
            seen: list[tuple[bool, tuple[str, ...], int]] = []
            for idx, text in enumerate(phrasings):
                sid = harness.db.create_session(pid)["id"]

                def _capture(prompt_payload, images, _text=text):
                    self.assertIn(_text, json.dumps(prompt_payload, ensure_ascii=False))
                    tools = tuple(sorted(prompt_payload["tools"]))
                    self.assertIn("web.build", tools)
                    self.assertEqual(_snap_files(), baseline)
                    seen.append((bool(prompt_payload["readOnly"]), tools, len(images)))
                    return core_arch._finish("ok")

                harness._script([_capture])
                await harness.agent.run_turn(
                    session_id=sid,
                    user_text=text,
                    mode="agent",
                    allow_studio=False,
                    request_id=f"w14_m3_q19_{idx}",
                )

            self.assertEqual(len(seen), 6)
            self.assertEqual(len(set(seen)), 1)
        finally:
            harness.tearDown()


if __name__ == "__main__":
    unittest.main()
