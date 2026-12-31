"""Tests for workspace ZIP archive tools, clarify/propose warm-pool reuse, and OAuth-stable credentials."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from gas.agent import models
from gas.agent.runtime import archive_tools, authz, planner_pool, tools, turn_transport as tt
from gas.agent.runtime.providers import Binding
from test_r5_r7_main_chain_runtime import _make_agent


class _GbkZipInfo(zipfile.ZipInfo):
    """ZipInfo subclass that writes raw GBK bytes with UTF-8 flag bit 0x800 cleared (Windows Explorer style)."""

    def __init__(self, unicode_name: str):
        super().__init__(unicode_name)
        self._gbk_bytes = unicode_name.encode("gbk")

    def _encodeFilenameFlags(self):
        return self._gbk_bytes, self.flag_bits & ~0x800


def _make_gbk_zip(dst: Path) -> None:
    """Create a ZIP containing UTF-8 text, GBK-encoded Chinese filename (no UTF-8 flag), and unsafe entries."""
    with zipfile.ZipFile(dst, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("readme.md", "# 潮汐印刷所\n设计文档正文".encode("utf-8"))
        # Simulate Windows Explorer GBK zip entry without flag bit 0x800
        gbk_info = _GbkZipInfo("设计/主策划.txt")
        zf.writestr(gbk_info, "章节一：潮汐与活字印刷".encode("gb18030"))
        # Unsafe traversal entry
        zf.writestr("../escape.txt", b"should never escape")
        # Unsafe symlink entry
        sym = zipfile.ZipInfo("link_secret")
        sym.external_attr = (0o120777 << 16)
        zf.writestr(sym, b"/etc/passwd")


class ArchiveToolsTests(unittest.IsolatedAsyncioTestCase):
    async def test_inspect_lists_gbk_entries_previews_text_and_filters_unsafe(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            att = root / "attachments"
            att.mkdir()
            zip_file = att / "潮汐印刷所-设计全包.zip"
            _make_gbk_zip(zip_file)

            ctx = {
                "projectId": "p1",
                "sessionId": "s1",
                "projectRoot": str(root),
                "mode": "ask",
                "engineKind": "web",
                "context_ok": lambda: True,
            }
            # Read-only mode permits archive.inspect, denies archive.extract
            self.assertTrue(authz.authorize_operation(ctx, "archive.inspect", {"path": "attachments/潮汐印刷所-设计全包.zip"})["allowed"])
            self.assertFalse(authz.authorize_operation(ctx, "archive.extract", {"path": "attachments/潮汐印刷所-设计全包.zip"})["allowed"])

            res = await archive_tools.invoke(
                None,
                "archive.inspect",
                {"path": "attachments/潮汐印刷所-设计全包.zip", "previewFile": "设计/主策划.txt"},
                ctx,
            )
            self.assertTrue(res["ok"])
            self.assertFalse(res["mutated"])
            data = res["data"]
            paths = [e["path"] for e in data["entries"]]
            self.assertIn("readme.md", paths)
            self.assertIn("设计/主策划.txt", paths)
            self.assertNotIn("../escape.txt", paths)
            self.assertNotIn("link_secret", paths)
            self.assertEqual(data["skippedUnsafeEntries"], 2)
            self.assertIn("潮汐与活字印刷", data["preview"]["content"])

            # Path escape rejected
            bad = await archive_tools.invoke(None, "archive.inspect", {"path": "../outside.zip"}, ctx)
            self.assertFalse(bad["ok"])
            self.assertEqual(bad["errorCode"], "PATH_OUT_OF_SCOPE")

    async def test_extract_safe_default_dir_blocks_zip_slip_symlinks_and_respects_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            att = root / "attachments"
            att.mkdir()
            zip_file = att / "设计包.zip"
            _make_gbk_zip(zip_file)

            ctx = {
                "projectId": "p1",
                "sessionId": "s1",
                "projectRoot": str(root),
                "mode": "agent",
                "engineKind": "web",
                "context_ok": lambda: True,
            }
            # Verify discoverable in catalog
            names = {e["name"] for e in tools.catalog(ctx, include_unavailable=False)}
            self.assertIn("archive.inspect", names)
            self.assertIn("archive.extract", names)

            res = await archive_tools.invoke(None, "archive.extract", {"path": "attachments/设计包.zip"}, ctx)
            self.assertTrue(res["ok"])
            self.assertTrue(res["mutated"])
            self.assertTrue(res["verified"])
            data = res["data"]
            self.assertEqual(data["destDir"], "attachments/设计包")
            self.assertEqual(data["extractedCount"], 2)
            self.assertEqual(data["skippedUnsafeCount"], 2)
            self.assertTrue((root / "attachments/设计包/readme.md").is_file())
            self.assertTrue((root / "attachments/设计包/设计/主策划.txt").is_file())
            self.assertFalse((root / "attachments/escape.txt").exists())
            self.assertFalse((root / "escape.txt").exists())
            self.assertFalse((root / "attachments/设计包/link_secret").exists())

            # Modify extracted file, extract again with overwrite=False -> skipped existing
            (root / "attachments/设计包/readme.md").write_text("custom edit", encoding="utf-8")
            res2 = await archive_tools.invoke(
                None, "archive.extract", {"path": "attachments/设计包.zip", "overwrite": False}, ctx
            )
            self.assertTrue(res2["ok"])
            self.assertEqual(res2["data"]["extractedCount"], 0)
            self.assertEqual(res2["data"]["skippedExistingCount"], 2)
            self.assertEqual((root / "attachments/设计包/readme.md").read_text(encoding="utf-8"), "custom edit")

            # Enforce maxFiles cap
            res_cap = await archive_tools.invoke(
                None, "archive.extract", {"path": "attachments/设计包.zip", "destDir": "attachments/cap", "maxFiles": 1}, ctx
            )
            self.assertFalse(res_cap["ok"])
            self.assertEqual(res_cap["errorCode"], "ARCHIVE_LIMIT_EXCEEDED")


_WARM_Q_CHILD = r"""
import json, sys
turn = 0
for line in sys.stdin:
    turn += 1
    msg = json.loads(line)["message"]["content"]
    print(json.dumps({"event": "step_update", "step_update": {"step_type": "user_input"}}), flush=True)
    if turn == 1:
        reply = {
            "kind": "propose",
            "message": "请选择方案",
            "questionCard": {
                "question": "先推进哪条路径？",
                "options": [
                    {"label": "1A 直接解包构建", "description": "立即解包并生成原型", "recommended": True},
                    {"label": "1B 先看文档大纲", "description": "仅预览策划文档"},
                ],
            },
        }
    else:
        reply = {
            "kind": "finish",
            "outcome": "answer",
            "message": "收到选择，已按同进程续接：" + ("reused" if "新一轮用户指令" in msg else "fresh"),
        }
    usage = {"input_tokens": 1000 * turn, "output_tokens": 50 * turn, "total_tokens": 1050 * turn}
    print(json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "usage": {"input_tokens": 1000, "output_tokens": 50, "total_tokens": 1050}}}), flush=True)
    print(json.dumps({"event": "result", "result": {"status": "SUCCESS", "conversation_id": "cid-warm-q", "usage": usage, "response": json.dumps(reply, ensure_ascii=False)}}), flush=True)
"""


class WarmPoolClarifyAndCredentialsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncTearDown(self) -> None:
        await planner_pool.shutdown()

    async def test_propose_waiting_user_parks_warm_and_reuses_on_silent_choice(self) -> None:
        procs = []
        create = asyncio.create_subprocess_exec

        async def spawn(*cmd, **kw):
            proc = await create(sys.executable, "-u", "-c", _WARM_Q_CHILD, **kw)
            procs.append(proc)
            return proc

        with tempfile.TemporaryDirectory() as td:
            agent, _cfg, db, _pid, _pid_b, sid, _sid_b, _root, _root_b = _make_agent(
                Path(td), provider="cli_agy", model="gemini-4-neon"
            )
            with patch.dict(os.environ, {"GAMECRAFT_WARM_CLI_POOL": "1"}), \
                 patch.object(tt, "_credentials", return_value=("stable",)), \
                 patch.object(models, "find_agy_bin", return_value=sys.executable), \
                 patch.object(models, "_agy_profile_supported", return_value=True), \
                 patch.object(asyncio, "create_subprocess_exec", spawn):
                out1 = await agent.run_turn(
                    session_id=sid,
                    user_text="帮我规划这个项目",
                    mode="agent",
                    allow_studio=False,
                )
                self.assertEqual(out1["status"], "waiting_user")
                self.assertIsInstance(out1.get("questionCard"), dict)
                self.assertEqual(len(procs), 1)
                self.assertIsNone(procs[0].returncode)
                self.assertEqual(len(planner_pool._idle), 1)

                out2 = await agent.run_turn(
                    session_id=sid,
                    user_text="1A 直接解包构建",
                    mode="agent",
                    allow_studio=False,
                    hide_user_message=True,
                )
                self.assertEqual(out2["status"], "answered")
                self.assertEqual(len(procs), 1)
                self.assertIn("reused", out2["reply"])
                tstats = (out2.get("workflow") or {}).get("metrics", {}).get("transportStats") or {}
                self.assertTrue(tstats.get("warmPoolHit"))
                self.assertTrue(tstats.get("crossTurnReused"))
                msgs = db.list_messages(sid, limit=10)
                hidden_user = [m for m in msgs if m["role"] == "user" and (m.get("meta") or {}).get("hiddenInChat")]
                self.assertEqual(len(hidden_user), 1)
                self.assertEqual(hidden_user[0]["content"], "1A 直接解包构建")

    def test_cli_agy_credentials_ignore_access_token_refresh_and_codex_writes_but_detect_account_change(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            fake_home = Path(td)
            codex_dir = fake_home / ".codex"
            agy_dir = fake_home / ".gemini" / "antigravity-cli"
            codex_dir.mkdir(parents=True)
            agy_dir.mkdir(parents=True)

            codex_auth = codex_dir / "auth.json"
            codex_auth.write_text('{"a": 1}', encoding="utf-8")
            agy_settings = agy_dir / "settings.json"
            agy_settings.write_text('{"theme": "dark"}', encoding="utf-8")
            agy_token = agy_dir / "antigravity-oauth-token"
            agy_token.write_text(
                json.dumps({
                    "auth_method": "oauth",
                    "id_token_email": "alice@example.com",
                    "writer_id": "writer-1",
                    "token": {"access_token": "tok-1", "expiry": "2026-12-31T13:00:00Z", "token_type": "Bearer"},
                }),
                encoding="utf-8",
            )

            with patch.object(Path, "home", return_value=fake_home), patch.dict(os.environ, {"CODEX_HOME": str(codex_dir)}):
                s1 = tt._credentials_for("cli_agy")
                # Routine OAuth access_token + expiry + writer_id refresh changes size & mtime
                time.sleep(0.02)
                agy_token.write_text(
                    json.dumps({
                        "auth_method": "oauth",
                        "id_token_email": "alice@example.com",
                        "writer_id": "writer-2-longer",
                        "token": {"access_token": "tok-2-refreshed-longer-payload", "expiry": "2026-12-31T14:00:00Z", "token_type": "Bearer"},
                    }),
                    encoding="utf-8",
                )
                # Unrelated Codex auth mutation must not affect cli_agy
                codex_auth.write_text('{"a": 2, "extra": true}', encoding="utf-8")
                s2 = tt._credentials_for("cli_agy")
                self.assertEqual(s1, s2)

                # Account switch MUST invalidate immediately
                agy_token.write_text(
                    json.dumps({
                        "auth_method": "oauth",
                        "id_token_email": "bob@example.com",
                        "writer_id": "writer-3",
                        "token": {"access_token": "tok-3", "token_type": "Bearer"},
                    }),
                    encoding="utf-8",
                )
                s3 = tt._credentials_for("cli_agy")
                self.assertNotEqual(s1, s3)

                # Settings change MUST invalidate immediately
                time.sleep(0.02)
                agy_settings.write_text('{"theme": "light", "extra": 1}', encoding="utf-8")
                s4 = tt._credentials_for("cli_agy")
                self.assertNotEqual(s3, s4)

                # Sign-out (token file removed) MUST invalidate immediately
                agy_token.unlink()
                s5 = tt._credentials_for("cli_agy")
                self.assertNotEqual(s4, s5)

    async def test_mid_turn_context_limit_reset_preserves_pool_key_unless_revoked(self) -> None:
        binding = Binding("cli_agy", "gemini-4-neon", "high")
        with patch.dict(os.environ, {"GAMECRAFT_WARM_CLI_POOL": "1"}), \
             patch.object(tt, "_credentials", return_value=("stable",)):
            tr = tt.TurnTransport("p_ctx", "s_ctx")
            tr.pool_options = dict(
                project_binding="root", mode="agent", read_only=False, preview_only=False,
                compaction_epoch="0", undo_epoch="0", boundary="b", history="h", owner="o", valid=None,
            )
            prompt = json.dumps({"tools": {"project.list": "list"}, "results": []})
            await tr.prepare("sys", prompt, binding)
            self.assertIsNotNone(tr.pool_key)

            # Simulate live process hitting context_limit mid-turn
            proc = await asyncio.create_subprocess_exec(sys.executable, "-c", "import sys;sys.stdin.read()", stdin=-1)
            tr.process = proc
            tr.accumulated = 400_000
            await tr.prepare("sys", prompt, binding)
            self.assertEqual(tr.stats["plannerResets"].get("context_limit"), 1)
            # Active lease was NOT revoked -> pool_key refreshed so respawned process can park at turn end
            self.assertIsNotNone(tr.pool_key)

            # If pool invalidates active lease, subsequent reset must NOT restore pool_key
            await planner_pool.invalidate(session_id="s_ctx")
            self.assertIsNone(tr.pool_key)
            proc2 = await asyncio.create_subprocess_exec(sys.executable, "-c", "import sys;sys.stdin.read()", stdin=-1)
            tr.process = proc2
            tr.accumulated = 400_000
            await tr.prepare("sys", prompt, binding)
            self.assertIsNone(tr.pool_key)
            await planner_pool.release(tr, False)


if __name__ == "__main__":
    unittest.main()
