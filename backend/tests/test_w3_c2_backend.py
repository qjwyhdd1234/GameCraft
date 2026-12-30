"""Wave 3 shared storage, Luau, router contracts and on-demand knowledge."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from gas.agent import knowledge
from gas.agent.runtime import tools
from gas.app import create_app
from gas.config import ConfigStore
from gas.db import StudioDB
from gas.engines import _io
from gas.engines._luau import escape_luau_literal, validate_path_segment
from gas.engines.adaptive_builder import AdaptiveBuildManager, CreativeCardManager, ModelExperienceLedger
from gas.engines.creation_flow import CreationFlowManager
from gas.engines.map_editor import AssetLibraryStore, build_place_map_batch_luau


class SharedEngineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_independent_instances_publish_complete_files(self):
        stores = [AssetLibraryStore(self.root) for _ in range(8)]
        path = stores[0].path
        for i, store in enumerate(stores):
            store._state["writer"] = [i] * 500
        with ThreadPoolExecutor(max_workers=4) as pool:
            pending = [pool.submit(store._save) for store in stores]
            for future in pending:
                future.result()
                data = json.loads(path.read_text(encoding="utf-8"))
                self.assertIn(data, [s._state for s in stores])
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_failures_leave_old_state_and_remove_only_own_temporary_files(self):
        path = self.root / "sub" / "state.json"
        _io.atomic_write_json(path, {"name": "旧"})
        other = path.with_name("state.json.tmp")
        other.write_bytes(b"other")
        for failure in ("fsync", "replace"):
            with self.subTest(failure=failure), patch.object(os, failure, side_effect=OSError(failure)):
                with self.assertRaises(OSError):
                    _io.atomic_write_json(path, {"name": "新"})
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"name": "旧"})
                self.assertEqual(list(path.parent.glob("*.tmp")), [other])
                self.assertEqual(other.read_bytes(), b"other")

    def test_each_state_store_syncs_and_uses_a_distinct_sibling(self):
        managers = [cls(self.root) for cls in (CreationFlowManager, CreativeCardManager,
                                              ModelExperienceLedger, AdaptiveBuildManager)]
        with (patch.object(os, "fsync", wraps=os.fsync) as sync,
              patch.object(os, "replace", wraps=os.replace) as replace):
            for manager in managers:
                manager._save()
                manager._save()
        self.assertEqual(sync.call_count, 8)
        self.assertEqual(replace.call_count, 8)
        siblings = set()
        for call in replace.call_args_list:
            source, dest = call.args
            self.assertEqual(source.parent, dest.parent)
            self.assertIn(f".{os.getpid()}.", source.name)
            self.assertFalse(source.exists())
            self.assertNotIn(source, siblings)
            siblings.add(source)
        self.assertEqual(managers[0]._state_sig, managers[0]._file_sig())

    def test_luau_quotes_unicode_control_characters_and_names(self):
        self.assertEqual(escape_luau_literal('树"\\\n\t\0' + '1'), r'"树\"\\\n\t\0001"')
        name = '树林"][==[x]==]'
        script = build_place_map_batch_luau([], name)
        self.assertIn('local rootName = "树林\\"][==[x]==]"', script)
        for invalid in ("", " ", "..", ".", "a/b", "a\\b", "line\nfeed", "null\0"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate_path_segment(invalid)
            with self.assertRaises(ValueError):
                build_place_map_batch_luau([], invalid)


class RouterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        root = Path(temp.name)
        with patch("gas.config.APP_DATA_DIR", root):
            app = create_app(config_store=ConfigStore(root / "config.json"), db=StudioDB(root / "studio.db"))

        @app.get("/test/http-error")
        async def http_error():
            raise HTTPException(409, detail={"code": "conflict"}, headers={"Retry-After": "3"})

        @app.get("/test/forbidden")
        async def forbidden():
            raise PermissionError("denied")

        @app.get("/test/failed")
        async def failed():
            return {"ok": False, "error": "no_result", "extra": 7}

        @app.get("/test/no-reason")
        async def no_reason():
            return {"ok": False}

        @app.get("/test/internal")
        async def internal():
            raise RuntimeError("private failure")

        cls.client = TestClient(app, raise_server_exceptions=False)
        cls.addClassCleanup(cls.client.close)

    def assert_error(self, response, status):
        self.assertEqual(response.status_code, status, response.text)
        body = response.json()
        self.assertIs(body["ok"], False)
        self.assertTrue(body["error"])
        self.assertIn("detail", body)
        return body

    def test_diagnostics_and_sessions_keep_success_shapes(self):
        self.assertEqual(self.client.get("/api/sessions").json(), {"sessions": []})
        response = self.client.get("/api/diagnostics/message/w3-not-present")
        self.assertEqual(response.json(), {"ok": True, "found": False, "record": None, "reportMarkdown": ""})
        response = self.client.get("/api/diagnostics/turns?limit=0")
        self.assertIsInstance(self.assert_error(response, 422)["detail"], list)

    def test_engines_and_multi_engine_share_the_persisted_scene(self):
        def catalog():
            return self.client.get("/api/engines").json()["manifests"]["godot"]

        self.assertFalse(catalog()["configured"])
        fixture = self.client.post("/api/multi-engine/godot/fixture").json()
        self.assertTrue(fixture["ok"], fixture)
        scene = Path(fixture["scenePath"])
        self.assertTrue(scene.is_file())
        with patch("gas.engines.studio_bridge.StudioBridge.list_studios", return_value=[]):
            probe = self.client.get("/api/multi-engine/probe").json()["manifests"]["godot"]
        self.assertTrue(probe["ready"])
        self.assertFalse(probe["liveEngineVerified"])
        self.assertEqual(catalog(), probe)
        scene.unlink()
        self.assertFalse(catalog()["ready"])

    def test_auth_validation_and_structured_error_contract(self):
        execute = [r for r in self.client.app.routes if getattr(r, "path", None) == "/api/multi-engine/execute"]
        self.assertEqual([r.methods for r in execute], [{"POST"}])
        for path in ("/api/sessions", "/api/multi-engine/probe", "/api/diagnostics/latest", "/api/network/proxy"):
            body = self.assert_error(self.client.get(path, headers={"Host": "other.invalid"}), 403)
            self.assertEqual(body["detail"], "Forbidden Host")
        response = self.client.post("/api/network/proxy/select", json={})
        self.assertIsInstance(self.assert_error(response, 422)["detail"], list)
        response = self.client.post("/api/multi-engine/execute", json={"utterance": "move"})
        body = self.assert_error(response, 410)
        self.assertEqual(body["error"], "AI_NATIVE_STRUCTURED_ONLY")
        self.assertTrue(body["structuredRequired"])
        self.assertEqual(body["message"], body["detail"])

    def test_error_details_headers_and_status_preserved(self):
        response = self.client.get("/test/http-error")
        self.assertEqual(self.assert_error(response, 409)["detail"], {"code": "conflict"})
        self.assertEqual(response.headers["retry-after"], "3")
        self.assertEqual(self.assert_error(self.client.get("/test/forbidden"), 403)["detail"], "denied")
        self.assertEqual(self.assert_error(self.client.get("/test/failed"), 200)["extra"], 7)
        self.assertEqual(self.assert_error(self.client.get("/test/no-reason"), 200)["error"], "REQUEST_FAILED")
        response = self.client.get("/test/internal")
        self.assert_error(response, 500)
        self.assertNotIn("private failure", response.text)


class KnowledgeTests(unittest.TestCase):
    def test_catalog_guides_resolve_through_runtime_tools(self):
        entries = {e["id"]: e for e in knowledge.list_skills_catalog()["skills"]}
        for name, cluster in (("pixel_art_and_spritesheet_guide", "2d_art"),
                              ("autotile_and_2d_maps_guide", "2d_art"), ("procedural_sfx_guide", "audio")):
            with self.subTest(name=name):
                self.assertEqual(entries[name]["cluster"], cluster)
                hit = asyncio.run(tools.knowledge(None, "skills.search", {"query": name}, {}))
                self.assertTrue(hit["verified"])
                self.assertIn(name, [s["id"] for s in hit["data"]["skills"]])
                read = asyncio.run(tools.knowledge(None, "skills.read", {"id": name, "section": "1"}, {}))
                self.assertTrue(read["verified"])
                self.assertEqual(read["data"]["digest"], entries[name]["digest"])
                self.assertTrue(read["data"]["content"])
        hint = knowledge.load_skill_section("w3_missing_guide")["hint"]
        self.assertIn("skills.search", hint)
        self.assertIn("skills.read", hint)
        self.assertNotIn("read_skill_section", hint)
