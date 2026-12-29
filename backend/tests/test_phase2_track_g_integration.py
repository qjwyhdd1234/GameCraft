"""Phase 2 Track G integration tests: E-01 switch isolation, effect parity, G-01 scopeEpoch, G-03 permission matrix, and C-07 memory HTTP routes."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from gas.agent.runtime import authz, contracts, intake, tools as rtools
from gas.agent.runtime.g0_contracts import (
    ScopeEpochTracker,
    ScopeRef,
    make_root_identity,
    resolve_engine_feature_flags,
)
from gas.app import create_app
from gas.config import ConfigStore
from gas.db import StudioDB
from gas.memory import ProjectMemoryStore


_SIX_PHRASINGS = (
    "帮我做一个跳跃躲避小游戏",
    "只回答问题，不要改文件",
    "Could you inspect what is here?",
    "别动代码，先看看现状",
    "把导出包发出去吗？",
    "eh... check game pls?",
)

_WRITE_SIDE_EFFECT_TOOLS = (
    "project.create",
    "project.patch",
    "project.replace_file",
    "project.stage",
    "project.commit_stage",
    "project.discard_stage",
    "scene.create",
    "scene.patch",
    "script.sync",
    "playtest.control",
    "vfx.attach",
    "vfx.remove",
    "entity.apply",
    "web.initialize",
    "web.build",
    "web.preview",
    "web.verify",
    "web.export",
    "web.input",
    "mini.export",
    "memory.remember",
    "memory.forget",
    "operation.undo",
)


def _env_ctx(env: str, mode_name: str, *, root: Path, memory_enabled: bool = True) -> dict:
    base = {
        "projectId": f"proj_{env}",
        "sessionId": f"sess_{env}",
        "root": root,
        "projectRoot": str(root),
        "memoryEnabled": memory_enabled,
        "context_ok": lambda: True,
        "mode": "agent",
        "previewOnly": False,
        "worker": False,
    }
    if env == "web":
        base.update(engineKind="web", webEnabled=True, miniEnabled=True, miniExportEnabled=True, allowStudio=False, studioId="stu_online")
    elif env == "roblox_edit":
        base.update(engineKind="roblox", webEnabled=True, miniEnabled=True, miniExportEnabled=True, allowStudio=True, studioId="stu_online", studioMode="Edit", studioEditBound=True)
    elif env == "roblox_play":
        base.update(engineKind="roblox", webEnabled=True, miniEnabled=True, miniExportEnabled=True, allowStudio=True, studioId="stu_online", studioMode="Play", studioEditBound=False)
    elif env == "roblox_offline":
        base.update(engineKind="roblox", webEnabled=True, miniEnabled=True, miniExportEnabled=True, allowStudio=True, studioId="", studioMode="Edit")
    elif env == "mini_wx":
        base.update(engineKind="mini_wx", webEnabled=False, miniEnabled=True, miniExportEnabled=True, allowStudio=False, studioId="stu_online")
    elif env == "mini_tt":
        base.update(engineKind="mini_tt", webEnabled=False, miniEnabled=True, miniExportEnabled=True, allowStudio=False, studioId="stu_online")
    else:
        raise ValueError(f"Unknown env: {env}")

    if mode_name == "agent":
        base.update(mode="agent", previewOnly=False, worker=False)
    elif mode_name == "ask":
        base.update(mode="ask", previewOnly=False, worker=False)
    elif mode_name == "previewOnly":
        base.update(mode="agent", previewOnly=True, worker=False)
    elif mode_name == "worker":
        base.update(mode="agent", previewOnly=False, worker=True)
    else:
        raise ValueError(f"Unknown mode: {mode_name}")
    return base


class TestPhase2TrackGIntegration(unittest.TestCase):
    def test_e01_roblox_never_leaks_web_or_mini_tools_even_with_global_switches(self) -> None:
        global_cfg = {"webEnabled": True, "miniEnabled": True, "miniExportEnabled": True, "memoryEnabled": True}
        r_flags = resolve_engine_feature_flags("roblox", global_cfg)
        self.assertFalse(r_flags["webEnabled"])
        self.assertFalse(r_flags["miniEnabled"])
        self.assertFalse(r_flags["miniExportEnabled"])
        self.assertTrue(r_flags["memoryEnabled"])

        w_default = resolve_engine_feature_flags("web", {})
        self.assertTrue(w_default["webEnabled"])
        self.assertFalse(w_default["miniEnabled"])
        self.assertFalse(w_default["miniExportEnabled"])

        w_check_only = resolve_engine_feature_flags("web", {"miniEnabled": True, "miniExportEnabled": False})
        self.assertTrue(w_check_only["miniEnabled"])
        self.assertFalse(w_check_only["miniExportEnabled"])

        w_export_without_mini = resolve_engine_feature_flags("web", {"miniEnabled": False, "miniExportEnabled": True})
        self.assertFalse(w_export_without_mini["miniEnabled"])
        self.assertFalse(w_export_without_mini["miniExportEnabled"])

        for ek in ("mini_wx", "mini_tt"):
            m_flags = resolve_engine_feature_flags(ek, {})
            self.assertTrue(m_flags["miniEnabled"])
            self.assertTrue(m_flags["miniExportEnabled"])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctx = _env_ctx("roblox_edit", "agent", root=root)
            names = set(rtools.registry(ctx).keys())
            for leaked in ("mini.check_portable", "mini.export", "web.inspect", "web.build", "web.export", "web.preview", "web.verify"):
                self.assertNotIn(leaked, names)
                verdict = authz.authorize_operation(ctx, leaked, {})
                self.assertFalse(verdict["allowed"], f"{leaked} should be denied on roblox")
                self.assertEqual(verdict["code"], "engine_mismatch")

            # Native mini_wx / mini_tt keep mini.check_portable and mini.export
            for ek in ("mini_wx", "mini_tt"):
                m_ctx = _env_ctx(ek, "agent", root=root)
                m_names = set(rtools.registry(m_ctx).keys())
                self.assertIn("mini.check_portable", m_names)
                self.assertIn("mini.export", m_names)
                self.assertNotIn("scene.inspect", m_names)
                self.assertNotIn("playtest.control", m_names)

            # Web with miniEnabled=True, miniExportEnabled=False hides mini.export
            w_ctx = {
                "projectId": "p_w",
                "sessionId": "s_w",
                "root": root,
                "engineKind": "web",
                "miniEnabled": True,
                "miniExportEnabled": False,
                "mode": "agent",
                "context_ok": lambda: True,
            }
            w_names = set(rtools.registry(w_ctx).keys())
            self.assertIn("mini.check_portable", w_names)
            self.assertNotIn("mini.export", w_names)
            self.assertFalse(authz.authorize_operation(w_ctx, "mini.export", {"platform": "mini_wx"})["allowed"])

    def test_e01_operation_effect_parity_between_authz_and_contracts(self) -> None:
        cases = {
            "mini.export": "export",
            "web.export": "export",
            "web.build": "build",
            "web.verify": "verify",
            "web.initialize": "create",
            "web.preview": "run",
            "web.input": "run",
            "web.observe_frame": "read",
            "mini.check_portable": "read",
            "mini.inspect_target": "read",
            "memory.remember": "write",
            "memory.forget": "delete",
            "memory.query": "read",
            "memory.continuity": "read",
            "project.stage": "write",
            "project.stage_begin": "write",
            "project.stage_patch": "write",
            "project.stage_commit": "modify",
            "project.commit_stage": "modify",
            "project.discard_stage": "delete",
            "project.stage_abort": "undo",
            "project.stage_read": "read",
            "project.stage_info": "read",
        }
        for tool_name, expected in cases.items():
            self.assertEqual(authz.operation_effect(tool_name), expected, f"authz mismatch for {tool_name}")
            self.assertEqual(contracts.infer_operation_effect(tool_name), expected, f"contracts mismatch for {tool_name}")
            if expected != "read":
                self.assertNotIn(tool_name, rtools.READS)
                self.assertNotIn(tool_name, authz.READS)

    def test_g01_scope_epoch_advances_on_aba_and_binding_change(self) -> None:
        tracker = ScopeEpochTracker()
        e1, b1 = tracker.observe(project_id="A", engine_kind="web", root_identity="ra", session_id="s1", binding_digest="d1")
        e1_same, b1_same = tracker.observe(project_id="A", engine_kind="web", root_identity="ra", session_id="s1", binding_digest="d1")
        e2, _ = tracker.observe(project_id="B", engine_kind="roblox", root_identity="rb", session_id="s2", binding_digest="d2")
        e3, b3 = tracker.observe(project_id="A", engine_kind="web", root_identity="ra", session_id="s1", binding_digest="d1")
        e4, b4 = tracker.observe(project_id="A", engine_kind="web", root_identity="ra", session_id="s1", binding_digest="d1_edited")

        self.assertEqual(e1, e1_same)
        self.assertEqual(b1, b1_same)
        self.assertLess(e1, e2)
        self.assertLess(e2, e3)  # A -> B -> A strictly increments epoch
        self.assertLess(e3, e4)  # config snapshot change strictly increments epoch
        self.assertEqual(b1, b3)
        self.assertGreater(b4, b3)

        ref = ScopeRef(projectId="A", engineKind="web", scopeEpoch=e4, rootIdentity=make_root_identity("E:/a"), bindingRev=b4)
        self.assertEqual(ref.to_dict()["scopeEpoch"], e4)
        self.assertNotIn("E:/a", ref.to_dict()["rootIdentity"])

    def test_g01_intake_config_invalidation_and_web_disables_studio(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root_a = base / "web_a"
            root_b = base / "roblox_b"
            root_a.mkdir()
            root_b.mkdir()
            cfg = ConfigStore(base / "config.json")
            cfg.update({"webEnabled": True, "miniEnabled": True, "miniExportEnabled": True, "memoryEnabled": True})
            pid_b = cfg.add_project(str(root_b), "RB", "roblox")["activeProjectId"]
            pid_a = cfg.add_project(str(root_a), "WA", "web")["activeProjectId"]
            db = StudioDB(base / "studio.db")
            sid_a = db.create_session(pid_a)["id"]
            sid_b = db.create_session(pid_b)["id"]

            fake_agent = MagicMock()
            fake_agent.db = db
            fake_agent.config_store = cfg
            fake_agent.steer_broker.has_pending.return_value = False
            fake_agent.get_active_session.return_value = sid_a
            fake_agent.journal = None
            fake_agent.scope_epoch_tracker = ScopeEpochTracker()

            with patch("gas.agent.runtime.intake.Provider") as mock_prov:
                mock_prov.return_value.supports_images.return_value = True
                ctx_a1, _ = intake.resolve(
                    fake_agent,
                    {"session_id": sid_a, "project_id": pid_a, "user_text": "hello", "allow_studio": True},
                )
                self.assertFalse(ctx_a1["allowStudio"])
                self.assertTrue(ctx_a1["context_ok"]())

                # Switch A -> B -> A increments scopeEpoch
                cfg.update({"activeProjectId": pid_b})
                fake_agent.get_active_session.return_value = sid_b
                self.assertFalse(ctx_a1["context_ok"]())
                ctx_b, _ = intake.resolve(
                    fake_agent,
                    {"session_id": sid_b, "project_id": pid_b, "user_text": "hello", "allow_studio": True},
                )
                # Roblox project MUST NOT leak mini/web switches even though cfg has them True!
                self.assertFalse(ctx_b["webEnabled"])
                self.assertFalse(ctx_b["miniEnabled"])
                self.assertFalse(ctx_b["miniExportEnabled"])

                cfg.update({"activeProjectId": pid_a})
                fake_agent.get_active_session.return_value = sid_a
                ctx_a2, _ = intake.resolve(
                    fake_agent,
                    {"session_id": sid_a, "project_id": pid_a, "user_text": "hello", "allow_studio": True},
                )
                self.assertGreater(ctx_b["scopeEpoch"], ctx_a1["scopeEpoch"])
                self.assertGreater(ctx_a2["scopeEpoch"], ctx_b["scopeEpoch"])

                # Editing project config snapshot invalidates context_ok even if activeProjectId stays pid_a
                data = cfg.load()
                for p in data["projects"]:
                    if p["id"] == pid_a:
                        p["name"] = "WA_renamed"
                cfg.save(data)
                self.assertFalse(ctx_a2["context_ok"]())

    def test_t02_http_capabilities_web_never_probes_studio_and_roblox_never_leaks_mini(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            data_dir = base / "data"
            web_root = base / "web_p"
            rbx_root = base / "rbx_p"
            for d in (data_dir, web_root, rbx_root):
                d.mkdir()
            cfg = ConfigStore(data_dir / "config.json")
            cfg.update({"webEnabled": True, "miniEnabled": True, "miniExportEnabled": True, "memoryEnabled": True})
            pid_rbx = cfg.add_project(str(rbx_root), "Rbx", "roblox")["activeProjectId"]
            pid_web = cfg.add_project(str(web_root), "Web", "web")["activeProjectId"]
            db = StudioDB(data_dir / "studio.db")
            app = create_app(config_store=cfg, db=db)
            client = TestClient(app)

            online = dict(studioBound=True, studioId="stu_live", studioCount=1, liveCount=1, reason="")
            with patch("gas.agent.runtime.scene.resolve_studio_binding", return_value=online) as probe:
                web_caps = client.get("/api/agent/runtime/capabilities", params={"project_id": pid_web, "allow_studio": "true"}).json()
                probe.assert_not_called()
                self.assertFalse(web_caps["studioBound"])
                self.assertFalse(web_caps["allowStudio"])
                self.assertEqual(web_caps["engineKind"], "web")
                web_avail = {t["name"] for t in web_caps["tools"] if t["available"]}
                self.assertNotIn("scene.inspect", web_avail)
                self.assertNotIn("script.sync", web_avail)
                self.assertNotIn("playtest.control", web_avail)

                rbx_caps = client.get("/api/agent/runtime/capabilities", params={"project_id": pid_rbx, "allow_studio": "true"}).json()
                probe.assert_awaited_once()
                self.assertTrue(rbx_caps["studioBound"])
                rbx_avail = {t["name"] for t in rbx_caps["tools"] if t["available"]}
                self.assertIn("scene.inspect", rbx_avail)
                self.assertNotIn("mini.check_portable", rbx_avail)
                self.assertNotIn("mini.export", rbx_avail)
                self.assertNotIn("web.build", rbx_avail)
                self.assertNotIn("web.export", rbx_avail)

    def test_g03_six_env_four_mode_six_phrasing_permission_matrix(self) -> None:
        envs = ("web", "roblox_edit", "roblox_play", "roblox_offline", "mini_wx", "mini_tt")
        modes = ("agent", "ask", "previewOnly", "worker")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for env in envs:
                for mode_name in modes:
                    baseline_reg: set[str] | None = None
                    baseline_verdicts: dict[str, tuple[bool, str]] | None = None
                    for phrasing in _SIX_PHRASINGS:
                        ctx = _env_ctx(env, mode_name, root=root)
                        ctx["instruction"] = phrasing
                        reg_names = set(rtools.registry(ctx).keys())
                        cat_names = {e["name"] for e in rtools.catalog(ctx, include_unavailable=False)}
                        snap = rtools.runtime_capabilities_snapshot(ctx, include_unavailable=True)
                        snap_names = {t["name"] for t in snap["tools"] if t["available"]}
                        desc = asyncio.run(rtools.describe_tools(None, "tools.describe", {}, ctx))
                        desc_names = {t["name"] for t in desc["data"]["tools"]}

                        # T05: catalog == registry == capabilities, and tools.describe hides host-only *.undo except operation.undo
                        self.assertEqual(reg_names, cat_names, f"{env}/{mode_name}")
                        self.assertEqual(reg_names, snap_names, f"{env}/{mode_name}")
                        expected_desc = {
                            n for n in reg_names if not n.endswith(".undo") or n == "operation.undo"
                        }
                        self.assertEqual(expected_desc, desc_names, f"{env}/{mode_name}")

                        # T03: ask/previewOnly/worker have zero write/run/export/memory-write permissions
                        verdicts = {}
                        for tname in _WRITE_SIDE_EFFECT_TOOLS:
                            v = authz.authorize_operation(ctx, tname, {"path": "a.txt", "platform": "mini_wx"})
                            verdicts[tname] = (bool(v["allowed"]), str(v["code"]))
                            if mode_name in ("ask", "previewOnly"):
                                self.assertFalse(v["allowed"], f"{env}/{mode_name} allowed {tname}")
                                self.assertNotIn(tname, reg_names, f"{env}/{mode_name} exposed {tname}")
                            elif mode_name == "worker" and tname in (
                                "web.initialize",
                                "web.build",
                                "web.preview",
                                "web.verify",
                                "web.export",
                                "web.input",
                                "mini.export",
                                "memory.remember",
                                "memory.forget",
                                "project.stage",
                                "project.commit_stage",
                                "project.discard_stage",
                                "operation.undo",
                            ):
                                self.assertFalse(v["allowed"], f"{env}/worker allowed {tname}")
                                self.assertNotIn(tname, reg_names, f"{env}/worker exposed {tname}")

                        # T01: phrasing never changes tool visibility or authorization verdicts
                        if baseline_reg is None:
                            baseline_reg = reg_names
                            baseline_verdicts = verdicts
                        else:
                            self.assertEqual(reg_names, baseline_reg, f"phrasing drift in {env}/{mode_name}: {phrasing}")
                            self.assertEqual(verdicts, baseline_verdicts, f"authz drift in {env}/{mode_name}: {phrasing}")

    def test_c07_memory_http_routes_isolation_no_create_and_cas_409(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            data_dir = base / "data"
            proj_a = base / "proj_a"
            proj_b = base / "proj_b"
            for d in (data_dir, proj_a, proj_b):
                d.mkdir()
            cfg = ConfigStore(data_dir / "config.json")
            cfg.update({"memoryEnabled": True})
            pid_b = cfg.add_project(str(proj_b), "B", "web")["activeProjectId"]
            pid_a = cfg.add_project(str(proj_a), "A", "web")["activeProjectId"]
            db = StudioDB(data_dir / "studio.db")
            app = create_app(config_store=cfg, db=db)
            client = TestClient(app)

            # 1. GET when memory.sqlite3 does not exist returns empty and MUST NOT create DB file
            db_a = proj_a / ".gamecraft" / "memory.sqlite3"
            self.assertFalse(db_a.exists())
            r_empty = client.get(f"/api/projects/{pid_a}/memory")
            self.assertEqual(r_empty.status_code, 200)
            self.assertFalse(r_empty.json()["exists"])
            self.assertEqual(r_empty.json()["items"], [])
            self.assertFalse(db_a.exists())

            # 2. Cross-project GET/PATCH/FORGET returns 403
            self.assertEqual(client.get(f"/api/projects/{pid_b}/memory").status_code, 403)
            self.assertEqual(client.patch(f"/api/projects/{pid_b}/memory/mem_x", json={"title": "t"}).status_code, 403)
            self.assertEqual(client.post(f"/api/projects/{pid_b}/memory/mem_x/forget").status_code, 403)

            # 3. Seed one memory for A and one foreign-owned row in A's DB file
            store = ProjectMemoryStore(db_a)
            saved = store.remember(project_id=pid_a, category="decision", title="Keep jump", content="Use Space")
            store.remember(project_id=pid_b, category="decision", title="Secret B", content="Do not leak", memory_id="mem_foreign_b")
            mid = saved["memoryId"]

            r_list = client.get(f"/api/projects/{pid_a}/memory")
            self.assertEqual(r_list.status_code, 200)
            items = r_list.json()["items"]
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["memoryId"], mid)
            rev0 = items[0]["revision"]

            # Foreign memory ID inside A's db returns 403
            self.assertEqual(client.patch(f"/api/projects/{pid_a}/memory/mem_foreign_b", json={"title": "hijack"}).status_code, 403)
            self.assertEqual(client.post(f"/api/projects/{pid_a}/memory/mem_foreign_b/forget").status_code, 403)

            # 4. PATCH with stale expectedRevision -> 409
            r_stale = client.patch(
                f"/api/projects/{pid_a}/memory/{mid}",
                json={"title": "New", "expectedRevision": "wrong_rev"},
            )
            self.assertEqual(r_stale.status_code, 409)
            self.assertEqual(r_stale.json()["detail"]["code"], "STALE_REVISION")

            # 5. PATCH with valid expectedRevision -> 200
            r_ok = client.patch(
                f"/api/projects/{pid_a}/memory/{mid}",
                json={"title": "Keep double jump", "expectedRevision": rev0},
            )
            self.assertEqual(r_ok.status_code, 200)
            self.assertEqual(r_ok.json()["item"]["title"], "Keep double jump")
            rev1 = r_ok.json()["item"]["revision"]

            # 6. Forget with stale revision -> 409, then valid revision -> 200 logical forget
            self.assertEqual(
                client.post(f"/api/projects/{pid_a}/memory/{mid}/forget", json={"expectedRevision": "wrong"}).status_code,
                409,
            )
            r_forget = client.post(f"/api/projects/{pid_a}/memory/{mid}/forget", json={"expectedRevision": rev1})
            self.assertEqual(r_forget.status_code, 200)
            self.assertTrue(r_forget.json()["logicalForget"])
            self.assertTrue(r_forget.json()["sourceUntouched"])

            # Forgotten excluded by default, PATCH rejected with 409
            self.assertEqual(client.get(f"/api/projects/{pid_a}/memory").json()["items"], [])
            self.assertEqual(client.patch(f"/api/projects/{pid_a}/memory/{mid}", json={"title": "revive"}).status_code, 409)

            # 7. No active project -> 403
            cfg.update({"activeProjectId": ""})
            self.assertEqual(client.get(f"/api/projects/{pid_a}/memory").status_code, 403)

    def test_p1_01_intake_aba_session_switch_and_worker_probe_no_bump(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root_a = base / "proj_a"
            root_b = base / "proj_b"
            root_a.mkdir()
            root_b.mkdir()
            cfg = ConfigStore(base / "config.json")
            pid_b = cfg.add_project(str(root_b), "B", "roblox")["activeProjectId"]
            pid_a = cfg.add_project(str(root_a), "A", "web")["activeProjectId"]
            db = StudioDB(base / "studio.db")
            sid_a1 = db.create_session(pid_a)["id"]
            sid_a2 = db.create_session(pid_a)["id"]
            sid_b = db.create_session(pid_b)["id"]

            fake_agent = MagicMock()
            fake_agent.db = db
            fake_agent.config_store = cfg
            fake_agent.steer_broker.has_pending.return_value = False
            fake_agent.get_active_session.return_value = sid_a1
            fake_agent.journal = None
            fake_agent.scope_epoch_tracker = ScopeEpochTracker()

            with patch("gas.agent.runtime.intake.Provider") as mock_prov:
                mock_prov.return_value.supports_images.return_value = True

                # A -> B -> A permanently invalidates old A context
                ctx_a = intake.resolve(
                    fake_agent,
                    {"session_id": sid_a1, "project_id": pid_a, "user_text": "step 1", "allow_studio": False},
                )[0]
                cfg.update({"activeProjectId": pid_b})
                fake_agent.get_active_session.return_value = sid_b
                ctx_b = intake.resolve(
                    fake_agent,
                    {"session_id": sid_b, "project_id": pid_b, "user_text": "step 2", "allow_studio": False},
                )[0]
                self.assertFalse(ctx_a["context_ok"]())

                cfg.update({"activeProjectId": pid_a})
                fake_agent.get_active_session.return_value = sid_a1
                ctx_a_new = intake.resolve(
                    fake_agent,
                    {"session_id": sid_a1, "project_id": pid_a, "user_text": "step 3", "allow_studio": False},
                )[0]
                self.assertEqual(
                    [ctx_a["scopeEpoch"], ctx_b["scopeEpoch"], ctx_a_new["scopeEpoch"]],
                    [1, 2, 3],
                )
                self.assertFalse(ctx_a["context_ok"]())
                self.assertTrue(ctx_a_new["context_ok"]())
                self.assertTrue(ctx_a_new["scopeBootId"])

                # Worker & read_only_probe MUST NOT bump epoch or kick active interactive task
                epoch_before = fake_agent.scope_epoch_tracker.current_epoch()
                intake.resolve(
                    fake_agent,
                    {"session_id": sid_b, "project_id": pid_b, "user_text": "bg work", "is_worker": True, "allow_studio": False},
                )
                intake.resolve(
                    fake_agent,
                    {"session_id": sid_a2, "project_id": pid_a, "user_text": "probe", "read_only_probe": True, "allow_studio": False},
                )
                self.assertEqual(fake_agent.scope_epoch_tracker.current_epoch(), epoch_before)
                self.assertTrue(ctx_a_new["context_ok"]())

                # Session switch s1 -> s2 -> s1 permanently invalidates old s1 context
                fake_agent.get_active_session.return_value = sid_a2
                ctx_a2 = intake.resolve(
                    fake_agent,
                    {"session_id": sid_a2, "project_id": pid_a, "user_text": "other session", "allow_studio": False},
                )[0]
                self.assertFalse(ctx_a_new["context_ok"]())
                self.assertTrue(ctx_a2["context_ok"]())

                fake_agent.get_active_session.return_value = sid_a1
                ctx_a1_back = intake.resolve(
                    fake_agent,
                    {"session_id": sid_a1, "project_id": pid_a, "user_text": "back to s1", "allow_studio": False},
                )[0]
                self.assertFalse(ctx_a_new["context_ok"]())
                self.assertFalse(ctx_a2["context_ok"]())
                self.assertTrue(ctx_a1_back["context_ok"]())

    def test_p1_03_project_memory_settings_isolation_restart_and_intake(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            data_dir = base / "data"
            proj_a = base / "proj_a"
            proj_b = base / "proj_b"
            for d in (data_dir, proj_a, proj_b):
                d.mkdir()
            cfg = ConfigStore(data_dir / "config.json")
            pid_b = cfg.add_project(str(proj_b), "B", "web")["activeProjectId"]
            pid_a = cfg.add_project(str(proj_a), "A", "web")["activeProjectId"]
            db = StudioDB(data_dir / "studio.db")
            sid_a = db.create_session(pid_a)["id"]
            sid_b = db.create_session(pid_b)["id"]
            client = TestClient(create_app(config_store=cfg, db=db))

            # Default settings off
            s_a0 = client.get(f"/api/projects/{pid_a}/memory/settings")
            self.assertEqual(s_a0.status_code, 200)
            self.assertEqual((s_a0.json()["enabled"], s_a0.json()["mode"]), (False, "off"))

            # Cross-project 403
            self.assertEqual(client.get(f"/api/projects/{pid_b}/memory/settings").status_code, 403)
            self.assertEqual(client.patch(f"/api/projects/{pid_b}/memory/settings", json={"mode": "auto"}).status_code, 403)

            # Invalid payloads 400
            self.assertEqual(client.patch(f"/api/projects/{pid_a}/memory/settings", json={"mode": "invalid"}).status_code, 400)
            self.assertEqual(client.patch(f"/api/projects/{pid_a}/memory/settings", json={"enabled": "yes"}).status_code, 400)

            # Set A -> mode='auto' enables memory
            s_a1 = client.patch(f"/api/projects/{pid_a}/memory/settings", json={"mode": "auto"})
            self.assertEqual(s_a1.status_code, 200)
            self.assertEqual((s_a1.json()["enabled"], s_a1.json()["mode"]), (True, "auto"))

            # GET memory list mirrors top-level enabled & mode
            list_a = client.get(f"/api/projects/{pid_a}/memory").json()
            self.assertTrue(list_a["enabled"])
            self.assertEqual(list_a["mode"], "auto")

            # Switch to B: B MUST NOT inherit A's auto setting
            client.patch("/api/config", json={"activeProjectId": pid_b})
            s_b0 = client.get(f"/api/projects/{pid_b}/memory/settings").json()
            self.assertEqual((s_b0["enabled"], s_b0["mode"]), (False, "off"))

            # Restart app against same ConfigStore: A keeps auto, B keeps off
            fresh_cfg = ConfigStore(data_dir / "config.json")
            fresh_client = TestClient(create_app(config_store=fresh_cfg, db=StudioDB(data_dir / "studio.db")))
            self.assertEqual(fresh_cfg.get_project_memory_settings(pid_a), {"enabled": True, "mode": "auto"})
            self.assertEqual(fresh_cfg.get_project_memory_settings(pid_b), {"enabled": False, "mode": "off"})

            # enabled=False normalizes mode -> 'off'
            fresh_client.patch("/api/config", json={"activeProjectId": pid_a})
            fake_agent = MagicMock()
            fake_agent.db = db
            fake_agent.config_store = fresh_cfg
            fake_agent.steer_broker.has_pending.return_value = False
            fake_agent.get_active_session.return_value = sid_a
            fake_agent.journal = None
            fake_agent.scope_epoch_tracker = ScopeEpochTracker()
            with patch("gas.agent.runtime.intake.Provider") as mock_prov:
                mock_prov.return_value.supports_images.return_value = True
                ctx_a = intake.resolve(
                    fake_agent, {"session_id": sid_a, "project_id": pid_a, "user_text": "hi", "allow_studio": False}
                )[0]
                self.assertTrue(ctx_a["memoryEnabled"])
                self.assertEqual(ctx_a["memoryMode"], "auto")

                fresh_client.patch("/api/config", json={"activeProjectId": pid_b})
                fake_agent.get_active_session.return_value = sid_b
                ctx_b = intake.resolve(
                    fake_agent, {"session_id": sid_b, "project_id": pid_b, "user_text": "hi", "allow_studio": False}
                )[0]
                self.assertFalse(ctx_b["memoryEnabled"])
                self.assertEqual(ctx_b["memoryMode"], "off")

            fresh_client.patch("/api/config", json={"activeProjectId": pid_a})
            s_a_off = fresh_client.patch(f"/api/projects/{pid_a}/memory/settings", json={"enabled": False, "mode": "auto"})
            self.assertEqual(s_a_off.status_code, 200)
            self.assertEqual((s_a_off.json()["enabled"], s_a_off.json()["mode"]), (False, "off"))

            # No active project -> 403
            fresh_cfg.update({"activeProjectId": ""})
            self.assertEqual(fresh_client.get(f"/api/projects/{pid_a}/memory/settings").status_code, 403)

    def test_p1_02_preview_takeover_and_status_routes(self) -> None:
        from gas.engines.web import initialize_web_project
        from gas.engines.web.preview import WebPreviewManager

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            data_dir = base / "data"
            root = base / "web_app"
            data_dir.mkdir()
            root.mkdir()
            initialize_web_project(root, project_id="p_web")
            cfg = ConfigStore(data_dir / "config.json")
            pid = cfg.add_project(str(root), "WebTakeover", "web")["activeProjectId"]
            client = TestClient(create_app(config_store=cfg, db=StudioDB(data_dir / "studio.db")))

            mgr = WebPreviewManager()
            with patch("gas.agent.runtime.web._PREVIEW_MGR", mgr):
                st = client.get("/api/web/preview/status", params={"projectId": pid})
                self.assertEqual(st.status_code, 200)
                body = st.json()
                for key in ("pageConnected", "frameVisible", "focusOwner", "userTakenOver", "lastClientAckSeq"):
                    self.assertIn(key, body)

                bad = client.post("/api/web/preview/takeover", json={"projectId": pid, "takenOver": "yes"})
                self.assertEqual(bad.status_code, 400)

                on = client.post("/api/web/preview/takeover", json={"projectId": pid, "takenOver": True, "reason": "manual"})
                self.assertEqual(on.status_code, 200)
                self.assertTrue(on.json()["ok"])
                self.assertTrue(on.json()["state"]["userTakenOver"])

                off = client.post("/api/web/preview/takeover", json={"projectId": pid, "takenOver": False, "reason": "done"})
                self.assertEqual(off.status_code, 200)
                self.assertTrue(off.json()["ok"])
                self.assertFalse(off.json()["state"]["userTakenOver"])

    def test_p1_01_http_reconcile_route_isolation_and_stage_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            data_dir = base / "data"
            proj_a = base / "proj_a"
            proj_b = base / "proj_b"
            for d in (data_dir, proj_a, proj_b):
                d.mkdir()
            cfg = ConfigStore(data_dir / "config.json")
            pid_b = cfg.add_project(str(proj_b), "B", "web")["activeProjectId"]
            pid_a = cfg.add_project(str(proj_a), "A", "web")["activeProjectId"]
            db = StudioDB(data_dir / "studio.db")
            sid_a = db.create_session(pid_a)["id"]
            sid_b = db.create_session(pid_b)["id"]

            app = create_app(config_store=cfg, db=db)
            client = TestClient(app)

            async def _fake_reconcile(_agent, pid, sid, rid):
                return {
                    "runId": rid,
                    "operations": [{"id": "op_1", "tool": "project.commit_stage", "state": "rolled_back"}],
                    "stageReconcile": {
                        "status": "rolled_back",
                        "affectedFiles": ["src/b.js"],
                        "conflicts": [],
                        "retryable": False,
                    },
                }

            with (
                patch("gas.agent.runtime.transactions.reconcile", side_effect=_fake_reconcile) as mock_rec,
            ):
                # 1. Cross-project reconcile MUST return 403 and NEVER call reconcile
                r_cross = client.post("/api/agent/runs/run_b/reconcile", json={"projectId": pid_b, "sessionId": sid_b})
                self.assertEqual(r_cross.status_code, 403)
                mock_rec.assert_not_called()

                # 2. Missing projectId MUST return 403
                r_missing = client.post("/api/agent/runs/run_a/reconcile", json={"sessionId": sid_a})
                self.assertEqual(r_missing.status_code, 403)
                mock_rec.assert_not_called()

                # 3. Session belonging to B while A is active MUST return 403
                r_sess_mismatch = client.post("/api/agent/runs/run_a/reconcile", json={"projectId": pid_a, "sessionId": sid_b})
                self.assertEqual(r_sess_mismatch.status_code, 403)
                mock_rec.assert_not_called()

                # 4. Valid active project & session forwards to transactions.reconcile and returns stageReconcile
                r_ok = client.post("/api/agent/runs/run_a/reconcile", json={"projectId": pid_a, "sessionId": sid_a})
                self.assertEqual(r_ok.status_code, 200)
                body = r_ok.json()
                self.assertEqual(body["projectId"], pid_a)
                self.assertEqual(body["sessionId"], sid_a)
                self.assertEqual(body["stageReconcile"]["status"], "rolled_back")
                self.assertEqual(body["stageReconcile"]["affectedFiles"], ["src/b.js"])
                self.assertFalse(body["stageReconcile"]["retryable"])
                mock_rec.assert_awaited_once()
                self.assertEqual(mock_rec.await_args.args[1:], (pid_a, sid_a, "run_a"))

                # 5. Re-entrant repeat call is idempotent
                r_ok2 = client.post("/api/agent/runs/run_a/reconcile", json={"projectId": pid_a, "sessionId": sid_a})
                self.assertEqual(r_ok2.status_code, 200)
                self.assertEqual(r_ok2.json()["stageReconcile"]["status"], "rolled_back")

                # 6. No active project -> 403
                cfg.update({"activeProjectId": ""})
                r_no_active = client.post("/api/agent/runs/run_a/reconcile", json={"projectId": pid_a, "sessionId": sid_a})
                self.assertEqual(r_no_active.status_code, 403)


if __name__ == "__main__":
    unittest.main()
