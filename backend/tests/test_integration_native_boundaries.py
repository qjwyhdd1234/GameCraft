"""Runtime boundary regressions for static export, native schemas and staging."""
import json
import tempfile
import unittest
from pathlib import Path

from gas.agent.runtime import native_tool_schema as native
from gas.agent.runtime.contracts import digest
from gas.agent.runtime.journal import Journal
from gas.agent.runtime.provider_contracts import ToolCallEnvelope
from gas.agent.runtime.tool_bridge import ToolBridge, _result_from_dict
from test_r5_r7_main_chain_runtime import _make_agent


class RuntimeFixture:
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.agent, cfg, db, pid, _, sid, _, self.root, _ = _make_agent(Path(tmp.name))
        self.root = self.root.resolve()
        self.agent.journal = Journal(db)
        run, _ = self.agent.journal.accept(sid, pid, "test", "test",
            {"projectBinding": digest(cfg.get_project(pid)), "studio": {}})
        self.ctx = dict(projectId=pid, sessionId=sid, runId=run, mode="agent", scopeEpoch="1",
                        root=self.root, projectRoot=str(self.root), context_ok=lambda: True,
                        dataDir=db.path.parent, engineKind="web", miniEnabled=True, miniExportEnabled=True, allowStudio=False)
        self.bridge = ToolBridge()
        self.step = 0

    def envelope(self, name, args):
        self.step += 1
        return ToolCallEnvelope(str(self.step), None, name, args, self.ctx["projectId"],
                                self.ctx["sessionId"], "1", origin="model_native")

    async def call(self, name, /, **args):
        call = self.envelope(name, args)
        return await self.bridge.execute(self.agent, self.ctx, call, step=self.step)

    def op(self, name):
        return next(row for row in self.agent.journal.writes(self.ctx["runId"]) if row["tool"] == name)


class RuntimeBoundary(RuntimeFixture, unittest.IsolatedAsyncioTestCase):
    async def test_static_export_does_not_block_other_undo(self):
        (self.root / "src").mkdir(exist_ok=True)
        (self.root / "src/main.js").write_text("export function bootGame(port) { return 1; }")
        made = await self.call("project.create", path="extra.txt", content="test")
        self.assertTrue(made.ok, made)
        export = await self.call("mini.export", platform="mini_wx")
        self.assertTrue(export.ok, export)
        self.assertFalse(export.verified)
        self.assertEqual(export.data["verifiedLevel"], "static_export")
        self.assertEqual(self.op("mini.export")["state"], "static_export")
        self.assertEqual(export.status, "static_export")
        report = json.loads(self.op("mini.export")["result"])
        self.assertNotEqual(report["mutationStatus"], "unknown")
        self.assertFalse(report.get("outcomeUnknown") or report.get("requiresReconcile"))
        undo = await self.call("operation.undo", scope="operation", operationId=self.op("project.create")["id"])
        self.assertTrue(undo.ok, undo)
        self.assertFalse((self.root / "extra.txt").exists())

    async def test_uncertain_mutation_still_blocks_undo(self):
        from unittest.mock import patch
        from gas.agent.runtime import mini

        await self.call("project.create", path="keep.txt", content="keep")
        uncertain = dict(ok=False, verified=False, mutated=True, status="static_export",
                         verifiedLevel="static_export")
        with patch.object(mini, "invoke", return_value=uncertain):
            await self.call("mini.export", platform="mini_wx")
        self.assertEqual(self.op("mini.export")["state"], "unknown")
        result = await self.call("operation.undo", scope="operation", operationId=self.op("project.create")["id"])
        self.assertFalse(result.ok)
        self.assertTrue((self.root / "keep.txt").exists())

    async def test_native_staging_from_envelope_only(self):
        for action in ("discard_stage", "commit_stage"):
            result = await self.call("project.stage", items=[dict(op="create", path=action+".txt", content="abc")])
            self.assertTrue(result.ok, result)
            data = result.to_model_payload()["data"]
            self.assertIn("stageId", data)
            self.assertEqual(data["totalBytes"], 3)
            info = await self.call("project.stage_info", stageId=data["stageId"])
            self.assertEqual(info.data["manifestDigest"], data["manifestDigest"])
            args = {"stageId": data["stageId"]}
            if action == "commit_stage":
                args["manifestDigest"] = data["manifestDigest"]
            done = await self.call("project." + action, **args)
            self.assertTrue(done.ok, done)
            if action == "commit_stage":
                self.assertEqual(done.data["changedPaths"], [action+".txt"])
                self.assertEqual((self.root / (action+".txt")).read_text(), "abc")
            else:
                self.assertTrue(done.data["discarded"])
                self.assertFalse((self.root / (action+".txt")).exists())

    def test_bounded_metadata_and_secrets(self):
        fields = dict(stageId="st_a", manifestDigest="abc", totalLines=100, nextStartLine=2,
                      totalMatches=21, filesScanned=9, writtenBytes=7, changedLines=2,
                      changeSummary="diff", state="ready", totalBytes=1, discarded=False)
        for n in (1, 15000):
            raw = dict(fields, ok=True, content="x"*n, changes=[dict(path="a", undoToken="hidden")],
                       conflicts=[], changedPaths=["a"], _internalUndoToken="hidden")
            view = _result_from_dict(self.envelope("project.stage", {}), raw).to_model_payload()
            self.assertNotIn("hidden", json.dumps(view))
            self.assertEqual({k: view["data"].get(k) for k in fields}, fields)
            self.assertEqual(view["data"]["changes"], [{"path":"a"}])
            self.assertEqual(view["data"]["conflicts"], [])
            self.assertEqual(view["data"]["changedPaths"], ["a"])
        raw["changes"] = [{"path": "x" * 15000}]
        data = _result_from_dict(self.envelope("project.stage_info", {}), raw).to_model_payload()["data"]
        self.assertTrue(data["truncated"])
        self.assertNotIn("changes", data)
        self.assertEqual(data["stageId"], "st_a")


class NativeShapes(unittest.TestCase):
    def test_arguments_across_providers(self):
        defs = native.build_catalog_tool_definitions(dict(deferredTools=False,mode="agent", engineKind="roblox",
                                                        allowStudio=True, studioId="test"))
        expected = {"scene__create":"parts", "scene__patch":"changes", "scene__place_model":"draftId",
                    "scene__overview":"maxDepth", "scene__probe":"origin", "scene__capture":"useLiveFrame",
                    "scene__resolve":"uv", "scene__inspect":"targetRef", "evidence__read":"limit",
                    "evidence__compare":"beforeEvidenceId"}
        for batch, key in [(native.to_openai_responses_tools(defs), "parameters"),
                           ([x["function"] for x in native.to_openai_chat_tools(defs)], "parameters"),
                           (native.to_anthropic_tools(defs), "input_schema"),
                           (native.to_gemini_tools(defs)[0]["functionDeclarations"], "parameters")]:
            params = {v["name"]:v[key] for v in batch}
            for name, arg in expected.items():
                self.assertIn(arg, params[name]["properties"], name)
            self.assertNotIn("required", params["scene__inspect"])
            self.assertEqual(params["scene__create"]["required"], ["name","parts"])
            self.assertNotIn("changes", params["scene__patch"].get("required", []))
            self.assertIn("modelTransform", params["scene__patch"]["properties"])
            self.assertEqual(params["scene__probe"]["properties"]["origin"]["items"]["type"], "number")
            self.assertEqual(params["scene__resolve"]["properties"]["candidate"]["type"], "string")
            self.assertEqual(params["scene__capture"]["properties"]["useLiveFrame"]["type"], "boolean")

    def test_projected_types(self):
        def check(p, path):
            self.assertIn(p.get("type"), ("string","integer","number","boolean","array","object"), path)
            if p["type"]=="array":
                check(p["items"], path+"[]")
            for k,v in p.get("properties",{}).items():
                check(v,path+"."+k)
        for engine in ("roblox","web","mini_tt","mini_wx"):
            for d in native.build_catalog_tool_definitions(dict(deferredTools=False,mode="agent", engineKind=engine,
                                                              allowStudio=True, studioId="test")):
                check(d["parameters"], d["name"])
        schema = native._compact_schema_to_json_schema("""{'key?':20, "enabled"? : false, 'name':str}""")
        self.assertEqual(schema["required"], ["name"])
        self.assertEqual(schema["properties"]["key"]["type"], "integer")
