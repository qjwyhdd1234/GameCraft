"""Batch 3.1 runtime regression tests: A1 (dedupe/cache/undo), E2 (approval/project switch/RO batch), and F1 (integration)."""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from gas.agent.orchestrator import AgentOrchestrator
from gas.agent.runtime import authz, operations, tools, transactions
from gas.agent.runtime.contracts import digest, infer_read_query_key
from gas.agent.runtime.providers import Provider
from gas.config import ConfigStore
from gas.db import StudioDB


def _make_runtime(tmp_dir: Path):
    root_a = tmp_dir / "project_a"
    root_b = tmp_dir / "project_b"
    root_a.mkdir(parents=True, exist_ok=True)
    root_b.mkdir(parents=True, exist_ok=True)
    cfg = ConfigStore(tmp_dir / "config.json")
    pid_a = cfg.add_project(str(root_a))["activeProjectId"]
    cfg.save(
        {
            **cfg.load(),
            "engine": {
                "provider": "openai_compat",
                "model": "gpt-test",
                "effort": "high",
                "openaiBaseUrl": "http://127.0.0.1:1/v1",
                "openaiApiKey": "fictional",
            },
        }
    )
    db = StudioDB(tmp_dir / "db.sqlite")
    sid_a = db.create_session(pid_a)["id"]
    agent = AgentOrchestrator(cfg, db, MagicMock())
    return cfg, db, agent, pid_a, sid_a, root_a, root_b


async def _run_scripted(agent, sid, text, decisions, **kw):
    queue = list(decisions)
    prompts = []

    async def _ask(system, prompt, images=()):
        parsed = json.loads(prompt)
        prompts.append(parsed)
        item = queue.pop(0)
        if callable(item):
            item = item(parsed)
        if isinstance(item, BaseException):
            raise item
        return {"text": json.dumps(item, ensure_ascii=False), "reported_model": "gpt-test"}

    with patch.object(Provider, "ask", new=AsyncMock(side_effect=_ask)):
        res = await agent.run_turn(session_id=sid, user_text=text, allow_studio=False, **kw)
    return res, prompts


class Batch31RuntimeA1E2F1Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name).resolve()
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "GAMECRAFT_DATA_DIR": str(self.data),
                    "GAME_AGENT_STUDIO_DATA_DIR": str(self.data),
                    "DREAMCRAFT_DATA_DIR": str(self.data),
                },
            )
        )
        self.enterContext(patch("gas.config.APP_DATA_DIR", self.data))
        self.enterContext(patch("gas.agent.runtime.delivery.record_turn_diagnostic"))
        (
            self.cfg,
            self.db,
            self.agent,
            self.pid_a,
            self.sid_a,
            self.root_a,
            self.root_b,
        ) = _make_runtime(self.data)

    # ------------------------------------------------------------------
    # A1: Idempotent replay, partial failure receipt/task consistency, undo scope & replay
    # ------------------------------------------------------------------

    async def test_n08_replay_zero_duplicate_write_and_partial_failure_undo_only_succeeded(self) -> None:
        (self.root_a / "taken.txt").write_text("existing", encoding="utf-8")
        decisions = [
            {
                "kind": "call",
                "tool": "project.create",
                "args": {"path": "ok.txt", "content": "OK"},
                "goals": [
                    {"id": "g1", "target": "ok.txt", "effect": "create"},
                    {"id": "g2", "target": "taken.txt", "effect": "create"},
                ],
                "final": False,
            },
            {
                "kind": "call",
                "tool": "project.create",
                "args": {"path": "taken.txt", "content": "OVERWRITE"},
                "final": False,
            },
            {"kind": "finish", "message": "ok.txt created, taken.txt already exists."},
        ]
        res, prompts = await _run_scripted(
            self.agent, self.sid_a, "create ok.txt and taken.txt", decisions, request_id="rq_n08"
        )
        self.assertEqual(res["status"], "partial")
        self.assertFalse(res["workflow"]["gate"]["passed"])
        self.assertTrue(res["undoable"])
        self.assertTrue((self.root_a / "ok.txt").exists())
        self.assertEqual((self.root_a / "taken.txt").read_text(encoding="utf-8"), "existing")

        # Same requestId replay never calls model or rewrites disk.
        replay, replay_prompts = await _run_scripted(
            self.agent, self.sid_a, "create ok.txt and taken.txt", [], request_id="rq_n08"
        )
        self.assertEqual(replay["runId"], res["runId"])
        self.assertEqual(replay["status"], "partial")
        self.assertEqual(replay_prompts, [])
        self.assertEqual(len(prompts), 3)

        # Undo affects only succeeded ok.txt; taken.txt remains untouched.
        undone = await transactions.undo(
            self.agent, self.pid_a, self.sid_a, res["operationReceipt"]["undoToken"]
        )
        self.assertTrue(undone["ok"])
        self.assertEqual(len(undone["undoneOperationIds"]), 1)
        self.assertFalse((self.root_a / "ok.txt").exists())
        self.assertEqual((self.root_a / "taken.txt").read_text(encoding="utf-8"), "existing")

        # Replaying old undo token after undo must fail without modifying anything.
        with self.assertRaises(ValueError):
            await transactions.undo(
                self.agent, self.pid_a, self.sid_a, res["operationReceipt"]["undoToken"]
            )

    def test_n09_read_query_keys_preserve_case_and_separate_rays_frames_candidates(self) -> None:
        ctx = {"projectId": self.pid_a, "studioId": "st_1"}
        k_lower = infer_read_query_key("script.inspect", {"studioPath": "ServerScriptService/main.luau"}, ctx)
        k_upper = infer_read_query_key("script.inspect", {"studioPath": "ServerScriptService/Main.luau"}, ctx)
        self.assertNotEqual(k_lower, k_upper)

        k_ray_1 = infer_read_query_key("scene.probe", {"kind": "ground", "origin": [0, 5, 0], "direction": [0, -1, 0]}, ctx)
        k_ray_2 = infer_read_query_key("scene.probe", {"kind": "ground", "origin": [1, 5, 0], "direction": [0, -1, 0]}, ctx)
        self.assertNotEqual(k_ray_1, k_ray_2)

        k_frame_1 = infer_read_query_key("scene.resolve", {"obsId": "o1", "frameId": 1, "generation": 1, "candidate": "A"}, ctx)
        k_frame_2 = infer_read_query_key("scene.resolve", {"obsId": "o1", "frameId": 2, "generation": 1, "candidate": "A"}, ctx)
        k_cand_2 = infer_read_query_key("scene.resolve", {"obsId": "o1", "frameId": 1, "generation": 1, "candidate": "B"}, ctx)
        self.assertNotEqual(k_frame_1, k_frame_2)
        self.assertNotEqual(k_frame_1, k_cand_2)

    async def test_n09_dual_case_distinct_targets_counted_separately(self) -> None:
        decisions = [
            {
                "kind": "call",
                "tool": "project.create",
                "args": {"path": "item_a.txt", "content": "A"},
                "goals": [
                    {"id": "g1", "target": "item_a.txt", "effect": "create"},
                    {"id": "g2", "target": "Item_A.txt", "effect": "create"},
                ],
                "final": False,
            },
            {"kind": "finish", "message": "only lowercase written"},
        ]
        res, _ = await _run_scripted(self.agent, self.sid_a, "dual targets", decisions, request_id="rq_n09_dual")
        self.assertEqual(res["goalCoverage"], "incomplete")
        self.assertEqual(res["status"], "partial")
        self.assertFalse(res["allGoalsVerified"])

    async def test_n29_empty_op_id_rejected_and_already_undone_token_rejected(self) -> None:
        r1, _ = await _run_scripted(
            self.agent,
            self.sid_a,
            "create one.txt",
            [
                {"kind": "call", "tool": "project.create", "args": {"path": "one.txt", "content": "1"}, "final": True}
            ],
            request_id="rq_n29_1",
        )
        ops = self.agent.journal.list_recent_operations(self.sid_a, self.pid_a, undoable_only=True)
        self.assertEqual(len(ops), 1)
        op_id = ops[0]["operationId"]
        turn_id = r1["runId"]

        # Empty/None/whitespace operationId must never broaden to turn-level undo.
        for bad_op_id in ("", "   ", None):
            with self.assertRaises(ValueError):
                await transactions.undo(
                    self.agent, self.pid_a, self.sid_a, turn_id, operation_id=bad_op_id, scope="operation"
                )
        for bad_args in (
            {"operationId": "", "turnId": turn_id, "scope": "operation"},
            {"operationId": "   ", "scope": "operation"},
            {"scope": "operation"},
            {},
        ):
            out = await operations.invoke(
                self.agent,
                "operation.undo",
                bad_args,
                {"sessionId": self.sid_a, "projectId": self.pid_a, "runId": "run_cur"},
            )
            self.assertFalse(out["ok"])
            self.assertEqual(out["status"], "rejected")
        self.assertTrue((self.root_a / "one.txt").exists())

        # Undo once succeeds; repeating via operation.undo or old token is rejected.
        ok_undo = await operations.invoke(
            self.agent,
            "operation.undo",
            {"operationId": op_id, "scope": "operation"},
            {"sessionId": self.sid_a, "projectId": self.pid_a, "runId": "run_cur"},
        )
        self.assertTrue(ok_undo["ok"])
        self.assertFalse((self.root_a / "one.txt").exists())

        replay_undo = await operations.invoke(
            self.agent,
            "operation.undo",
            {"operationId": op_id, "scope": "operation"},
            {"sessionId": self.sid_a, "projectId": self.pid_a, "runId": "run_cur"},
        )
        self.assertFalse(replay_undo["ok"])
        self.assertEqual(replay_undo["code"], "not_undoable")
        with self.assertRaises(ValueError):
            await transactions.undo(self.agent, self.pid_a, self.sid_a, turn_id)

    # ------------------------------------------------------------------
    # E2: Approvals, project switch isolation (X15), read-only batch rejection (N02)
    # ------------------------------------------------------------------

    async def test_n03_approval_guards_expiry_missing_version_args_change_scope_and_replay(self) -> None:
        args = {"path": "guarded.txt", "baseVersion": "v1", "oldText": "a", "newText": "b"}
        tool = "project.patch"
        appr = self.agent.journal.create_approval(
            self.sid_a,
            self.pid_a,
            tool,
            digest([tool, args]),
            target="guarded.txt",
            target_version="v1",
            ttl_sec=60.0,
        )
        base_ctx = {
            "sessionId": self.sid_a,
            "projectId": self.pid_a,
            "root": self.root_a,
            "mode": "agent",
            "context_ok": lambda: True,
        }
        # Missing version when approval pins targetVersion="v1" must be rejected.
        args_no_ver = {"path": "guarded.txt", "oldText": "a", "newText": "b"}
        v_missing = authz.authorize_operation(base_ctx, tool, args_no_ver, approval=appr)
        self.assertFalse(v_missing["allowed"])
        self.assertEqual(v_missing["code"], "approval_args_changed")

        # Directly verify missing version even if digest matched (defense-in-depth).
        appr_no_ver_digest = {**appr, "argsDigest": digest([tool, args_no_ver])}
        v_stale = authz.authorize_operation(base_ctx, tool, args_no_ver, approval=appr_no_ver_digest)
        self.assertFalse(v_stale["allowed"])
        self.assertEqual(v_stale["code"], "approval_stale")

        # Expired approval rejected.
        expired = self.agent.journal.create_approval(
            self.sid_a, self.pid_a, tool, digest([tool, args]), target="guarded.txt", target_version="v1", ttl_sec=-1.0
        )
        v_exp = authz.authorize_operation(base_ctx, tool, args, approval=expired)
        self.assertFalse(v_exp["allowed"])
        self.assertEqual(v_exp["code"], "approval_expired")

        # Cross-session / cross-project rejected.
        sid_other = self.db.create_session(self.pid_a)["id"]
        v_sess = authz.authorize_operation({**base_ctx, "sessionId": sid_other}, tool, args, approval=appr)
        self.assertFalse(v_sess["allowed"])
        self.assertEqual(v_sess["code"], "approval_scope_mismatch")

        # Args change rejected.
        args_changed = {**args, "newText": "evil"}
        v_args = authz.authorize_operation(base_ctx, tool, args_changed, approval=appr)
        self.assertFalse(v_args["allowed"])
        self.assertEqual(v_args["code"], "approval_args_changed")

        # Single atomic consume succeeds once, replay fails.
        c1 = self.agent.journal.verify_and_consume_approval(
            appr["id"],
            session=self.sid_a,
            project=self.pid_a,
            tool=tool,
            args_digest=digest([tool, args]),
            target_version="v1",
            run_id="run_1",
        )
        self.assertTrue(c1["ok"])
        c2 = self.agent.journal.verify_and_consume_approval(
            appr["id"],
            session=self.sid_a,
            project=self.pid_a,
            tool=tool,
            args_digest=digest([tool, args]),
            target_version="v1",
            run_id="run_2",
        )
        self.assertFalse(c2["ok"])
        self.assertEqual(c2["code"], "invalid_state")

    async def test_x15_project_switch_invalidates_pending_plan_approval_and_undo(self) -> None:
        r1, _ = await _run_scripted(
            self.agent,
            self.sid_a,
            "create p1.txt",
            [
                {"kind": "call", "tool": "project.create", "args": {"path": "p1.txt", "content": "P1"}, "final": True}
            ],
            request_id="rq_x15_1",
        )
        appr = self.agent.journal.create_approval(
            self.sid_a, self.pid_a, "project.create", digest(["project.create", {"path": "x.txt", "content": "X"}])
        )
        self.agent.journal.save_pending_plan(self.sid_a, self.pid_a, r1["runId"], "plan", "msg", {"files": ["p1.txt"]})

        # Switch active project to project_b.
        pid_b = self.cfg.add_project(str(self.root_b))["activeProjectId"]
        sid_b = self.db.create_session(pid_b)["id"]

        # Old pending plan, approval, and undo are completely isolated/invalid after switch.
        self.assertIsNone(self.agent.journal.get_active_pending_plan(sid_b, pid_b))
        self.assertIsNone(self.agent.journal.find_operation_for_undo(sid_b, pid_b, turn_id=r1["runId"]))
        c_sw = self.agent.journal.verify_and_consume_approval(
            appr["id"],
            session=sid_b,
            project=pid_b,
            tool="project.create",
            args_digest=digest(["project.create", {"path": "x.txt", "content": "X"}]),
            run_id="run_b",
        )
        self.assertFalse(c_sw["ok"])
        self.assertEqual(c_sw["code"], "scope_mismatch")
        with self.assertRaises(ValueError):
            await transactions.undo(self.agent, self.pid_a, self.sid_a, r1["runId"])
        self.assertTrue((self.root_a / "p1.txt").exists())

    async def test_n02_readonly_preview_worker_mixed_observe_batch_rejected_zero_writes(self) -> None:
        mixed_batch = {
            "kind": "observe",
            "calls": [
                {"tool": "project.list", "args": {}},
                {"tool": "project.create", "args": {"path": "bad.txt", "content": "NO"}},
            ],
        }
        for label, extra in (
            ("ask", {"mode": "ask"}),
            ("preview", {"mode": "agent", "preview_only": True}),
            ("worker", {"mode": "agent", "system_prompt_extra": "worker mode"}),
        ):
            with self.subTest(label=label):
                sid = self.db.create_session(self.pid_a)["id"]
                res, prompts = await _run_scripted(
                    self.agent,
                    sid,
                    f"mixed batch {label}",
                    [mixed_batch, {"kind": "finish", "message": "rejected"}],
                    request_id=f"rq_n02_{label}",
                    **extra,
                )
                self.assertEqual(res["status"], "answered")
                self.assertFalse((self.root_a / "bad.txt").exists())
                self.assertFalse(res["mutated"])
                last_res = prompts[1]["results"][-1]
                self.assertFalse(last_res["ok"])
                self.assertEqual(last_res["status"], "rejected")

    async def test_probe_tool_catalog_four_modes(self) -> None:
        for mode in ("agent", "ask", "preview", "worker"):
            reg = tools.registry(
                {
                    "mode": "ask" if mode == "ask" else "agent",
                    "previewOnly": mode == "preview",
                    "worker": mode == "worker",
                    "allowStudio": True,
                    "studioId": "fake",
                    "studioEditBound": True,
                    "studioMode": "Edit",
                }
            )
            if mode == "agent":
                self.assertTrue({"model.create", "scene.place_model", "stage.edit", "stage.refine", "operation.undo"} <= reg.keys())
            elif mode in ("ask", "preview"):
                self.assertFalse({"model.create", "stage.edit", "scene.place_model", "operation.undo"} & reg.keys())
            elif mode == "worker":
                self.assertNotIn("operation.undo", reg)

    def test_vfx_entities_integration_catalog_and_authz(self) -> None:
        base_ctx = {
            "mode": "agent",
            "previewOnly": False,
            "worker": False,
            "allowStudio": True,
            "studioId": "st_fake",
            "studioEditBound": True,
            "studioMode": "Edit",
            "projectId": self.pid_a,
            "sessionId": self.sid_a,
            "root": self.root_a,
            "context_ok": lambda: True,
        }
        # Agent mode exposes live VFX/entity tools, hides raw vfx.undo / entity.undo.
        reg_agent = tools.registry(base_ctx)
        self.assertTrue({"vfx.attach", "vfx.trigger", "vfx.remove", "entity.inspect", "entity.apply"} <= reg_agent.keys())
        self.assertFalse({"vfx.undo", "entity.undo"} & reg_agent.keys())

        # Ask / preview modes expose entity.inspect only, never writes.
        for ro_patch in ({"mode": "ask"}, {"previewOnly": True}):
            reg_ro = tools.registry({**base_ctx, **ro_patch})
            self.assertIn("entity.inspect", reg_ro)
            self.assertFalse({"vfx.attach", "vfx.trigger", "vfx.remove", "entity.apply"} & reg_ro.keys())
            for wtool in ("vfx.attach", "vfx.trigger", "vfx.remove", "entity.apply"):
                v = authz.authorize_operation({**base_ctx, **ro_patch}, wtool, {"targetObjectId": "Lamp", "path": "Workspace/Hero"})
                self.assertFalse(v["allowed"])
                self.assertEqual(v["code"], "read_only")

        # Studio offline hides and blocks VFX/entity tools.
        reg_off = tools.registry({**base_ctx, "studioId": ""})
        self.assertFalse({"vfx.attach", "vfx.trigger", "vfx.remove", "entity.inspect", "entity.apply"} & reg_off.keys())
        v_off = authz.authorize_operation({**base_ctx, "studioId": ""}, "vfx.attach", {"targetObjectId": "Lamp"})
        self.assertFalse(v_off["allowed"])
        self.assertEqual(v_off["code"], "studio_unavailable")

        # Locked targets block VFX and entity edits.
        v_lock_vfx = authz.authorize_operation({**base_ctx, "lockedObjects": ["Workspace/Lamp"]}, "vfx.attach", {"targetObjectId": "Workspace/Lamp"})
        self.assertFalse(v_lock_vfx["allowed"])
        self.assertEqual(v_lock_vfx["code"], "locked")
        v_lock_ent = authz.authorize_operation({**base_ctx, "lockedObjects": ["Workspace/Hero"]}, "entity.apply", {"path": "Workspace/Hero", "changes": {"WalkSpeed": 20}})
        self.assertFalse(v_lock_ent["allowed"])
        self.assertEqual(v_lock_ent["code"], "locked")

    async def test_b1_01_decide_forwards_image_specs_and_rejects_tampered_pixels(self) -> None:
        import hashlib
        from PIL import Image
        from gas.agent.runtime import loop as loop_mod, providers

        vis = self.data / "tamper.png"
        Image.new("RGB", (16, 16), "red").save(vis)
        expected_sha = hashlib.sha256(vis.read_bytes()).hexdigest()
        ctx = {
            "runId": "run_b1_test",
            "_pendingVisualAttachments": [
                {"path": str(vis), "evidenceId": "ev_b1", "sha256": expected_sha, "bytes": vis.stat().st_size}
            ],
        }
        # Mutate bytes after queueing.
        Image.new("RGB", (16, 16), "blue").save(vis)
        sent = []
        provider = providers.Provider({}, "openai_compat", "offline-fixture", "default")

        async def _fake_api(system, prompt, images):
            sent.extend(images)
            return {"text": "{}"}

        provider._api = _fake_api
        with self.assertRaises(providers.PlanningFailure):
            await loop_mod.decide(provider, "check image", MagicMock(), ctx, MagicMock())
        self.assertEqual(sent, [])
        self.assertEqual(ctx.get("providerReceivedImages", []), [])

    async def test_b3_01_delivery_attaches_visual_comparison_receipt(self) -> None:
        from PIL import Image
        import io
        from gas.agent.runtime import delivery, evidence
        from gas.agent.telemetry import TurnMetricsAccumulator

        def _png_bytes(color):
            buf = io.BytesIO()
            Image.new("RGB", (16, 16), color).save(buf, format="PNG")
            return buf.getvalue()

        self.agent.journal.accept(
            self.sid_a, self.pid_a, "rq_b3_cmp", "h_b3", {"studio": {}, "projectBinding": "b", "worker": False}
        )
        with self.agent.journal.connect() as c:
            row = c.execute(
                "SELECT run FROM agent_runs WHERE session=? AND request=?", (self.sid_a, "rq_b3_cmp")
            ).fetchone()
            rid = row["run"]
        cam = {"position": [0.0, 10.0, 20.0], "lookVector": [0.0, -0.4, -0.9], "fov": 70.0, "viewportSize": [640, 360]}
        ev_before = evidence.save_screenshot_evidence(
            self.data, self.pid_a, self.sid_a, rid, _png_bytes((20, 40, 80)),
            studio_id="st1", scene_identity_key="sc1", generation=1, frame_id=10, source_sequence=10,
            camera=cam, captured_at=1700000001.0,
        )
        ev_after = evidence.save_screenshot_evidence(
            self.data, self.pid_a, self.sid_a, rid, _png_bytes((40, 80, 120)),
            studio_id="st1", scene_identity_key="sc1", generation=1, frame_id=11, source_sequence=11,
            camera=cam, captured_at=1700000002.0,
        )
        ctx = {
            "runId": rid,
            "sessionId": self.sid_a,
            "projectId": self.pid_a,
            "operationId": "op_b3_cmp",
            "mode": "agent",
            "worker": False,
            "dataDir": self.data,
        }
        cmp_res = await evidence.invoke(
            self.agent,
            "evidence.compare",
            {"beforeEvidenceId": ev_before["evidenceId"], "afterEvidenceId": ev_after["evidenceId"]},
            ctx,
        )
        self.assertTrue(cmp_res["ok"] and cmp_res["data"]["comparable"], cmp_res)
        ctx["lastVisualComparison"] = dict(cmp_res["data"])
        acc = TurnMetricsAccumulator(provider="openai_compat", model="gpt-test", effort="high", lane="agent_runtime")
        res = delivery.finish(
            self.agent,
            ctx,
            "answered",
            "comparison done",
            [],
            acc.finalize(duration_sec=0.1),
            {"content": "compare"},
            exit_kind="finish",
        )
        op = res["operationReceipt"]
        vc = op.get("visualComparison")
        self.assertIsInstance(vc, dict)
        self.assertTrue(vc["comparable"])
        self.assertEqual(vc["operationId"], "op_b3_cmp")
        self.assertTrue(op.get("beforeImageUrl") and op.get("afterImageUrl"), op)
        self.assertIn(ev_before["evidenceId"], op["beforeImageUrl"])
        self.assertIn(ev_after["evidenceId"], op["afterImageUrl"])
        self.assertIn("op_b3_cmp", op["beforeImageUrl"])

    async def test_c2_c3_operation_undo_map_item_and_atmosphere_real_factory(self) -> None:
        import sys as _sys
        from types import SimpleNamespace
        from gas.agent.creator_workbench_tools import workbench_service
        from gas.engines.map_editor import MapEditorEngine, scatter_request

        tests_dir = str(Path(__file__).resolve().parent)
        if tests_dir not in _sys.path:
            _sys.path.insert(0, tests_dir)
        from test_batch31_map_scene_c1c3 import _MapFakeBridge

        bridge = _MapFakeBridge()
        real_agent = SimpleNamespace(
            journal=self.agent.journal,
            write_lock=self.agent.write_lock,
            studio_bridge=bridge,
        )
        me = workbench_service(MapEditorEngine, self.data)
        pre = await scatter_request(
            me,
            {
                "projectId": self.pid_a,
                "region": [10, -20, 40, 20],
                "assetIds": ["camp_pine_tree"],
                "maxItems": 3,
                "density": 0.03,
                "minSpacing": 6,
                "seed": 7,
            },
            apply=False,
            bridge=bridge,
        )
        self.assertTrue(pre["ok"], pre)
        applied = await scatter_request(
            me,
            {"projectId": self.pid_a, "planId": pre["planId"], "previewDigest": pre["previewDigest"]},
            apply=True,
            bridge=bridge,
        )
        self.assertTrue(applied["ok"], applied)
        bid = applied["batchId"]
        ids = [obj["objectId"] for obj in applied["objects"]]
        self.assertGreaterEqual(len(ids), 2)

        # Real registry + real transactions.execute + real workbench_service (no mock factory).
        self.agent.journal.accept(
            self.sid_a, self.pid_a, "rq_map_undo_real", "h_mu", {"studio": {}, "projectBinding": "b", "worker": False}
        )
        with self.agent.journal.connect() as c:
            rid = c.execute(
                "SELECT run FROM agent_runs WHERE session=? AND request=?", (self.sid_a, "rq_map_undo_real")
            ).fetchone()["run"]
        ctx = {
            "sessionId": self.sid_a,
            "projectId": self.pid_a,
            "runId": rid,
            "dataDir": self.data,
            "studioId": bridge.studio_id,
            "mode": "agent",
            "allowStudio": True,
            "studioMode": "Edit",
            "studioEditBound": True,
            "context_ok": lambda: True,
        }
        reg = tools.registry(ctx)
        dec_item = SimpleNamespace(
            tool="operation.undo",
            args={"scope": "map_item", "batchId": bid, "itemObjectId": ids[0]},
            kind="call",
        )
        r_item = await transactions.execute(real_agent, ctx, dec_item, reg, 1)
        self.assertTrue(r_item["ok"], r_item)
        self.assertNotIn(ids[0], bridge.objects)
        self.assertIn(ids[1], bridge.objects)

        # Cross-project rejection (no deletion).
        dec_cross = SimpleNamespace(
            tool="operation.undo",
            args={"scope": "map_item", "batchId": bid, "itemObjectId": ids[1]},
            kind="call",
        )
        r_cross = await transactions.execute(real_agent, {**ctx, "projectId": "other_proj"}, dec_cross, reg, 2)
        self.assertFalse(r_cross["ok"], r_cross)
        self.assertIn(ids[1], bridge.objects)

        # Atmosphere: apply two presets, reject stale opId, undo top opId via real factory.
        atmo_1 = await me.apply_atmosphere_preset(bridge, "outdoor_daylight", project_id=self.pid_a)
        atmo_2 = await me.apply_atmosphere_preset(bridge, "rainy_night", project_id=self.pid_a)
        self.assertTrue(atmo_1["ok"] and atmo_2["ok"])

        dec_atmo_old = SimpleNamespace(
            tool="operation.undo",
            args={"scope": "atmosphere", "atmosphereOpId": atmo_1["opId"]},
            kind="call",
        )
        r_atmo_old = await transactions.execute(real_agent, ctx, dec_atmo_old, reg, 3)
        self.assertFalse(r_atmo_old["ok"], r_atmo_old)
        self.assertEqual(r_atmo_old.get("code"), "stale_atmosphere_op", r_atmo_old)

        dec_atmo_top = SimpleNamespace(
            tool="operation.undo",
            args={"scope": "atmosphere", "atmosphereOpId": atmo_2["opId"]},
            kind="call",
        )
        r_atmo_top = await transactions.execute(real_agent, ctx, dec_atmo_top, reg, 4)
        self.assertTrue(r_atmo_top["ok"], r_atmo_top)

        # Offline Studio rejects map_item cleanly.
        r_off = await operations.invoke(
            real_agent,
            "operation.undo",
            {"scope": "map_item", "itemObjectId": ids[1]},
            {**ctx, "studioId": ""},
        )
        self.assertFalse(r_off["ok"])
        self.assertEqual(r_off["code"], "studio_unavailable")

        # Invalid context_ok blocks map_item undo before delete.
        r_ctx_bad = await operations.invoke(
            real_agent,
            "operation.undo",
            {"scope": "map_item", "batchId": bid, "itemObjectId": ids[1]},
            {**ctx, "context_ok": lambda: False},
        )
        self.assertFalse(r_ctx_bad["ok"])
        self.assertIn(ids[1], bridge.objects)


if __name__ == "__main__":
    unittest.main()
