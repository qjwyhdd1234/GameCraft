"""Batch A unit tests: capability registry, explicit worker auth, mixed undo, skill pagination, codex flags."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from gas.agent import knowledge, models
from gas.agent.runtime import authz, delivery, tools as rtools
from gas.agent.workers import WorkerManager
from gas.config import ConfigStore
from gas.db import StudioDB


class _FakeJournal:
    def __init__(self, writes: list[dict], unknown: list[dict] | None = None) -> None:
        self._writes = writes
        self._unknown = unknown or []

    def operations(self, rid: str) -> list[dict]:
        return list(self._writes) + list(self._unknown)

    def finish(self, rid: str, status: str, result: dict) -> None:
        self.last_finish = (rid, status, result)


class BatchACapabilitiesAndIsolationTests(unittest.TestCase):
    # -- P1-01: Unified capability registry & tools.describe --
    def test_p1_01_registry_matches_catalog_and_no_unregistered_reads(self) -> None:
        all_registered = {
            item["name"]
            for item in rtools.catalog(
                {"mode": "agent", "previewOnly": False, "worker": False, "allowStudio": True, "studioId": "studio-1"},
                include_unavailable=True,
            )
        }
        self.assertTrue(rtools.READS <= all_registered, msg=f"Unregistered in tools.READS: {rtools.READS - all_registered}")
        self.assertTrue(authz.READS <= all_registered, msg=f"Unregistered in authz.READS: {authz.READS - all_registered}")

        ctx = {
            "mode": "agent",
            "previewOnly": False,
            "worker": False,
            "allowStudio": True,
            "studioId": "studio-1",
        }
        cat = rtools.catalog(ctx, include_unavailable=False)
        reg = rtools.registry(ctx)
        self.assertEqual(set(reg.keys()), {item["name"] for item in cat})
        self.assertIn("tools.describe", reg)

        snap = rtools.runtime_capabilities_snapshot(ctx, include_unavailable=True)
        self.assertTrue(snap["ok"])
        self.assertEqual(snap["source"], "agent_runtime")
        self.assertEqual(snap["availableCount"], len(reg))

    def test_p1_01_tools_describe_all_single_and_missing(self) -> None:
        ctx = {
            "mode": "agent",
            "previewOnly": False,
            "worker": False,
            "allowStudio": False,
            "studioId": "",
        }
        all_res = asyncio.run(rtools.describe_tools(None, "tools.describe", {}, ctx))
        self.assertTrue(all_res["ok"])
        self.assertTrue(all_res["verified"])
        names = {t["name"] for t in all_res["data"]["tools"]}
        self.assertIn("project.read", names)
        self.assertIn("tools.describe", names)

        one_res = asyncio.run(rtools.describe_tools(None, "tools.describe", {"name": "project.read"}, ctx))
        self.assertTrue(one_res["ok"])
        self.assertEqual(one_res["data"]["tool"]["name"], "project.read")

        missing_res = asyncio.run(rtools.describe_tools(None, "tools.describe", {"name": "does.not.exist"}, ctx))
        self.assertFalse(missing_res["ok"])
        self.assertFalse(missing_res["verified"])

    def test_p1_01_http_runtime_capabilities_and_legacy_flag(self) -> None:
        from fastapi.testclient import TestClient
        from gas.app import create_app

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            cfg = ConfigStore(path=data_dir / "config.json")
            db = StudioDB(path=data_dir / "studio.db")
            with patch("gas.config._default_projects", return_value=[{"id": "workspace", "name": "workspace", "root": tmp, "kind": "workspace"}]):
                app = create_app(config_store=cfg, db=db)
                client = TestClient(app)

                legacy = client.get("/api/capabilities")
                self.assertEqual(legacy.status_code, 200)
                legacy_data = legacy.json()
                self.assertEqual(legacy_data.get("source"), "legacy")
                self.assertTrue(legacy_data.get("legacy"))

                online = dict(studioBound=True, studioId="qa-online", studioCount=1, liveCount=1, reason="")
                with patch("gas.agent.runtime.scene.resolve_studio_binding", return_value=online) as probe:
                    # Default workspace project MUST NOT bind Roblox Studio even when allow_studio=true.
                    default_caps = client.get("/api/agent/runtime/capabilities?mode=agent&allow_studio=true")
                    self.assertEqual(default_caps.status_code, 200)
                    self.assertFalse(default_caps.json()["studioBound"])
                    self.assertEqual(default_caps.json()["engineKind"], "unsupported")
                    probe.assert_not_called()

                    # Explicit Roblox project binds Studio when allow_studio=true and skips probe when false.
                    rbx_dir = Path(tmp) / "rbx_proj"
                    rbx_dir.mkdir(parents=True, exist_ok=True)
                    cfg.add_project(str(rbx_dir), "RbxTest", "roblox")

                    rt = client.get("/api/agent/runtime/capabilities?mode=agent&allow_studio=false")
                    self.assertFalse(rt.json()["studioBound"])
                    probe.assert_not_called()
                    allowed = client.get("/api/agent/runtime/capabilities?mode=agent&allow_studio=true")
                    self.assertTrue(allowed.json()["studioBound"])
                    probe.assert_awaited_once()
                self.assertEqual(rt.status_code, 200)
                rt_data = rt.json()
                self.assertEqual(rt_data.get("source"), "agent_runtime")
                self.assertFalse(rt_data.get("studioBound"))
                self.assertIn("tools", rt_data)

    # -- P1-02: Worker permissions invariant across prompts & explicit is_worker --
    def test_p1_02_worker_permissions_invariant_across_prompts(self) -> None:
        prompts = [
            "仅只读核查项目结构，不改文件",
            "不要修改任何文件，只查代码",
            "连接 Studio 做一次实机 Playtest",
            "不连接 Studio，仅在本地建模",
            "帮我把大厅地形改一下",
            "排查 RemoteEvent 安全漏洞",
            "做一个检查清单",
            "修改主菜单 UI 布局",
            "只读排查 UI 体检",
            "不要操作 Studio，重构脚本",
            "实机压测一下性能",
            "查看项目目录并总结",
            "复用核查现有模型资产",
            "创建一个新脚本模块",
            "不碰 Studio，优化材质",
            "在 Studio 里放置树木",
            "未修改任何内容的复审任务",
            "新增金币掉落逻辑",
            "只查不改：读取配置",
            "普通建模任务：生成一个木箱",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            cfg_store = MagicMock()
            cfg_store.get_project.return_value = {"id": "p1", "root": tmp, "kind": "roblox"}
            cfg_store.load.return_value = {"engine": {}}
            db = MagicMock()
            db.create_session.return_value = {"id": "s1"}
            orch = MagicMock()
            mgr = WorkerManager(orch, db, cfg_store)
            with patch.object(mgr, "_launch_task"):
                for p in prompts:
                    wk_qa = mgr.spawn(role="qa", prompt=p)
                    self.assertTrue(wk_qa["readonly"], msg=f"qa readonly changed for: {p}")
                    self.assertFalse(wk_qa["isolated"], msg=f"qa isolated changed for: {p}")
                    self.assertFalse(wk_qa["allowStudio"], msg=f"qa allowStudio changed for: {p}")

                    wk_mod = mgr.spawn(role="modeling", prompt=p)
                    self.assertFalse(wk_mod["readonly"], msg=f"modeling readonly changed for: {p}")
                    self.assertTrue(wk_mod["isolated"], msg=f"modeling isolated changed for: {p}")
                    self.assertFalse(wk_mod["allowStudio"], msg=f"modeling allowStudio changed for: {p}")

                    wk_map = mgr.spawn(role="map", prompt=p)
                    self.assertFalse(wk_map["readonly"], msg=f"map readonly changed for: {p}")
                    self.assertFalse(wk_map["isolated"], msg=f"map isolated changed for: {p}")
                    self.assertTrue(wk_map["allowStudio"], msg=f"map allowStudio changed for: {p}")

                wk_explicit = mgr.spawn(role="qa", prompt="只读核查", readonly=False, allow_studio=True, isolated=False)
                self.assertFalse(wk_explicit["readonly"])
                self.assertTrue(wk_explicit["allowStudio"])

                wk_iso = mgr.spawn(role="modeling", prompt="连接 Studio", isolated=True, allow_studio=True)
                self.assertTrue(wk_iso["isolated"])
                self.assertFalse(wk_iso["allowStudio"])

    def test_p1_02_intake_does_not_infer_worker_from_prompt_extra(self) -> None:
        intake_path = Path(__file__).resolve().parents[1] / "gas" / "agent" / "runtime" / "intake.py"
        intake_src = intake_path.read_text(encoding="utf-8")
        self.assertIn('worker = bool(req.get("is_worker") or req.get("worker"))', intake_src)
        self.assertNotIn('req.get("system_prompt_extra") or req.get("project_root_override")', intake_src)

    # -- P1-03: Mixed-operation undo preservation --
    def test_p1_03_mixed_operation_preserves_undo_and_draft_recovery(self) -> None:
        # Pure check of delivery.py mixed-recovery branch via real delivery.finish()
        proj_write = {
            "id": "op_proj_1",
            "tool": "project.create",
            "state": "verified",
            "result": json.dumps(
                {
                    "ok": True,
                    "verified": True,
                    "undoable": True,
                    "undoToken": "op_proj_1",
                    "tool": "project.create",
                    "id": "op_proj_1",
                    "target": "src/a.luau",
                    "data": {"path": "src/a.luau"},
                }
            ),
        }
        draft_write = {
            "id": "op_draft_1",
            "tool": "model.create",
            "state": "verified",
            "result": json.dumps(
                {
                    "ok": True,
                    "verified": True,
                    "draftSaved": True,
                    "previewBound": False,
                    "canvasVisible": False,
                    "placedInStudio": False,
                    "data": {"draftId": "draft_1", "versionId": "v1", "version": 1, "bindError": "canvas unavailable"},
                }
            ),
        }

        def _make_fake_agent(ops: list[dict]):
            ag = MagicMock()
            ag.journal = _FakeJournal(ops)
            ag.db = MagicMock()
            ag.db.add_message.return_value = {"id": "m1", "content": ""}
            ag.db.list_messages.return_value = []
            ag.db.get_session.return_value = {"id": "s1", "title": "test"}
            ag.drafts = MagicMock()
            ag.drafts.get.return_value = None
            ag.model_store = MagicMock()
            ag.model_store.get.return_value = None
            return ag

        saved_draft = {"name": "Crate", "draftId": "draft_1", "versionId": "v1", "parts": [{"name": "body"}]}
        ctx = {
            "runId": "run_mixed",
            "sessionId": "s1",
            "projectId": "p1",
            "mode": "agent",
            "operationId": "op_1",
            "studioId": "",
            "allowStudio": False,
            "modelDraft": saved_draft,
            "previewBound": False,
            "bindError": "canvas unavailable",
        }
        fake_mixed = _make_fake_agent([proj_write, draft_write])
        with patch("gas.agent.runtime.delivery.brief", return_value=([proj_write, draft_write], [], [])):
            res_mixed = delivery.finish(
                fake_mixed,
                ctx,
                {},
                "Created file and saved draft.",
                [],
                {"provider": "test", "model": "test"},
                {"id": "u1", "content": "do both"},
                outcome="partial",
                verified_writes=[json.loads(proj_write["result"]), json.loads(draft_write["result"])],
            )
        receipt = fake_mixed.journal.last_finish[2].get("operationReceipt") or (res_mixed.get("assistantMessage") or {}).get("meta", {}).get("operationReceipt") or {}
        self.assertTrue(receipt.get("undoable"))
        self.assertEqual(receipt.get("undoToken"), "run_mixed")
        self.assertTrue(receipt.get("recoveryAvailable"))
        self.assertTrue(receipt.get("mixedRecovery"))
        kinds = {r.get("kind") for r in receipt.get("recoveries") or []}
        self.assertIn("open_draft", kinds)
        self.assertIn("undo", kinds)

        # Pure saved-unbound draft stays undoable=False with recoveryAvailable=True
        ctx_pure = {
            "runId": "run_pure",
            "sessionId": "s1",
            "projectId": "p1",
            "mode": "agent",
            "operationId": "op_2",
            "studioId": "",
            "allowStudio": False,
            "modelDraft": saved_draft,
            "previewBound": False,
            "bindError": "canvas unavailable",
        }
        fake_pure = _make_fake_agent([draft_write])
        with patch("gas.agent.runtime.delivery.brief", return_value=([draft_write], [], [])):
            res_pure = delivery.finish(
                fake_pure,
                ctx_pure,
                {},
                "Saved draft only.",
                [],
                {"provider": "test", "model": "test"},
                {"id": "u2", "content": "make model"},
                outcome="partial",
                verified_writes=[json.loads(draft_write["result"])],
            )
        pure_receipt = fake_pure.journal.last_finish[2].get("operationReceipt") or (res_pure.get("assistantMessage") or {}).get("meta", {}).get("operationReceipt") or {}
        self.assertFalse(pure_receipt.get("undoable"))
        self.assertTrue(pure_receipt.get("recoveryAvailable"))

    # -- P1-04: Knowledge pagination & error propagation --
    def test_p1_04_skill_read_pagination_and_errors(self) -> None:
        missing = knowledge.load_skill_section("nonexistent_skill_xyz_123")
        self.assertFalse(missing["ok"])

        ctx = {"mode": "agent", "previewOnly": False, "worker": False, "allowStudio": False, "studioId": ""}
        tool_missing = asyncio.run(rtools.knowledge(None, "skills.read", {"id": "nonexistent_skill_xyz_123"}, ctx))
        self.assertFalse(tool_missing["ok"])
        self.assertFalse(tool_missing["verified"])

        page1 = knowledge.load_skill_section("pvp_multiplayer_wave_arenas", max_chars=2000)
        self.assertTrue(page1["ok"])
        self.assertTrue(page1["truncated"])
        self.assertTrue(page1["version"])
        self.assertTrue(page1["sections"])
        self.assertTrue(page1["nextCursor"])
        self.assertEqual(page1["offset"], 0)
        self.assertGreater(page1["totalChars"], 2000)

        page2 = knowledge.load_skill_section(
            "pvp_multiplayer_wave_arenas", max_chars=2000, cursor=page1["nextCursor"]
        )
        self.assertTrue(page2["ok"])
        expected_offset = int(str(page1["nextCursor"]).rsplit(":", 1)[-1])
        self.assertEqual(page2["offset"], expected_offset)
        self.assertEqual(page2["version"], page1["version"])

        bad_cursor = knowledge.load_skill_section("pvp_multiplayer_wave_arenas", cursor="not-a-number")
        self.assertFalse(bad_cursor["ok"])

        tool_bad_cursor = asyncio.run(
            rtools.knowledge(None, "skills.read", {"id": "pvp_multiplayer_wave_arenas", "cursor": "abc"}, ctx)
        )
        self.assertFalse(tool_bad_cursor["ok"])
        self.assertFalse(tool_bad_cursor["verified"])

    # -- P1-05: Codex CLI --no-subagents compatibility --
    def test_p1_05_codex_exec_args_flag_gating(self) -> None:
        args_no_sub = models.codex_exec_args(
            "codex",
            "gpt-5",
            "high",
            "plan",
            editor_only=True,
            supported_flags={"--ephemeral", "--sandbox", "--ignore-user-config"},
        )
        self.assertIn("--ephemeral", args_no_sub)
        self.assertNotIn("--no-subagents", args_no_sub)

        args_with_sub = models.codex_exec_args(
            "codex",
            "gpt-5",
            "high",
            "plan",
            editor_only=True,
            supported_flags={"--ephemeral", "--sandbox", "--no-subagents"},
        )
        self.assertIn("--ephemeral", args_with_sub)
        self.assertIn("--no-subagents", args_with_sub)

        with self.assertRaises(ValueError):
            models.codex_exec_args(
                "codex",
                "gpt-5",
                "high",
                "plan",
                editor_only=True,
                supported_flags={"--sandbox"},
            )


if __name__ == "__main__":
    unittest.main()
