"""End-to-end tool registration, permissions and host-owned sprite undo."""
import json
import unittest

from gas.agent.runtime import authz, contracts, native_tool_schema, sprite2d, tools
from gas.agent.runtime.provider_contracts import strip_sensitive_payload
from test_integration_native_boundaries import RuntimeFixture
from test_sprite2d_p0_gates import _knight_spec


class SpriteRouting(unittest.TestCase):
    def test_catalog_and_authorization(self):
        self.assertEqual(tools.READS, authz.READS)
        for kind in ("roblox", "web", "mini_wx", "mini_tt"):
            for flags in ({}, {"mode":"ask"}, {"previewOnly":True}, {"worker":True}):
                ctx = dict(engineKind=kind, mode="agent", projectId="p", allowStudio=False)
                ctx.update(flags)
                registry = tools.registry(ctx)
                expected = sprite2d.READS if flags else set(sprite2d.SCHEMAS)
                self.assertEqual({n for n in registry if n.startswith("sprite.")}, expected)
                self.assertNotIn("sprite.undo", {e["name"] for e in tools.catalog(ctx, include_unavailable=True)})
                for name, effect in sprite2d.EFFECTS.items():
                    self.assertEqual(authz.operation_effect(name), effect)
                    self.assertEqual(contracts.infer_operation_effect(name), effect)
                    self.assertEqual(tools.LABELS[name], sprite2d.LABELS[name])
                    self.assertEqual(authz.authorize_operation(ctx,name,{})["allowed"], name in expected)
        for name in ("model.inspect","model.list","model.reopen","operation.recover"):
            self.assertTrue(tools.LABELS.get(name))
        self.assertEqual(authz.operation_effect("model.reopen"), "open")
        self.assertEqual(authz.operation_effect("operation.recover"), "modify")
        self.assertEqual(contracts.infer_operation_effect("operation.recover", {"mode":"preview"}), "read")

    def test_native_sprite_shapes_and_private_token(self):
        definitions = native_tool_schema.build_catalog_tool_definitions(dict(deferredTools=False,mode="agent",engineKind="web"))
        props = {d["name"]: d["parameters"]["properties"] for d in definitions}
        render = props["sprite.render_spec"]
        self.assertEqual(render["palette"]["type"], "object")
        self.assertEqual(render["frames"]["items"]["type"], "object")
        self.assertEqual(props["sprite.build_map_assets"]["grid"]["items"]["items"]["type"], "integer")
        self.assertNotIn("spriteundo:", str(strip_sensitive_payload({"result":["spriteundo:secret"]})))


class SpriteTransactions(RuntimeFixture, unittest.IsolatedAsyncioTestCase):
    async def test_describe_exposes_runnable_layer_syntax(self):
        description = await self.call("tools.describe", name="sprite.render_spec")
        spec = description.data["tool"]["detailedSchema"]["example"]
        self.assertIn("ops", spec["layers"][0])
        result = await self.call("sprite.render_spec", **spec)
        self.assertTrue(result.verified, result)
        self.assertTrue((self.root / result.data["previewPath"]).is_file())

    async def test_actual_outputs_and_scoped_undo(self):
        self.ctx.update(miniEnabled=False,miniExportEnabled=False)
        caps = await self.call("sprite.capabilities")
        self.assertTrue(caps.ok, caps)
        generated = await self.call("sprite.render_spec", **_knight_spec())
        self.assertTrue(generated.ok and generated.verified and generated.undoable, generated)
        preview = self.root / generated.data["previewPath"]
        self.assertTrue(preview.is_file())
        qa = await self.call("sprite.qa", path=generated.data["previewPath"])
        self.assertTrue(qa.ok and qa.verified, qa)
        sheet = await self.call("sprite.process_sheet",title="Sheet",inputPaths=[generated.data["previewPath"]],
                                exportFormats=["web_atlas"])
        self.assertTrue(sheet.ok, sheet)
        tiles = await self.call("sprite.build_map_assets", kind="parallax", title="Sky", width=120, height=64,
                                layers=[dict(name="sky",depth=0.1,baseColor="#0f172a",accentColor="#1e293b",pattern="sky")])
        self.assertTrue(tiles.ok, tiles)
        for tool, result in (("sprite.build_map_assets",tiles),("sprite.process_sheet",sheet),("sprite.render_spec",generated)):
            row = self.op(tool)
            token = json.loads(row["result"])["undoToken"]
            self.assertTrue(token.startswith("spriteundo:"))
            self.assertNotIn("spriteundo:", json.dumps(result.to_model_payload()))
            self.assertTrue(result.undoable)
            history = await self.call("operation.history", limit=20)
            self.assertNotIn("spriteundo:", json.dumps(history.to_model_payload()))
            undone = await self.call("operation.undo", scope="operation", operationId=row["id"])
            self.assertTrue(undone.ok and undone.verified, undone)
            self.assertEqual(self.op(tool)["state"],"undone")
        self.assertFalse(preview.exists())

    async def test_private_undo_and_manual_edits_protected(self):
        made = await self.call("sprite.render_spec", **_knight_spec())
        self.assertTrue(made.ok, made)
        path = self.root / made.data["previewPath"]
        row = self.op("sprite.render_spec")
        private = await self.call("sprite.undo", undoToken=json.loads(row["result"])["undoToken"])
        self.assertFalse(private.ok)
        path.write_bytes(b"manual")
        result = await self.call("operation.undo", scope="operation", operationId=row["id"])
        self.assertFalse(result.ok)
        self.assertEqual(path.read_bytes(), b"manual")
