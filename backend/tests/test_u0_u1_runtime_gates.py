"""Phase 3 U0/U1/U2 runtime gate tests: G04, G08-G10, G14-G15, G20-G24, and mesh tool wiring."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from gas.agent.creator_workbench_tools import AssetWorkbenchManager, workbench_service
from gas.agent.runtime import authz, contracts, scene, tools as rtools
from gas.agent.runtime.g0_contracts import normalize_engine_kind, resolve_engine_feature_flags
from gas.app import create_app
from gas.config import ConfigStore
from gas.db import StudioDB


class TestU0U1RuntimeGates(unittest.TestCase):
    def test_g04_scene_resolve_draft_rejects_unowned_draft(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            store = workbench_service(AssetWorkbenchManager, data)
            unowned = store.create_asset_draft(
                project_id=None,
                name="LegacyUnowned",
                dimensions=[2, 2, 2],
                parts=[{"name": "P0", "shape": "block", "color": "#334455", "pos": [0, 1, 0], "size": [1, 1, 1]}],
            )
            own = store.create_asset_draft(
                project_id="proj_a",
                name="OwnA",
                dimensions=[2, 2, 2],
                parts=[{"name": "P0", "shape": "block", "color": "#334455", "pos": [0, 1, 0], "size": [1, 1, 1]}],
            )
            ctx = {"projectId": "proj_a", "dataDir": data}
            with self.assertRaisesRegex(ValueError, "UNOWNED_DRAFT"):
                scene._resolve_draft_placement(ctx, {"draftId": unowned["draftId"], "versionId": unowned["versionId"]})

            resolved_draft, _, _ = scene._resolve_draft_placement(ctx, {"draftId": own["draftId"], "versionId": own["versionId"]})
            self.assertEqual(resolved_draft["draftId"], own["draftId"])

    def test_g08_g09_four_platforms_expose_local_editors_without_cross_engine_leaks(self) -> None:
        self.assertEqual(rtools.READS, authz.READS)
        for ek in ("roblox", "web", "mini_wx", "mini_tt"):
            ctx = {
                "projectId": f"p_{ek}",
                "engineKind": ek,
                "mode": "agent",
                "allowStudio": True,
                "studioId": "stu_1",
                "studioMode": "Edit",
                "memoryEnabled": True,
            }
            reg = set(rtools.registry(ctx).keys())
            pub = {t["name"] for t in rtools.runtime_capabilities_snapshot(ctx)["tools"] if t["available"]}
            self.assertEqual(reg, pub)
            for local_tool in ("model.create", "model.patch", "model.list", "model.inspect", "model.reopen", "stage.read", "stage.edit"):
                self.assertIn(local_tool, reg, f"{ek} missing {local_tool}")
            if ek == "roblox":
                self.assertFalse(any(t.startswith(("web.", "mini.")) for t in reg))
            else:
                self.assertFalse(any(t.startswith(("scene.", "script.", "playtest.", "vfx.", "entity.")) for t in reg))

    def test_g10_explicit_unknown_engine_never_falls_back_to_roblox(self) -> None:
        self.assertEqual(normalize_engine_kind(""), "roblox")
        self.assertEqual(normalize_engine_kind(None), "roblox")
        self.assertEqual(normalize_engine_kind("unregistered_test_only"), "unsupported")
        flags = resolve_engine_feature_flags("unregistered_test_only", {"webEnabled": True, "miniEnabled": True})
        self.assertFalse(flags["webEnabled"])
        self.assertFalse(flags["miniEnabled"])
        self.assertFalse(flags["miniExportEnabled"])

        ctx = {
            "projectId": "sim",
            "engineKind": "unregistered_test_only",
            "mode": "agent",
            "studioId": "fixture",
            "allowStudio": True,
            "studioMode": "Edit",
        }
        reg = set(rtools.registry(ctx).keys())
        self.assertFalse(any(n.startswith(("scene.", "script.", "playtest.", "vfx.", "entity.", "web.", "mini.")) for n in reg))
        self.assertFalse(authz.authorize_operation(ctx, "scene.patch", {})["allowed"])
        self.assertEqual(authz.authorize_operation(ctx, "scene.patch", {})["code"], "engine_mismatch")

    def test_g14_g15_http_capabilities_sync_single_play_instance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            data_dir = base / "data"
            proj_dir = base / "rbx"
            data_dir.mkdir()
            proj_dir.mkdir()
            cfg = ConfigStore(data_dir / "config.json")
            pid = cfg.add_project(str(proj_dir), "RbxPlay", "roblox")["activeProjectId"]
            db = StudioDB(data_dir / "studio.db")
            app = create_app(config_store=cfg, db=db)
            client = TestClient(app)

            play_binding = {
                "studioBound": False,
                "studioId": "",
                "studioCount": 1,
                "liveCount": 1,
                "liveStudio": {"id": "pqa", "mode": "Play", "name": "qa.rbxlx"},
                "reason": "studio_not_in_edit_mode",
            }
            with (
                patch("gas.agent.runtime.scene.resolve_studio_binding", return_value=play_binding),
                patch.object(app.state, "bridge", create=True),
                patch("gas.engines.studio_bridge.StudioBridge.get_studio_state", new=AsyncMock(return_value={"mode": "Play", "isEditMode": False, "isPlaying": True})),
            ):
                resp = client.get("/api/agent/runtime/capabilities", params={"project_id": pid, "allow_studio": "true"})
                self.assertEqual(resp.status_code, 200)
                avail = {t["name"] for t in resp.json()["tools"] if t["available"]}
                self.assertIn("playtest.control", avail)
                self.assertIn("playtest.output", avail)
                self.assertNotIn("scene.patch", avail)
                self.assertNotIn("script.sync", avail)
                self.assertNotIn("scene.place_model", avail)

    def test_g20_g21_g22_http_web_default_project_and_engine_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            data_dir = base / "data"
            rbx_dir = base / "rbx"
            web_dir = base / "web"
            for d in (data_dir, rbx_dir, web_dir):
                d.mkdir()
            (rbx_dir / "index.html").write_text("<html><body>not web</body></html>", encoding="utf-8")
            (web_dir / "index.html").write_text("<html><body>web</body></html>", encoding="utf-8")
            cfg = ConfigStore(data_dir / "config.json")
            pid_rbx = cfg.add_project(str(rbx_dir), "Rbx", "roblox")["activeProjectId"]
            client = TestClient(create_app(config_store=cfg, db=StudioDB(data_dir / "studio.db")))

            before = {str(p.relative_to(rbx_dir)) for p in rbx_dir.rglob("*")}
            bad = client.post("/api/web/build", json={"projectId": pid_rbx})
            after = {str(p.relative_to(rbx_dir)) for p in rbx_dir.rglob("*")}
            self.assertEqual(bad.status_code, 403)
            self.assertEqual(before, after)

            pid_web = cfg.add_project(str(web_dir), "Web", "web")["activeProjectId"]
            st_imp = client.get("/api/web/state")
            st_exp = client.get("/api/web/state", params={"projectId": pid_web})
            self.assertEqual(st_imp.status_code, 200)
            self.assertEqual(st_exp.status_code, 200)
            self.assertEqual(st_imp.json()["projectId"], pid_web)
            self.assertEqual(st_exp.json()["projectId"], pid_web)

            good = client.post("/api/web/build", json={"projectId": pid_web})
            self.assertEqual(good.status_code, 200)
            self.assertTrue(good.json()["ok"])
            self.assertEqual(good.json()["build"]["projectId"], pid_web)

    def test_mesh_effects_and_readonly_parity(self) -> None:
        expected = {
            "mesh.capabilities": "read",
            "mesh.inspect_glb": "read",
            "mesh.generate": "create",
            "material.inspect": "read",
            "material.patch": "modify",
        }
        for name, eff in expected.items():
            self.assertEqual(authz.operation_effect(name), eff)
            self.assertEqual(contracts.infer_operation_effect(name), eff)
            if eff == "read":
                self.assertIn(name, rtools.READS)
                self.assertIn(name, authz.READS)
            else:
                self.assertNotIn(name, rtools.READS)
                self.assertNotIn(name, authz.READS)

    def test_effect_effects_and_readonly_parity(self) -> None:
        expected = {
            "effect.list": "read",
            "effect.inspect": "read",
            "effect.preview": "read",
            "effect.create": "create",
            "effect.patch_layer": "modify",
            "effect.timeline": "modify",
        }
        for name, eff in expected.items():
            self.assertEqual(authz.operation_effect(name), eff)
            self.assertEqual(contracts.infer_operation_effect(name), eff)
            if eff == "read":
                self.assertIn(name, rtools.READS)
                self.assertIn(name, authz.READS)
            else:
                self.assertNotIn(name, rtools.READS)
                self.assertNotIn(name, authz.READS)

    def test_p0_01_http_vfx_cross_project_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            data_dir = base / "data"
            proj_a = base / "proj_a"
            proj_b = base / "proj_b"
            for d in (data_dir, proj_a, proj_b):
                d.mkdir()
            cfg = ConfigStore(data_dir / "config.json")
            pid_a = cfg.add_project(str(proj_a), "A", "roblox")["activeProjectId"]
            client = TestClient(create_app(config_store=cfg, db=StudioDB(data_dir / "studio.db")))

            created = client.post(
                "/api/workbench/vfx/create",
                json={"name": "ProjectAOnly", "layers": [{"type": "particle", "name": "QA", "params": {"rate": 10}}]},
            )
            self.assertEqual(created.status_code, 200)
            preset = created.json()["preset"]
            vid = preset["vfxId"]
            lid = preset["layers"][0]["layerId"]
            self.assertEqual(preset.get("projectId"), pid_a)

            # Switch active project to B
            pid_b = cfg.add_project(str(proj_b), "B", "roblox")["activeProjectId"]
            self.assertNotEqual(pid_a, pid_b)

            # B list MUST NOT contain A's preset
            b_list = client.get("/api/workbench/vfx")
            self.assertEqual(b_list.status_code, 200)
            self.assertFalse(any(p["vfxId"] == vid for p in b_list.json()["presets"]))

            # B mutating or exporting A's preset by ID MUST return 403
            b_patch = client.post(f"/api/workbench/vfx/{vid}/layer/{lid}", json={"patch": {"params": {"rate": 55}}})
            self.assertEqual(b_patch.status_code, 403)
            b_export = client.get(f"/api/workbench/vfx/{vid}/export")
            self.assertEqual(b_export.status_code, 403)

            # Switch back to A: rate must remain 10
            cfg.update({"activeProjectId": pid_a})
            a_export = client.get(f"/api/workbench/vfx/{vid}/export")
            self.assertEqual(a_export.status_code, 200)
            self.assertEqual(a_export.json()["preset"]["layers"][0]["params"]["rate"], 10)

            # No active project -> 403
            cfg.update({"activeProjectId": ""})
            self.assertEqual(client.get("/api/workbench/vfx").status_code, 403)

    def test_p0_02_http_material_route_version_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            data_dir = base / "data"
            proj_a = base / "proj_a"
            data_dir.mkdir()
            proj_a.mkdir()
            cfg = ConfigStore(data_dir / "config.json")
            pid_a = cfg.add_project(str(proj_a), "A", "roblox")["activeProjectId"]
            with patch("gas.config.APP_DATA_DIR", data_dir):
                app = create_app(config_store=cfg, db=StudioDB(data_dir / "studio.db"))
                client = TestClient(app)

                store = workbench_service(AssetWorkbenchManager, data_dir)
                draft = store.create_asset_draft(
                    project_id=pid_a,
                    name="MatRace",
                    dimensions=[2, 2, 2],
                    parts=[{"name": "P0", "shape": "block", "color": "#334455", "pos": [0, 1, 0], "size": [1, 1, 1]}],
                )
                did = draft["draftId"]
                v0 = draft["versionId"]

                # Import draft via HTTP route if store dir differs; verify direct material route.
                ok_res = client.post(
                    f"/api/workbench/assets/{did}/material",
                    json={"materialId": "primary", "baseColor": "#112233", "expectedVersionId": v0},
                )
                if not ok_res.json().get("ok") and "not found" in str(ok_res.json().get("error") or ""):
                    imp = client.post(
                        "/api/workbench/assets/import",
                        json={"package": store.export_roundtrip_package(did)},
                    )
                    self.assertEqual(imp.status_code, 200)
                    did = imp.json()["draftId"]
                    v0 = imp.json()["draft"]["versionId"]
                    ok_res = client.post(
                        f"/api/workbench/assets/{did}/material",
                        json={"materialId": "primary", "baseColor": "#112233", "expectedVersionId": v0},
                    )
                self.assertEqual(ok_res.status_code, 200, ok_res.text)
                self.assertTrue(ok_res.json()["ok"], ok_res.json())

                stale_res = client.post(
                    f"/api/workbench/assets/{did}/material",
                    json={"materialId": "primary", "baseColor": "#CCBB00", "expectedVersionId": v0},
                )
                self.assertEqual(stale_res.status_code, 409, stale_res.text)
                self.assertEqual(stale_res.json()["code"], "VERSION_CONFLICT")

    def test_p0_c_http_vfx_timeline_cas_and_strict_bool(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            data_dir = base / "data"
            proj_a = base / "proj_a"
            data_dir.mkdir()
            proj_a.mkdir()
            cfg = ConfigStore(data_dir / "config.json")
            cfg.add_project(str(proj_a), "A", "roblox")
            client = TestClient(create_app(config_store=cfg, db=StudioDB(data_dir / "studio.db")))

            created = client.post(
                "/api/workbench/vfx/create",
                json={"name": "TimelineCAS", "layers": [{"type": "particle", "name": "Glow", "params": {"rate": 10}}]},
            )
            self.assertEqual(created.status_code, 200)
            preset = created.json()["preset"]
            vid = preset["vfxId"]
            v0 = preset["versionId"]

            # String "false" for replaceCues / loop MUST return 400 INVALID_ARGUMENT
            bad_bool = client.post(
                f"/api/workbench/vfx/{vid}/timeline",
                json={"durationSec": 5.0, "replaceCues": "false", "expectedVersionId": v0},
            )
            self.assertEqual(bad_bool.status_code, 400)
            bad_loop = client.post(
                f"/api/workbench/vfx/{vid}/timeline",
                json={"durationSec": 5.0, "loop": "true", "expectedVersionId": v0},
            )
            self.assertEqual(bad_loop.status_code, 400)

            # First CAS update 8.0s succeeds
            r1 = client.post(
                f"/api/workbench/vfx/{vid}/timeline",
                json={"durationSec": 8.0, "expectedVersionId": v0},
            )
            self.assertEqual(r1.status_code, 200, r1.text)

            # Second update with stale v0 (3.5s) MUST return 409 and preserve 8.0s
            r2 = client.post(
                f"/api/workbench/vfx/{vid}/timeline",
                json={"durationSec": 3.5, "expectedVersionId": v0},
            )
            self.assertEqual(r2.status_code, 409, r2.text)
            self.assertEqual(r2.json()["code"], "VERSION_CONFLICT")
            cur = client.get(f"/api/workbench/vfx/{vid}/export").json()["preset"]
            self.assertEqual(cur["timeline"]["durationSec"], 8.0)

    def test_map_and_cloud_tool_isolation_and_read_parity(self) -> None:
        self.assertEqual(rtools.READS, authz.READS)
        for name in ("map.layers", "map.scatter_preview", "cloud.capabilities", "reference.list"):
            self.assertIn(name, rtools.READS)
            for ek in ("roblox", "web", "mini_wx", "mini_tt"):
                reg = set(rtools.registry({"projectId": "p1", "engineKind": ek, "mode": "agent"}))
                self.assertIn(name, reg, f"{ek} missing {name}")

        # Roblox Edit online gets map.inspect_region, map.extract_to_workbench, cloud.search_assets
        edit_reg = set(
            rtools.registry(
                {"projectId": "p1", "engineKind": "roblox", "mode": "agent", "allowStudio": True, "studioId": "s1", "studioMode": "Edit"}
            )
        )
        self.assertIn("map.inspect_region", edit_reg)
        self.assertIn("map.extract_to_workbench", edit_reg)
        self.assertIn("cloud.search_assets", edit_reg)

        # Roblox Play / offline / worker / Web / Mini must NOT get map.extract_to_workbench
        for bad_ctx in (
            {"projectId": "p1", "engineKind": "roblox", "mode": "agent", "allowStudio": True, "studioId": "s1", "studioMode": "Play"},
            {"projectId": "p1", "engineKind": "roblox", "mode": "agent", "allowStudio": False},
            {"projectId": "p1", "engineKind": "roblox", "mode": "agent", "worker": True, "allowStudio": True, "studioId": "s1", "studioMode": "Edit"},
            {"projectId": "p1", "engineKind": "web", "mode": "agent", "allowStudio": True, "studioId": "s1", "studioMode": "Edit"},
            {"projectId": "p1", "engineKind": "mini_wx", "mode": "agent"},
            {"projectId": "p1", "engineKind": "unregistered_test_only", "mode": "agent"},
        ):
            reg = set(rtools.registry(bad_ctx))
            self.assertNotIn("map.extract_to_workbench", reg)
            if bad_ctx.get("engineKind") != "roblox":
                self.assertNotIn("cloud.search_assets", reg)
                self.assertNotIn("map.inspect_region", reg)

    def test_p1_03_effect_vfxid_target_evidence_and_negative_invariants(self) -> None:
        from gas.agent.runtime import delivery, loop

        # Server-returned vfxId takes precedence over request args.vfxId
        op_tgt = contracts.infer_operation_target(
            "effect.create",
            {"vfxId": "requested_id"},
            {"data": {"projectId": "proj_a", "vfxId": "server_fx_1"}},
        )
        self.assertEqual(op_tgt, "server_fx_1")
        self.assertEqual(authz.operation_target("effect.preview", {"vfxId": "qa_frost"}), "qa_frost")
        self.assertIn("qa_frost", loop._verified_write_targets("", {"vfxId": "qa_frost"}))

        # Positive: matching vfxId, projectId, versionId, operation & verification types
        goals = [
            {"id": "g1", "target": "qa_frost", "effect": "create"},
            {"id": "g2", "target": "qa_frost", "effect": "modify", "expectedVersion": "v2"},
            {"id": "g3", "target": "qa_frost", "effect": "read"},
        ]
        ev_ok = [
            {
                "callId": "c1",
                "goalId": "g1",
                "projectId": "proj_a",
                "tool": "effect.create",
                "effect": "create",
                "target": "qa_frost",
                "targetAliases": ["qa_frost"],
                "mutated": True,
                "verified": True,
                "versionId": "v1",
                "stale": False,
            },
            {
                "callId": "c2",
                "goalId": "g2",
                "projectId": "proj_a",
                "tool": "effect.timeline",
                "effect": "modify",
                "target": "qa_frost",
                "targetAliases": ["qa_frost"],
                "mutated": True,
                "verified": True,
                "versionId": "v2",
                "stale": False,
            },
            {
                "callId": "c3",
                "goalId": "g3",
                "projectId": "proj_a",
                "tool": "effect.preview",
                "effect": "read",
                "target": "qa_frost",
                "targetAliases": ["qa_frost"],
                "mutated": False,
                "verified": True,
                "previewFidelity": "approximate_preview",
                "engineTriggered": False,
                "stale": False,
            },
        ]
        cov, unsat = delivery.evaluate_goals(goals, goal_evidence=ev_ok, project_id="proj_a")
        self.assertEqual(cov, "satisfied")
        self.assertEqual(unsat, [])

        # Negative 1: wrong vfxId -> incomplete
        wrong_cov, wrong_unsat = delivery.evaluate_goals(
            [{"id": "g1", "target": "other_preset", "effect": "create"}],
            goal_evidence=ev_ok,
            project_id="proj_a",
        )
        self.assertEqual(wrong_cov, "incomplete")
        self.assertEqual(len(wrong_unsat), 1)

        # Negative 2: same vfxId in different project (or missing projectId) -> incomplete
        cross_cov, _ = delivery.evaluate_goals(
            [{"id": "g1", "target": "qa_frost", "effect": "create"}],
            goal_evidence=[dict(ev_ok[0], projectId="proj_b")],
            project_id="proj_a",
        )
        self.assertEqual(cross_cov, "incomplete")
        missing_pid_cov, _ = delivery.evaluate_goals(
            [{"id": "g1", "target": "qa_frost", "effect": "create"}],
            goal_evidence=[dict(ev_ok[0], projectId="")],
            project_id="proj_a",
        )
        self.assertEqual(missing_pid_cov, "incomplete")

        # Negative 3: stale evidence, failed write, or wrong versionId -> incomplete
        stale_cov, stale_unsat = delivery.evaluate_goals(
            [{"id": "g1", "target": "qa_frost", "effect": "create"}],
            goal_evidence=[dict(ev_ok[0], stale=True)],
            project_id="proj_a",
        )
        self.assertEqual(stale_cov, "incomplete")
        self.assertEqual(stale_unsat[0]["errorCode"], "STALE_EVIDENCE")
        ver_cov, _ = delivery.evaluate_goals(
            [{"id": "g2", "target": "qa_frost", "effect": "modify", "expectedVersion": "v3"}],
            goal_evidence=[ev_ok[1]],
            project_id="proj_a",
        )
        self.assertEqual(ver_cov, "incomplete")
        unver_cov, _ = delivery.evaluate_goals(
            [{"id": "g1", "target": "qa_frost", "effect": "create"}],
            goal_evidence=[dict(ev_ok[0], verified=False)],
            project_id="proj_a",
        )
        self.assertEqual(unver_cov, "incomplete")

        # Negative 4: explicit engine playback goal cannot be satisfied by offline effect.preview
        for eng_goal in (
            {"id": "ge1", "target": "qa_frost", "effect": "play"},
            {"id": "ge2", "target": "qa_frost", "effect": "read", "requiresEnginePlayback": True},
            {"id": "ge3", "target": "engine:qa_frost", "effect": "read"},
        ):
            ecov, _ = delivery.evaluate_goals([eng_goal], goal_evidence=[ev_ok[2]], project_id="proj_a")
            self.assertEqual(ecov, "incomplete", f"engine goal must reject offline preview: {eng_goal}")

        # Negative 5: independent stage.read failure remains blocking in summarize_turn
        summary = delivery.summarize_turn(
            exit_kind="finish",
            reply="done",
            outcome="completed",
            goals=goals,
            goal_evidence=ev_ok,
            verified_writes=[{"callId": "c1", "tool": "effect.create", "target": "qa_frost", "effect": "create"}],
            unresolved_failures=[
                {
                    "tool": "stage.read",
                    "target": "stage",
                    "effect": "read",
                    "errorCode": "STUDIO_DISCONNECTED",
                    "summary": "Studio disconnected",
                }
            ],
            project_id="proj_a",
        )
        self.assertEqual(summary["goalCoverage"], "satisfied")
        self.assertEqual(summary["status"], "partial")

    def test_gc7_b1_b2_b3_c_failure_progress_candidate_recovery_deferred_bind_and_mismatch(self) -> None:
        from gas.agent.runtime import delivery, loop

        # B1: distinct failure signatures are allowed to continue; identical / fatal signatures differ
        sig_a = loop._failure_progress_signature(
            "mesh.generate",
            {"title": "s1", "primitives": []},
            {"errorCode": "INVALID_ARGUMENT", "data": {"candidateId": "c1", "validation": {"issues": [{"code": "MIN_SIZE", "field": "size"}]}}},
            "invalid",
        )
        sig_b = loop._failure_progress_signature(
            "mesh.generate",
            {"candidateId": "c1", "primitivePatches": [{"index": 0}]},
            {"errorCode": "QA_FAILED", "data": {"candidateId": "c1", "qa": {"errors": ["floating"]}}},
            "qa failed",
        )
        sig_a_dup = loop._failure_progress_signature(
            "mesh.generate",
            {"title": "s1", "primitives": []},
            {"errorCode": "INVALID_ARGUMENT", "data": {"candidateId": "c1", "validation": {"issues": [{"code": "MIN_SIZE", "field": "size"}]}}},
            "invalid",
        )
        self.assertNotEqual(sig_a, sig_b)
        self.assertEqual(sig_a, sig_a_dup)

        # B2: candidate-chain recovery clears unmutated prior mesh.generate failure strictly in same (project, session, candidate)
        prior_fail = {
            "tool": "mesh.generate",
            "target": "",
            "projectId": "proj_a",
            "sessionId": "sess_1",
            "candidateId": "mcand_1",
            "errorCode": "INVALID_ARGUMENT",
            "status": "rejected",
            "mutated": False,
            "effect": "create",
            "writeIntentDigest": "d1",
            "callId": "call_1",
        }
        kept_ok, rec_ok = loop._reconcile_recovered_write_failures(
            [prior_fail],
            tool_name="mesh.generate",
            op_target="draft_9",
            data={"localSaved": True, "candidateId": "mcand_1", "recoveredFromCandidateId": "mcand_1"},
            write_intent_digest="d2",
            project_id="proj_a",
            studio_id="",
            call_id="call_2",
            write_ok=True,
            write_mutated=True,
            write_verified=True,
            session_id="sess_1",
            args={"candidateId": "mcand_1"},
        )
        self.assertEqual(kept_ok, [])
        self.assertEqual(len(rec_ok), 1)
        # Cross-project / cross-session / mutated / non-mesh must NOT be recovered
        for bad_fail, bad_kwargs in (
            ({**prior_fail, "projectId": "proj_b"}, {"project_id": "proj_a", "session_id": "sess_1"}),
            ({**prior_fail, "sessionId": "sess_2"}, {"project_id": "proj_a", "session_id": "sess_1"}),
            ({**prior_fail, "candidateId": "mcand_other"}, {"project_id": "proj_a", "session_id": "sess_1"}),
            ({**prior_fail, "mutated": True}, {"project_id": "proj_a", "session_id": "sess_1"}),
            ({**prior_fail, "tool": "scene.patch"}, {"project_id": "proj_a", "session_id": "sess_1"}),
        ):
            kept_bad, rec_bad = loop._reconcile_recovered_write_failures(
                [bad_fail],
                tool_name="mesh.generate",
                op_target="draft_9",
                data={"localSaved": True, "candidateId": "mcand_1", "recoveredFromCandidateId": "mcand_1"},
                write_intent_digest="d2",
                studio_id="",
                call_id="call_2",
                write_ok=True,
                write_mutated=True,
                write_verified=True,
                args={"candidateId": "mcand_1"},
                **bad_kwargs,
            )
            self.assertEqual(len(kept_bad), 1)
            self.assertEqual(rec_bad, [])

        # B3: deferred create binding ONLY for server-minted create asset with explicit goalId (one-to-one, same project)
        minted_ev = {
            "callId": "cm1",
            "goalId": "g1",
            "projectId": "proj_a",
            "tool": "mesh.generate",
            "effect": "create",
            "target": "draft_real_1",
            "targetAliases": ["draft_real_1"],
            "mutated": True,
            "verified": True,
            "serverMintedCreate": True,
            "serverMintedId": "draft_real_1",
            "stale": False,
        }
        cov_b3, unsat_b3 = delivery.evaluate_goals(
            [{"id": "g1", "target": "mesh_draft_custom_item", "effect": "create"}],
            goal_evidence=[minted_ev],
            project_id="proj_a",
        )
        self.assertEqual(cov_b3, "satisfied")
        self.assertEqual(unsat_b3, [])
        # Cross-project rejected; explicit non-minted ID (serverMintedCreate=False) rejected
        cov_b3_x, _ = delivery.evaluate_goals(
            [{"id": "g1", "target": "mesh_draft_custom_item", "effect": "create"}],
            goal_evidence=[dict(minted_ev, projectId="proj_b")],
            project_id="proj_a",
        )
        self.assertEqual(cov_b3_x, "incomplete")
        cov_b3_exp, _ = delivery.evaluate_goals(
            [{"id": "g1", "target": "other_preset", "effect": "create"}],
            goal_evidence=[dict(minted_ev, tool="effect.create", target="qa_frost", targetAliases=["qa_frost"], serverMintedCreate=False, serverMintedId="")],
            project_id="proj_a",
        )
        self.assertEqual(cov_b3_exp, "incomplete")

        # C: EVIDENCE_MISMATCH structured diagnostics when run goal receives offline effect.preview
        prev_ev = {
            "callId": "cp1",
            "goalId": "g_run",
            "projectId": "proj_a",
            "tool": "effect.preview",
            "effect": "read",
            "target": "vfx_frost_burst",
            "targetAliases": ["vfx_frost_burst"],
            "mutated": False,
            "verified": True,
            "previewFidelity": "approximate_preview",
            "engineTriggered": False,
            "stale": False,
        }
        cov_c, unsat_c = delivery.evaluate_goals(
            [{"id": "g_run", "target": "vfx_frost_burst", "effect": "run"}],
            goal_evidence=[prev_ev],
            project_id="proj_a",
        )
        self.assertEqual(cov_c, "incomplete")
        self.assertEqual(unsat_c[0]["errorCode"], "EVIDENCE_MISMATCH")
        self.assertEqual(unsat_c[0]["requiredEffect"], "run")
        self.assertEqual(unsat_c[0]["observedEffect"], "read")
        self.assertEqual(unsat_c[0]["previewFidelity"], "approximate_preview")
        self.assertIs(unsat_c[0]["engineTriggered"], False)
        self.assertIs(unsat_c[0]["canReviseGoal"], True)


if __name__ == "__main__":
    unittest.main()
