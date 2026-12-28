"""New-chat engine binding and read-only canvas discovery on isolated real files."""
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from gas.app import create_app
from gas.config import ConfigStore
from gas.db import StudioDB
from gas.engines.asset_vfx_workbench import AssetWorkbenchManager, VfxWorkbenchManager
from gas.engines.canvas_assets import canvas_files


class EngineChoiceCanvas(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.source = self.base / "original"
        self.source.mkdir()
        (self.source / "keep.lua").write_bytes(b"unchanged")
        self.store = ConfigStore(self.base / "registry" / "config.json")
        self.pid = self.store.add_project(str(self.source), "同名", "roblox")["activeProjectId"]

    def test_explicit_engine_and_guarded_session(self):
        db = StudioDB(self.base / "sessions.db")
        client = TestClient(create_app(config_store=self.store, db=db))
        self.addCleanup(client.close)
        pid = self.pid
        self.assertEqual(db.list_sessions(pid), [])
        for kind in ("web", "mini_wx", "mini_tt", "roblox"):
            payload = {"kind": kind, "expectedProjectId": pid, "name": "同名"}
            response = client.post("/api/projects/new-game", json=payload)
            self.assertEqual(response.status_code, 200, response.text[:200])
            created = response.json()["activeProjectId"]
            self.assertNotEqual(created, pid)
            project = self.store.get_project(created)
            self.assertEqual(project["kind"], kind)
            self.assertEqual(project["name"], "同名")
            self.assertEqual(list(Path(project["root"]).iterdir()), [])
            self.assertEqual(client.post("/api/projects/new-game", json=payload).status_code, 409)
            for wrong in ({"project_id": pid, "expectedKind": kind},
                          {"project_id": created, "expectedKind": "roblox" if kind == "web" else "web"}):
                self.assertEqual(client.post("/api/sessions", json=wrong).status_code, 409)
            self.assertEqual(db.list_sessions(created), [])
            session = client.post("/api/sessions", json={"project_id": created, "expectedKind": kind})
            self.assertEqual(session.json()["project_id"], created)
            self.assertEqual(len(db.list_sessions(created)), 1)
            pid = created
        self.assertEqual((self.source / "keep.lua").read_bytes(), b"unchanged")
        self.assertEqual(self.store.get_project(self.pid)["kind"], "roblox")
        self.assertEqual(client.post("/api/projects/new-game", json={"kind": "auto", "expectedProjectId": pid}).status_code, 422)
        self.assertEqual(self.store.load()["activeProjectId"], pid)
        self.assertEqual(len(list((self.base / "registry/projects").iterdir())), 4)

    def test_canvas_excludes_private_builds_and_attaches_published_cover(self):
        included = {"assets/audio/铃声.ogg", "public/img/灯塔.svg", "sprites/hit.png",
                    "src/art/play.webp", "title.png", ".gamecraft/assets/mesh_1/model.glb"}
        excluded = {"exports/duplicate.png", ".gamecraft/builds/one/icons/icon.png",
                    ".gamecraft/assets/mesh_1/preview.png", ".gamecraft/.tmp/bad.glb",
                    "assets/.cache/bad.jpg", "public/node_modules/test.png", "index.html"}
        for name in included | excluded:
            p = self.source / name
            p.parent.mkdir(exist_ok=True, parents=True)
            p.write_bytes(b"first")
        rows = {v["path"]: v for v in canvas_files(self.source)}
        self.assertEqual(set(rows), included)
        self.assertEqual(rows[".gamecraft/assets/mesh_1/model.glb"]["previewImage"],
                         ".gamecraft/assets/mesh_1/preview.png")
        (self.source / "title.png").unlink()
        self.assertNotIn("title.png", {v["path"] for v in canvas_files(self.source)})

    def test_canvas_refuses_symlinks(self):
        outside = self.base / "private.png"
        outside.write_bytes(b"secret")
        try:
            (self.source / "art").symlink_to(self.base, target_is_directory=True)
            (self.source / "alias.png").symlink_to(outside)
        except OSError:
            self.skipTest("symlinks unavailable")
        self.assertEqual(canvas_files(self.source), [])

    def test_canvas_workbench_entries_are_compact_and_scoped(self):
        assets = AssetWorkbenchManager(self.base)
        vfx = VfxWorkbenchManager(self.base)
        for pid in ("a", "b", None):
            assets.create_asset_draft(name="屋顶", dimensions=[4, 2, 2], project_id=pid,
                                      task_id="private", operation_id="private",
                                      parts=[{"name":"part","size":[4,2,2],"pos":[0,0,0]}])
            vfx.create_vfx_preset(name="余烬", project_id=pid, layers=[{"type":"particle", "params":{"rate":8}}])
        for mgr in (assets, vfx):
            self.assertEqual(mgr.canvas_entries(""), [])
            a, b = mgr.canvas_entries("a"), mgr.canvas_entries("b")
            self.assertEqual(len(a), 1)
            self.assertEqual(len(b), 1)
            self.assertNotEqual(a[0]["id"], b[0]["id"])
            self.assertEqual(a[0]["count"], 1)
            self.assertFalse({"parts","layers","taskId","operationId","sessionId"}.intersection(a[0]))
        entry = vfx.canvas_entries("a")[0]
        frame = vfx.preview_timeline_frames(entry["id"], project_id="a")
        self.assertEqual(frame["versionId"], entry["version"])

    def test_geometry_is_bounded_versioned_and_private_to_the_active_project(self):
        from unittest.mock import patch
        db = StudioDB(self.base / "geometry.db")
        with patch("gas.config.APP_DATA_DIR", self.base / "local"):
            client = TestClient(create_app(config_store=self.store, db=db))
        self.addCleanup(client.close)
        part = {"name": "Private", "size": [1, 2, 1], "pos": [0, 1, 0], "color": "#36bbcd"}
        res = client.post("/api/workbench/assets/draft", json={"name": "船帆", "parts": [part]})
        d = res.json()["draft"]
        url = f"/api/workbench/assets/{d['draftId']}/canvas-geometry"
        params = {"project_id": self.pid, "version_id": d["versionId"]}
        response = client.get(url, params=params)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.json()["parts"], [{k: v for k, v in part.items() if k != "name"}])
        self.assertNotIn("versions", response.json())
        self.assertEqual(client.get(url, params={**params, "version_id": "old"}).status_code, 204)
        pid = self.store.new_game_project(self.pid, "web")["activeProjectId"]
        self.assertEqual(client.get(url, params=params).status_code, 409)
        self.assertEqual(client.get(url, params={**params, "project_id": pid}).status_code, 204)
        local = AssetWorkbenchManager(self.base / "other")
        big = local.create_asset_draft(name="large", dimensions=[1, 2, 1], project_id=pid, parts=[part]*257)
        self.assertIsNone(local.canvas_geometry(pid, big["draftId"], big["versionId"]))
