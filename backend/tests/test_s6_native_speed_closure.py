"""Stage 6: local SSE streams, real journal, no cloud credentials."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from gas.agent.runtime import tools, transactions
from gas.agent.runtime.adapters.http_pool import get_http_pool
from gas.agent.runtime.providers import Provider
from test_core_hardening_h1 import Capture, call, DONE
from test_r5_r7_main_chain_runtime import _make_agent
from test_sprite2d_p0_gates import _knight_spec


class Stage6(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.agent, self.cfg, self.db, self.pid, _, self.sid, _, self.root, _ = _make_agent(Path(tmp.name))
        self.addAsyncCleanup(get_http_pool().aclose_all)

    async def turn(self, adapter=None, **kw):
        if adapter:
            kw.update(provider_adapter=adapter, tool_mode="native")
        return await self.agent.run_turn(session_id=self.sid, user_text="continue", allow_studio=False, **kw)

    async def test_hot_live_schema_and_revoke(self):
        ctx = dict(projectId=self.pid, sessionId=self.sid, mode="agent", engineKind="web")
        data = (await tools.describe_tools(self.agent, "tools.describe", {"domain": "sprite2d"}, ctx))["data"]
        for change in (dict(mode="ask"), dict(readOnly=True), dict(previewOnly=True), dict(worker=True),
                       dict(projectId="other"), dict(scopeEpoch=8), dict(lockedFields=["x"])):
            tools.discovery_view(self.agent, ctx, tools.registry(ctx), data=data)
            base = {}
            tools.project_discovery(self.agent, ctx, tools.registry(ctx), base, [])
            schemas = base["loadedToolSchemas"]
            self.assertLessEqual(len(schemas), 4)
            self.assertLessEqual(len(json.dumps(schemas, ensure_ascii=False, separators=(",", ":"))), 6000)
            self.assertIn("pixel_stamp", str(schemas["sprite.render_spec"]))
            other = dict(ctx, **change)
            tools.project_discovery(self.agent, other, tools.registry(other), base, [])
            self.assertNotIn("loadedToolSchemas", base)

    async def test_gemini_signatures_alias_and_accounting(self):
        cfg = self.cfg.load()
        cfg["engine"].update(nativeToolsEnabled=True, geminiApiKeys=["fixture"], geminiModel="gemini-test")
        self.cfg.save(cfg)
        sent, events = [], []
        async def sink(event):
            events.append(event)

        async def stream(client, request, **kw):
            sent.append(json.loads(request.content))
            parts = [dict(thought=True, text="PRIVATE", thoughtSignature="sig1"),
                     dict(text="checking", thoughtSignature="sig2"), dict(thoughtSignature="sig3"),
                     dict(functionCall=dict(id="f", name="project__read", args=dict(path="notes.txt")),
                          thoughtSignature="sig4")] if len(sent) == 1 else [dict(text="done")]
            data = dict(candidates=[dict(content=dict(parts=parts))],
                        usageMetadata=dict(promptTokenCount=100, cachedContentTokenCount=60,
                                           candidatesTokenCount=7, thoughtsTokenCount=3, totalTokenCount=110))
            return httpx.Response(200, request=request, text="data: " + json.dumps(data) + "\n\n")

        with patch.object(httpx.AsyncClient, "send", stream):
            result = await self.turn(provider_override="gemini", model_override="gemini-3.8-flash", effort_override="low", emit=sink)
        self.assertTrue(result["ok"], result.get("error"))
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[1]["generationConfig"]["thinkingConfig"]["thinkingLevel"], "LOW")
        self.assertEqual(sent[1]["contents"][-2]["role"], "model")
        self.assertEqual(sent[1]["contents"][-1]["role"], "user")
        self.assertIn("functionResponse", sent[1]["contents"][-1]["parts"][0])
        parts = sent[1]["contents"][-2]["parts"]
        self.assertEqual([p.get("thoughtSignature") for p in parts], ["sig1","sig2","sig3","sig4"])
        self.assertNotIn("PRIVATE", str(events))
        self.assertNotIn("sig1", str(events))
        m = result["workflow"]["metrics"]
        self.assertTrue(m["pricingMatched"])
        self.assertEqual(m["effectiveEffort"], "low")
        self.assertEqual(m["cacheHitRate"], .6)
        row = json.loads(self.agent.usage_ledger.path.read_text(encoding="utf8").splitlines()[-1])
        self.assertEqual(row["runId"], result["runId"])
        for u in (m["usage"], row):
            self.assertEqual([u[k] for k in ("inputTokens", "uncachedInputTokens", "cacheReadTokens",
                                             "outputTokens", "thinkingTokens")], [200, 80, 120, 20, 6])
        self.assertNotIn("PRIVATE", str(result))

    async def test_native_mixed_order(self):
        (self.root / "project.godot").write_text('[application]\nconfig/name="Demo"\n')
        for i in range(4):
            (self.root / f"{i}.txt").write_text(str(i))
        calls = [call("project.read", str(i), path=f"{i}.txt") for i in range(4)]
        calls += [call("tools.call", "inspect", tool="godot.inspect", argsJson="{}"),
                  call("project.create", "write", path="done.txt", content="once")]
        adapter = Capture([[call("tools.load", "load", domain="godot")], calls, DONE])
        execute = transactions.execute
        overlapped = asyncio.Event()
        reading = set()
        trace = []

        async def instrument(agent, ctx, decision, *args, **kwargs):
            if decision.tool == "project.read":
                self.assertTrue(ctx.get("_parallelFileRead") and ctx.get("readOnly") and ctx.get("worker"))
                self.assertNotIn("approval", ctx)
                path = decision.args["path"]
                reading.add(path)
                if len(reading) >= 2:
                    overlapped.set()
                try:
                    await asyncio.wait_for(overlapped.wait(), 2)
                    return await execute(agent, ctx, decision, *args, **kwargs)
                finally:
                    reading.remove(path)
                    trace.append(path)
            self.assertFalse(reading)
            self.assertFalse(ctx.get("worker"))
            trace.append(decision.tool)
            return await execute(agent, ctx, decision, *args, **kwargs)

        with patch.object(transactions, "execute", instrument):
            result = await self.turn(adapter)
        self.assertTrue(result["ok"], result.get("error"))
        self.assertTrue(overlapped.is_set())
        self.assertEqual(trace[-2:], ["godot.inspect", "project.create"])
        self.assertEqual([r.call_id for r in adapter.submitted_results],
                         ["load", "0", "1", "2", "3", "inspect", "write"])
        self.assertTrue(all(r.ok for r in adapter.submitted_results))
        self.assertEqual((self.root/"done.txt").read_text(), "once")
        self.assertFalse(self.agent.write_lock.locked())

    async def test_sse_before_completion(self):
        streams = {
            "gemini": ([dict(candidates=[dict(content=dict(parts=[dict(thought=True, text="PRIVATE"),
                                                                    dict(text="visible")]))])],
                       [dict(usageMetadata=dict(promptTokenCount=100, cachedContentTokenCount=60,
                                                candidatesTokenCount=7))]),
            "anthropic": ([
                dict(type="message_start", message=dict(usage=dict(input_tokens=30, cache_read_input_tokens=60,
                                                                   cache_creation_input_tokens=10))),
                dict(type="content_block_start", index=0, content_block=dict(type="text", text="")),
                dict(type="content_block_delta", index=0, delta=dict(type="text_delta", text="visible"))],
                [dict(type="content_block_stop", index=0), dict(type="message_delta", usage=dict(output_tokens=7)),
                 dict(type="message_stop")]),
            "openai_responses": ([dict(type="response.output_text.delta", delta="visible")],
                [dict(type="response.completed", response=dict(id="resp_test", usage=dict(
                    input_tokens=100, input_tokens_details=dict(cached_tokens=60), output_tokens=7)))])
        }
        for proto, (start, finish) in streams.items():
            with self.subTest(proto=proto):
                ready = asyncio.Event()
                cfg = self.cfg.load()
                cfg["engine"].update(nativeToolsEnabled=True, customProviders=[dict(
                    id="local", apiKey="fixture", baseUrl="https://local.invalid/v1",
                    models=["gpt-test"], protocol=proto)])
                self.cfg.save(cfg)

                async def sink(event):
                    if event.get("type") == "model_text_delta":
                        self.assertEqual(event["payload"]["text"], "visible")
                        ready.set()

                class Stream(httpx.AsyncByteStream):
                    async def __aiter__(self):
                        for group in (start, finish):
                            for chunk in group:
                                yield ("data: " + json.dumps(chunk) + "\n\n").encode()
                            await asyncio.wait_for(ready.wait(), 1)

                async def send(client, request, **kw):
                    return httpx.Response(200, request=request, stream=Stream())

                with patch.object(httpx.AsyncClient, "send", send):
                    result = await self.turn(provider_override="custom:local", model_override="gpt-test", emit=sink)
                self.assertTrue(result["ok"], result.get("error"))
                self.assertTrue(ready.is_set())
                m = result["workflow"]["metrics"]
                self.assertIsNotNone(m["turnTelemetry"]["firstUserVisibleMs"])
                u = m["usage"]
                self.assertEqual((u["inputTokens"], u["cacheReadTokens"], u["outputTokens"]), (100, 60, 7))
                self.assertEqual(u["uncachedInputTokens"], 30 if proto == "anthropic" else 40)
                if proto == "anthropic":
                    self.assertEqual(u["cacheWriteTokens"], 10)

    async def test_godot_conflict_can_reread(self):
        from test_godot4_runtime import SCENE
        (self.root / "project.godot").write_text('[application]\nconfig/name="Demo"\n')
        scene = self.root / "main.tscn"
        scene.write_text(SCENE)
        def host(cid, tool="godot.read_scene", **args):
            return [call("tools.call", cid, tool=tool, argsJson=json.dumps(dict(path=scene.name, **args)))]

        class Editor(Capture):
            async def submit_tool_result(self, session, result):
                await super().submit_tool_result(session, result)
                if result.call_id == "r1":
                    scene.write_text(SCENE.replace("Root", "Changed"))
                if result.call_id in ("r1", "r2"):
                    self.turns.append(host("p" + result.call_id, "godot.patch_scene",
                                           expectedVersion=result.data["version"],
                                           ops=[dict(op="add_node", name="Child", type="Node", parent=".")]))
                    self.turns.append(host("r2") if result.call_id == "r1" else DONE)

        adapter = Editor([[call("tools.load", "load", domain="godot")], host("r1")])
        result = await self.turn(adapter)
        self.assertEqual(len(adapter.submitted_results), 5, result.get("error"))
        _, before, conflict, after, retried = adapter.submitted_results
        self.assertTrue(before.ok)
        self.assertFalse(conflict.ok)
        self.assertEqual(conflict.data.get("code"), "VERSION_CONFLICT")
        self.assertTrue(after.ok, after)
        self.assertNotEqual(before.data["version"], after.data["version"])
        self.assertTrue(retried.verified and retried.mutated)
        self.assertIn("Changed", scene.read_text())
        self.assertEqual(scene.read_text().count('name="Child"'), 1)
        self.assertTrue(result["ok"], result.get("error"))
        self.assertFalse(self.agent.write_lock.locked())

    async def test_compat_godot_retry_settles_persisted_task(self):
        from gas.agent.runtime.godot4 import read_tscn_scene
        from test_godot4_runtime import SCENE
        (self.root / "project.godot").write_text('[application]\nconfig/name="Demo"\n')
        scene = self.root / "main.tscn"
        scene.write_text(SCENE)
        version = read_tscn_scene(self.root, scene.name)["version"]
        scene.write_text(SCENE.replace("Root", "Changed"))
        current = read_tscn_scene(self.root, scene.name)["version"]

        def add_child(expected):
            args = dict(path=scene.name, expectedVersion=expected,
                        ops=[dict(op="add_node", name="Child", type="Node", parent=".")])
            return dict(kind="call", tool="godot.patch_scene", args=args)

        actions = [dict(kind="observe", tool="tools.describe", args=dict(domain="godot")),
                   add_child(version), add_child(current),
                   dict(kind="finish", message="done", outcome="completed")]

        async def ask(client, system, prompt, images=(), **kwargs):
            return {"text": json.dumps(actions.pop(0))}

        with patch.object(Provider, "ask", ask):
            result = await self.turn()
        self.assertTrue(result["ok"], result.get("error"))
        self.assertEqual(scene.read_text().count('name="Child"'), 1)
        with self.agent.journal.connect() as db:
            row = db.execute("SELECT completed_ops_json, failed_ops_json FROM agent_tasks WHERE last_run_id=?",
                             (result["runId"],)).fetchone()
        completed, = json.loads(row["completed_ops_json"])
        self.assertEqual(len(completed["recoveredCallIds"]), 1)
        self.assertEqual(json.loads(row["failed_ops_json"]), [])

    async def test_cancel_stops_next_segment(self):
        signal = asyncio.Event()
        async def sink(event):
            if event.get("type") == "tool_start" and event.get("tool") == "project.read":
                signal.set()
        adapter = Capture([[call("project.read", "read", path="notes.txt"),
                            call("project.create", "write", path="blocked.txt", content="oops")], DONE])
        await self.turn(adapter, cancel_event=signal, emit=sink)
        self.assertTrue(signal.is_set())
        self.assertFalse((self.root / "blocked.txt").exists())
        self.assertFalse(self.agent.write_lock.locked())
        self.assertTrue((await self.turn(Capture([DONE])))["ok"])

    async def test_undo_retry_and_legacy_partial_response(self):
        adapter = Capture([[call("project.create", "w", path="undo.txt", content="original")], DONE])
        result = await self.turn(adapter)
        rid = result["runId"]
        op = next(o for o in self.agent.journal.writes(rid) if o["tool"] == "project.create")
        path = self.root / "undo.txt"
        original = path.rename(self.root / "preserved.txt")
        path.write_text("manual")
        def undo(cid):
            return [call("tools.call", cid, tool="operation.undo",
                         argsJson=json.dumps(dict(scope="operation", operationId=op["id"])))]
        adapter = Capture([[call("tools.load", "load", domain="operation")], undo("a"), undo("b"), DONE])
        async def restore(event):
            if event.get("type") == "tool_end" and event.get("tool") == "operation.undo" and original.exists():
                original.replace(path)
        result = await self.turn(adapter, emit=restore)
        _, conflict, retried = adapter.submitted_results
        self.assertFalse(conflict.ok)
        self.assertEqual(conflict.data.get("code"), "undo_conflict")
        self.assertTrue(retried.ok, retried)
        self.assertFalse(path.exists())
        self.assertTrue(result["ok"], result.get("error"))
        journal = self.agent.journal
        with journal.connect() as db:
            db.execute("UPDATE agent_runs SET response=? WHERE run=?", (json.dumps("legacy"), rid))
        journal.record_partial_undo(rid, undone_ids={op["id"]}, remaining_ids=["other"])
        for state in ("verified", "partial", "unknown"):
            key = journal.reserve(rid, "project.create", state, 20)
            journal.mark(key, state, dict(ok=False, mutated=False))
            with self.assertRaises(ValueError):
                journal.reserve(rid, "project.create", state, 21)

    def test_repeated_history_commits_preserve_pairs(self):
        from types import SimpleNamespace
        from gas.agent.runtime.adapters.request_state import (
            PreparedHistory, RequestRejected, fit_body, validate_tool_call_pairs)
        live = dict(contents=[dict(role="user", parts=[dict(text="anchor")])], pending_fn_responses=[])
        for n in range(3):
            for i in range(8):
                cid = f"{n}-{i}"
                live["contents"].extend([
                    dict(role="model", parts=[dict(functionCall=dict(id=cid, name="read", args={}))]),
                    dict(role="user", parts=[dict(functionResponse=dict(id=cid, name="read",
                                                                        response=dict(data="x"*1100)))])])
            prepared = PreparedHistory(live)
            req = SimpleNamespace(input_limit_tokens=1600, wire_metrics={}, context_projection={})
            body = fit_body(dict(contents=list(live["contents"])), prepared.state, req, "gemini")
            self.assertGreater(req.wire_metrics["droppedItems"], 0)
            self.assertTrue(validate_tool_call_pairs(body["contents"], protocol="gemini")[0])
            stale = PreparedHistory(live)
            prepared.commit()
            with self.assertRaises(RequestRejected):
                stale.commit()
            self.assertEqual(live["contents"], body["contents"])
            self.assertEqual(live["_generation"], n+1)

    async def test_eight_turn_compaction_and_recolor(self):
        ledger = self.root / ".gamecraft" / "progress_ledger.json"
        ledger.parent.mkdir(exist_ok=True)
        ledger.write_text(json.dumps(dict(projectId=self.pid, goal="keep", features=[
            dict(id="F1", title="stage", status="pending")])))
        actions = [dict(kind="observe", tool="tools.describe", args=dict(domain="sprite2d")),
                   dict(kind="call", tool="sprite.render_spec", args=_knight_spec())]
        prompts = []
        async def ask(client, system, prompt, images=(), **kwargs):
            view = json.loads(prompt)
            if "compactSource" in view:
                return {"text": json.dumps(dict(keep=[1], summary="older notes"))}
            prompts.append(view)
            if actions:
                return {"text": json.dumps(actions.pop(0))}
            if turn == 1 and len(prompts) == 1:
                ref = view["priorAssetVersions"][0]
                return {"text": json.dumps(dict(kind="call", tool="sprite.render_spec", args=dict(
                    assetId=ref["assetId"], baseVersion=ref["versionId"],
                    palette=dict(_knight_spec()["palette"], plume="#00ff00"))))}
            return {"text": json.dumps(dict(kind="finish", message="done",
                                            outcome="completed" if turn < 2 else "answer"))}

        installed = set()
        versions = []
        with patch.object(Provider, "ask", ask):
            for turn in range(8):
                prompts.clear()
                if turn in (1, 2, 3, 4):
                    for i in range(18):
                        self.db.add_message(self.sid, "assistant" if i % 2 else "user", str(i) + " detail" * 75)
                adapter = Capture([DONE]) if turn >= 3 and turn % 2 else None
                if turn == 3:
                    adapter = Capture([[call("project.read", "missing", path="absent.txt")],
                                       [call("project.read", "retry", path="absent.txt")], DONE])
                if turn == 5:
                    signal = asyncio.Event()
                    async def stop(event):
                        if event.get("type") == "tool_start":
                            signal.set()
                    adapter = Capture([[call("project.create", "cancelled", path="never.txt", content="never")]])
                    await self.turn(adapter, emit=stop, cancel_event=signal)
                    self.assertTrue(signal.is_set())
                    self.assertFalse((self.root / "never.txt").exists())
                    continue
                async def recover(event):
                    if turn == 3 and event.get("type") == "tool_end" and not event.get("ok"):
                        (self.root / "absent.txt").write_text("restored")
                result = await self.turn(adapter, emit=recover)
                if turn == 3:
                    self.assertEqual([r.ok for r in adapter.submitted_results], [False, True])
                self.assertTrue(result["ok"], result.get("error"))
                m = result["workflow"]["metrics"]
                if (m.get("compaction") or {}).get("installed"):
                    installed.add(turn)
                if not turn:
                    continue
                first = adapter.requests[0][1].context_projection["dynamic"] if adapter else prompts[0]
                self.assertIn("pixel_stamp", str(first["loadedToolSchemas"]["sprite.render_spec"]))
                self.assertIn("F1", first["progressSummary"])
                self.assertIn("sprite.render_spec", str(first["priorVerifiedWrites"]))
                versions.append(first["priorAssetVersions"][0]["versionId"])
                if turn == 1:
                    self.assertEqual(len(prompts), 2)
                    self.assertTrue(prompts[-1]["results"][-1]["ok"])
        self.assertTrue({1, 2, 3}.issubset(installed), installed)
        self.assertNotEqual(versions[0], versions[1])
        self.assertEqual(len(set(versions[1:])), 1)

    def test_gemini_tariff_and_effort(self):
        from gas.agent.models import enrich_catalog_models
        from gas.agent.telemetry import resolve_model_rate
        from gas.agent.runtime.adapters.gemini_adapter import GeminiProviderAdapter
        from test_core_requests import request
        from types import SimpleNamespace
        model = "gemini-3.8-flash"
        with patch("gas.agent.telemetry._load_powertools_rates", return_value=[]):
            for year, prices in [(2026, (.75, .075, 3.75)), (2027, (1.5, .15, 7.5))]:
                with patch("gas.agent.telemetry.time.gmtime", return_value=SimpleNamespace(tm_year=year)):
                    rate = resolve_model_rate("models/" + model)
                self.assertEqual((rate["input"], rate["cache"], rate["output"]), prices)
            self.assertIsNone(resolve_model_rate(model + "-tts"))
        entry, = enrich_catalog_models("gemini", [dict(id=model)])
        self.assertEqual(entry["defaultEffort"], "medium")
        adapter = GeminiProviderAdapter()
        session = SimpleNamespace(handle_id="test", binding=SimpleNamespace(model_id=model, effort=None))
        for value in ("minimal", "low", "medium", "high"):
            _, body = adapter._build_request_body(session, request(effort=value))
            sent = body.get("generationConfig", {}).get("thinkingConfig", {}).get("thinkingLevel")
            self.assertEqual(sent, None if value == "minimal" else value.upper())

    async def test_native_read_only_load_survives_revocation(self):
        adapter = Capture([[call("tools.load", "full", domain="sprite2d")], DONE])
        await self.turn(adapter)
        self.assertIn("sprite.render_spec", str(adapter.requests[-1][1].context_projection["dynamic"]))
        read = Capture([[call("tools.load", "ro", domain="sprite2d")],
                        [call("tools.call", "inspect", tool="sprite.capabilities", argsJson="{}")], DONE])
        result = await self.turn(read, mode="ask")
        self.assertTrue(result["ok"], result.get("error"))
        self.assertEqual([r.ok for r in read.submitted_results], [True, True])
        for _, req in read.requests:
            self.assertNotIn("sprite.render_spec", str(req.context_projection["dynamic"]))
        again = Capture([DONE])
        await self.turn(again)
        self.assertNotIn("loadedToolSchemas", again.requests[0][1].context_projection["dynamic"])

    async def test_live_schema_promotion_and_signature_fallback(self):
        from gas.agent.runtime import sprite2d
        ctx = dict(projectId=self.pid, sessionId=self.sid, mode="agent", engineKind="godot")
        live = tools.registry(ctx)
        tools.discovery_view(self.agent, ctx, live, used="godot.patch_scene")
        data = (await tools.describe_tools(self.agent, "tools.describe", {"domain": "sprite2d"}, ctx))["data"]
        tools.discovery_view(self.agent, ctx, live, data=data)
        base = {}
        tools.project_discovery(self.agent, ctx, live, base, [])
        schemas = base["loadedToolSchemas"]
        self.assertEqual(schemas["godot.patch_scene"]["properties"]["ops"]["items"]["type"], "object")
        name = "sprite.render_spec"
        tools.discovery_view(self.agent, ctx, live, used=name)
        current = dict(sprite2d.DETAILED_SCHEMAS[name], description="new public description")
        with patch.dict(sprite2d.DETAILED_SCHEMAS, {name: current}):
            tools.project_discovery(self.agent, ctx, live, base, [], native=True)
            self.assertEqual(base["loadedToolSchemas"][name], current)
        self.assertNotIn("new public description", str(self.agent._tool_discovery))
        tools.project_discovery(self.agent, ctx, live, base, [], native=True)
        self.assertNotEqual(base["loadedToolSchemas"][name], current)
        self.assertLessEqual(len(json.dumps(base["loadedToolSchemas"], ensure_ascii=False, separators=(",", ":"))), 12000)

    async def test_cancel_while_queued_for_write_lock(self):
        from gas.agent.runtime.provider_contracts import ToolCallEnvelope
        from gas.agent.runtime.tool_bridge import ToolBridge
        signal = asyncio.Event()
        ctx = dict(projectId=self.pid, sessionId=self.sid, engineKind="web", scopeEpoch="1",
                   mode="agent", root=self.root, runId="pending", context_ok=lambda: True)
        pending = ToolCallEnvelope(call_id="c", provider_call_id="c", name="project.create",
                                   arguments=dict(path="after.txt", content="never"), project_id=self.pid,
                                   session_id=self.sid, scope_epoch="1", idempotency_key="same", origin="model_native")
        async with self.agent.write_lock:
            task = asyncio.create_task(ToolBridge().execute(self.agent, ctx, pending, cancel_event=signal))
            await asyncio.sleep(.03)
            self.assertFalse(task.done())
            signal.set()
            done, _ = await asyncio.wait([task], timeout=.5)
            if not done:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                self.fail("queued write did not observe cancellation")
            self.assertEqual(task.result().status, "cancelled")
            self.assertTrue(self.agent.write_lock.locked())
        self.assertFalse(self.agent.write_lock.locked())
        self.assertFalse((self.root / "after.txt").exists())
        self.assertFalse(self.agent.journal.writes("pending"))

    async def test_rebuild_after_older_write_and_cross_turn_reference(self):
        paths = [f"read-{i}.txt" for i in range(9)]
        for path in paths:
            (self.root / path).write_text(path)
        adapter = Capture([[call("project.create", "write", path="kept.txt", content="one")],
                           [call("project.read", path, path=path) for path in paths],
                           [dict(type="error", code="CONTEXT_EXPIRED", message="context window exceeded")], DONE])
        result = await self.turn(adapter)
        self.assertTrue(result["ok"], result.get("error"))
        self.assertEqual(adapter.open_count, 2)
        dyn = adapter.requests[-1][1].context_projection["dynamic"]
        self.assertNotIn("kept.txt", str(dyn["recovery"]["recentOperations"]))
        self.assertEqual(dyn["verifiedWrites"], [dict(tool="project.create", target="kept.txt")])
        self.assertEqual([r.call_id for r in adapter.submitted_results], ["write", *paths])
        self.assertEqual(len(self.agent.journal.writes(result["runId"])), 1)
        next_turn = Capture([DONE])
        await self.turn(next_turn)
        view = next_turn.requests[0][1].context_projection["dynamic"]
        self.assertEqual(view["priorVerifiedWrites"], dyn["verifiedWrites"])
        self.assertNotIn("loadedToolSchemas", view)
        self.assertEqual((self.root / "kept.txt").read_text(), "one")

    def test_rejected_with_unknown_outcome_retains_fence_and_dedup(self):
        journal = self.agent.journal
        for field in ("requiresReconcile", "outcomeUnknown"):
            key = journal.reserve("run", "project.create", field, 1, resource=field)
            journal.mark(key, "rejected", dict(ok=False, mutated=False, **{field: True}))
            with self.assertRaises(ValueError):
                journal.reserve("run", "project.create", field, 2)
            self.assertIsNotNone(journal.pending_fence(field))

    async def test_interrupted_streams_never_repeat_public_text_or_consume_pending(self):
        import copy
        from test_core_requests import channels, collect, request, seed

        frames = {
            "gemini_native": dict(candidates=[dict(content=dict(parts=[dict(text="first")]))]),
            "anthropic_messages": dict(type="content_block_start", index=0, content_block=dict(type="text", text="first")),
            "openai_responses": dict(type="response.output_text.delta", delta="first"),
            "openai_chat": dict(choices=[dict(delta=dict(content="first"))]),
        }
        for adapter, session, state in channels(backoff_base=0):
            with self.subTest(adapter=adapter.protocol):
                seed(state)
                before = copy.deepcopy(state)
                calls = []

                class Broken(httpx.AsyncByteStream):
                    async def __aiter__(self):
                        yield ("data: " + json.dumps(frames[adapter.protocol]) + "\n\n").encode()
                        raise httpx.ReadError("stream interrupted")

                async def send(client, request, **kw):
                    calls.append(request)
                    return httpx.Response(200, request=request, stream=Broken())

                with patch.object(httpx.AsyncClient, "send", send):
                    events = await collect(adapter, session, request("", continuation=True))
                self.assertEqual(state, before)
                self.assertEqual(events[-1].type, "model_error")
                self.assertEqual([e.payload["text"] for e in events if e.type == "model_text_delta"], ["first"])
                self.assertEqual(len(calls), 1)

    async def test_gemini_read_timeout_does_not_restart_expensive_generation(self):
        from test_core_requests import channels, collect, request
        adapter, session, state = list(channels(backoff_base=0))[-1]
        attempts = []
        async def send(client, request, **kw):
            attempts.append(request)
            raise httpx.ReadTimeout("read timeout")
        with patch.object(httpx.AsyncClient, "send", send):
            events = await collect(adapter, session, request())
        self.assertEqual(events[-1].type, "model_error")
        self.assertEqual(events[-1].payload["errorCategory"], "PROVIDER_TIMEOUT")
        self.assertEqual(state["contents"], [])
        self.assertEqual(len(attempts), 1)

    async def test_empty_or_private_only_stream_preserves_history(self):
        import copy
        from test_core_requests import channels, collect, request, seed
        empty = {
            "gemini_native": [dict(candidates=[dict(content=dict(parts=[
                dict(thought=True, text="PRIVATE", thoughtSignature="signed"), dict(thoughtSignature="extra")]))])],
            "anthropic_messages": [dict(type="content_block_start", index=0,
                                        content_block=dict(type="text", text="  ")),
                                   dict(type="content_block_stop", index=0), dict(type="message_stop")],
            "openai_responses": [dict(type="response.completed", response=dict(id="empty"))],
            "openai_chat": [dict(choices=[dict(delta=dict(content="  "), finish_reason="stop")])],
        }
        for adapter, session, state in channels():
            with self.subTest(adapter=adapter.protocol):
                seed(state)
                before = copy.deepcopy(state)
                async def send(client, request, **kw):
                    data = "".join("data: " + json.dumps(item) + "\n\n" for item in empty[adapter.protocol])
                    return httpx.Response(200, request=request, text=data)
                with patch.object(httpx.AsyncClient, "send", send):
                    events = await collect(adapter, session, request("", continuation=True))
                self.assertEqual(events[-1].type, "model_error")
                self.assertNotIn("PRIVATE", str(events))
                self.assertEqual(state, before)
                self.assertIsNone(session.native_session_id)

    async def test_native_recolor_without_another_load(self):
        first = Capture([[call("tools.load", "load", domains=["sprite2d", "web"])],
                         [call("tools.call", "paint", tool="sprite.render_spec", argsJson=json.dumps(_knight_spec()))],
                         DONE])
        created = await self.turn(first)
        self.assertTrue(created["ok"], created.get("error"))
        row = next(o for o in self.agent.journal.writes(created["runId"]) if o["tool"] == "sprite.render_spec")
        old = json.loads(row["result"])
        args = dict(assetId=old["assetId"], baseVersion=old["versionId"],
                    palette=dict(_knight_spec()["palette"], plume="#00ff00"))
        second = Capture([[call("tools.call", "color", tool="sprite.render_spec", argsJson=json.dumps(args))], DONE])
        updated = await self.turn(second)
        self.assertTrue(updated["ok"], updated.get("error"))
        self.assertEqual([r.call_id for r in second.submitted_results], ["color"])
        self.assertTrue(second.submitted_results[0].verified)
        before = first.requests[0][1].context_projection
        after = second.requests[0][1].context_projection
        self.assertEqual(before["system"], after["system"])
        self.assertEqual(before["tools"], after["tools"])
        self.assertIn("pixel_stamp", str(after["dynamic"]["loadedToolSchemas"]["sprite.render_spec"]))
        self.assertEqual(after["dynamic"]["priorAssetVersions"][0]["versionId"], args["baseVersion"])
        op, = self.agent.journal.writes(updated["runId"])
        new = json.loads(op["result"])
        self.assertEqual(old["assetId"], new["assetId"])
        self.assertNotEqual(old["versionId"], new["versionId"])

    async def test_gemini_compat_aliases_keep_selected_model(self):
        from gas.agent.runtime.providers import normalize_gemini_request
        cfg = self.cfg.load()
        cfg["engine"].update(provider="gemini", model="gemini-3.8-flash", geminiModel="legacy",
                             nativeToolsEnabled=False, geminiApiKeys=["fixture"])
        self.cfg.save(cfg)
        for provider in ("gemini", "gemini_api"):
            original = dict(provider=provider, user_text="verbatim", session_id=self.sid)
            req = normalize_gemini_request(self.agent, original)
            self.assertEqual(req["provider_override"], "gemini_api")
            self.assertEqual(req["model_override"], "gemini-3.8-flash")
            self.assertEqual(req["user_text"], original["user_text"])
            client = Provider(cfg["engine"], provider, req["model_override"], "medium")
            response = dict(candidates=[dict(content=dict(parts=[dict(text="ok")]))],
                            usageMetadata=dict(promptTokenCount=42, cachedContentTokenCount=0,
                                               candidatesTokenCount=7))
            with patch("gas.agent.models.GeminiAPIAdapter.generate", return_value=response):
                result = await client.ask("system", "verbatim")
            self.assertEqual(result["text"], "ok")
            self.assertEqual(result["usage_normalized"]["cached_tokens"], 0)

    def test_changed_patch_or_missing_undo_receipt_keeps_failure(self):
        from gas.agent.runtime.contracts import infer_write_intent_digest
        from gas.agent.runtime.turn_lifecycle import _cas_retry_digest, _reconcile_recovered_write_failures
        for name, error, args, new_args, receipt in [
            ("godot.patch_scene", "VERSION_CONFLICT", dict(path="main.tscn", ops=[dict(name="A")], expectedVersion="v1"),
             dict(path="main.tscn", ops=[dict(name="B")], expectedVersion="v2"),
             dict(previousVersion="v2", version="v3")),
            ("operation.undo", "undo_conflict", dict(operationId="a"), dict(operationId="a"),
             dict(undoneOperationIds=["b"])),
        ]:
            failure = dict(tool=name, effect="modify", target=args.get("path") or args["operationId"], projectId=self.pid,
                           sessionId=self.sid, runId="run", status="rejected", mutated=False,
                           errorCode=error, writeIntentDigest=infer_write_intent_digest(name, args),
                           casRetryDigest=_cas_retry_digest(name, args))
            kept, resolved = _reconcile_recovered_write_failures(
                [failure], tool_name=name, op_target=failure["target"], data=receipt,
                write_intent_digest=infer_write_intent_digest(name, new_args), project_id=self.pid,
                session_id=self.sid, studio_id="", run_id="run", call_id="later", args=new_args,
                write_ok=True, write_mutated=True, write_verified=True)
            self.assertEqual(kept, [failure])
            self.assertFalse(resolved)
