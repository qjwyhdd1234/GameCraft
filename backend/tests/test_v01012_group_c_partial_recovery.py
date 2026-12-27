"""v0.10.12 Group C regression tests: conflictDiagnostics and 3-way X/Y/Z safe partial recovery (R-C01 ~ R-C05)."""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from gas.agent.orchestrator import AgentOrchestrator
from gas.agent.runtime import operations, project as files, tools as rtools, transactions
from gas.agent.runtime.providers import Provider
from gas.config import ConfigStore
from gas.db import StudioDB


def _assert_no_secrets(test: unittest.TestCase, obj: object, path: str = "root") -> None:
    forbidden = {"undoToken", "_internalUndoToken", "candidateContent", "sourceUndoToken"}
    if isinstance(obj, dict):
        for k, v in obj.items():
            test.assertNotIn(str(k), forbidden, f"Forbidden key {k!r} leaked at {path}.{k}")
            _assert_no_secrets(test, v, f"{path}.{k}")
    elif isinstance(obj, (list, tuple)):
        for idx, item in enumerate(obj):
            _assert_no_secrets(test, item, f"{path}[{idx}]")
    elif isinstance(obj, str):
        test.assertNotIn('"undoToken"', obj, f"undoToken JSON leaked in string at {path}")
        test.assertNotIn("'_internalUndoToken'", obj, f"_internalUndoToken leaked in string at {path}")


class GroupCPartialRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name).resolve()
        self.root_a = self.data / "proj_a"
        self.root_b = self.data / "proj_b"
        self.root_a.mkdir()
        self.root_b.mkdir()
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
        self.cfg = ConfigStore(self.data / "config.json")
        self.pid_a = self.cfg.add_project(str(self.root_a), "GameA", "web")["activeProjectId"]
        self.cfg.save(
            {
                **self.cfg.load(),
                "engine": {
                    "provider": "openai_compat",
                    "model": "gpt-test",
                    "effort": "high",
                    "openaiBaseUrl": "http://127.0.0.1:1/v1",
                    "openaiApiKey": "fictional",
                },
            }
        )
        self.db = StudioDB(self.data / "db.sqlite")
        self.sid_a = self.db.create_session(self.pid_a)["id"]
        self.bridge = MagicMock()
        self.agent = AgentOrchestrator(self.cfg, self.db, self.bridge)
        self.prompts: list[dict] = []
        self.ask_mock = AsyncMock(side_effect=AssertionError("unexpected Provider.ask"))
        self.enterContext(patch.object(Provider, "ask", new=self.ask_mock))

    def _script(self, items: list) -> None:
        queue = list(items)

        async def _respond(system: str, prompt: str, images=()):
            parsed = json.loads(prompt)
            self.prompts.append(parsed)
            if not queue:
                raise AssertionError(f"unexpected extra Provider.ask #{len(self.prompts)}")
            item = queue.pop(0)
            if callable(item):
                item = item(parsed)
            return {"text": json.dumps(item, ensure_ascii=False), "reported_model": "gpt-test"}

        self.ask_mock.side_effect = _respond

    async def _seed_and_patch(
        self,
        rel_path: str,
        initial_text: str,
        old_text: str,
        new_text: str,
        *,
        req_id: str = "seed_patch",
    ) -> tuple[str, str, str]:
        target = self.root_a / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        # The X/Y/Z fixtures include literal LF, CRLF and mixed byte sequences.
        # Platform newline translation would change the conflict being tested.
        target.write_bytes(initial_text.encode("utf-8"))

        def _do_patch(parsed: dict) -> dict:
            rd = next(r for r in reversed(parsed["results"]) if r.get("tool") == "project.read")
            ver = rd.get("version") or (rd.get("data") or {}).get("version")
            return {
                "kind": "call",
                "tool": "project.patch",
                "args": {
                    "path": rel_path,
                    "baseVersion": ver,
                    "oldText": old_text,
                    "newText": new_text,
                },
                "final": False,
            }

        self._script(
            [
                {"kind": "observe", "tool": "project.read", "args": {"path": rel_path}},
                _do_patch,
                {"kind": "finish", "message": "已调整速度。", "outcome": "completed"},
            ]
        )
        res = await self.agent.run_turn(
            session_id=self.sid_a,
            user_text="把玩家移动速度调快一点，其他都别改。",
            mode="agent",
            allow_studio=False,
            request_id=req_id,
        )
        self.assertEqual(res["status"], "completed")
        rid = res["runId"]
        ops = [op for op in self.agent.journal.writes(rid) if op["tool"] == "project.patch"]
        self.assertEqual(len(ops), 1)
        op_id = ops[0]["id"]
        undo_tok = json.loads(ops[0]["result"])["undoToken"]
        return rid, op_id, undo_tok

    async def test_http_recover_preview_confirm_replay_and_undo_after_restart(self) -> None:
        from fastapi.testclient import TestClient
        from gas.app import create_app, get_local_auth_token

        x = "const speed = 660;\nconst jump = 420;\n"
        rid, oid, secret = await self._seed_and_patch("game.js", x, "660", "760")
        path = self.root_a / "game.js"
        z = "// 人工改动\n" + x.replace("660", "760")
        path.write_bytes(z.encode("utf-8"))
        hdr = {"X-GameCraft-Token": get_local_auth_token()}
        def connect():
            return TestClient(create_app(config_store=self.cfg, db=self.db),
                              base_url="http://127.0.0.1", client=("127.0.0.1", 1234))
        c = connect()
        ids = {"sessionId": self.sid_a, "projectId": self.pid_a}
        def post(endpoint, **fields):
            result = c.post("/api/agent/" + endpoint, json={**ids, **fields}, headers=hdr)
            self.assertEqual(result.status_code, 200, result.text[:250])
            self.assertNotIn(secret, result.text)
            return result.json()

        conflict = post("undo", undoToken=rid, operationId=oid, scope="operation")
        self.assertFalse(conflict["ok"])
        self.assertTrue(conflict["conflictDiagnostics"]["partialRecoveryEligible"])
        self.assertEqual(conflict["conflictDiagnostics"]["operationId"], oid)
        self.assertEqual(c.post("/api/agent/recover", json={}).status_code, 403)
        preview = {"operationId": oid, "mode": "preview"}
        other = self.db.create_session(self.pid_a)["id"]
        self.assertFalse(post("recover", **preview, sessionId=other)["ok"])
        self.assertFalse(post("recover", **preview, undoToken=rid)["ok"])
        plan = post("recover", **preview)
        self.assertTrue(plan["ok"], plan)
        self.assertIn("660", plan["diffPreview"])
        self.assertIn("760", plan["diffPreview"])
        apply = dict(mode="apply", operationId=oid, recoveryPlanId=plan["recoveryPlanId"])
        self.assertFalse(post("recover", **apply)["ok"])
        self.assertFalse(post("recover", **apply, confirmed="true")["ok"])
        apply["confirmed"] = True
        self.assertFalse(post("recover", **apply, sessionId=other)["ok"])
        self.assertEqual(path.read_bytes().decode("utf-8"), z)
        z += "// 预览后又编辑\n"
        path.write_bytes(z.encode("utf-8"))
        self.assertFalse(post("recover", **apply)["ok"])
        self.assertEqual(path.read_bytes().decode("utf-8"), z)
        apply["recoveryPlanId"] = post("recover", **preview)["recoveryPlanId"]
        out = post("recover", **apply)
        self.assertTrue(out.get("ok") and out.get("verified") and out.get("mutated"), str(out)[:550])
        self.assertEqual(path.read_bytes().decode("utf-8"), z.replace("760", "660"))
        receipt = out["operationReceipt"]
        self.assertTrue(receipt["undoable"])
        self.assertEqual(receipt["recoverySource"]["operationId"], oid)
        self.assertEqual(receipt["recoverySource"]["turnId"], rid)
        self.assertEqual(receipt["recoverySource"], out["systemMessage"]["meta"]["operationReceipt"]["recoverySource"])
        self.assertEqual(receipt["undoToken"], out["systemMessage"]["meta"]["runId"])
        self.assertNotEqual(receipt["undoToken"], rid)
        self.assertNotIn("systemError", out["systemMessage"]["meta"])
        c.close()
        c = connect()
        self.assertFalse(post("recover", **apply)["ok"])
        restored = post("undo", undoToken=receipt["undoToken"], scope="turn")
        self.assertTrue(restored["ok"], restored)
        self.assertEqual(path.read_bytes().decode("utf-8"), z)
        self.assertFalse(post("recover", **apply)["ok"])
        self.assertEqual(path.read_bytes().decode("utf-8"), z)
        with self.agent.journal.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM agent_runs WHERE state='running'").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM agent_operations WHERE run NOT IN (SELECT run FROM agent_runs)").fetchone()[0], 0)
        c.close()

    def test_operation_recover_in_tool_catalog(self) -> None:
        entries = rtools.catalog(
            {"engineKind": "web", "allowStudio": False, "worker": False}
        )
        names = {e["name"] for e in entries}
        self.assertIn("operation.recover", names)
        self.assertIn("operation.undo", names)
        # Worker must NOT see operation.recover
        worker_entries = rtools.catalog(
            {"engineKind": "web", "allowStudio": False, "worker": True}
        )
        self.assertNotIn("operation.recover", {e["name"] for e in worker_entries})

    async def test_rc01_non_overlapping_comment_recovery_preserves_manual_edits(self) -> None:
        initial = "const config = {\n  speed: 660,\n  jump: 420,\n};\n"
        _rid, patch_op_id, _tok = await self._seed_and_patch(
            "src/game.js", initial, "speed: 660", "speed: 760", req_id="rc01_t1"
        )
        target = self.root_a / "src/game.js"
        # User adds multibyte Chinese + emoji comment and also tweaks unrelated jump value.
        manual_z = "// 玩家手改注释 🚀\nconst config = {\n  speed: 760,\n  jump: 500,\n};\n"
        target.write_bytes(manual_z.encode("utf-8"))
        z_bytes = target.read_bytes()

        # T2: model tries operation.undo -> rejected with conflictDiagnostics,
        # then previews recovery (no write), then applies recovery (independent compensation op).
        preview_plan: dict[str, str] = {}
        undo_diag_seen: list[dict] = []

        def _preview_step(parsed: dict) -> dict:
            undo_res = next(r for r in reversed(parsed["results"]) if r.get("tool") == "operation.undo")
            self.assertFalse(undo_res["ok"])
            self.assertFalse(undo_res["mutated"])
            diag = undo_res.get("conflictDiagnostics") or undo_res["data"]["conflictDiagnostics"]
            undo_diag_seen.append(diag)
            self.assertEqual(diag["scope"], "operation")
            self.assertEqual(diag["target"], "src/game.js")
            self.assertEqual(diag["operationId"], patch_op_id)
            self.assertFalse(diag["versionMatches"])
            self.assertTrue(diag["hasHistoricalUndoRecord"])
            self.assertFalse(diag["directUndoAvailable"])
            self.assertTrue(diag["trustedDiffAvailable"])
            self.assertTrue(diag["partialRecoveryEligible"])
            self.assertFalse(diag["overlapDetected"])
            self.assertTrue(diag["requiresUserConfirmation"])
            self.assertIn("660", diag["proposedDiffPreview"])
            self.assertIn("760", diag["proposedDiffPreview"])
            # Z must still be untouched byte-for-byte after rejected undo.
            self.assertEqual(target.read_bytes(), z_bytes)
            _assert_no_secrets(self, undo_res, "undo_conflict_res")
            return {
                "kind": "call",
                "tool": "operation.recover",
                "args": {"mode": "preview", "operationId": patch_op_id},
                "final": False,
            }

        def _apply_step(parsed: dict) -> dict:
            prev_res = next(r for r in reversed(parsed["results"]) if r.get("tool") == "operation.recover")
            self.assertTrue(prev_res["ok"])
            self.assertFalse(prev_res["mutated"])
            # Z must STILL be untouched byte-for-byte after preview!
            self.assertEqual(target.read_bytes(), z_bytes)
            plan_id = prev_res["data"]["recoveryPlanId"]
            self.assertTrue(plan_id.startswith("rec_"))
            self.assertTrue(prev_res["data"]["requiresUserConfirmation"])
            preview_plan["id"] = plan_id
            _assert_no_secrets(self, prev_res, "preview_res")
            return {
                "kind": "call",
                "tool": "operation.recover",
                "args": {"mode": "apply", "recoveryPlanId": plan_id},
                "final": False,
            }

        self._script(
            [
                {"kind": "call", "tool": "operation.undo", "args": {"operationId": patch_op_id, "scope": "operation"}, "final": False},
                _preview_step,
                _apply_step,
                {"kind": "finish", "message": "已恢复速度并保留你的修改。", "outcome": "completed"},
            ]
        )
        r2 = await self.agent.run_turn(
            session_id=self.sid_a,
            user_text="撤回刚才改的速度，保留我自己写的内容。",
            mode="agent",
            allow_studio=False,
            request_id="rc01_t2",
        )
        self.assertEqual(r2["status"], "completed")
        self.assertTrue(r2["operationReceipt"]["undoable"])
        self.assertNotIn("conflictDiagnostics", r2["operationReceipt"])
        self.assertEqual(r2["operationReceipt"]["recoveredFailureCount"], 1)
        self.assertTrue(undo_diag_seen)

        expected_z_prime = "// 玩家手改注释 🚀\nconst config = {\n  speed: 660,\n  jump: 500,\n};\n"
        self.assertEqual(target.read_bytes(), expected_z_prime.encode("utf-8"))

        # Original rejected operation.undo MUST stay honestly recorded as rejected.
        t2_ops = self.agent.journal.writes(r2["runId"])
        undo_ops = [op for op in t2_ops if op["tool"] == "operation.undo"]
        self.assertEqual(len(undo_ops), 1)
        self.assertEqual(undo_ops[0]["state"], "rejected")

        # Compensation op is an independent verified undoable operation linked to source op.
        rec_ops = [op for op in t2_ops if op["tool"] == "operation.recover" and op["state"] == "verified"]
        self.assertEqual(len(rec_ops), 1)
        rec_res = json.loads(rec_ops[0]["result"])
        self.assertEqual(rec_res["compensatesOperationId"], patch_op_id)
        self.assertEqual(rec_res["recoveryPlanId"], preview_plan["id"])
        self.assertTrue(rec_res.get("undoToken"))

        # Public operation.history surfaces the compensation op as undoable without exposing tokens.
        hist = self.agent.journal.list_recent_operations(self.sid_a, self.pid_a, limit=10)
        comp_pub = next(op for op in hist if op["operationId"] == rec_ops[0]["id"])
        self.assertTrue(comp_pub["undoable"])
        self.assertEqual(comp_pub["tool"], "operation.recover")
        prev_ops = [op for op in t2_ops if op["tool"] == "operation.recover" and op["state"] == "no_change"]
        self.assertEqual(len(prev_ops), 1)
        _assert_no_secrets(self, hist, "operation_history")

        # No internal tokens ever leaked into model prompts or returned events.
        _assert_no_secrets(self, self.prompts, "prompts")
        _assert_no_secrets(self, r2["assistantMessage"]["tool_events"], "tool_events")

    async def test_rc02_overlapping_manual_edits_refused_and_preserved(self) -> None:
        cases = [
            ("direct_value_change", "const speed = 660;\nlet a = 1;\n", "660", "760", "const speed = 795;\nlet a = 1;\n"),
            ("same_line_expression", "const speed = 760;\nlet a = 1;\n", "760", "800", "const speed = 800 + 20;\nlet a = 1;\n"),
            ("same_line_comment", "const speed = 660;\nlet a = 1;\n", "speed = 660", "speed = 760", "const speed = 760; // keep fast\nlet a = 1;\n"),
        ]
        for idx, (label, initial, old, new, manual_z) in enumerate(cases):
            with self.subTest(case=label):
                rel = f"src/overlap_{idx}.js"
                _rid, op_id, _tok = await self._seed_and_patch(rel, initial, old, new, req_id=f"rc02_seed_{idx}")
                target = self.root_a / rel
                target.write_bytes(manual_z.encode("utf-8"))
                z_bytes = target.read_bytes()

                ctx = {"sessionId": self.sid_a, "projectId": self.pid_a, "runId": f"probe_rc02_{idx}"}
                undo_res = await operations.invoke(
                    self.agent, "operation.undo", {"operationId": op_id, "scope": "operation"}, ctx
                )
                self.assertFalse(undo_res["ok"])
                self.assertFalse(undo_res["mutated"])
                self.assertEqual(undo_res["code"], "undo_conflict")
                diag = undo_res["conflictDiagnostics"]
                self.assertTrue(diag["trustedDiffAvailable"])
                self.assertFalse(diag["partialRecoveryEligible"])
                self.assertTrue(diag["overlapDetected"])
                self.assertEqual(diag["cannotRecoverReason"], "overlapping_manual_edit")
                self.assertTrue(diag["needsReread"])
                self.assertFalse(diag["requiresUserConfirmation"])
                self.assertEqual(target.read_bytes(), z_bytes)

                prev_res = await operations.invoke(
                    self.agent, "operation.recover", {"mode": "preview", "operationId": op_id}, ctx
                )
                self.assertFalse(prev_res["ok"])
                self.assertEqual(prev_res["code"], "overlapping_manual_edit")
                self.assertEqual(target.read_bytes(), z_bytes)

    async def test_rc03_ambiguous_encoding_crlf_missing_legacy_batch_and_isolation(self) -> None:
        # 1) Duplicate snippet -> ambiguous_patch_location
        _rid, dup_op_id, _tok = await self._seed_and_patch(
            "src/dup.js", "const a = 10;\nconst b = 20;\n", "a = 10", "a = 99", req_id="rc03_dup"
        )
        dup_file = self.root_a / "src/dup.js"
        dup_z = "const a = 99;\nconst b = 20;\n// copy: const a = 99;\n"
        dup_file.write_bytes(dup_z.encode("utf-8"))
        ctx = {"sessionId": self.sid_a, "projectId": self.pid_a, "runId": "probe_rc03"}
        r_dup = await operations.invoke(self.agent, "operation.recover", {"mode": "preview", "operationId": dup_op_id}, ctx)
        self.assertFalse(r_dup["ok"])
        self.assertEqual(r_dup["code"], "ambiguous_patch_location")
        self.assertEqual(dup_file.read_bytes(), dup_z.encode("utf-8"))

        # 2) CRLF mismatch (mixed LF added into CRLF file) -> encoding_mismatch
        _rid, crlf_op_id, _tok = await self._seed_and_patch(
            "src/crlf.js", "const speed = 100;\r\nconst hp = 50;\r\n", "speed = 100", "speed = 200", req_id="rc03_crlf"
        )
        crlf_file = self.root_a / "src/crlf.js"
        mixed_z = b"const speed = 200;\r\nconst hp = 50;\r\n// lf line\n"
        crlf_file.write_bytes(mixed_z)
        r_mixed = await operations.invoke(self.agent, "operation.recover", {"mode": "preview", "operationId": crlf_op_id}, ctx)
        self.assertFalse(r_mixed["ok"])
        self.assertEqual(r_mixed["code"], "encoding_mismatch")
        self.assertEqual(crlf_file.read_bytes(), mixed_z)

        # 2b) Consistent uniform CRLF non-overlapping edit -> recovers preserving exact CRLF bytes!
        uniform_crlf_z = b"// user crlf\r\nconst speed = 200;\r\nconst hp = 50;\r\n"
        crlf_file.write_bytes(uniform_crlf_z)
        r_crlf_ok = await operations.invoke(self.agent, "operation.recover", {"mode": "preview", "operationId": crlf_op_id}, ctx)
        self.assertTrue(r_crlf_ok["ok"], r_crlf_ok)
        r_crlf_apply = await operations.invoke(
            self.agent,
            "operation.recover",
            {"mode": "apply", "recoveryPlanId": r_crlf_ok["data"]["recoveryPlanId"]},
            ctx,
        )
        self.assertTrue(r_crlf_apply["ok"], r_crlf_apply)
        self.assertEqual(crlf_file.read_bytes(), b"// user crlf\r\nconst speed = 100;\r\nconst hp = 50;\r\n")

        # 3) Invalid UTF-8 bytes -> encoding_mismatch, exact bytes untouched
        _rid, enc_op_id, _tok = await self._seed_and_patch(
            "src/enc.js", "const s = 1;\n", "s = 1", "s = 2", req_id="rc03_enc"
        )
        enc_file = self.root_a / "src/enc.js"
        bad_bytes = b"const s = 2;\n// \xff\xfe invalid\n"
        enc_file.write_bytes(bad_bytes)
        r_enc = await operations.invoke(self.agent, "operation.undo", {"operationId": enc_op_id, "scope": "operation"}, ctx)
        self.assertFalse(r_enc["ok"])
        self.assertEqual(r_enc["conflictDiagnostics"]["cannotRecoverReason"], "encoding_mismatch")
        self.assertEqual(enc_file.read_bytes(), bad_bytes)

        # 4) BOM added manually -> encoding_mismatch
        bom_bytes = "\ufeffconst s = 2;\n// bom\n".encode("utf-8")
        enc_file.write_bytes(bom_bytes)
        r_bom = await operations.invoke(self.agent, "operation.recover", {"mode": "preview", "operationId": enc_op_id}, ctx)
        self.assertFalse(r_bom["ok"])
        self.assertEqual(r_bom["code"], "encoding_mismatch")
        self.assertEqual(enc_file.read_bytes(), bom_bytes)

        # 5) File missing -> file_missing
        enc_file.unlink()
        r_miss = await operations.invoke(self.agent, "operation.undo", {"operationId": enc_op_id, "scope": "operation"}, ctx)
        self.assertFalse(r_miss["ok"])
        self.assertEqual(r_miss["conflictDiagnostics"]["cannotRecoverReason"], "file_missing")

        # 6) Legacy record missing patchMeta -> missing_trusted_baseline, trustedDiffAvailable=False
        _rid, leg_op_id, leg_tok = await self._seed_and_patch(
            "src/legacy.js", "const v = 10;\n", "v = 10", "v = 20", req_id="rc03_legacy"
        )
        leg_rec_path = self.data / ".project-ops" / leg_tok
        leg_rec = json.loads(leg_rec_path.read_text(encoding="utf-8"))
        leg_rec.pop("patchMeta", None)
        leg_rec_path.write_text(json.dumps(leg_rec), encoding="utf-8")
        leg_file = self.root_a / "src/legacy.js"
        leg_z = "// note\nconst v = 20;\n"
        leg_file.write_text(leg_z, encoding="utf-8", newline="")
        r_leg = await operations.invoke(self.agent, "operation.undo", {"operationId": leg_op_id, "scope": "operation"}, ctx)
        self.assertFalse(r_leg["ok"])
        self.assertFalse(r_leg["conflictDiagnostics"]["trustedDiffAvailable"])
        self.assertFalse(r_leg["conflictDiagnostics"]["partialRecoveryEligible"])
        self.assertEqual(r_leg["conflictDiagnostics"]["cannotRecoverReason"], "missing_trusted_baseline")
        self.assertEqual(leg_file.read_text(encoding="utf-8"), leg_z)

        # 7) Multi-file atomic batch (project.commit_stage) -> non_single_text_patch
        (self.root_a / "src/b1.js").write_text("export const A = 1;\n", encoding="utf-8", newline="")
        (self.root_a / "src/b2.js").write_text("export const B = 2;\n", encoding="utf-8", newline="")

        def _commit_stage(parsed: dict) -> dict:
            st = next(r for r in reversed(parsed["results"]) if r.get("tool") == "project.stage")
            st_data = st.get("data") if isinstance(st.get("data"), dict) else st
            return {
                "kind": "call",
                "tool": "project.commit_stage",
                "args": {"stageId": st_data["stageId"], "manifestDigest": st_data["manifestDigest"]},
                "final": False,
            }

        def _stage_items(parsed: dict) -> dict:
            def _rd(p: str) -> dict:
                r = next(
                    x for x in parsed["results"]
                    if x.get("tool") == "project.read"
                    and (x.get("path") or (x.get("data") or {}).get("path")) == p
                )
                return r.get("data") if isinstance(r.get("data"), dict) else r
            rd1 = _rd("src/b1.js")
            rd2 = _rd("src/b2.js")
            return {
                "kind": "call",
                "tool": "project.stage",
                "args": {
                    "items": [
                        {"op": "patch", "path": "src/b1.js", "baseVersion": rd1["version"], "oldText": "A = 1", "newText": "A = 10"},
                        {"op": "patch", "path": "src/b2.js", "baseVersion": rd2["version"], "oldText": "B = 2", "newText": "B = 20"},
                    ]
                },
                "final": False,
            }

        self._script(
            [
                {"kind": "observe", "tool": "project.read", "args": {"path": "src/b1.js"}},
                {"kind": "observe", "tool": "project.read", "args": {"path": "src/b2.js"}},
                _stage_items,
                _commit_stage,
                {"kind": "finish", "message": "已批量更新。", "outcome": "completed"},
            ]
        )
        r_batch = await self.agent.run_turn(
            session_id=self.sid_a,
            user_text="批量更新两个文件",
            mode="agent",
            allow_studio=False,
            request_id="rc03_batch",
        )
        batch_op = next(op for op in self.agent.journal.writes(r_batch["runId"]) if op["tool"] == "project.commit_stage")
        (self.root_a / "src/b1.js").write_text("// manual\nexport const A = 10;\n", encoding="utf-8", newline="")
        r_batch_prev = await operations.invoke(
            self.agent, "operation.recover", {"mode": "preview", "operationId": batch_op["id"]}, ctx
        )
        self.assertFalse(r_batch_prev["ok"])
        self.assertEqual(r_batch_prev["code"], "non_single_text_patch")
        self.assertEqual((self.root_a / "src/b1.js").read_text(encoding="utf-8"), "// manual\nexport const A = 10;\n")

        # 8) Worker and read-only contexts rejected
        r_worker = await operations.invoke(
            self.agent, "operation.recover", {"mode": "preview", "operationId": dup_op_id}, {**ctx, "worker": True}
        )
        self.assertFalse(r_worker["ok"])
        self.assertEqual(r_worker["code"], "worker_forbidden")

        # 9) Subsequent AI write conflict blocks recovery of earlier patch
        _rid1, sub_op1, _tok1 = await self._seed_and_patch(
            "src/seq.js", "const x = 1;\nconst y = 2;\n", "x = 1", "x = 10", req_id="rc03_seq1"
        )
        def _seq2(parsed: dict) -> dict:
            rd = next(r for r in reversed(parsed["results"]) if r.get("tool") == "project.read")
            ver = rd.get("version") or (rd.get("data") or {}).get("version")
            return {
                "kind": "call",
                "tool": "project.patch",
                "args": {"path": "src/seq.js", "baseVersion": ver, "oldText": "y = 2", "newText": "y = 20"},
                "final": False,
            }
        self._script(
            [
                {"kind": "observe", "tool": "project.read", "args": {"path": "src/seq.js"}},
                _seq2,
                {"kind": "finish", "message": "已改 y。", "outcome": "completed"},
            ]
        )
        await self.agent.run_turn(
            session_id=self.sid_a, user_text="再改 y", mode="agent", allow_studio=False, request_id="rc03_seq2"
        )
        seq_file = self.root_a / "src/seq.js"
        seq_file.write_text("// note\nconst x = 10;\nconst y = 20;\n", encoding="utf-8", newline="")
        r_sub = await operations.invoke(self.agent, "operation.recover", {"mode": "preview", "operationId": sub_op1}, ctx)
        self.assertFalse(r_sub["ok"])
        self.assertEqual(r_sub["code"], "subsequent_ai_write_conflict")
        self.assertEqual(seq_file.read_text(encoding="utf-8"), "// note\nconst x = 10;\nconst y = 20;\n")

    async def test_rc04_stale_preview_invalidated_on_edit_project_session_or_expiry(self) -> None:
        _rid, op_id, _tok = await self._seed_and_patch(
            "src/stale.js", "const speed = 660;\nconst lives = 3;\n", "speed = 660", "speed = 760", req_id="rc04_seed"
        )
        target = self.root_a / "src/stale.js"
        target.write_text("// first edit\nconst speed = 760;\nconst lives = 3;\n", encoding="utf-8", newline="")
        ctx = {"sessionId": self.sid_a, "projectId": self.pid_a, "runId": "probe_rc04"}

        prev = await operations.invoke(self.agent, "operation.recover", {"mode": "preview", "operationId": op_id}, ctx)
        self.assertTrue(prev["ok"], prev)
        plan_id = prev["data"]["recoveryPlanId"]

        # (a) Cross-session apply rejected
        sid_other = self.db.create_session(self.pid_a)["id"]
        r_sess = await operations.invoke(
            self.agent,
            "operation.recover",
            {"mode": "apply", "recoveryPlanId": plan_id},
            {"sessionId": sid_other, "projectId": self.pid_a, "runId": "probe_other"},
        )
        self.assertFalse(r_sess["ok"])

        # (b) Cross-project apply rejected
        pid_b = self.cfg.add_project(str(self.root_b), "GameB", "web")["activeProjectId"]
        sid_b = self.db.create_session(pid_b)["id"]
        r_proj = await operations.invoke(
            self.agent,
            "operation.recover",
            {"mode": "apply", "recoveryPlanId": plan_id},
            {"sessionId": sid_b, "projectId": pid_b, "runId": "probe_b"},
        )
        self.assertFalse(r_proj["ok"])
        # Switch active project back to A for remaining checks.
        self.cfg.save({**self.cfg.load(), "activeProjectId": self.pid_a})

        # (c) User edits file again after preview -> lock recheck rejects, zero writes!
        second_edit = "// first edit\n// second edit\nconst speed = 760;\nconst lives = 3;\n"
        target.write_bytes(second_edit.encode("utf-8"))
        r_changed = await operations.invoke(
            self.agent, "operation.recover", {"mode": "apply", "recoveryPlanId": plan_id}, ctx
        )
        self.assertFalse(r_changed["ok"])
        self.assertEqual(r_changed["code"], "recovery_base_version_changed")
        self.assertEqual(target.read_bytes(), second_edit.encode("utf-8"))

        # (d) Expired preview plan rejected, zero writes!
        prev2 = await operations.invoke(self.agent, "operation.recover", {"mode": "preview", "operationId": op_id}, ctx)
        self.assertTrue(prev2["ok"])
        plan2_id = prev2["data"]["recoveryPlanId"]
        plan_file = self.data / ".project-recovery" / f"{plan2_id}.json"
        plan_data = json.loads(plan_file.read_text(encoding="utf-8"))
        plan_data["expiresAt"] = time.time() - 10
        plan_file.write_text(json.dumps(plan_data), encoding="utf-8")
        r_exp = await operations.invoke(
            self.agent, "operation.recover", {"mode": "apply", "recoveryPlanId": plan2_id}, ctx
        )
        self.assertFalse(r_exp["ok"])
        self.assertEqual(r_exp["code"], "recovery_plan_expired")
        self.assertEqual(target.read_bytes(), second_edit.encode("utf-8"))

        # (e) Read-only mode apply rejected
        r_ro = await operations.invoke(
            self.agent,
            "operation.recover",
            {"mode": "apply", "recoveryPlanId": plan2_id},
            {**ctx, "previewOnly": True},
        )
        self.assertFalse(r_ro["ok"])
        self.assertEqual(r_ro["code"], "read_only")

    async def test_rc05_restart_idempotency_crash_replay_and_undo_compensation_back_to_exact_z(self) -> None:
        initial = "const speed = 660;\nconst score = 0;\n"
        _rid, patch_op_id, _tok = await self._seed_and_patch(
            "src/comp.js", initial, "speed = 660", "speed = 760", req_id="rc05_seed"
        )
        target = self.root_a / "src/comp.js"
        manual_z = "// 我的手工注释\nconst speed = 760;\nconst score = 0;\n"
        target.write_bytes(manual_z.encode("utf-8"))
        z_bytes = target.read_bytes()

        # Preview & apply through full orchestrator turn.
        held_plan: dict[str, str] = {}

        def _apply_from_preview(parsed: dict) -> dict:
            prev_res = next(r for r in reversed(parsed["results"]) if r.get("tool") == "operation.recover")
            self.assertTrue(prev_res["ok"])
            held_plan["id"] = prev_res["data"]["recoveryPlanId"]
            return {
                "kind": "call",
                "tool": "operation.recover",
                "args": {"mode": "apply", "recoveryPlanId": held_plan["id"]},
                "final": False,
            }

        self._script(
            [
                {"kind": "call", "tool": "operation.recover", "args": {"mode": "preview", "operationId": patch_op_id}, "final": False},
                _apply_from_preview,
                {"kind": "finish", "message": "已提交补偿操作。", "outcome": "completed"},
            ]
        )
        r_apply = await self.agent.run_turn(
            session_id=self.sid_a,
            user_text="确认应用局部恢复",
            mode="agent",
            allow_studio=False,
            request_id="rc05_apply",
        )
        self.assertEqual(r_apply["status"], "completed")
        expected_z_prime = "// 我的手工注释\nconst speed = 660;\nconst score = 0;\n".encode("utf-8")
        self.assertEqual(target.read_bytes(), expected_z_prime)
        comp_op = next(
            op for op in self.agent.journal.writes(r_apply["runId"])
            if op["tool"] == "operation.recover" and op["state"] == "verified"
        )
        comp_op_id = comp_op["id"]
        comp_run_id = r_apply["runId"]

        # Simulate process restart with brand-new ConfigStore / StudioDB / AgentOrchestrator.
        cfg2 = ConfigStore(self.data / "config.json")
        db2 = StudioDB(self.data / "db.sqlite")
        agent2 = AgentOrchestrator(cfg2, db2, MagicMock())
        ctx2 = {"sessionId": self.sid_a, "projectId": self.pid_a, "runId": "probe_after_restart"}

        # 1) Replay same recoveryPlanId after restart -> idempotent, zero extra write!
        r_replay = await operations.invoke(
            agent2, "operation.recover", {"mode": "apply", "recoveryPlanId": held_plan["id"]}, ctx2
        )
        self.assertTrue(r_replay["ok"], r_replay)
        self.assertFalse(r_replay["mutated"])
        self.assertTrue(r_replay["data"]["replayed"])
        self.assertTrue(r_replay["data"]["alreadyApplied"])
        self.assertEqual(target.read_bytes(), expected_z_prime)

        # 2) Crash-window simulation: reset plan file state back to "previewed" while deterministic
        #    .project-ops compensation record exists -> still idempotent, zero double write!
        plan_file = self.data / ".project-recovery" / f"{held_plan['id']}.json"
        plan_obj = json.loads(plan_file.read_text(encoding="utf-8"))
        plan_obj["state"] = "previewed"
        plan_file.write_text(json.dumps(plan_obj), encoding="utf-8")
        r_crash_replay = await operations.invoke(
            agent2, "operation.recover", {"mode": "apply", "recoveryPlanId": held_plan["id"]}, ctx2
        )
        self.assertTrue(r_crash_replay["ok"], r_crash_replay)
        self.assertFalse(r_crash_replay["mutated"])
        self.assertTrue(r_crash_replay["data"]["alreadyApplied"])
        self.assertEqual(target.read_bytes(), expected_z_prime)

        # 3) Undo the compensation op -> MUST return byte-for-byte to exact manual edit Z!
        u_comp = await agent2.undo_turn(
            self.pid_a, self.sid_a, comp_run_id, operation_id=comp_op_id, scope="operation"
        )
        self.assertTrue(u_comp["ok"], u_comp)
        self.assertEqual(target.read_bytes(), z_bytes)

        # 4) Replaying the same recoveryPlanId AFTER compensation was undone -> rejected, stays exact Z!
        r_after_undo = await operations.invoke(
            agent2, "operation.recover", {"mode": "apply", "recoveryPlanId": held_plan["id"]}, ctx2
        )
        self.assertFalse(r_after_undo["ok"])
        self.assertEqual(r_after_undo["code"], "recovery_plan_already_used")
        self.assertEqual(target.read_bytes(), z_bytes)


if __name__ == "__main__":
    unittest.main()
