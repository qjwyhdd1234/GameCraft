"""Cross the actual tool, orchestrator and model transport boundaries without using a cloud account."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from gas.agent import models
from gas.agent.runtime import loop
from gas.agent.runtime.adapters.http_pool import get_http_pool
from gas.agent.runtime.providers import Provider
from backend.tests.test_r5_r7_main_chain_runtime import _make_agent, _ScriptedNativeAdapter


class RuntimeDelivery(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.a, self.cfg, _, self.pid, _, self.sid, _, self.root, _ = _make_agent(Path(tmp.name))
        self.events = []

    async def run_case(self, text="Read notes", **opts):
        async def sink(ev):
            self.events.append(ev)
        return await self.a.run_turn(session_id=self.sid, user_text=text, allow_studio=False, emit=sink, **opts)

    async def test_cli_decision_stream_never_shows_tool_json(self):
        async def cli(*args, **kwargs):
            self.assertTrue(kwargs['editor_only'])
            self.assertFalse(kwargs.get('cli_conversation_id'))
            response = '{"kind":"finish","message":"hello there"}'
            if kwargs.get("emit"):
                for part in [response[:24], response[24:]]:
                    await kwargs["emit"]({"type":"token","delta":part})
            return {"ok":True,"text":response}
        with patch.object(models,"run_local_cli_turn",new=cli):
            r = await self.run_case(provider_override='cli_codex',model_override='test')
        self.assertEqual(r["status"],"answered")
        text = "".join(e["payload"]["text"] for e in self.events if e["type"]=="model_text_delta")
        self.assertEqual(text, "hello there")
        tel = r["workflow"]["metrics"]["turnTelemetry"]
        self.assertIsNotNone(tel["firstTextEmittedMs"])
        self.assertFalse(tel["providerResumeAttempted"])
        self.assertIsNone(tel["transportReused"])

    async def test_studio_probe_does_not_block_chat_or_survive_the_turn(self):
        cfg = self.cfg.load()
        for project in cfg["projects"]:
            project["kind"] = "roblox"
        self.cfg.save(cfg)
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def slow_bind(*_):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        async def answer(*args, **kwargs):
            self.assertTrue(started.is_set())
            self.assertFalse(cancelled.is_set())
            return dict(text='{"kind":"finish","message":"OK"}', reported_model="gpt-test")

        with patch.object(loop.scene, "bind", new=slow_bind), patch.object(Provider, "ask", new=answer):
            result = await asyncio.wait_for(self.a.run_turn(
                session_id=self.sid, user_text="Hello", mode="ask"), timeout=2)
        self.assertEqual(result["status"], "answered")
        self.assertTrue(cancelled.is_set())
        self.assertFalse(result["mutated"])

    async def test_custom_protocols_execute_and_pair_real_tool_results(self):
        name = "project__read"
        args = {"path": "notes.txt"}
        params = json.dumps(args)
        protocols = {
            "openai_responses": (
                "https://local.invalid/v1", "/v1/responses",
                [{"type": "response.output_item.done", "item": {
                    "id": "item1", "type": "function_call", "name": name,
                    "call_id": "gc_call1", "arguments": params}},
                 {"type": "response.completed", "response": {"id": "response1"}}],
                [{"type": "response.output_text.delta", "delta": "OK"},
                 {"type": "response.completed", "response": {"id": "response2"}}]),
            "anthropic": (
                "https://local.invalid/v1", "/v1/messages",
                [{"type": "content_block_start", "index": 0, "content_block": {
                    "id": "gc_call1", "name": name, "type": "tool_use", "input": {}}},
                 {"type": "content_block_delta", "index": 0,
                  "delta": {"type": "input_json_delta", "partial_json": params}},
                 {"type": "content_block_stop", "index": 0}, {"type": "message_stop"}],
                [{"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": "OK"}},
                 {"type": "content_block_stop", "index": 0}, {"type": "message_stop"}]),
            "gemini": (
                "https://local.invalid/v1beta", "/v1beta/models/gpt-test:streamGenerateContent",
                [{"candidates": [{"content": {"parts": [{"functionCall": {
                    "name": name, "id": "gc_call1", "args": args}, "thoughtSignature": "opaque"}]}}]}],
                [{"candidates": [{"content": {"parts": [{"thought": True, "text": "INTERNAL"},
                                                          {"text": "OK"}]}}]}]),
        }
        self.addAsyncCleanup(get_http_pool().aclose_all)
        for proto, (base, path, first, last) in protocols.items():
            with self.subTest(protocol=proto):
                self.events.clear()
                captured = []
                cfg = self.cfg.load()
                cfg["engine"].update(nativeToolsEnabled=True, customProviders=[{
                    "id": "local", "apiKey": "fixture", "baseUrl": base,
                    "models": ["gpt-test"], "protocol": proto}])
                self.cfg.save(cfg)

                async def local_stream(client, request, **kwargs):
                    captured.append((request.url.path, json.loads(request.content)))
                    chunks = first if len(captured) == 1 else last
                    body = "".join("data: " + json.dumps(e) + "\n\n" for e in chunks)
                    return httpx.Response(200, request=request, headers={"content-type": "text/event-stream"}, content=body)

                with patch.object(httpx.AsyncClient, "send", new=local_stream):
                    r = await self.run_case(provider_override="custom:local", model_override="gpt-test")
                self.assertEqual([x[0] for x in captured], [path, path], r.get("reply"))
                self.assertIn(name, json.dumps(captured[0][1]["tools"]))
                body = captured[1][1]
                wire = body.get("contents", body.get("messages", body.get("input")))
                self.assertEqual(wire[-1]["role"], "user")
                self.assertIn("Host state", json.dumps(wire[-1]))
                if proto == "gemini":
                    self.assertEqual(wire[-2]["role"], "model")
                    self.assertEqual(wire[-2]["parts"][0]["functionCall"]["id"], "gc_call1")
                    item = wire[-1]["parts"][0]["functionResponse"]
                    self.assertEqual(item["id"], "gc_call1")
                    self.assertEqual(item["name"], name)
                    self.assertEqual(wire[-2]["parts"][0]["thoughtSignature"], "opaque")
                elif proto == "anthropic":
                    self.assertEqual(wire[-2]["role"], "assistant")
                    self.assertEqual(wire[-2]["content"][0]["type"], "tool_use")
                    self.assertEqual(wire[-2]["content"][0]["id"], "gc_call1")
                    item = wire[-1]["content"][0]
                    self.assertEqual(item["type"], "tool_result")
                    self.assertEqual(item["tool_use_id"], "gc_call1")
                else:
                    item = body["input"][-2]
                    self.assertEqual(item["call_id"], "gc_call1")
                    self.assertEqual(body["previous_response_id"], "response1")
                self.assertIn("hello world", json.dumps(item))
                self.assertEqual(r["status"], "answered")
                self.assertEqual([e["payload"]["text"] for e in self.events if e["type"] == "model_text_delta"], ["OK"])
                self.assertEqual(sum(e["type"] == "model_turn_completed" for e in self.events), 1)

    async def test_native_bulk_results_keep_data_and_names(self):
        calls = [('project__read_many',{'paths':['notes.txt']}),('project.list',{}),('project.search',{'query':'hello'})]
        a = _ScriptedNativeAdapter([[dict(type='tool_call',callId=str(i),name=n,args=v) for i,(n,v) in enumerate(calls)],
                                    [dict(type='text',text='OK'),dict(type='completed')]])
        await self.run_case(provider_adapter=a,tool_mode="native")
        self.assertEqual(len(a.submitted_results),3)
        for r,k in zip(a.submitted_results,("items","entries","matches")):
            with self.subTest(key=k):
                self.assertTrue(r.ok)
                self.assertIn('notes.txt',json.dumps(r.data[k]))

    async def test_native_time_and_usage_limit(self):
        class Delayed(_ScriptedNativeAdapter):
            async def run_turn(self, session, req):
                await asyncio.sleep(.2)
                async for ev in super().run_turn(session,req):
                    yield ev
        with self.subTest(limit='deadline'), patch.object(loop,'_MODEL_IDLE_SEC',.08):
            r=await self.run_case(provider_adapter=Delayed([[dict(type='text',text='TOO LATE')]]))
            self.assertNotEqual(r["status"],"answered")
        self.a.policy_store.save({"max_tokens_per_turn":600000})
        a = _ScriptedNativeAdapter([[{"type":"usage","in":600001,"out":10},
                         dict(type="tool_call",callId="x",name="project.read",args={"path":"notes.txt"})],
                         [dict(type="text",text="budget overshoot")]])
        await self.run_case(provider_adapter=a)
        self.assertLessEqual(a.turn_idx,1)

    async def test_timeout_after_native_write_remains_undoable(self):
        class LateFollowUp(_ScriptedNativeAdapter):
            async def run_turn(self, session, request):
                if request.continuation:
                    await asyncio.sleep(2)
                async for event in super().run_turn(session, request):
                    yield event

        adapter = LateFollowUp([
            [dict(type="tool_call", callId="write1", name="project__create",
                  args={"path": "first.txt", "content": "saved"})],
            [dict(type="tool_call", callId="write2", name="project__create",
                  args={"path": "late.txt", "content": "late"})],
        ])
        with patch.object(loop, "_MODEL_IDLE_SEC", 0.6):
            result = await self.run_case(provider_adapter=adapter)
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["undoable"])
        self.assertEqual((self.root / "first.txt").read_text(), "saved")
        self.assertFalse((self.root / "late.txt").exists())
        self.assertEqual(result["workflow"]["metrics"]["turnTelemetry"]["errorCategory"], "PROVIDER_TIMEOUT")
        await self.a.undo_turn(self.pid, self.sid, result["operationReceipt"]["turnId"])
        self.assertFalse((self.root / "first.txt").exists())

    async def test_configured_chat_transport_two_turns_and_native_read(self):
        cfg=self.cfg.load()
        cfg['engine'].update(nativeToolsEnabled=True,openaiBaseUrl='https://test.invalid/v1',openaiApiKey='local-fixture')
        self.cfg.save(cfg)
        captured=[]
        async def offline(client,request,**kwargs):
            req = request
            captured.append(json.loads(req.content))
            delta={"content":"OK"}
            if len(captured)==1:
                delta={"tool_calls":[{"index":0,"id":"call1","type":"function",
                       "function":{"name":"project__read","arguments":json.dumps({"path":"notes.txt"})}}]}
            choice={"delta":delta,"finish_reason":"tool_calls" if "tool_calls" in delta else "stop"}
            payload='data: '+json.dumps({"choices":[choice]})+'\n\ndata: [DONE]\n\n'
            return httpx.Response(200,request=req,headers={'content-type':'text/event-stream'},content=payload)
        try:
            with patch.object(httpx.AsyncClient,'send',new=offline),patch.object(Provider,'_api',side_effect=AssertionError("fallback")):
                for q in ("Read marker_A1", "What was my marker?"):
                    await self.run_case(q)
            self.assertEqual(len(captured),3)
            self.assertIn('project__read',[t["function"]["name"] for t in captured[0]["tools"]])
            self.assertEqual(captured[1]["messages"][-2]["role"], "tool")
            self.assertIn("hello world", captured[1]["messages"][-2]["content"])
            self.assertIn("Host state", captured[1]["messages"][-1]["content"])
            self.assertIn("marker_A1",json.dumps(captured[2]["messages"]))
            self.assertEqual(sum(e['type']=='model_session_started' for e in self.events),2)
        finally:
            await get_http_pool().aclose_all()
