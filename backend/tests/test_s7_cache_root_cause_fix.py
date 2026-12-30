"""S7 acceptance tests. Child processes use actual pipes, never a logged-in CLI."""
import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from gas.agent import models
from gas.agent.runtime import turn_transport as tt, context_budget as cb, turn_context as tc
from gas.agent.runtime.providers import Provider, PlanningFailure
from gas.agent.runtime.continuity import revalidate_reads
from gas.agent.runtime.read_freshness import file_dependency_version
from gas.agent.runtime.adapters.request_state import PreparedHistory
from gas.agent.runtime import native_tool_schema
from test_core_requests import channels, request

CHILD = r"""
import json,sys
for line in sys.stdin:
    text = json.loads(line)["message"]["content"]
    payload = json.loads(text.split("\n")[-1])
    step = payload.get("budget",{}).get("step")
    def send(**kv): print(json.dumps(kv),flush=True)
    send(event="step_update",step_update=dict(step_type="user_input"))
    if step=="transient":
        send(event="step_update",step_update=dict(step_type="agent_response",model="other"))
    if step=="transient-cid":
        send(event="step_update",step_update=dict(step_type="agent_response",conversation_id="another"))
    if step == "tool":
        send(event="step_update",step_update=dict(step_type="run_command"))
    if step == "unknown":
        send(event="strange")
    action = dict(read=("observe","project.list"),write=("call","project.patch"),
                  build=("call","web.build"),bad=("call","hidden.write")).get(step)
    reply = dict(kind=action[0],tool=action[1],args={}) if action else dict(kind="finish",message=text)
    if step==1:
        reply = dict(kind="call",tool="project.create",args=dict(path="requires-approval.txt",content="X"))
    result = dict(status="SUCCESS",conversation_id="other" if step=="drift" else "cid",
                  response="not JSON" if step=="invalid" else json.dumps(reply))
    if step=="model": result["model"]="wrong"
    if step=="denied": result["denied_actions"]=[dict(name="write")]
    send(event="result",result=result)
"""
TOOLS = {"project.list":"list", "project.patch":"patch"}
MODEL = "gemini-4-neon"  # effort is a separate scope dimension


class Planner(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.procs = []
        create = asyncio.create_subprocess_exec

        async def spawn(*cmd, **kw):
            proc = await create(sys.executable, "-u", "-c", CHILD, **kw)
            self.procs.append(proc)
            return proc

        self.enterContext(patch.dict(os.environ, GAMECRAFT_WARM_CLI_POOL="1"))
        self.enterContext(patch.object(models, "find_agy_bin", return_value=sys.executable))
        self.enterContext(patch.object(models, "_agy_profile_supported", return_value=True))
        self.enterContext(patch.object(asyncio, "create_subprocess_exec", spawn))
        self.providers = []

    async def asyncTearDown(self):
        for p in self.providers:
            await p.end_turn()
        if "gas.agent.runtime.planner_pool" in sys.modules:
            await sys.modules["gas.agent.runtime.planner_pool"].shutdown()

    def begin(self, pid="p", sid="s", model=MODEL, effort="high", **scope):
        p = Provider({}, "cli_agy", model, effort)
        p.begin_turn(pid, sid)
        self.providers.append(p)
        if hasattr(p,"configure_pool"):
            p.configure_pool(**{"project_binding":"root","mode":"agent","read_only":False,
                                "preview_only":False, **scope})
        return p

    async def step(self, p, action, **fields):
        obj = dict(user="first", tools=TOOLS, mode="agent", results=[],
                   loadedTools={"web.build":"build"}, budget={"step":action})
        obj.update(fields)
        return await p.ask("static", json.dumps(obj))

    async def settle(self,p,status="completed"):
        if hasattr(p,"settle"):
            p.settle(status)
        await p.end_turn()

    async def test_01_mixed_calls(self):
        p = self.begin()
        for a in ("read","read","write","read","build","finish"):
            await self.step(p,a)
        self.assertEqual(len(self.procs),1)
        stats = p.transport_stats
        self.assertEqual((stats["plannerStarts"],stats["processReuses"]),(1,5))
        self.assertNotIn("call",stats.get("plannerStops",{}))
        self.assertEqual(stats["reuseByDecision"]["host_call"],2)

    async def test_02_guard_and_lifecycle(self):
        for a in ("bad","write","model","invalid","drift","denied","tool","unknown","build",
                  "transient","transient-cid"):
            with self.subTest(action=a):
                p = self.begin(read_only=(a=="write"))
                if a=="drift":
                    await self.step(p,"read")
                try:
                    await self.step(p,a,readOnly=a=="write",loadedTools={})
                except PlanningFailure:
                    pass
                self.assertIsNone(p._turn.process)
                self.assertIsNotNone(self.procs[-1].returncode)
                await p.end_turn()
        for status in ("awaiting_approval","cancelled","unknown","blocked"):
            p = self.begin()
            await self.step(p,"write")
            self.assertIsNotNone(p._turn.process)
            await self.settle(p,status)
            self.assertIsNotNone(self.procs[-1].returncode)

    async def test_07_cross_turn(self):
        p = self.begin()
        await self.step(p,"finish",results=[{"secret":"old-receipt"}])
        await self.settle(p)
        other = self.begin()
        response = await self.step(other,"finish",user="new")
        self.assertEqual(len(self.procs),1)
        self.assertTrue(other.transport_stats["warmPoolHit"] and other.transport_stats["crossTurnReused"])
        wire = json.loads(response["text"])["message"]
        delta = json.loads(wire.splitlines()[-1])
        self.assertEqual((delta["results"],delta["user"]),([], "new"))
        self.assertNotIn("old-receipt",wire)
        self.assertNotIn("tools",delta)

    async def test_08_scope(self):
        for field, val in dict(pid="p2",sid="s2",model="other",effort="low",mode="ask",
                               project_binding="q",read_only=True,preview_only=True,
                               credentials=True,compaction_epoch=1,undo_epoch=1,
                               history="edited",boundary="changed",owner="other").items():
            with self.subTest(field=field):
                first = self.begin()
                await self.step(first,"finish",readOnly=False,previewOnly=False)
                proc = self.procs[-1]
                await self.settle(first)
                self.assertIsNone(proc.returncode)
                with patch.object(tt,"_credentials",return_value=("new",) if field=="credentials" else tt._credentials()):
                    p = self.begin(**({} if field=="credentials" else {field:val}))
                    await self.step(p,"read",readOnly=field=="read_only",previewOnly=field=="preview_only",
                                    mode="ask" if field=="mode" else "agent")
                    self.assertIsNot(proc,self.procs[-1])
                    self.assertIsNotNone(proc.returncode)
                    self.assertFalse(p.transport_stats["crossTurnReused"])
                    await p.end_turn()

    async def test_pool_rechecks_host_system_catalog_and_signatures(self):
        for system, changes in [
            ("different",{}), ("static",{"tools":{"project.list":"different"}}),
            ("static",{"loadedTools":{"web.build":"changed"}}), ("static",{"loadedTools":{}}),
        ]:
            first = self.begin()
            await self.step(first,"finish")
            proc = self.procs[-1]
            await self.settle(first)
            self.assertIsNone(proc.returncode)
            other = self.begin()
            payload = dict(user="new", tools=TOOLS, mode="agent", results=[],
                           loadedTools={"web.build":"build"},budget={"step":"read"})
            payload.update(changes)
            await other.ask(system,json.dumps(payload))
            self.assertIsNotNone(proc.returncode)
            self.assertFalse(other.transport_stats["warmPoolHit"])
            await other.end_turn()

    async def test_09_pool_cleanup(self):
        self.assertTrue(hasattr(Provider,"configure_pool"))
        from gas.agent.runtime import planner_pool
        for expire in (True,False):
            with patch.object(planner_pool,"WARM_IDLE_TTL_SEC",0.05 if expire else 300):
                p = self.begin()
                await self.step(p,"finish")
                folder = p._turn.workspace()
                await self.settle(p)
                self.assertTrue(folder.is_dir())
                if expire:
                    async with asyncio.timeout(5):
                        while folder.exists():
                            await asyncio.sleep(0.03)
                else:
                    await planner_pool.shutdown()
                self.assertIsNotNone(self.procs[-1].returncode)
                self.assertFalse(folder.exists())

    async def test_pool_concurrent_turns_lru_and_rollback(self):
        p, q = self.begin(), self.begin()
        await self.step(p,"read")
        await self.step(q,"read")
        self.assertIsNot(p._turn.process, q._turn.process)
        for current in (p, q):
            await self.step(current,"finish")
            await self.settle(current)
        self.assertTrue(all(proc.returncode is not None for proc in self.procs))
        for i in range(3):
            p = self.begin(pid=f"p{i}",sid=f"s{i}")
            await self.step(p,"finish")
            await self.settle(p)
        self.assertIsNotNone(self.procs[-3].returncode)
        self.assertIsNone(self.procs[-2].returncode)
        self.assertIsNone(self.procs[-1].returncode)
        with patch.dict(os.environ, GAMECRAFT_WARM_CLI_POOL="0"):
            p = self.begin(pid="p2",sid="s2")
            await self.step(p,"finish")
            self.assertFalse(p.transport_stats["warmPoolHit"])
            await self.settle(p)
            self.assertTrue(all(proc.returncode is not None for proc in self.procs))

    async def test_invalid_parked_lease_never_reused_before_expiry(self):
        alive = True
        p = self.begin(valid=lambda: alive)
        await self.step(p,"finish")
        await self.settle(p)
        alive = False
        q = self.begin()
        await self.step(q,"read")
        self.assertFalse(q.transport_stats["warmPoolHit"])
        self.assertIsNotNone(self.procs[0].returncode)

    async def test_permission_scope_survives_missing_prompt_flags(self):
        for scope in ({"read_only":True},{"mode":"plan"},{"preview_only":True}):
            p = self.begin(**scope)
            await self.step(p,"write")
            self.assertIsNone(p._turn.process)
            await p.end_turn()

    async def test_host_approval_and_stop_destroy_child(self):
        from test_r5_r7_main_chain_runtime import _make_agent
        from gas.agent.runtime import planner_pool
        for stop in (False,True):
            with tempfile.TemporaryDirectory() as folder:
                agent,_,_,_,_,sid,_,root,_ = _make_agent(Path(folder),provider="cli_agy",model=MODEL)
                original = Provider.ask
                async def ask(provider,*args,**kwargs):
                    result = await original(provider,*args,**kwargs)
                    self.assertIsNotNone(provider._turn.process)
                    if stop:
                        agent.steer_broker.push(sid,"stop",kind="cancel")
                    return result
                with patch.object(Provider, "ask", ask):
                    out = await agent.run_turn(session_id=sid, user_text="create", mode="agent",
                                               allow_studio=False, require_approval_tools=["project.create"])
                self.assertEqual(out["status"], "cancelled" if stop else "awaiting_approval")
                self.assertFalse((root/"requires-approval.txt").exists())
                self.assertIsNotNone(self.procs[-1].returncode)
                self.assertFalse(planner_pool._idle)
                self.assertFalse(planner_pool._active)

    def test_codex_exec_flags_are_stable_and_ephemeral(self):
        flags = {"--ephemeral","--ignore-user-config","--ignore-rules","--web-search","--disable"}
        def args():
            return models.codex_exec_args("codex","gpt-test","high","agent",editor_only=True,
                                          supported_flags=flags,disabled_features={"apps","browser_use"})
        first = args()
        self.assertEqual(first,args())
        self.assertEqual(first[first.index("--sandbox")+1],"read-only")
        self.assertEqual(first[first.index("--web-search")+1],"disabled")
        for flag in ("--ephemeral","--ignore-user-config","--ignore-rules"):
            self.assertIn(flag,first)
        self.assertNotIn("resume",first)
        flags.remove("--web-search")
        flags.add("--config")
        self.assertIn('web_search="disabled"',args())

    async def test_10_codex_workspace(self):
        seen = []
        async def runner(provider,text,project_root,**kw):
            self.assertEqual(list(project_root.iterdir()),[])
            seen.append(project_root)
            return dict(ok=True,text="ok")
        p = Provider({},"cli_codex","gpt-test","high")
        p.begin_turn("p","s")
        with patch.object(models,"run_local_cli_turn",runner):
            for _ in range(4):
                await p.ask("system","{}")
        await p.end_turn()
        self.assertEqual(len(set(seen)),1)
        self.assertFalse(seen[0].exists())


class Delta(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tr = tt.TurnTransport("p","s")

    async def frame(self,**kw):
        a,b,_ = await self.tr.prepare("sys",json.dumps(dict(tools=TOOLS,**kw)),"agy")
        if self.tr.process is None:
            self.tr.process = SimpleNamespace(returncode=None)
        return json.loads(b),len(a)+len(b)+1

    async def test_http_prefix_uses_encoded_body_and_never_headers(self):
        import httpx
        from gas.agent.runtime.adapters.http_pool import get_http_pool
        self.addAsyncCleanup(get_http_pool().aclose_all)
        bodies = []
        def reply(req):
            bodies.append(req.content)
            return httpx.Response(200,json=dict(choices=[dict(message=dict(content="OK"))]))
        client = Provider(dict(openaiApiKey="header-only-marker",openaiBaseUrl="http://127.0.0.1"),
                          "openai_compat","test","")
        client.begin_turn("p","s")
        self.addAsyncCleanup(client.end_turn)
        with patch.object(models, "create_async_http_client",
                          side_effect=lambda **_: httpx.AsyncClient(transport=httpx.MockTransport(reply))):
            first = await client.ask("稳定","第一步")
            second = await client.ask("稳定","第二步")
        self.assertIsNone(first["requestMeasurement"]["outboundPrefixMatchRatio"])
        ratio = len(os.path.commonprefix(bodies)) / len(bodies[0])
        self.assertAlmostEqual(second["requestMeasurement"]["outboundPrefixMatchRatio"],ratio,places=6)
        self.assertNotIn("header-only-marker",str(client.transport_stats))
        self.assertNotIn("稳定",str(client.transport_stats))

    async def test_03_append(self):
        items = []
        total = full = 0
        for i in range(5):
            items.append({"content":str(i)*4096})
            data,n = await self.frame(results=items)
            total += n
            full += len(json.dumps(dict(tools=TOOLS,results=items)))
        self.assertLessEqual(total,0.45*full)
        self.assertEqual(data["resultsDelta"],items[-1:])
        self.assertNotIn("0"*100,json.dumps(data))

    async def test_04_stale(self):
        with tempfile.TemporaryDirectory() as root:
            f = Path(root)/"a.txt"
            f.write_text("old")
            rows = [dict(path=f.name,tool="project.read",ok=True,content="old",
                         version=file_dependency_version(Path(root),f.name)),{"output":"b"*1500}]
            await self.frame(results=rows)
            f.write_text("new")
            data,_ = await self.frame(results=revalidate_reads(root,rows))
            self.assertIn("resultsUpdates",data)
            self.assertEqual(data["resultsUpdates"][0]["index"],0)
            self.assertTrue(data["resultsUpdates"][0]["entry"]["stale"])

    async def test_05_domains(self):
        await self.frame(loadedTools={"x":"a"},loadedToolSchemas={"x":{}},loadedDomains=["x"],ledger={"a":1})
        data,_ = await self.frame(loadedTools={"x":"a","y":"b"},loadedToolSchemas={"x":{},"y":{}},loadedDomains=["x","y"])
        self.assertEqual(data.get("addedLoadedTools"),{"y":"b"})
        self.assertEqual(data["addedLoadedDomains"],["y"])
        self.assertEqual(data["addedLoadedToolSchemas"],{"y":{}})
        self.assertIn("ledger",data["clearedFields"])
        data,_ = await self.frame(loadedTools={"y":"b"})
        self.assertEqual(data["loadedTools"],{"y":"b"})
        self.assertNotIn("x",data["loadedTools"])

    async def test_06_window(self):
        for i in range(10):
            await self.frame(results=list(range(i)),budget=dict(step=i))
        self.assertFalse(self.tr.stats.get("plannerResets"))

    def test_11_byte_order(self):
        static = dict(tools={"a":"中"*3200},toolDomains="web",project="p",user="你好")
        previous = None
        for i in range(5):
            p = dict(**static,results=[{"v":k} for k in range(i+1)],loadedTools={"n":i},
                     loadedDomains=[str(i)],loadedToolSchemas={"n":i},studio=i,task=i,
                     ledger=i,budget=i,staleResults=[i],progressSummary=i)
            b = tc.serialize_model_payload(p).encode()
            self.assertEqual(b,cb.serialize_payload_stable(p).encode())
            if previous:
                self.assertTrue(b.startswith(previous.split(b'],"loadedDomains"')[0]))
                self.assertGreaterEqual(tc.prefix_ratio(previous,b),0.8)
            previous = b
        self.assertEqual(tc.prefix_ratio(b"abc",b"abcdef"),1)
        self.assertEqual(tc.prefix_ratio(b"abc",b"az"),round(1/3,6))

    def test_12_segments(self):
        for eng in ("web","roblox","godot"):
            data = {k:"x" for k in ("toolDomains loadedTools loadedDomains loadedToolSchemas project "
                   "progressSummary priorAssetVersions priorVerifiedWrites user files engineKind previewOnly "
                   "mode readOnly role task ledger webPreview observationSummary origin feature pendingPlan "
                   "staleResults capabilityAdvice capabilitySelection capabilitySelectionPrompt resumeContext").split()}
            data["engineKind"] = eng
            seg = cb.measure_payload_segments("sys",data)["segments"]
            self.assertEqual(seg["unattributed"]["keyCount"],0)

    def test_13_native(self):
        defs = native_tool_schema.build_catalog_tool_definitions({"mode":"agent","engineKind":"web"})
        for adapter,session,state in channels():
            with self.subTest(protocol=adapter.protocol):
                prefixes = set()
                for i in range(8):
                    projection = dict(system="fixed",tools=defs if not i else list(reversed(defs)),
                                      dynamic=dict(studio=str(i),loadedDomains=["sprite"],progressSummary="goal"))
                    req = request("first" if not i else "",continuation=i>0,context_projection=projection)
                    prep = PreparedHistory(state)
                    _,body = adapter._build_request_body(session,req,prepared=prep)
                    wire = body.get("messages",body.get("contents",body.get("input")))
                    sys = body.get("instructions") or body.get("system") or body.get("systemInstruction") or wire[0]
                    prefixes.add(json.dumps([sys,body["tools"],body.get("prompt_cache_key")]))
                    if i:
                        self.assertIn("outboundPrefixMatchRatio",req.wire_metrics)
                        self.assertNotIn("progressSummary",json.dumps(wire[-1]))
                    prep.commit()
                self.assertEqual(len(prefixes),1)

    def test_14_terminal_guard(self):
        self.assertTrue(hasattr(tt,"can_keep_planner_alive"))
        for name,allowed,reason in [("project.patch",True,"final_call"),("bad",False,"unavailable_call")]:
            d = json.dumps(dict(kind="call",tool=name,args={},final=True,message="ok"))
            self.assertEqual(tt.can_keep_planner_alive(d,TOOLS,read_only=False,allow_terminal_park=True),(allowed,reason))
            self.assertFalse(tt.can_keep_planner_alive(d,TOOLS,read_only=False)[0])
            self.assertFalse(tt.can_keep_planner_alive(d,TOOLS,read_only=True,allow_terminal_park=True)[0])

    async def test_native_eight_step_wire_history_and_usage(self):
        import hashlib
        import httpx
        from gas.agent.runtime.provider_contracts import ToolResultEnvelope
        from gas.agent.runtime.adapters.http_pool import ProviderHttpPool
        from test_core_requests import collect

        defs = native_tool_schema.build_catalog_tool_definitions(dict(mode="agent", engineKind="web"))
        bodies = []
        pool = ProviderHttpPool()
        self.addAsyncCleanup(pool.aclose_all)

        def handle(req):
            i = len(bodies)
            bodies.append(req.content)
            cid = "c" + str(i)
            tool = ("tools__load", "project__create", "project__read", "web__build")[i % 4]
            args = ({"domain":"sprite2d"}, {"path":f"{i}.txt","content":"ok"},
                    {"path":f"{i-1}.txt"}, {})[i % 4]
            payload = json.loads(req.content)
            if "contents" in payload:
                part = dict(functionCall=dict(id=cid,name=tool,args=args), thoughtSignature="sig"+cid)
                chunks = [dict(candidates=[dict(content=dict(parts=[part]))])]
            elif "instructions" in payload:
                chunks = [dict(type="response.output_item.done", item=dict(
                    type="function_call", id=cid, call_id=cid, name=tool, arguments=json.dumps(args))),
                    dict(type="response.completed",response=dict(id="resp"+cid))]
            elif "system" in payload:
                chunks = [dict(type="content_block_start",index=0,content_block=dict(
                    type="tool_use", id=cid, name=tool, input={})),
                    dict(type="content_block_delta",index=0,delta=dict(
                        type="input_json_delta",partial_json=json.dumps(args))),
                    dict(type="content_block_stop",index=0),dict(type="message_stop")]
            else:
                call = dict(index=0, id=cid, type="function",function=dict(name=tool,arguments=json.dumps(args)))
                chunks = [dict(choices=[dict(delta=dict(tool_calls=[call]),finish_reason="tool_calls")])]
            return httpx.Response(200, text="".join("data: "+json.dumps(x)+"\n\n" for x in chunks))

        def fingerprint(value):
            return hashlib.sha256(json.dumps(value,ensure_ascii=False,separators=(",",":")).encode()).digest()

        for adapter,session,state in channels(transport=httpx.MockTransport(handle),pool=pool,max_retries=0):
            with self.subTest(protocol=adapter.protocol):
                bodies.clear()
                hashes = set()
                for i in range(8):
                    history = state.get("contents",state.get("messages",[]))
                    old = fingerprint(history)
                    size = len(history)
                    dynamic = dict(progressSummary="项目",studio=str(i))
                    if i:
                        dynamic.update(loadedDomains=["sprite2d"],loadedToolSchemas={"sprite.render_spec":{"args":"x"}})
                    if i >= 2:
                        dynamic["verifiedWrites"] = [{"tool":"project.create","target":"1.txt"}]
                    proj = dict(system="fixed",tools=defs if not i%2 else defs[::-1],dynamic=dynamic)
                    req = request("" if i else "build",context_projection=proj,continuation=bool(i))
                    events = await collect(adapter,session,req)
                    self.assertEqual(events[-1].type,"model_turn_completed",events[-1])
                    wire = json.loads(bodies[-1])
                    msgs = wire.get("contents",wire.get("messages",wire.get("input")))
                    prefix = wire.get("systemInstruction") or wire.get("system") or wire.get("instructions") or msgs[0]
                    hashes.add(fingerprint([prefix,wire["tools"],wire.get("prompt_cache_key")]))
                    if i:
                        self.assertEqual(req.wire_metrics["outboundPrefixMatchRatio"],
                                         tc.prefix_ratio(bodies[-2],bodies[-1]))
                        self.assertNotIn("progressSummary", str(msgs[-1]))
                        if "instructions" in wire:
                            self.assertEqual(wire["previous_response_id"],"respc"+str(i-1))
                        else:
                            offset = int(adapter.protocol=="openai_chat")
                            self.assertEqual(fingerprint(msgs[offset:offset+size]),old)
                        if "system" in wire:
                            self.assertEqual(req.wire_metrics["cacheBreakpoints"],3)
                        if "contents" in wire:
                            self.assertIn("sigc"+str(i-1),str(msgs))
                    cid, = [e.payload["callId"] for e in events if e.type=="model_tool_call"]
                    await adapter.submit_tool_result(session,ToolResultEnvelope(cid, True, True, i%4==1, "ok", str(i)))
                self.assertEqual(len(hashes),1)

    def test_native_preserves_sent_oversize_reads_while_window_allows(self):
        from test_runtime_token_efficiency import _make_adapter, _append_tool_turn, _make_big_payload
        adapter,session,state = _make_adapter("openai")
        proj = dict(system="sys",dynamic={"studio":"ready"})
        req = request("do it",context_projection=proj)
        prepared = PreparedHistory(state)
        adapter._build_request_body(session,req,prepared=prepared)
        prepared.commit()
        for i in range(6):
            cid = f"read_{i}"
            _append_tool_turn(state,"openai",[(cid,_make_big_payload(cid,size=6000))])
            before = json.dumps(state["messages"])
            req = request("",continuation=True,context_projection=proj)
            prepared = PreparedHistory(state)
            _, body = adapter._build_request_body(session,req,prepared=prepared)
            self.assertEqual(json.dumps(body["messages"][1:1+len(state["messages"])]),before)
            self.assertEqual(req.wire_metrics["microCompactedResults"],0)
            prepared.commit()

    async def test_large_rewrite_contraction_and_real_window_limit(self):
        await self.frame(results=["a","b","c"])
        updated,_ = await self.frame(results=["x","y","z"])
        self.assertEqual(updated["results"],["x","y","z"])
        shrunk,_ = await self.frame(results=["final"])
        self.assertEqual(shrunk["results"],["final"])
        self.tr.process = None
        self.tr.process = await asyncio.create_subprocess_exec(
            sys.executable, "-c", "import sys;sys.stdin.read()", stdin=-1)
        self.tr.accumulated = 360000
        await self.tr.prepare("sys",json.dumps(dict(tools=TOOLS)),"agy")
        self.assertEqual(self.tr.stats["plannerResets"],{"context_limit":1})
        self.assertIsNone(self.tr.process)

    def test_late_catalog_expansion_and_budget_archive(self):
        window = tc.ResultWindow()
        base = dict(tools=TOOLS,toolDomains="project",results=[dict(tool="project.read",content="x"*2048)])
        first = window.project(base,{},TOOLS,incremental=False)
        expanded = dict(TOOLS, **{"scene.inspect":"inspect"})
        second = window.project(dict(base, tools=expanded,toolDomains="project scene"),{},expanded,incremental=False)
        self.assertEqual(first["tools"],second["tools"])
        self.assertEqual(first["toolDomains"],second["toolDomains"])
        self.assertIn("scene.inspect",second["loadedTools"])
        compact = cb._fold_result_entry(first["results"][0],reason="older_result")
        window.archive([compact])
        self.assertEqual(window.project(base,{},TOOLS,incremental=False)["results"],[compact])
        self.assertIn("content",base["results"][0])

    def test_revoked_search_invalidates_all_paths_and_keeps_other_reads_stable(self):
        window = tc.ResultWindow()
        keep = dict(tool="project.read",path="other.txt",content="ok",ok=True)
        proof = dict(tool="project.search",ok=True,fileVersions={"a.txt":"old","b.txt":"old"},
                     matches=[{"path":"a.txt","preview":"old"}])
        base = dict(tools=TOOLS,results=[keep,proof])
        first = window.project(base,{},TOOLS,incremental=False)
        base["results"] = [keep,dict(tool="project.search",stale=True,supersededByMutation=True)]
        second = window.project(base,{},TOOLS,incremental=False)
        self.assertEqual(first["results"][0],second["results"][0])
        self.assertEqual(second["staleResults"][0]["index"],1)
        self.assertNotIn("fileVersions",second["results"][1])
        self.assertNotIn("matches",second["results"][1])
        self.assertIn("fileVersions",first["results"][1])

    def test_stale_tail_keeps_original_bytes_and_host_rejects_old_proof(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)/"note.txt"
            path.write_text("first")
            row = dict(tool="project.read",ok=True,path=path.name,version=file_dependency_version(
                Path(root),path.name),content="first")
            base = dict(tools=TOOLS,results=[row])
            window = tc.ResultWindow()
            sent = window.project(base, {}, TOOLS, incremental=False)
            path.write_text("external")
            base["results"] = revalidate_reads(root,base["results"])
            nxt = window.project(base, {}, TOOLS, incremental=False)
            self.assertEqual(sent["results"],nxt["results"])
            self.assertNotIn("content",base["results"][0])
            self.assertTrue(nxt["staleResults"][0]["stale"])
            self.assertEqual(nxt["staleResults"][0]["path"],path.name)
            self.assertTrue(window.project(base,{},TOOLS,incremental=True)["results"][0]["stale"])
