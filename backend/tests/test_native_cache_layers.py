import json
import unittest
from gas.agent.runtime import native_tool_schema as schema
from gas.agent.telemetry import TurnMetricsAccumulator
from test_core_requests import channels, request, seed


class PrefixTests(unittest.TestCase):
    def test_three_calls_frozen_prefix(self):
        defs = schema.build_catalog_tool_definitions(dict(mode="agent", engineKind="web"))
        for adapter, session, state in channels():
            seed(state)
            prefixes = []
            for i in range(3):
                marker = f"live-{i}"
                proj = dict(system="static", tools=defs, recentHistory=[marker],
                            memorySummary=marker, dynamic={"selection":marker, "undoToken":"hidden"})
                _, b = adapter._build_request_body(session, request("verbatim", context_projection=proj))
                wire = b.get("contents", b.get("messages", b.get("input")))
                static = b.get("instructions") or b.get("systemInstruction") or b.get("system") or wire[0]
                prefixes.append(json.dumps([static,b["tools"],b.get("prompt_cache_key")]))
                self.assertNotIn(marker, prefixes[-1])
                self.assertIn(marker, json.dumps(wire[-1]))
                self.assertIn("selection", json.dumps(wire[-1]))
                self.assertNotIn("hidden", json.dumps(b))
                if "system" in b:
                    for block in (b["system"][-1], b["tools"][-1]):
                        self.assertEqual(block["cache_control"], {"type":"ephemeral"})
                if "systemInstruction" not in b and "system" not in b:
                    self.assertTrue(b["prompt_cache_key"])
                    other = request("verbatim", context_projection=proj)
                    other.project_id = "other"
                    self.assertNotEqual(adapter._build_request_body(session, other)[1]["prompt_cache_key"],
                                        b["prompt_cache_key"])
            self.assertEqual(len(set(prefixes)),1)

    def test_provider_accounting(self):
        for source,raw in [
            ("openai",dict(input_tokens=100,input_tokens_details={"cached_tokens":60},output_tokens=7)),
            ("openai",dict(prompt_tokens=100,prompt_tokens_details={"cached_tokens":60},completion_tokens=7)),
            ("anthropic",dict(input_tokens=30,cache_creation_input_tokens=10,cache_read_input_tokens=60,output_tokens=7)),
            ("gemini",dict(promptTokenCount=100,cachedContentTokenCount=60,candidatesTokenCount=7))]:
            acc = TurnMetricsAccumulator(provider=source)
            acc.add_usage(raw,source=source)
            metrics=acc.finalize()
            self.assertEqual(metrics["cacheReadTokens"],60)
            self.assertEqual(metrics["uncachedInputTokens"],30 if source=="anthropic" else 40)
            self.assertEqual(metrics["cacheHitRate"],0.6)

class LayerTests(unittest.IsolatedAsyncioTestCase):
    def test_volume_and_permissions(self):
        for engine in ("web","mini_wx","mini_tt","roblox"):
            ctx = dict(mode="agent", engineKind=engine, allowStudio=True, studioId="qa")
            new = schema.build_catalog_tool_definitions(ctx)
            old = schema.build_catalog_tool_definitions(dict(ctx, deferredTools=False))
            self.assertLessEqual(len(new),18)
            self.assertTrue({"tools.load","tools.call","operation.undo"} <= {d["name"] for d in new})
            for render in (schema.to_anthropic_tools,schema.to_gemini_tools,
                           schema.to_openai_chat_tools,schema.to_openai_responses_tools):
                size = lambda defs: len(json.dumps(render(defs),ensure_ascii=False,separators=(",",":")).encode())
                self.assertLessEqual(size(new),0.45*size(old))

    async def test_load_scope(self):
        from gas.agent.runtime import tools
        for flags in ({},{"mode":"ask"},{"previewOnly":True},{"worker":True}):
            ctx = dict(engineKind="web",mode="agent")
            ctx.update(flags)
            for group,write in (("sprite2d","sprite.render_spec"),("mesh","mesh.generate"),("effect","effect.create"),("project","project.create")):
                r = await tools.describe_tools(None,"tools.describe",{"domain":group},ctx)
                names = {item["name"] for item in r["data"]["tools"]}
                self.assertTrue(names)
                self.assertTrue(all(n.split(".")[0] == group.replace("sprite2d","sprite") for n in names))
                self.assertFalse(any(n.endswith(".undo") for n in names))
                if group!="project" or not flags.get("worker"):
                    self.assertEqual(write in names,not flags)

    async def test_call_and_undo_on_fixed_catalog(self):
        from test_r5_r7_main_chain_runtime import _make_agent, _ScriptedNativeAdapter
        from test_sprite2d_p0_gates import _knight_spec
        from pathlib import Path
        import tempfile
        captured=[]
        class Capture(_ScriptedNativeAdapter):
            async def run_turn(self,session,request):
                captured.append(request)
                async for ev in super().run_turn(session,request):
                    yield ev
        def call(i,name,**args):
            return [{"type":"tool_call","callId":str(i),"name":name,"args":args},{"type":"completed"}]
        with tempfile.TemporaryDirectory() as tmp:
            agent,_,_,_,_,sid,_,root,_=_make_agent(Path(tmp))
            adapter=Capture([call(1,"tools__load",domain="sprite2d"),
                             call(2,"tools__load",domain="mesh"),
                             call(3,"tools__call",tool="sprite.render_spec",argsJson=json.dumps(_knight_spec())),
                             [{"type":"text","text":"ok"},{"type":"completed"}]])
            async def run(text):
                return await agent.run_turn(session_id=sid,user_text=text,mode="agent",allow_studio=False,
                                            tool_mode="native",provider_adapter=adapter)
            result=await run("Make a sprite")
            self.assertEqual(result["status"],"completed",result.get("hostSummary"))
            self.assertEqual(len({v.tool_catalog_ref for v in captured}),1)
            self.assertEqual(len({v.context_projection["system"] for v in captured}),1)
            load,mesh,write=adapter.submitted_results
            self.assertIn("mesh.generate",str(mesh.data))
            self.assertIn("sprite.render_spec",str(load.data))
            self.assertNotIn("spriteundo:",str(write.to_model_payload()))
            path=root/write.data["previewPath"]
            self.assertTrue(path.is_file())
            adapter.turns.extend([call(4,"operation__undo",operationId=write.operation_id,scope="operation"),
                                  [{"type":"text","text":"done"},{"type":"completed"}]])
            undone=await run("Undo")
            self.assertEqual(undone["status"],"completed",undone.get("hostSummary"))
            self.assertFalse(path.exists())

            from unittest.mock import patch
            from test_g3_m2_inplace_mesh_iteration import _fake_blender_runner, _fake_qa_pass, _tree_primitives
            from gas.agent.runtime import mesh as mesh_tools
            args = dict(backend="blender",title="Tree",category="foliage",primitives=_tree_primitives())
            adapter.turns.extend([call(5,"tools__load",domain="mesh"),
                                  call(6,"tools__call",tool="mesh.generate",argsJson=json.dumps(args)),
                                  [{"type":"text","text":"ok"},{"type":"completed"}]])
            with patch.object(mesh_tools,"run_blender_script",side_effect=_fake_blender_runner), patch.object(
                    mesh_tools,"run_blender_mesh_qa",side_effect=_fake_qa_pass):
                generated=await run("Make mesh")
            self.assertEqual(generated["status"],"completed",generated.get("hostSummary"))
            written=adapter.submitted_results[-1]
            self.assertTrue(written.verified and written.undoable,written)
            adapter.turns.extend([call(7,"operation__undo",operationId=written.operation_id,scope="operation"),
                                  [{"type":"text","text":"done"},{"type":"completed"}]])
            self.assertEqual((await run("Undo mesh"))["status"],"completed")
            self.assertTrue(adapter.submitted_results[-1].verified)
