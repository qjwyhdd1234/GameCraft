"""Foundation Round 1 tests: Section 06 base Skill fixes + B1/B2 (DS01/02/06, PJ01, IN05/06, J01/10)."""
from __future__ import annotations

import asyncio
import concurrent.futures
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from gas.agent.domain_workflows import _all_subtopic_clusters, select_turn_subtopic_skills
from gas.agent.knowledge import list_skills_catalog, load_skill_section, search_skills
from gas.agent.tools import TOOL_SCHEMAS, LocalToolExecutor
from gas.app import create_app
from gas.config import ConfigStore, get_local_auth_token
from gas.db import StudioDB
from gas.engines.intent_resolution import PendingOperationStore, can_undo_receipt, resolve_intent


class _MockCards:
    def __init__(self, preserve: list[str], updated_at: str = "v1") -> None:
        self.preserve = list(preserve)
        self.updated_at = updated_at

    def get_card(self, project_id: str) -> dict[str, Any]:
        return {"projectId": project_id, "mustPreserve": list(self.preserve), "updatedAt": self.updated_at}


class _MockControlPlane:
    def __init__(self, ui_state: dict[str, Any]) -> None:
        self.ui_state = ui_state


def _extract_voice_adapter(app: Any) -> Any:
    for r in app.routes:
        ep = getattr(r, "endpoint", None)
        closure = getattr(ep, "__closure__", None)
        code = getattr(ep, "__code__", None)
        if closure and code and "voice_adapter" in code.co_freevars:
            return closure[code.co_freevars.index("voice_adapter")].cell_contents
    return None


class TestSection06SkillFixes(unittest.TestCase):
    def test_all_51_official_skills_load_and_tool_examples_are_valid(self) -> None:
        all_ids: list[str] = []
        for _cluster, skills in _all_subtopic_clusters():
            for item in skills:
                all_ids.append(item["id"])
        self.assertEqual(len(all_ids), 51, f"Expected 51 official skills, got {len(all_ids)}")
        self.assertEqual(len(set(all_ids)), 51, "Official skill IDs must be unique")

        for sid in all_ids:
            res = load_skill_section(sid, "full")
            self.assertTrue(res.get("ok"), f"Official skill failed to load: {sid} -> {res}")
            self.assertTrue(str(res.get("content") or "").strip())

        schema = next(s for s in TOOL_SCHEMAS if s["name"] == "read_skill_section")
        desc = schema["parameters"]["properties"]["skill_id"]["description"]
        self.assertNotIn("audio_spatial_occlusion_reverb", desc)
        self.assertNotIn("modeling_vehicle_hard_surface", desc)
        self.assertIn("spatial_3d_audio_attenuation_occlusion_reverb", desc)
        self.assertIn("vehicles_mechs", desc)
        self.assertTrue(load_skill_section("spatial_3d_audio_attenuation_occlusion_reverb", "1")["ok"])
        self.assertTrue(load_skill_section("vehicles_mechs", "1")["ok"])

    def test_missing_skill_returns_discoverable_suggestions(self) -> None:
        res_audio = load_skill_section("audio_spatial_occlusion_reverb", "full")
        self.assertFalse(res_audio["ok"])
        sug_audio = [s["id"] for s in res_audio.get("suggestions") or []]
        self.assertIn("spatial_3d_audio_attenuation_occlusion_reverb", sug_audio)

        res_veh = load_skill_section("modeling_vehicle_hard_surface", "full")
        self.assertFalse(res_veh["ok"])
        sug_veh = [s["id"] for s in res_veh.get("suggestions") or []]
        self.assertIn("vehicles_mechs", sug_veh)

    def test_catalog_and_search_functions_and_tool_executor(self) -> None:
        cat = list_skills_catalog()
        self.assertTrue(cat["ok"])
        self.assertEqual(cat["total"], 51)
        self.assertEqual(len(cat["skills"]), 51)

        audio_cat = list_skills_catalog(cluster="audio")
        self.assertTrue(audio_cat["ok"])
        self.assertIn("spatial_3d_audio_attenuation_occlusion_reverb", [s["id"] for s in audio_cat["skills"]])
        self.assertTrue(all(s["cluster"] == "audio" for s in audio_cat["skills"]))

        s_audio = search_skills("隔壁还像在耳边")
        self.assertTrue(s_audio["ok"])
        self.assertEqual(s_audio["skills"][0]["id"], "spatial_3d_audio_attenuation_occlusion_reverb")

        s_veh = search_skills("给我做一辆车")
        self.assertTrue(s_veh["ok"])
        self.assertEqual(s_veh["skills"][0]["id"], "vehicles_mechs")

        with tempfile.TemporaryDirectory() as td:
            executor = LocalToolExecutor(project_id="proj_test", project_root=Path(td), studio_bridge=MagicMock())
            r_cat = asyncio.run(executor.execute("read_skill_section", {"mode": "catalog", "cluster": "audio"}))
            self.assertTrue(r_cat["ok"])
            self.assertGreaterEqual(r_cat["total"], 1)

            r_search = asyncio.run(executor.execute("read_skill_section", {"mode": "search", "query": "门外脚步声没有距离感"}))
            self.assertTrue(r_search["ok"])
            self.assertIn("spatial_3d_audio_attenuation_occlusion_reverb", [s["id"] for s in r_search["skills"]])

            r_missing_id = asyncio.run(executor.execute("read_skill_section", {"mode": "read"}))
            self.assertFalse(r_missing_id["ok"])
            self.assertIn("hint", r_missing_id)

            r_read = asyncio.run(executor.execute("read_skill_section", {"skill_id": "vehicles_mechs", "section": "1"}))
            self.assertTrue(r_read["ok"])

    def test_general_semantic_recall_without_hardcoded_overfit(self) -> None:
        audio_queries = [
            "隔壁还像在耳边",
            "门外脚步声没有距离感",
            "空间音频遮挡",
            "楼上说话听不出远近",
        ]
        for q in audio_queries:
            picked = select_turn_subtopic_skills("gameplay_system", "", q)
            ids = [s["id"] for items in picked.values() for s in items]
            self.assertIn("spatial_3d_audio_attenuation_occlusion_reverb", ids, f"Recall failed for: {q} -> {ids}")

        veh_queries = [
            "给我做一辆车",
            "造一台越野车并加轮胎",
            "设计一个科幻赛车",
            "帮我弄辆救护车",
        ]
        for q in veh_queries:
            picked = select_turn_subtopic_skills("scene_prop_foliage", "", q)
            ids = [s["id"] for items in picked.values() for s in items]
            self.assertIn("vehicles_mechs", ids, f"Recall failed for: {q} -> {ids}")

        # Negative controls: building words containing "车" should not trigger vehicles_mechs
        for q in ("帮我建个车库", "旁边有个车站"):
            picked = select_turn_subtopic_skills("map_level", "", q)
            ids = [s["id"] for items in picked.values() for s in items]
            self.assertNotIn("vehicles_mechs", ids, f"Unexpected vehicles_mechs recall for: {q} -> {ids}")


class TestB1B2OfflineProjectsAndConfirmationClosure(unittest.TestCase):
    def test_ds01_ds02_ds06_pj01_j01_offline_zero_key_project_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            proj_dir = Path(td) / "测试 工程 中文"
            proj_dir.mkdir(parents=True, exist_ok=True)
            marker = proj_dir / "existing_user_file.txt"
            marker.write_text("KEEP_ME_INTACT", encoding="utf-8")

            cfg_path = Path(td) / "config.json"
            db_path = Path(td) / "studio.db"
            cfg = ConfigStore(cfg_path)
            cfg.save(
                {
                    "activeProjectId": "default",
                    "projects": [],
                    "engine": {
                        "provider": "openai",
                        "openaiApiKey": "sk-test-secret-123456",
                        "geminiApiKeys": [],
                        "agyBin": "nonexistent_agy_bin",
                        "codexBin": "nonexistent_codex_bin",
                    },
                    "ui": {"theme": "dark", "splitRatio": 0.34},
                }
            )
            db = StudioDB(db_path)
            app = create_app(config_store=cfg, db=db, studio_bridge=MagicMock())
            client = TestClient(app)
            headers = {"X-GameCraft-Token": get_local_auth_token()}

            # Health OK offline with zero Studio/model
            r_health = client.get("/api/health")
            self.assertEqual(r_health.status_code, 200)
            self.assertTrue(r_health.json()["ok"])

            # Skills catalog API available offline
            r_skills = client.get("/api/skills/catalog", headers=headers, params={"query": "隔壁还像在耳边"})
            self.assertEqual(r_skills.status_code, 200)
            self.assertEqual(r_skills.json()["skills"][0]["id"], "spatial_3d_audio_attenuation_occlusion_reverb")

            # Create project with Chinese + spaces; secrets masked; existing files untouched
            r_add = client.post(
                "/api/projects",
                headers=headers,
                json={"root": str(proj_dir), "name": "中文测试工程", "kind": "roblox"},
            )
            self.assertEqual(r_add.status_code, 200)
            body_add = r_add.json()
            self.assertNotIn("sk-test-secret-123456", str(body_add))
            new_pid = body_add["activeProjectId"]
            self.assertEqual(marker.read_text(encoding="utf-8"), "KEEP_ME_INTACT")

            # Create a session inside the project
            r_sess = client.post(
                "/api/sessions",
                headers=headers,
                json={"project_id": new_pid, "title": "离线首会话", "provider": "openai"},
            )
            self.assertEqual(r_sess.status_code, 200)
            sess_id = r_sess.json()["id"]

            # Simulated restart (DS06): fresh ConfigStore + StudioDB reload persisted state
            cfg2 = ConfigStore(cfg_path)
            db2 = StudioDB(db_path)
            self.assertEqual(cfg2.load()["activeProjectId"], new_pid)
            self.assertEqual(cfg2.get_project(new_pid)["name"], "中文测试工程")
            sessions2 = db2.list_sessions(new_pid)
            self.assertTrue(any(s["id"] == sess_id for s in sessions2))

    def test_in05_in06_j10_selection_switch_concurrency_and_cancel_isolation(self) -> None:
        # IN06: concurrent consume allows AT MOST ONE winner
        with tempfile.TemporaryDirectory() as td:
            store = PendingOperationStore(Path(td) / "pending.json", ttl_sec=60.0)
            ir = resolve_intent("清空整个场景")
            plan = store.create(
                project_id="proj_a",
                session_id="sess_1",
                strategy=ir["strategy"],
                original_message="清空整个场景",
                intent_resolution=ir,
                target_version="wb=v1|ed=map|sel=HouseA|m4=|map=r1",
            )
            pid = plan["pendingOperationId"]

            def _try_consume(_idx: int):
                return store.consume(
                    pid,
                    decision="confirm",
                    project_id="proj_a",
                    session_id="sess_1",
                    current_target_version="wb=v1|ed=map|sel=HouseA|m4=|map=r1",
                )

            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
                results = list(pool.map(_try_consume, range(6)))

            winners = [r for r in results if r[0] is not None and r[1] is None]
            losers = [r for r in results if r[0] is None and r[1] == "confirmation_already_used"]
            self.assertEqual(len(winners), 1, "Duplicate/concurrent confirm must consume EXACTLY once")
            self.assertEqual(len(losers), 5)

        # IN05 + J10 via FastAPI endpoints: selection change A->B invalidates confirmation; cancel keeps prior checkpoint untouched
        with tempfile.TemporaryDirectory() as td:
            root_a = Path(td) / "proj_a"
            root_a.mkdir(parents=True, exist_ok=True)
            cfg = ConfigStore(Path(td) / "config.json")
            cfg.save(
                {
                    "activeProjectId": "proj_a",
                    "projects": [{"id": "proj_a", "name": "A", "root": str(root_a), "kind": "roblox"}],
                    "engine": {"provider": "cli_agy", "model": "", "effort": "high"},
                    "ui": {"theme": "dark", "splitRatio": 0.34},
                }
            )
            db = StudioDB(Path(td) / "studio.db")
            sess = db.create_session("proj_a", "J10", "cli_agy")
            calls: list[dict[str, Any]] = []
            restore_mock = MagicMock()

            class _FakeOrch:
                def __init__(self, *_a: Any, **_kw: Any) -> None:
                    self.steer_broker = MagicMock()
                    self.steer_broker.has_pending.return_value = False
                    self.steer_broker.clear.return_value = None
                    self.worker_manager = None
                    self.desktop_uia = None
                    self.checkpoints = MagicMock()
                    self.checkpoints.restore = restore_mock

                async def run_turn(self, **kwargs: Any) -> dict[str, Any]:
                    calls.append(dict(kwargs))
                    ir = kwargs.get("intent_resolution") or {}
                    is_clarify = ir.get("strategy") == "clarify_target" or "那边" in str(kwargs.get("user_text") or "")
                    status = "waiting_user" if is_clarify else "completed"
                    from gas.engines.intent_resolution import build_operation_receipt
                    rec = build_operation_receipt(
                        project_id="proj_a",
                        session_id=kwargs["session_id"],
                        status=status,
                        mutated=False,
                        reason="clarify_target" if is_clarify else "",
                    )
                    return {
                        "ok": True,
                        "status": status,
                        "reply": ir.get("spokenPlan") or "请先明确目标对象。" if is_clarify else "done",
                        "assistantMessage": {"id": "m1", "tool_events": []},
                        "snapshot": None,
                        "workflow": {"status": status},
                        "operationReceipt": rec,
                    }

            cp = _MockControlPlane({"creatorWorkbench": {"projectId": "proj_a", "activeEditor": "map", "selectedPart": "HouseA", "draftVersionId": "D1"}})
            pending_store = None
            collect_ctx = None
            with patch("gas.app.AgentOrchestrator", _FakeOrch):
                app = create_app(config_store=cfg, db=db, studio_bridge=MagicMock())
                va = _extract_voice_adapter(app)
                assert va is not None
                va.control_plane = cp
                va.m4_builder = MagicMock(cards=_MockCards(["HouseA"]))
                for r in app.routes:
                    ep = getattr(r, "endpoint", None)
                    closure = getattr(ep, "__closure__", None)
                    code = getattr(ep, "__code__", None)
                    if closure and code and "pending_intent_ops" in code.co_freevars:
                        pending_store = closure[code.co_freevars.index("pending_intent_ops")].cell_contents
                    if closure and code and "_prepare_resumed_plan_execution" in code.co_freevars:
                        pfn = closure[code.co_freevars.index("_prepare_resumed_plan_execution")].cell_contents
                        pcode = getattr(pfn, "__code__", None)
                        pclos = getattr(pfn, "__closure__", None)
                        if pclos and pcode and "_collect_intent_context" in pcode.co_freevars:
                            collect_ctx = pclos[pcode.co_freevars.index("_collect_intent_context")].cell_contents

            client = TestClient(app)
            headers = {"X-GameCraft-Token": get_local_auth_token()}

            # 1) Batch 4 (N02): normal chat reaches run_turn directly without pre-model resolve_intent() blocking.
            assert pending_store is not None and collect_ctx is not None
            r_direct = client.post(
                "/api/chat/turn",
                headers=headers,
                json={"session_id": sess["id"], "project_id": "proj_a", "message": "把HouseA删掉"},
            )
            self.assertEqual(r_direct.status_code, 200)
            self.assertFalse(r_direct.json().get("gated", False))
            self.assertEqual(len(calls), 1)
            calls.clear()

            # Seed explicit pending confirmation bound to HouseA / target_version
            _pid_a, _wb_a, mp_a, lk_a, tv_a = collect_ctx("proj_a")
            ir_conflict = resolve_intent("把HouseA删掉", must_preserve=mp_a)
            pend_rec = pending_store.create(
                project_id="proj_a",
                session_id=sess["id"],
                strategy=ir_conflict["strategy"],
                original_message="把HouseA删掉",
                intent_resolution=ir_conflict,
                must_preserve=mp_a,
                locked_objects=lk_a,
                target_version=tv_a,
            )
            pend_id = pend_rec["pendingOperationId"]
            self.assertEqual(pend_rec["status"], "pending")

            # 2) User switches selection to HouseB -> stale confirmation MUST be rejected!
            cp.ui_state["creatorWorkbench"]["selectedPart"] = "HouseB"
            r_stale = client.post(
                "/api/intent/confirm",
                headers=headers,
                json={"pendingOperationId": pend_id, "decision": "confirm", "sessionId": sess["id"], "projectId": "proj_a"},
            )
            self.assertEqual(r_stale.status_code, 409)
            self.assertEqual(r_stale.json()["error"], "confirmation_stale_target_changed")
            self.assertEqual(len(calls), 0)

            # 3) Cancel cleans up without calling restore or run_turn
            r_cancel = client.post(
                "/api/intent/confirm",
                headers=headers,
                json={"pendingOperationId": pend_id, "decision": "cancel", "sessionId": sess["id"], "projectId": "proj_a"},
            )
            self.assertEqual(r_cancel.status_code, 200)
            self.assertTrue(r_cancel.json()["cancelled"])
            self.assertFalse(can_undo_receipt(r_cancel.json()["operationReceipt"]))
            self.assertEqual(len(calls), 0)
            restore_mock.assert_not_called()

            # 4) Unresolved deictic ("把那边改宽") routes directly to Agent (agent_direct) -> clarify (waiting_user) with 0 mutations & 0 undo handles
            cp.ui_state["creatorWorkbench"]["selectedPart"] = ""
            r_clar = client.post(
                "/api/chat/turn",
                headers=headers,
                json={"session_id": sess["id"], "project_id": "proj_a", "message": "把那边改宽一点"},
            )
            self.assertEqual(r_clar.status_code, 200)
            clar_body = r_clar.json()
            self.assertEqual(clar_body["intentResolution"]["strategy"], "agent_direct")
            self.assertEqual(clar_body["status"], "waiting_user")
            self.assertFalse(clar_body["operationReceipt"]["mutated"])
            self.assertFalse(can_undo_receipt(clar_body["operationReceipt"]))
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["intent_resolution"]["strategy"], "agent_direct")


if __name__ == "__main__":
    unittest.main()
