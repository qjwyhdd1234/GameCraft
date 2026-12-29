"""Unit & L1 adversarial tests for Batch R2 native_tool_schema and ToolBridge."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gas.agent.runtime import tools as runtime_tools, transactions
from gas.agent.runtime.native_tool_schema import (
    build_catalog_tool_definitions,
    build_name_reverse_map,
    compute_tool_catalog_ref,
    to_anthropic_tools,
    to_gemini_tools,
    to_openai_chat_tools,
    to_openai_responses_tools,
)
from gas.agent.runtime.provider_contracts import ToolCallEnvelope
from gas.agent.runtime.tool_bridge import ToolBridge


class _FakeJournal:
    def __init__(self) -> None:
        self.reserved: list[tuple[str, str, str, int]] = []
        self.completed: list[dict] = []

    def reserve(self, run_id: str, tool: str, fp: str, step: int) -> str:
        key = f"op_{len(self.reserved) + 1}"
        self.reserved.append((run_id, tool, fp, step))
        return key

    def finish(self, key: str, state: str, report: dict) -> None:
        self.completed.append({"key": key, "state": state, "report": report})

    def mark(self, key: str, state: str, report: dict) -> None:
        self.completed.append({"key": key, "state": state, "report": report})

    def record_progress(self, key: str, progress: dict) -> None:
        return None


class _FakeAgent:
    def __init__(self) -> None:
        self.write_lock = asyncio.Lock()
        self.journal = _FakeJournal()


class TestR2NativeToolSchemaAndToolBridge(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "proj_a"
        self.root.mkdir()
        (self.root / "src").mkdir()
        (self.root / "src" / "a.txt").write_text("alpha", encoding="utf-8")
        (self.root / "src" / "b.txt").write_text("beta", encoding="utf-8")
        self.agent = _FakeAgent()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _ctx(self, *, engine_kind: str = "web", allow_studio: bool = False, studio_id: str = "") -> dict:
        return {
            "projectId": "proj_a",
            "sessionId": "sess_1",
            "runId": "run_r2",
            "turnId": "run_r2",
            "scopeEpoch": "1",
            "engineKind": engine_kind,
            "mode": "agent",
            "allowStudio": allow_studio,
            "studioId": studio_id,
            "studioMode": "Edit",
            "projectRoot": str(self.root),
            "root": self.root,
            "dataDir": Path(self._tmp.name),
            "context_ok": lambda: True,
        }

    def _call(
        self,
        name: str,
        args: dict,
        *,
        call_id: str = "c1",
        origin: str = "model_native",
        project_id: str = "proj_a",
        session_id: str = "sess_1",
        scope_epoch: str = "1",
        idem: str = "",
    ) -> ToolCallEnvelope:
        return ToolCallEnvelope(
            call_id=call_id,
            provider_call_id=f"p_{call_id}",
            name=name,
            arguments=args,
            project_id=project_id,
            session_id=session_id,
            scope_epoch=scope_epoch,
            idempotency_key=idem,
            origin=origin,
        )

    def test_native_tool_schema_projections_and_isolation(self) -> None:
        web_ctx = self._ctx(engine_kind="web", allow_studio=False)
        defs = build_catalog_tool_definitions(dict(web_ctx,deferredTools=False))
        names = {d["name"] for d in defs}
        self.assertIn("project.read", names)
        self.assertIn("web.build", names)
        self.assertNotIn("scene.inspect", names)
        self.assertNotIn("cloud.search_assets", names)

        # Ensure detailedSchema nested objects are not expanded into default catalog.
        # Note: balanced `{...}` arg blocks are preserved verbatim even when >260 chars (e.g. material.patch).
        for d in defs:
            self.assertNotIn("detailedSchema", d)
            if not d["description"].endswith("}"):
                self.assertLessEqual(len(d["description"]), 260)

        ref1 = compute_tool_catalog_ref(defs)
        ref2 = compute_tool_catalog_ref(list(reversed(defs)))
        self.assertEqual(ref1, ref2)
        self.assertEqual(len(ref1), 64)

        rev = build_name_reverse_map(defs)
        oai_resp = to_openai_responses_tools(defs)
        oai_chat = to_openai_chat_tools(defs)
        anth = to_anthropic_tools(defs)
        gem = to_gemini_tools(defs)
        self.assertEqual(len(oai_resp), len(defs))
        self.assertEqual(len(oai_chat), len(defs))
        self.assertEqual(len(anth), len(defs))
        self.assertEqual(len(gem[0]["functionDeclarations"]), len(defs))
        for item in oai_resp:
            self.assertIn(item["name"], rev)
            self.assertIn("parameters", item)
        for item in anth:
            self.assertIn("input_schema", item)

        roblox_ctx = self._ctx(engine_kind="roblox", allow_studio=True, studio_id="s_1")
        r_names = {d["name"] for d in build_catalog_tool_definitions(dict(roblox_ctx,deferredTools=False))}
        self.assertIn("scene.inspect", r_names)
        self.assertIn("cloud.search_assets", r_names)
        self.assertNotIn("web.build", r_names)

    async def test_native_and_compat_json_share_execution_path_and_strip_secrets(self) -> None:
        bridge = ToolBridge()
        ctx = self._ctx(engine_kind="web")

        seen_kinds: list[str] = []
        orig_exec = transactions.execute

        async def _spy_exec(agent, c, dec, reg, step, *, approval=None):
            seen_kinds.append(dec.kind)
            res = await orig_exec(agent, c, dec, reg, step, approval=approval)
            if dec.tool == "project.create":
                # Inject a synthetic undoToken & secret to prove ToolBridge strips them.
                res = dict(res, data={**(res.get("data") or {}), "undoToken": "secret_undo", "api_key": "sk-12345678901234567890"})
            return res

        with patch.object(transactions, "execute", side_effect=_spy_exec):
            r_nat = await bridge.execute(
                self.agent,
                ctx,
                self._call("project.read", {"path": "src/a.txt"}, call_id="c_r1", origin="model_native"),
            )
            r_json = await bridge.execute(
                self.agent,
                ctx,
                self._call("project.read", {"path": "src/a.txt"}, call_id="c_r2", origin="model_json"),
            )
            self.assertTrue(r_nat.ok and r_json.ok)
            self.assertEqual(r_nat.data["content"], "alpha")
            self.assertEqual(r_json.data["content"], "alpha")

            w_res = await bridge.execute(
                self.agent,
                ctx,
                self._call(
                    "project.create",
                    {"path": "src/new_file.txt", "content": "hello"},
                    call_id="c_w1",
                    origin="model_native",
                    idem="idem_create_1",
                ),
            )
            self.assertTrue(w_res.ok, w_res)
            self.assertTrue(w_res.mutated)
            self.assertEqual((self.root / "src" / "new_file.txt").read_text(encoding="utf-8"), "hello")
            self.assertNotIn("undoToken", w_res.data)
            self.assertNotIn("api_key", w_res.data)

            # Idempotency replay must NOT execute a second write.
            replay = await bridge.execute(
                self.agent,
                ctx,
                self._call(
                    "project.create",
                    {"path": "src/new_file.txt", "content": "hello"},
                    call_id="c_w2",
                    origin="model_native",
                    idem="idem_create_1",
                ),
            )
            self.assertTrue(replay.ok)
            self.assertFalse(replay.mutated)
            self.assertEqual(replay.status, "duplicate_ignored")
            self.assertEqual(len(self.agent.journal.reserved), 1)
            self.assertEqual(seen_kinds, ["observe", "observe", "call"])

    async def test_l1_adversarial_rejections(self) -> None:
        bridge = ToolBridge()
        ctx = self._ctx(engine_kind="web")

        # Forged projectId
        r_proj = await bridge.execute(self.agent, ctx, self._call("project.read", {"path": "src/a.txt"}, call_id="a1", project_id="proj_b"))
        self.assertFalse(r_proj.ok)
        self.assertEqual(r_proj.error_code, "TOOL_SCOPE_DENIED")

        # Cross session
        r_sess = await bridge.execute(self.agent, ctx, self._call("project.read", {"path": "src/a.txt"}, call_id="a2", session_id="sess_other"))
        self.assertFalse(r_sess.ok)
        self.assertEqual(r_sess.error_code, "TOOL_SCOPE_DENIED")

        # Stale scopeEpoch
        r_epoch = await bridge.execute(self.agent, ctx, self._call("project.read", {"path": "src/a.txt"}, call_id="a3", scope_epoch="0"))
        self.assertFalse(r_epoch.ok)
        self.assertEqual(r_epoch.error_code, "TOOL_SCOPE_DENIED")
        self.assertEqual(r_epoch.status, "stale_target")

        # Unknown / cross-engine tool
        r_unk = await bridge.execute(self.agent, ctx, self._call("scene.inspect", {}, call_id="a4"))
        self.assertFalse(r_unk.ok)
        self.assertEqual(r_unk.error_code, "TOOL_SCOPE_DENIED")

        # Non-dict arguments
        r_arg = await bridge.execute(self.agent, ctx, self._call("project.read", ["bad"], call_id="a5"))  # type: ignore[arg-type]
        self.assertFalse(r_arg.ok)
        self.assertEqual(r_arg.error_code, "TOOL_ARGUMENT_INVALID")

        # Duplicate call_id
        r_ok = await bridge.execute(self.agent, ctx, self._call("project.read", {"path": "src/a.txt"}, call_id="dup1"))
        self.assertTrue(r_ok.ok)
        r_dup = await bridge.execute(self.agent, ctx, self._call("project.read", {"path": "src/a.txt"}, call_id="dup1"))
        self.assertFalse(r_dup.ok)
        self.assertEqual(r_dup.error_code, "TOOL_ARGUMENT_INVALID")

        # Late write after cancellation must never run.
        cancel = asyncio.Event()
        cancel.set()
        r_can = await bridge.execute(
            self.agent,
            ctx,
            self._call("project.create", {"path": "src/never.txt", "content": "nope"}, call_id="a6"),
            cancel_event=cancel,
        )
        self.assertFalse(r_can.ok)
        self.assertEqual(r_can.error_code, "CANCELLED")
        self.assertFalse((self.root / "src" / "never.txt").exists())

        # Missing required argument rejected cleanly by tool.
        r_miss = await bridge.execute(self.agent, ctx, self._call("project.read", {}, call_id="a7"))
        self.assertFalse(r_miss.ok)

    async def test_parallel_reads_and_serial_writes_stop_on_conflict(self) -> None:
        bridge = ToolBridge(max_parallel_reads=4)
        ctx = self._ctx(engine_kind="web")
        active_reads = 0
        max_concurrent_reads = 0
        order: list[str] = []

        orig_exec = transactions.execute

        async def _instrumented(agent, c, dec, reg, step, *, approval=None):
            nonlocal active_reads, max_concurrent_reads
            if dec.tool == "project.read":
                active_reads += 1
                max_concurrent_reads = max(max_concurrent_reads, active_reads)
                order.append(f"read:{dec.args['path']}")
                await asyncio.sleep(0.03)
                try:
                    return await orig_exec(agent, c, dec, reg, step, approval=approval)
                finally:
                    active_reads -= 1
            order.append(f"write:{dec.args['path']}")
            if dec.args["path"] == "src/conflict.txt":
                return {
                    "ok": False,
                    "verified": False,
                    "mutated": False,
                    "status": "stale_target",
                    "code": "VERSION_CONFLICT",
                    "summary": "version conflict",
                }
            return await orig_exec(agent, c, dec, reg, step, approval=approval)

        batch = [
            self._call("project.read", {"path": "src/a.txt"}, call_id="b1"),
            self._call("project.read", {"path": "src/b.txt"}, call_id="b2"),
            self._call("project.create", {"path": "src/conflict.txt", "content": "x"}, call_id="b3"),
            self._call("project.create", {"path": "src/after_conflict.txt", "content": "y"}, call_id="b4"),
        ]
        with patch.object(transactions, "execute", side_effect=_instrumented):
            out = await bridge.execute_batch(self.agent, ctx, batch)

        self.assertEqual(len(out), 4)
        self.assertTrue(out[0].ok and out[1].ok)
        self.assertGreaterEqual(max_concurrent_reads, 2)
        self.assertFalse(out[2].ok)
        self.assertEqual(out[2].error_code, "TOOL_VERSION_CONFLICT")
        # Subsequent write after conflict must be halted and never dispatched.
        self.assertFalse(out[3].ok)
        self.assertEqual(out[3].status, "stale_target")
        self.assertNotIn("write:src/after_conflict.txt", order)
        self.assertFalse((self.root / "src" / "after_conflict.txt").exists())

    async def test_mock_scene_inspect_and_web_build_boundary(self) -> None:
        bridge = ToolBridge()
        r_ctx = self._ctx(engine_kind="roblox", allow_studio=True, studio_id="studio_1")

        async def _mock_scene(agent, c, dec, reg, step, *, approval=None):
            return {"ok": True, "verified": True, "mutated": False, "status": "ok", "summary": "inspected", "data": {"items": []}}

        with patch.object(transactions, "execute", side_effect=_mock_scene):
            s_res = await bridge.execute(self.agent, r_ctx, self._call("scene.inspect", {}, call_id="s1"))
            self.assertTrue(s_res.ok)
            # web.build must be rejected under Roblox project context.
            w_res = await bridge.execute(self.agent, r_ctx, self._call("web.build", {}, call_id="w1"))
            self.assertFalse(w_res.ok)
            self.assertEqual(w_res.error_code, "TOOL_SCOPE_DENIED")


if __name__ == "__main__":
    unittest.main()
