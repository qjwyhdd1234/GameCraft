import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gas.agent import diagnostics, models
from gas.agent.runtime import commentary, native_loop, native_tool_schema, readonly_worker, tools, turn_context
from gas.agent.runtime.turn_transport import TurnTransport
from gas.agent.runtime.providers import Provider
from test_r5_r7_main_chain_runtime import _make_agent, _ScriptedNativeAdapter


class Closure(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.agent, _, self.db, self.pid, _, self.sid, _, self.root, _ = _make_agent(Path(tmp.name))

    async def compat(self, replies, **opts):
        prompts = []
        actions = iter(replies)

        async def ask(client, system, prompt, images, **kwargs):
            prompts.append(json.loads(prompt))
            return {"text": json.dumps(next(actions))}

        with patch.object(Provider, "ask", ask):
            result = await self.agent.run_turn(session_id=self.sid, user_text="继续", allow_studio=False, **opts)
        self.assertTrue(result["ok"], result.get("error"))
        return prompts

    def test_batch_contract_and_prefix_order(self):
        defs = native_tool_schema.build_catalog_tool_definitions(dict(mode="agent", engineKind="web"))
        schema = next(d["parameters"] for d in defs if d["name"] == "tools.load")
        self.assertEqual(schema["properties"]["domains"]["items"]["type"], "string")
        self.assertNotIn("domain", schema.get("required", []))
        for native in (False, True):
            self.assertIn("domains", turn_context.domain_index(["project.list"], native=native))
        def wire(step):
            return turn_context.serialize_model_payload(dict(
                budget={"step": step}, ledger=[step], results=[step], unresolvedSummary=str(step),
                project="p", toolDomains="index", tools={"a": "{}"}, preferences={"lang": "zh"}))
        prefix = wire(1).split('"results"')[0]
        self.assertTrue(wire(2).startswith(prefix))
        for key in ("project", "toolDomains", "preferences", "tools"):
            self.assertIn(f'"{key}"', prefix)

    async def test_descriptions_survive_eviction_and_revoke_on_ask(self):
        finish = dict(kind="finish", message="已核对。", outcome="answer")
        for i in range(9):
            (self.root / f"{i}.txt").write_text(str(i))
        requests = await self.compat([
            dict(kind="observe", tool="tools.describe", args=dict(domains=["sprite2d", "web"])),
            *(dict(kind="observe", tool="project.read", args=dict(path=f"{i}.txt")) for i in range(9)),
            finish,
        ])
        self.assertFalse(any(r.get("tool") == "tools.describe" for r in requests[-1]["results"]))
        for view in (requests[-1], (await self.compat([finish]))[0]):
            self.assertIn("layerPatches", view["loadedTools"]["sprite.render_spec"])
            self.assertIn("web.inspect", view["loadedTools"])
            self.assertLessEqual(len(view["tools"]), 18)
        for mode in ("ask", "agent"):
            self.assertNotIn("loadedTools", (await self.compat([finish], mode=mode))[0])

    async def test_native_reuses_prior_schema_without_changing_system(self):
        final = [{"type": "text", "text": "已读取"}, {"type": "completed"}]
        views = []
        class Capture(_ScriptedNativeAdapter):
            async def run_turn(self, session, request):
                views.append(request.context_projection)
                async for event in super().run_turn(session, request):
                    yield event

        for name, args in [
            ("tools__load", dict(domains=["project", "sprite"])),
            ("tools__call", dict(tool="project.read", argsJson='{"path":"notes.txt"}')),
        ]:
            adapter = Capture([[dict(type="tool_call", callId=name, name=name, args=args),
                                dict(type="completed")], final])
            result = await self.agent.run_turn(session_id=self.sid, user_text="核对", mode="agent",
                                               allow_studio=False, tool_mode="native", provider_adapter=adapter)
            self.assertTrue(result["ok"], result.get("error"))
            self.assertTrue(adapter.submitted_results[0].ok)
        self.assertIn("sprite.render_spec", views[2]["dynamic"]["loadedTools"])
        self.assertEqual(views[0]["system"], views[2]["system"])
        self.assertEqual(views[0]["tools"], views[2]["tools"])

    async def test_cli_status_is_not_public_text_and_disk_matches_emit(self):
        seen = []
        async def sink(event):
            seen.append(event)

        async def cli(*args, emit, **kwargs):
            await emit(dict(type="status", code="connected"))
            await asyncio.sleep(.04)
            parts = ['{"kind":"observe","tool":"project.list","progress":"开始', '检查。', '","args":{}}']
            if any(e["type"] == "tool_end" for e in seen):
                parts = ['{"kind":"finish","message":"完成。"}']
            for part in parts:
                await emit(dict(type="token", delta=part))
                if part == '检查。':
                    self.assertTrue(any(e["type"] == "assistant_commentary" for e in seen))
            return {"ok": True, "text": "".join(parts)}

        with patch.object(diagnostics, "LOGS_DIR", self.root.parent / "logs"), patch.object(models, "run_local_cli_turn", cli):
            out = await self.agent.run_turn(session_id=self.sid, user_text="查看", provider_override="cli_agy",
                                            model_override="gemini-4-neon-medium", allow_studio=False, emit=sink)
            self.assertTrue(out["ok"], out.get("error"))
            m = out["workflow"]["metrics"]
            self.assertGreaterEqual(m["firstUserVisibleSec"], .035)
            self.assertEqual(m["firstUserVisibleSec"], round(m["turnTelemetry"]["firstUserVisibleMs"]/1000, 3))
            disk = json.loads((diagnostics.LOGS_DIR / "latest_turn.json").read_text(encoding="utf-8"))
            self.assertEqual(disk["metrics"]["firstUserVisibleSec"], m["firstUserVisibleSec"])

    async def test_cancel_after_connect_has_no_visible_milestone(self):
        async def cancel(*args, emit, **kwargs):
            await emit(dict(type="status", code="connected"))
            await emit(dict(type="token", delta='{"kind":"observe","args":{"progress":"hidden。'))
            raise asyncio.CancelledError

        with patch.object(models, "run_local_cli_turn", cancel):
            result = await self.agent.run_turn(session_id=self.sid, user_text="查看", provider_override="cli_agy",
                                               model_override="gemini-4-neon-medium", allow_studio=False)
        self.assertEqual(result["status"], "cancelled")
        metrics = result["workflow"]["metrics"]
        self.assertIsNone(metrics["firstUserVisibleSec"])
        self.assertIsNone(metrics["turnTelemetry"]["firstUserVisibleMs"])

    def test_prefix_never_descends_into_args(self):
        self.assertFalse(commentary.read_prefix('{"kind":"call","args":{"progress":"内部。'))
        self.assertFalse(commentary.read_prefix('{"kind":"call","tool":"project.read","progress":"Bearer secret。'))

    def test_nested_visible_metric(self):
        for ms in (None, 0, 753):
            rec = diagnostics.record_turn_diagnostic(session_id="s", project_id="p",
                metrics=dict(firstUserVisibleSec=None, turnTelemetry={"firstUserVisibleMs": ms}))
            self.assertEqual(rec["metrics"]["firstUserVisibleSec"], None if ms is None else ms/1000)

    async def test_mixed_barriers_order_and_cancel(self):
        cancel = asyncio.Event()
        ctx = dict(mode="agent", root=self.root, projectId=self.pid, sessionId=self.sid, _cancelEvent=cancel)
        files = [("project.read", {"path": "notes.txt"})] * 2
        calls = files + [("sprite.qa", {})] + files + [("project.create", {})]
        trace = []
        async def callback(i, c):
            trace.append((i, c.get("worker", False)))
            if i == 0:
                await asyncio.sleep(.02)
            if i == 3:
                cancel.set()
                await asyncio.sleep(4)
            return i

        rows = await asyncio.wait_for(readonly_worker.run_read_batch(
            self.agent, ctx, calls, callback, lambda i, code, t: code), .6)
        self.assertEqual(trace[:3], [(0, True), (1, True), (2, False)])
        self.assertEqual(rows[:3], [0, 1, 2])
        self.assertEqual(rows[3:], ["CANCELLED"] * 3)
        self.assertNotIn(5, [i for i, _ in trace])

    async def test_completed_asset_version_is_public_scoped_and_not_a_grant(self):
        from test_sprite2d_p0_gates import _knight_spec
        finish = dict(kind="finish", message="ok", outcome="answer")
        await self.compat([dict(kind="observe", tool="tools.describe", args={"domain": "sprite2d"}),
                           dict(kind="call", tool="sprite.render_spec", args=_knight_spec()),
                           dict(kind="finish", message="done", outcome="completed")])
        prompt = (await self.compat([finish]))[0]
        self.assertIn("sprite2d", prompt["loadedDomains"])
        ref, = prompt["priorAssetVersions"]
        self.assertTrue(ref["versionId"])
        self.assertEqual(ref["tool"], "sprite.render_spec")
        self.assertLessEqual(ref.keys(), {"versionId", "assetId", "tool", "exportDir"})
        self.assertNotIn("priorAssetVersions", (await self.compat([finish], mode="ask"))[0])

    def test_discovery_is_scoped_and_never_restores_private_tools(self):
        ctx = dict(sessionId=self.sid, projectId=self.pid, engineKind="web", mode="agent",
                   scopeEpoch=1, root=self.root)
        for change in [dict(scopeEpoch=2), dict(projectId="other"), dict(previewOnly=True),
                       dict(requireApprovalTools=["sprite.render_spec"]), dict(approvalId="changed"), dict(worker=True)]:
            live = tools.registry(ctx)
            data = dict(tools=[dict(name=name, available=True) for name in
                               ("sprite.render_spec", "sprite.undo", "not.real")])
            tools.discovery_view(self.agent, ctx, live, data=data)
            old = tools.discovery_view(self.agent, ctx, live)
            self.assertEqual(set(old), {"sprite.render_spec"})
            self.assertIn("offsets", old["sprite.render_spec"])
            changed = dict(ctx, **change)
            self.assertFalse(tools.discovery_view(self.agent, changed, tools.registry(changed)))
            self.assertFalse(tools.discovery_view(self.agent, ctx, live))
        row = dict(tool="tools.describe", ok=True, data=dict(tool=dict(name="sprite.render_spec", available=True)))
        stale = turn_context.fold_discovery(row, {}, tools.registry(dict(ctx, mode="ask")))
        self.assertTrue(stale["stale"])
        self.assertNotIn("sprite.render_spec", str(stale))

    async def test_live_planner_replaces_changed_descriptions(self):
        from types import SimpleNamespace
        t = TurnTransport("p", "s")
        payload = dict(tools={"tools.describe": "{}"}, toolDomains="index", loadedTools={"a": "{}"},
                       progressSummary="goal", project="proj", budget={"step": 1})
        await t.prepare("sys", json.dumps(payload), "agy")
        t.process = SimpleNamespace(returncode=None)
        _, wire, _ = await t.prepare("sys", json.dumps(dict(payload, budget={"step": 2})), "agy")
        self.assertEqual(json.loads(wire), {"budget": {"step": 2}})
        _, wire, _ = await t.prepare("sys", json.dumps(dict(payload, loadedTools={"b": "{}"})), "agy")
        self.assertEqual(json.loads(wire)["loadedTools"], {"b": "{}"})

    async def test_mixed_godot_host_read_in_both_loops(self):
        (self.root / "project.godot").write_text('[application]\nconfig/name="Demo"\n')
        batch = [dict(tool="project.read", args={"path": "notes.txt"}),
                 dict(tool="godot.inspect", args={}), dict(tool="web.inspect", args={})]
        prompts = await self.compat([dict(kind="observe", calls=batch),
                                     dict(kind="finish", outcome="answer", message="ok")])
        rows = prompts[-1]["results"]
        self.assertEqual([r["tool"] for r in rows], [c["tool"] for c in batch])
        self.assertTrue(all(r["ok"] for r in rows), rows)
        adapter = _ScriptedNativeAdapter([
            [dict(type="tool_call", callId="load", name="tools__load", args={"domains": ["web", "godot"]}),
             dict(type="completed")],
            [dict(type="tool_call", callId="file", name="project__read", args=batch[0]["args"]),
             *(dict(type="tool_call", callId=c["tool"], name="tools__call",
                    args=dict(tool=c["tool"], argsJson="{}")) for c in batch[1:]),
             dict(type="completed")],
            [dict(type="text", text="done"), dict(type="completed")],
        ])
        out = await self.agent.run_turn(session_id=self.sid, user_text="check", allow_studio=False,
                                        tool_mode="native", provider_adapter=adapter)
        self.assertTrue(out["ok"], out.get("error"))
        self.assertEqual([r.call_id for r in adapter.submitted_results], ["load", "file", "godot.inspect", "web.inspect"])
        self.assertTrue(all(r.ok and not r.mutated for r in adapter.submitted_results))

    async def test_mixed_reads_use_host_for_stateful_tools_and_deny_writes(self):
        ctx = dict(mode="agent", engineKind="web", root=self.root, projectId=self.pid, sessionId=self.sid)
        files = [("project.read", {"path": "notes.txt"})] * 2
        async def mark(i, current):
            return i, current is ctx, current.get("readOnly")
        for name in ("godot.inspect", "web.inspect", "sprite.qa"):
            calls = files + [(name, {})] + files + [("project.create", {})]
            rows = await readonly_worker.run_read_batch(self.agent, ctx, calls, mark, lambda i, code, t: code)
            self.assertEqual(rows, [(0, False, True), (1, False, True), (2, True, None),
                                    (3, False, True), (4, False, True), "TOOL_SCOPE_DENIED"])

    async def test_progress_after_actual_session_compaction_and_native_rebuild(self):
        ledger = self.root / ".gamecraft" / "progress_ledger.json"
        ledger.parent.mkdir(exist_ok=True)
        ledger.write_text(json.dumps(dict(projectId=self.pid, goal="keep plaza", features=[
            dict(id="F1", title="stage", status="pending")])))
        for i in range(18):
            self.db.add_message(self.sid, "assistant" if i % 2 else "user", str(i) + " detail" * 75)
        requests = []
        async def ask(client, system, prompt, images=(), **kwargs):
            data = json.loads(prompt)
            if "compactSource" in data:
                return {"text": json.dumps({"keep": [1], "summary": "older notes"})}
            requests.append(data)
            return {"text": json.dumps(dict(kind="finish", message="done", outcome="answer"))}
        with patch.object(Provider, "ask", ask):
            result = await self.agent.run_turn(session_id=self.sid, user_text="continue", allow_studio=False)
        self.assertTrue(result["workflow"]["metrics"]["compaction"]["installed"])
        summary = requests[-1]["progressSummary"]
        self.assertEqual(json.loads(summary)["nextReadyFeatureIds"], ["F1"])
        projection = turn_context.native_projection(dict(mode="agent"), [], requests[-1], [], "")
        native_loop._recovery_projection(projection, [], set())
        self.assertEqual(projection["dynamic"]["progressSummary"], summary)
        other = self.db.create_session(self.pid)["id"]
        self.sid = other
        fresh = await self.compat([dict(kind="finish", message="ok", outcome="answer")])
        self.assertEqual(fresh[0]["progressSummary"], summary)

    def test_long_progress_is_valid_json(self):
        ledger = self.root / ".gamecraft" / "progress_ledger.json"
        ledger.parent.mkdir(exist_ok=True)
        ledger.write_text(json.dumps(dict(projectId=self.pid, goal="build", features=[
            dict(id=f"F{i}", title="long " * 100, status="pending") for i in range(6)])))
        text = turn_context.progress_summary(dict(projectId=self.pid, root=self.root))
        self.assertLessEqual(len(text), 600)
        self.assertIn("F0", json.loads(text)["nextReadyFeatureIds"])
        ledger.write_text(json.dumps(dict(projectId=self.pid, goal="Bearer abcdefghijklmnopqrstuvwxyz",
                                          features=[dict(id="F1", title="todo", status="pending")])))
        safe = turn_context.progress_summary(dict(projectId=self.pid, root=self.root))
        self.assertNotIn("Bearer", safe)
        self.assertIn("F1", json.loads(safe)["nextReadyFeatureIds"])
