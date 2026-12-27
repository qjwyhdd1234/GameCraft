from __future__ import annotations

import asyncio
import json
import os
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from gas.agent import models as mdl
from gas.agent.orchestrator import AgentOrchestrator
from gas.agent.runtime import project as proj_mod
from gas.config import ConfigStore
from gas.db import StudioDB


def _ctx(root: Path, data: Path, *, call_id: str = "call_1", run_id: str = "run_1") -> dict:
    return {
        "root": root,
        "dataDir": data,
        "projectId": "p1",
        "sessionId": "s1",
        "runId": run_id,
        "callId": call_id,
        "mode": "agent",
        "context_ok": lambda: True,
    }


class TestRuntimeProjectWinCompat(unittest.TestCase):
    def test_use_posix_dirfd_detection(self) -> None:
        if os.name != "nt":
            self.assertTrue(proj_mod._use_posix_dirfd())
        with patch.object(proj_mod.os, "name", "nt"):
            self.assertFalse(proj_mod._use_posix_dirfd())
        with patch.object(proj_mod, "_fcntl", None):
            self.assertFalse(proj_mod._use_posix_dirfd())

    def test_win_fallback_full_lifecycle_and_conflicts(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td).resolve()
            root = td_p / "proj"
            (root / "src").mkdir(parents=True)
            data = td_p / "data"
            data.mkdir()

            with patch.object(proj_mod, "_use_posix_dirfd", return_value=False):
                # 1. Create
                c_res = asyncio.run(
                    proj_mod.invoke(
                        None,
                        "project.create",
                        {"path": "src/demo.lua", "content": "local x = 1\nreturn x\n"},
                        _ctx(root, data, call_id="c1"),
                    )
                )
                self.assertTrue(c_res["ok"], c_res)
                self.assertTrue(c_res["verified"])
                self.assertTrue(c_res["mutated"])
                tok_create = c_res["undoToken"]
                self.assertTrue((root / "src/demo.lua").is_file())

                # 2. Idempotent replay (same callId + args)
                replay = asyncio.run(
                    proj_mod.invoke(
                        None,
                        "project.create",
                        {"path": "src/demo.lua", "content": "local x = 1\nreturn x\n"},
                        _ctx(root, data, call_id="c1"),
                    )
                )
                self.assertTrue(replay["ok"], replay)
                self.assertTrue(replay.get("replayed"))

                # 3. Call ID reused with different args must be rejected
                conflict_id = asyncio.run(
                    proj_mod.invoke(
                        None,
                        "project.create",
                        {"path": "src/demo.lua", "content": "local x = 2\n"},
                        _ctx(root, data, call_id="c1"),
                    )
                )
                self.assertFalse(conflict_id["ok"])

                # 4. List + Read + Check (also simulate Windows DirEntry.stat() returning st_nlink=0)
                orig_scandir = proj_mod.os.scandir

                def _fake_scandir(target):
                    ctx = orig_scandir(target)

                    class _WrapEntry:
                        def __init__(self, e):
                            self._e = e
                            self.name = e.name
                            self.path = e.path

                        def stat(self, *, follow_symlinks=True):
                            st = self._e.stat(follow_symlinks=follow_symlinks)
                            return types.SimpleNamespace(
                                st_mode=st.st_mode,
                                st_nlink=0,
                                st_size=st.st_size,
                            )

                    class _WrapCtx:
                        def __enter__(self_inner):
                            it = ctx.__enter__()
                            return (_WrapEntry(e) for e in it)

                        def __exit__(self_inner, *exc):
                            return ctx.__exit__(*exc)

                    return _WrapCtx()

                with patch.object(proj_mod.os, "scandir", side_effect=_fake_scandir):
                    l_res = asyncio.run(proj_mod.invoke(None, "project.list", {"path": "src"}, _ctx(root, data)))
                self.assertTrue(l_res["ok"], l_res)
                self.assertEqual(l_res["entries"], [{"path": "src/demo.lua", "type": "file"}])

                r_res = asyncio.run(proj_mod.invoke(None, "project.read", {"path": "src/demo.lua"}, _ctx(root, data)))
                self.assertTrue(r_res["ok"], r_res)
                self.assertEqual(r_res["content"], "local x = 1\nreturn x\n")
                ver1 = r_res["version"]

                chk_res = asyncio.run(
                    proj_mod.invoke(None, "project.check", {"path": "src/demo.lua", "version": ver1}, _ctx(root, data))
                )
                self.assertTrue(chk_res["ok"], chk_res)

                # 5. Stale version patch rejected
                stale = asyncio.run(
                    proj_mod.invoke(
                        None,
                        "project.patch",
                        {"path": "src/demo.lua", "baseVersion": "stale_ver", "oldText": "1", "newText": "2"},
                        _ctx(root, data, call_id="p_stale"),
                    )
                )
                self.assertFalse(stale["ok"])
                self.assertIn("Version conflict", stale["summary"])

                # 6. Valid patch
                p_res = asyncio.run(
                    proj_mod.invoke(
                        None,
                        "project.patch",
                        {"path": "src/demo.lua", "baseVersion": ver1, "oldText": "local x = 1", "newText": "local x = 42"},
                        _ctx(root, data, call_id="p1"),
                    )
                )
                self.assertTrue(p_res["ok"], p_res)
                self.assertTrue(p_res["mutated"])
                tok_patch = p_res["undoToken"]
                self.assertEqual((root / "src/demo.lua").read_text(encoding="utf-8"), "local x = 42\nreturn x\n")

                # 7. Undo patch restores v1
                u_patch = asyncio.run(
                    proj_mod.invoke(None, "project.undo", {"undoToken": tok_patch}, _ctx(root, data, call_id="u1"))
                )
                self.assertTrue(u_patch["ok"], u_patch)
                self.assertEqual((root / "src/demo.lua").read_text(encoding="utf-8"), "local x = 1\nreturn x\n")

                # 8. Undo create archives & removes file
                u_create = asyncio.run(
                    proj_mod.invoke(None, "project.undo", {"undoToken": tok_create}, _ctx(root, data, call_id="u2"))
                )
                self.assertTrue(u_create["ok"], u_create)
                self.assertFalse((root / "src/demo.lua").exists())

                # 9. External modification conflict blocks undo
                c2 = asyncio.run(
                    proj_mod.invoke(
                        None,
                        "project.create",
                        {"path": "src/ext.lua", "content": "return 1\n"},
                        _ctx(root, data, call_id="c2"),
                    )
                )
                self.assertTrue(c2["ok"], c2)
                (root / "src/ext.lua").write_text("return 999\n", encoding="utf-8")
                u_conflict = asyncio.run(
                    proj_mod.invoke(None, "project.undo", {"undoToken": c2["undoToken"]}, _ctx(root, data, call_id="u3"))
                )
                self.assertFalse(u_conflict["ok"])
                self.assertEqual(u_conflict["status"], "conflict")
                self.assertEqual(u_conflict["errorCode"], "UNDO_CONFLICT")
                self.assertIs(u_conflict["mutated"], False)
                self.assertIs(u_conflict["verified"], False)
                self.assertTrue(u_conflict["summary"].strip())
                self.assertEqual((root / "src/ext.lua").read_text(encoding="utf-8"), "return 999\n")

    def test_win_fallback_security_guards(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td).resolve()
            root = td_p / "proj"
            root.mkdir()
            outside = td_p / "outside.lua"
            outside.write_text("-- outside\n", encoding="utf-8")
            outside_dir = td_p / "outside_dir"
            outside_dir.mkdir()
            (outside_dir / "leak.lua").write_text("-- leak\n", encoding="utf-8")
            data = td_p / "data"
            data.mkdir()

            if hasattr(os, "symlink"):
                (root / "link.lua").symlink_to(outside)
                (root / "linkdir").symlink_to(outside_dir)

            with patch.object(proj_mod, "_use_posix_dirfd", return_value=False):
                # Traversal, backslash, drive letter, dotfiles, Windows reserved names, trailing dot
                for bad in [
                    "../outside.lua",
                    "src\\a.lua",
                    "C:a.lua",
                    ".env",
                    "CON.txt",
                    "nul.lua",
                    "COM1",
                    "foo.lua.",
                ]:
                    res = asyncio.run(proj_mod.invoke(None, "project.read", {"path": bad}, _ctx(root, data)))
                    self.assertFalse(res["ok"], f"Expected rejection for {bad!r}: {res}")

                if hasattr(os, "symlink"):
                    l_res = asyncio.run(proj_mod.invoke(None, "project.list", {"path": "."}, _ctx(root, data)))
                    self.assertTrue(l_res["ok"], l_res)
                    self.assertEqual(l_res["entries"], [])

                    r_sym = asyncio.run(proj_mod.invoke(None, "project.read", {"path": "link.lua"}, _ctx(root, data)))
                    self.assertFalse(r_sym["ok"], r_sym)
                    self.assertIn("Symlink", r_sym["summary"])

                    r_dir = asyncio.run(proj_mod.invoke(None, "project.read", {"path": "linkdir/leak.lua"}, _ctx(root, data)))
                    self.assertFalse(r_dir["ok"], r_dir)
                    self.assertIn("Symlink", r_dir["summary"])

                    c_sym = asyncio.run(
                        proj_mod.invoke(
                            None,
                            "project.create",
                            {"path": "link.lua", "content": "x = 1\n"},
                            _ctx(root, data, call_id="c_sym"),
                        )
                    )
                    self.assertFalse(c_sym["ok"], c_sym)

                # Simulated NTFS FILE_ATTRIBUTE_REPARSE_POINT (0x0400) junction
                real_file = root / "reparse.lua"
                real_file.write_text("-- ok\n", encoding="utf-8")
                orig_lstat = proj_mod.os.lstat

                def _fake_lstat(p):
                    st = orig_lstat(p)
                    if Path(p) == real_file:
                        return types.SimpleNamespace(
                            st_mode=st.st_mode,
                            st_file_attributes=0x0400,
                            st_reparse_tag=0,
                        )
                    return st

                with patch.object(proj_mod.os, "lstat", side_effect=_fake_lstat):
                    self.assertTrue(proj_mod._is_reparse_or_link(real_file))

                # Data dir overlapping project root must be denied
                same = asyncio.run(proj_mod.invoke(None, "project.list", {"path": "."}, _ctx(root, root)))
                self.assertFalse(same["ok"], same)
                self.assertIn("Private runtime data", same["summary"])

                # Permissive 0o777 .project-ops (as seen on Windows NTFS) still works in Windows fallback mode
                ops_dir = data / ".project-ops"
                ops_dir.mkdir(exist_ok=True)
                os.chmod(ops_dir, 0o777)
                ok_win = asyncio.run(
                    proj_mod.invoke(
                        None,
                        "project.create",
                        {"path": "ntfs.lua", "content": "return true\n"},
                        _ctx(root, data, call_id="c_ntfs"),
                    )
                )
                self.assertTrue(ok_win["ok"], ok_win)

            # On POSIX, strict 0o077 permission check stays intact
            if os.name != "nt":
                bad_posix = asyncio.run(
                    proj_mod.invoke(
                        None,
                        "project.create",
                        {"path": "posix_reject.lua", "content": "return true\n"},
                        _ctx(root, data, call_id="c_posix"),
                    )
                )
                self.assertFalse(bad_posix["ok"], bad_posix)
                self.assertIn("private", bad_posix["summary"].lower())

    def test_r2_2_and_wave2_scenarios_under_win_fallback(self) -> None:
        with patch.object(proj_mod, "_use_posix_dirfd", return_value=False):
            # 1. Normal create + undo (mirrors test_r2_2_gate_429_resilience.test_gate_normal_success_unchanged)
            with tempfile.TemporaryDirectory() as td:
                td_p = Path(td).resolve()
                proj = td_p / "proj"
                (proj / "src").mkdir(parents=True)
                data_dir = td_p / "data"
                data_dir.mkdir()
                cfg = ConfigStore(data_dir / "config.json")
                cfg.save(
                    {
                        "activeProjectId": "p1",
                        "projects": [{"id": "p1", "name": "P1", "root": str(proj), "kind": "roblox"}],
                        "engine": {"provider": "gemini_api", "geminiApiKeys": ["k"], "model": "gemini-3-flash-preview", "geminiModel": "gemini-3-flash-preview"},
                        "ui": {"theme": "dark", "splitRatio": 0.34},
                    }
                )
                db = StudioDB(data_dir / "studio.db")
                sess = db.create_session("p1", "normal-win")
                orch = AgentOrchestrator(cfg, db, MagicMock())
                decision = {"kind": "call", "tool": "project.create", "args": {"path": "src/ok.lua", "content": "return true\n"}, "final": True}
                with patch.object(
                    mdl.GeminiAPIAdapter,
                    "generate",
                    new=AsyncMock(return_value={"candidates": [{"content": {"role": "model", "parts": [{"text": json.dumps(decision)}]}}]}),
                ):
                    res = asyncio.run(
                        orch.run_turn(
                            session_id=sess["id"],
                            user_text="在项目里创建文件 src/ok.lua",
                            request_id="req_win_ok",
                            allow_studio=False,
                        )
                    )
                self.assertTrue(res["ok"], res)
                self.assertEqual(res["status"], "completed")
                self.assertTrue((proj / "src/ok.lua").is_file())
                undone = asyncio.run(orch.undo_turn("p1", sess["id"], res["runId"]))
                self.assertTrue(undone["ok"], undone)
                self.assertFalse((proj / "src/ok.lua").exists())

            # 2. 429 after write preserves partial receipt (mirrors test_gate_rework_429_preserves_applied_reply_and_tool_events)
            with tempfile.TemporaryDirectory() as td:
                td_p = Path(td).resolve()
                proj = td_p / "proj"
                (proj / "src").mkdir(parents=True)
                data_dir = td_p / "data"
                data_dir.mkdir()
                cfg = ConfigStore(data_dir / "config.json")
                cfg.save(
                    {
                        "activeProjectId": "p1",
                        "projects": [{"id": "p1", "name": "P1", "root": str(proj), "kind": "roblox"}],
                        "engine": {"provider": "gemini_api", "geminiApiKeys": ["k"], "model": "gemini-3-flash-preview", "geminiModel": "gemini-3-flash-preview"},
                        "ui": {"theme": "dark", "splitRatio": 0.34},
                    }
                )
                db = StudioDB(data_dir / "studio.db")
                sess = db.create_session("p1", "429-win")
                orch = AgentOrchestrator(cfg, db, MagicMock())
                calls = {"n": 0}

                async def _gen(**_kw):
                    calls["n"] += 1
                    if calls["n"] == 1:
                        decision = {"kind": "call", "tool": "project.create", "args": {"path": "src/note.lua", "content": "-- applied\n"}}
                        return {"candidates": [{"content": {"role": "model", "parts": [{"text": json.dumps(decision)}]}}]}
                    raise RuntimeError("HTTP 429: generate_content_free_tier_requests")

                with patch.object(mdl.GeminiAPIAdapter, "generate", new=AsyncMock(side_effect=_gen)):
                    res = asyncio.run(
                        orch.run_turn(
                            session_id=sess["id"],
                            user_text="在项目里创建文件 src/note.lua",
                            request_id="req_win_429",
                            allow_studio=False,
                        )
                    )
                self.assertEqual(res["status"], "partial", res)
                self.assertTrue(res["mutated"])
                self.assertTrue((proj / "src/note.lua").is_file())

            # 3. Read -> Patch -> Read coherence (mirrors test_wave2_runtime.test_p1_07_ro_cache_scope_and_mid_batch_invalidation)
            with tempfile.TemporaryDirectory() as td:
                td_p = Path(td).resolve()
                proj_a = td_p / "pA"
                proj_a.mkdir()
                (proj_a / "a.lua").write_text("v1", encoding="utf-8")
                data_dir = td_p / "data"
                data_dir.mkdir()
                cfg = ConfigStore(data_dir / "config.json")
                cfg.save(
                    {
                        "activeProjectId": "pA",
                        "projects": [{"id": "pA", "name": "PA", "root": str(proj_a), "kind": "roblox"}],
                        "engine": {"provider": "openai_compat", "openaiApiKey": "k", "model": "gpt-4.1", "openaiModel": "gpt-4.1"},
                        "ui": {"theme": "dark", "splitRatio": 0.34},
                    }
                )
                db = StudioDB(data_dir / "studio.db")
                sess_a = db.create_session("pA", "win-coherence")
                agent = AgentOrchestrator(cfg, db, None)  # type: ignore[arg-type]
                seen_reads: list[str] = []
                step = {"n": 0}
                read_ver = {"v": ""}

                async def _fake_chat(self_adapter, *, messages, tools=None, timeout=240.0, max_429_retries=0):
                    step["n"] += 1
                    payload = json.loads(messages[-1]["content"])
                    if payload.get("results"):
                        last = payload["results"][-1]
                        if last.get("tool") == "project.read":
                            seen_reads.append(str(last.get("content", "")))
                            read_ver["v"] = str(last.get("version", ""))
                    if step["n"] == 1:
                        d = {"kind": "observe", "tool": "project.read", "args": {"path": "a.lua"}}
                    elif step["n"] == 2:
                        d = {"kind": "call", "tool": "project.patch", "args": {"path": "a.lua", "baseVersion": read_ver["v"], "oldText": "v1", "newText": "v2"}}
                    elif step["n"] == 3:
                        d = {"kind": "observe", "tool": "project.read", "args": {"path": "a.lua"}}
                    else:
                        d = {"kind": "finish", "message": "updated"}
                    return {"model": self_adapter.model, "choices": [{"message": {"content": json.dumps(d)}}]}

                with patch.object(mdl.OpenAICompatAdapter, "chat", new=_fake_chat):
                    res = asyncio.run(
                        agent.run_turn(
                            session_id=sess_a["id"],
                            user_text="读取并修改脚本文件 a.lua，把 v1 改成 v2",
                            request_id="req_win_coherence",
                            allow_studio=False,
                        )
                    )
                self.assertTrue(res["ok"], res)
                self.assertEqual(seen_reads, ["v1", "v2"])


if __name__ == "__main__":
    unittest.main()
