import asyncio
import tempfile
import unittest
from pathlib import Path

from gas.agent.runtime import authz, godot4, tools


SCENE = '[gd_scene load_steps=2 format=3]\n\n[node name="Root" type="Node2D"]\n'


class Godot4RuntimeTests(unittest.TestCase):
    def test_deferred_registration_and_read_tools(self):
        catalog = tools.catalog({"engineKind": "web", "mode": "agent", "godotDomainEnabled": True})
        names = {entry["name"] for entry in catalog}
        self.assertIn("godot.inspect", names)
        self.assertIn("godot.patch_scene", names)
        self.assertIn("godot.read_scene", names)

    def test_read_patch_cas_readonly_and_undo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "project.godot").write_text("[application]\nconfig/name=\"Demo\"\n", encoding="utf-8")
            scene = root / "main.tscn"
            scene.write_text(SCENE, encoding="utf-8")
            ctx = {"projectId": "p1", "projectRoot": root, "mode": "agent"}
            read = asyncio.run(godot4.invoke(None, "godot.read_scene", {"path": "main.tscn"}, ctx))
            self.assertTrue(read["ok"])
            patched = asyncio.run(godot4.invoke(None, "godot.patch_scene", {"path": "main.tscn", "ops": [{"op": "add_node", "name": "Child", "type": "Node", "parent": "."}]}, ctx))
            self.assertTrue(patched["ok"])
            conflict = asyncio.run(godot4.invoke(None, "godot.patch_scene", {"path": "main.tscn", "expectedVersion": "bad", "ops": []}, ctx))
            self.assertFalse(conflict["ok"])
            ro = asyncio.run(godot4.invoke(None, "godot.patch_scene", {"path": "main.tscn", "ops": []}, {**ctx, "mode": "ask"}))
            self.assertFalse(ro["ok"])
            undone = asyncio.run(godot4.invoke(None, "godot.undo", {"undoToken": patched["undoToken"]}, ctx))
            self.assertTrue(undone["ok"])

    def test_authz_blocks_godot_writes_in_readonly_and_worker(self):
        for ctx in ({"mode": "ask"}, {"worker": True, "mode": "agent"}):
            self.assertFalse(authz.authorize_operation(ctx, "godot.patch_scene", {"path": "main.tscn", "ops": []})["allowed"])
