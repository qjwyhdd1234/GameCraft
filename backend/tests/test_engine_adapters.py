"""Standard EngineAdapter Contract, Fault-Isolated Plugin Registry & Voice Self-Discovery Tests (Batch 3)."""
from __future__ import annotations
import asyncio, json, tempfile, unittest
from pathlib import Path

from gas.engines.adapters import EngineRegistry, validate_adapter_contract
from gas.engines.adapters.roblox import RobloxEngineAdapter
from gas.engines.voice_adapter import VoiceAdapterEngine


class TestEngineAdaptersBatch3(unittest.TestCase):
    def test_roblox_adapter_satisfies_standard_contract(self) -> None:
        ad = RobloxEngineAdapter()
        ok, errs = validate_adapter_contract(ad)
        self.assertTrue(ok, errs)
        vm = ad.voice_manifest()
        self.assertEqual(vm["engineId"], "roblox")
        self.assertTrue(vm["capabilities"]["viewport_stream"])
        self.assertTrue(vm["capabilities"]["camera_control"])

    def test_dynamic_plugin_discovery_and_fault_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp)
            gdir = pdir / "godot"
            gdir.mkdir()
            (gdir / "manifest.json").write_text(json.dumps({
                "engine_id": "godot", "display_name": "Godot 4", "entry_module": "adapter.py", "entry_factory": "create_adapter"
            }), encoding="utf-8")
            (gdir / "adapter.py").write_text(
                "from gas.engines.adapters.base import EngineAdapter, EngineCapabilities\n"
                "class GodotMock(EngineAdapter):\n"
                "    engine_id = 'godot'\n"
                "    display_name = 'Godot 4'\n"
                "    def capabilities(self): return EngineCapabilities(scene_tree=True, script_edit=True, voice_actions=['edit_script'])\n"
                "    def detect_status(self): return {'installed': True, 'connected': False, 'ready': True, 'detail': 'mock'}\n"
                "def create_adapter(**kw): return GodotMock()\n",
                encoding="utf-8",
            )
            bdir = pdir / "broken_unity"
            bdir.mkdir()
            (bdir / "manifest.json").write_text(json.dumps({
                "engine_id": "broken_unity", "entry_module": "adapter.py", "entry_factory": "create_adapter"
            }), encoding="utf-8")
            (bdir / "adapter.py").write_text("raise RuntimeError('boom on import')\n", encoding="utf-8")

            reg = EngineRegistry(adapters_dir=pdir, auto_discover=True)
            cat = reg.voice_capabilities_catalog()
            self.assertEqual(cat["activeEngine"], "roblox")
            self.assertIn("roblox", cat["engines"])
            self.assertIn("godot", cat["engines"])
            self.assertIn("broken_unity", cat["disabledEngines"])
            self.assertTrue(reg.set_active("godot")["ok"])
            self.assertEqual(reg.voice_capabilities_catalog()["activeEngine"], "godot")
            self.assertFalse(reg.set_active("broken_unity")["ok"])

    def test_voice_adapter_engine_self_discovery(self) -> None:
        reg = EngineRegistry(auto_discover=False)
        class _DummyCfg:
            def load(self): return {"engine": {"provider": "cli_agy", "model": "gemini-4-neon-high"}}
            def update(self, patch): return self.load()
            def get_project(self, _pid=None): return {"id": "p1", "name": "Demo", "root": "."}
        class _DummyDB:
            def list_sessions(self, pid, limit=1): return [{"id": "s1", "project_id": pid}]
            def get_session(self, sid): return {"id": sid, "project_id": "p1"}
            def list_snapshots(self, pid, limit=3): return []
        async def _noop(_ev): pass
        va = VoiceAdapterEngine(db=_DummyDB(), config_store=_DummyCfg(), studio_bridge=None, orchestrator=None, broadcast=_noop)
        va.bind_runtime(engine_registry=reg)
        # Legacy privileged direct engine switching/listing is disabled from voice.
        r_list = asyncio.run(va._tool_system({"action": "engine_list"}))
        self.assertFalse(r_list["ok"])
        r_switch = asyncio.run(va._tool_system({"action": "engine_switch", "engine_id": "roblox"}))
        self.assertFalse(r_switch["ok"])
        # Read-only engine self-discovery works via EngineRegistry and voice observe/model_status.
        cat = reg.voice_capabilities_catalog()
        self.assertEqual(cat["activeEngine"], "roblox")
        r_obs = asyncio.run(va.call_tool("gamecraft_voice_observe", {}))
        self.assertTrue(r_obs["ok"])
        self.assertEqual(r_obs["data"]["engineId"], "roblox")
        r_mod = asyncio.run(va.call_tool("gamecraft_voice_system", {"action": "model_status"}))
        self.assertTrue(r_mod["ok"])
        self.assertEqual(r_mod["engine"]["provider"], "cli_agy")


if __name__ == "__main__":
    unittest.main()
