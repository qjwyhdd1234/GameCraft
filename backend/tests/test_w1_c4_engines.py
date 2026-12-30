"""W1-C4 engine boundaries. All files are disposable and all Studio/browser calls are fakes."""

from __future__ import annotations

import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch
import zipfile

from PIL import Image

from gas.engines import ai_native, open_cloud
from gas.engines.sprite2d import mcp_ingest
from gas.engines.web import builder, preview


class LuauBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_insert_moves_using_data_only_and_preserves_studio(self):
        bridge = AsyncMock()
        bridge.insert_asset.return_value = {"inserted": True}
        bridge.execute_luau.return_value = "MOVED"
        for parent in ("", "game.Workspace.My Folder.道具", "Workspace.Props"):
            with self.subTest(parent=parent):
                result = await open_cloud.insert_roblox_asset(
                    bridge, asset_id="123", asset_name='树 "A" ]=====]', parent_path=parent,
                    position=[1.5, 2, -3], studio_id="studio-A",
                )
                self.assertTrue(result["movedToPosition"], result)
                script = bridge.execute_luau.await_args.args[0]
                self.assertIn("local function resolvePath", script)
                self.assertIn(":FindFirstChild(", script)
                data = re.search(r":JSONDecode\(\[(=*)\[(.*?)\]\1\]\)", script)
                self.assertIsNotNone(data)
                payload = json.loads(data.group(2))
                self.assertNotIn("]" + data.group(1) + "]", data.group(2))
                self.assertEqual(payload["path"], (parent or "Workspace").removeprefix("game.").split("."))
                self.assertEqual(payload["name"], '树 "A" ]=====]')
                self.assertEqual(payload["position"], [1.5, 2, -3])
                self.assertNotIn("local p = game.Workspace", script)
                self.assertEqual(bridge.execute_luau.await_args.kwargs["studio_id"], "studio-A")

    async def test_missing_instance_does_not_report_a_move_or_repeat_insertion(self):
        bridge = AsyncMock()
        bridge.insert_asset.return_value = {"inserted": True}
        bridge.execute_luau.return_value = "NOT_FOUND"
        result = await open_cloud.insert_roblox_asset(
            bridge, asset_id="123", asset_name="Oak", parent_path="Workspace.Props", position=[1, 2, 3],
        )
        self.assertTrue(result["ok"])
        self.assertFalse(result["movedToPosition"])
        bridge.insert_asset.assert_awaited_once()

    async def test_invalid_parent_or_coordinates_never_reach_studio(self):
        bridge = AsyncMock()
        for parent, position in (
            ("Workspace..Props", [1, 2, 3]),
            ("game.Workspace; invalid", [1, 2, 3]),
            ("Workspace\nProps", [1, 2, 3]),
            ("Workspace", [1, float("inf"), 3]),
        ):
            with self.subTest(parent=parent, position=position):
                result = await open_cloud.insert_roblox_asset(
                    bridge, asset_id="123", asset_name="Oak", parent_path=parent, position=position,
                )
                self.assertFalse(result["ok"])
        bridge.insert_asset.assert_not_awaited()
        bridge.execute_luau.assert_not_awaited()

    async def test_unsafe_scatter_rejects_entire_patch_before_dispatch(self):
        bridge = AsyncMock()
        for kind in ("scatter_poisson", "scatter_clusters"):
            for folder in ("", " ", None, "game", "workspace", "Workspace", "game.Workspace",
                           "ServerScriptService", "game.ServerScriptService", "Workspace..Props",
                           "Workspace.game.Lighting"):
                with self.subTest(kind=kind, folder=folder):
                    op = {"op": kind, "clearFolder": True, "parentFolder": folder}
                    with self.assertRaisesRegex(ValueError, "parentFolder"):
                        await ai_native.apply_declarative_scene_patch(
                            bridge, {"lighting": {"brightness": 2}, "ops": [op]},
                        )
        bridge.execute_luau.assert_not_awaited()

    def test_scatter_keeps_nested_and_default_folders_and_guards_resolved_target(self):
        script = ai_native.compile_scene_patch_luau({"ops": [
            {"op": "scatter_clusters", "clearFolder": True, "parentFolder": "game.Workspace.My Trees"},
            {"op": "scatter_poisson", "clearFolder": True},
            {"op": "scatter_poisson", "clearFolder": False, "parentFolder": "Workspace"},
        ]})
        self.assertEqual(script.count(":ClearAllChildren()"), 1)
        clear = script.index(":ClearAllChildren()")
        for guard in ("folder == Workspace", "folder.Parent == game", 'folder:IsA("Folder")'):
            self.assertIn(guard, script[:clear])
        self.assertEqual(script.count("clearScatterFolder(parentF)"), 2)


class ProjectFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "project"
        self.root.mkdir()
        self.other = self.base / "other"
        self.other.mkdir()

    def link_dir(self, path: Path, target: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            path.symlink_to(target, target_is_directory=True)
        except (NotImplementedError, OSError) as exc:
            self.skipTest(f"Directory symlinks unavailable: {exc}")


class SpritePathTests(ProjectFixture):
    def ingest(self, asset_id, **kwargs):
        source = self.root / "source.png"
        if not source.exists():
            Image.new("RGBA", (8, 8), "green").save(source)
        return mcp_ingest.process_external_image_to_sprite(
            project_root=self.root, project_id="p", data_dir=self.base / "data",
            source_rel_path=source.name, export_dir="sprites/hero",
            asset_id=asset_id, remove_background=False, **kwargs,
        )

    def test_custom_id_keeps_snapshot_and_version_contract(self):
        result = self.ingest("Hero_1-blue")
        updated = self.ingest(result["assetId"], expected_version_id=result["versionId"])
        self.assertEqual(updated["revision"], 2)
        snapshots = self.root / ".gamecraft/assets/sprite2d/Hero_1-blue"
        for rec in (result, updated):
            self.assertTrue((snapshots / rec["versionId"] / "sheet.png").is_file())

    def test_invalid_asset_id_stops_before_staging_or_store_access(self):
        with patch.object(mcp_ingest, "Sprite2DAssetStore") as store:
            for aid in ("../other", r"..\other", "/other", "C:drive", ".", "..", "a/b",
                        "CON", "a ", "a\n", "a" * 129, 7):
                with self.subTest(aid=aid), self.assertRaises(ValueError):
                    self.ingest(aid)
            store.assert_not_called()
        self.assertFalse((self.root / ".gamecraft").exists())
        self.assertFalse((self.root / "sprites").exists())

    def test_snapshot_parent_cannot_redirect_writes(self):
        self.link_dir(self.root / ".gamecraft/assets/sprite2d/Hero", self.other)
        with self.assertRaises(PermissionError):
            self.ingest("Hero")
        self.assertFalse((self.root / "sprites").exists())
        self.assertEqual(list(self.other.iterdir()), [])

    def test_nested_frame_directory_cannot_redirect_publication(self):
        self.link_dir(self.root / "sprites/hero/frames", self.other)
        with self.assertRaises(PermissionError):
            self.ingest("Hero")
        self.assertFalse((self.root / "sprites/hero/sheet.png").exists())
        self.assertEqual(list(self.other.iterdir()), [])


class WebArtifactTests(ProjectFixture):
    def build(self, pid="p"):
        (self.root / "index.html").write_text("<html>Hello</html>", encoding="utf-8")
        built = builder.build_web_project(self.root, project_id=pid)
        self.assertTrue(built["ok"], built)
        return built["artifactId"], Path(built["snapshotDir"])

    def test_http_preview_and_export_check_project_before_use(self):
        from fastapi.testclient import TestClient
        from gas.app import create_app
        from gas.config import ConfigStore, get_local_auth_token
        from gas.db import StudioDB

        cfg = ConfigStore(self.base / "config.json")
        pid = cfg.add_project(str(self.root), "UI", "web")["activeProjectId"]
        app = create_app(config_store=cfg, db=StudioDB(self.base / "studio.db"))
        client = TestClient(app, base_url="http://127.0.0.1:47890", client=("127.0.0.1", 32101))
        self.addCleanup(client.close)
        client.headers["X-GameCraft-Token"] = get_local_auth_token()
        foreign, _ = self.build("other")
        for aid, code in (("../other", "INVALID_ARGUMENT"), (foreign, "SCOPE_CHANGED")):
            with self.subTest(artifact=aid):
                body = {"artifactId": aid, "projectId": pid}
                response = client.post("/api/web/preview/start", json=body)
                self.assertIn(response.status_code, (400, 403))
                result = client.post("/api/web/export", json=body).json()
                self.assertFalse(result["ok"])
                self.assertEqual(result["export"]["code"], code)
                self.assertNotIn(foreign, result["state"]["recentBuilds"])
                self.assertNotEqual(foreign, result["state"]["latestArtifactId"])
        self.assertFalse((self.root / "exports").exists())

    def test_verified_snapshot_exports_both_new_and_pinned(self):
        aid, directory = self.build()
        self.assertEqual(builder.resolve_artifact_dir(self.root, aid, project_id="p"), directory)
        for requested in (aid, ""):
            result = builder.export_web_project(self.root, artifact_id=requested, project_id="p")
            self.assertTrue(result["ok"], result)
            archive = Path(result["exportZipPath"])
            self.assertEqual(archive.parent, self.root / "exports")
            with zipfile.ZipFile(archive) as zf:
                self.assertEqual(zf.namelist(), ["index.html"])

    def test_non_segment_never_reaches_snapshot_or_archive(self):
        aid, directory = self.build()
        for raw in (".", "..", "../other", r"child\other", "C:build", str(directory),
                    "NUL", "x" * 129, aid + "\n", 7):
            with self.subTest(raw=raw):
                with self.assertRaises(builder.ArtifactError) as rejection:
                    builder.resolve_artifact_dir(self.root, raw, project_id="p")
                self.assertEqual(rejection.exception.code, "INVALID_ARGUMENT")
                result = builder.export_web_project(self.root, artifact_id=raw, project_id="p")
                self.assertFalse(result["ok"])
        self.assertFalse((self.root / "exports").exists())

    def test_missing_and_corrupt_artifact_are_distinct_failures(self):
        with self.assertRaises(builder.ArtifactError) as missing:
            builder.resolve_artifact_dir(self.root, "web_missing", project_id="p")
        self.assertEqual(missing.exception.code, "TARGET_UNAVAILABLE")
        aid, directory = self.build()
        (directory / ".build_manifest.json").write_text("[]", encoding="utf-8")
        with self.assertRaises(builder.ArtifactError) as corrupt:
            builder.resolve_artifact_dir(self.root, aid, project_id="p")
        self.assertEqual(corrupt.exception.code, "STALE_REVISION")

    def test_foreign_or_mislabelled_manifest_fails_closed(self):
        aid, directory = self.build()
        path = directory / ".build_manifest.json"
        original = json.loads(path.read_text(encoding="utf-8"))
        for change in ({"projectId": "other"}, {"projectId": ""}, {"artifactId": "other"}):
            with self.subTest(change=change):
                path.write_text(json.dumps({**original, **change}), encoding="utf-8")
                with self.assertRaises(ValueError):
                    builder.resolve_artifact_dir(self.root, aid, project_id="p")
                result = builder.export_web_project(self.root, artifact_id=aid, project_id="p")
                self.assertFalse(result["ok"])
                self.assertEqual(result["code"], "SCOPE_CHANGED" if "projectId" in change else "STALE_REVISION")
        self.assertFalse((self.root / "exports").exists())

    def test_manifest_file_list_must_match_verified_files_before_zipping(self):
        aid, directory = self.build()
        path = directory / ".build_manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["files"] = ["../other.html"]
        path.write_text(json.dumps(manifest), encoding="utf-8")
        self.assertFalse(builder.verify_artifact_integrity(directory)[0])
        self.assertFalse(builder.export_web_project(self.root, artifact_id=aid, project_id="p")["ok"])
        self.assertFalse((self.root / "exports").exists())

    def test_redirected_snapshot_is_rejected_even_with_matching_manifest(self):
        aid, directory = self.build()
        self.link_dir(self.other / ".gamecraft/builds" / aid, directory)
        with self.assertRaises(builder.ArtifactError) as rejection:
            builder.resolve_artifact_dir(self.other, aid, project_id="p")
        self.assertEqual(rejection.exception.code, "SCOPE_CHANGED")
        self.assertFalse(builder.export_web_project(self.other, artifact_id=aid, project_id="p")["ok"])
        self.assertFalse((self.other / "exports").exists())

    def test_builds_must_stay_under_project(self):
        self.link_dir(self.root / ".gamecraft/builds", self.other)
        (self.root / "index.html").write_text("Hello", encoding="utf-8")
        self.assertFalse(builder.build_web_project(self.root, project_id="p")["ok"])
        self.assertEqual(list(self.other.iterdir()), [])

    def test_redirected_export_directory_rejected_before_write(self):
        aid, _ = self.build()
        self.link_dir(self.root / "exports", self.other)
        self.assertFalse(builder.export_web_project(self.root, artifact_id=aid, project_id="p")["ok"])
        self.assertEqual(list(self.other.iterdir()), [])


class IsolatedWindowTests(ProjectFixture):
    def setUp(self):
        super().setUp()
        self.manager = preview.WebPreviewManager()
        session = Mock(url="http://127.0.0.1:1234/index.html")
        session.thread.is_alive.return_value = True
        self.manager._sessions["p"] = session
        self.profile = str(self.base / "mock-profile")
        self.proc = Mock(pid=123)
        self.proc.poll.return_value = None
        self.enterContext(patch.object(preview, "_find_chromium_binary", return_value="mock-browser"))
        self.enterContext(patch.object(preview.tempfile, "mkdtemp", return_value=self.profile))
        self.launch = self.enterContext(patch.object(preview.subprocess, "Popen", return_value=self.proc))
        self.terminate = self.enterContext(patch.object(preview, "_terminate_process_tree", return_value=(True, 0)))
        self.cleanup = self.enterContext(patch.object(preview, "cleanup_profile_dir", return_value=(True, "")))

    def test_windows_stop_reaps_tree_before_profile_and_is_idempotent(self):
        events = Mock()
        events.attach_mock(self.terminate, "tree")
        events.attach_mock(self.cleanup, "profile")
        with (
            patch.object(preview.sys, "platform", "win32"),
            patch.object(preview.subprocess, "CREATE_NEW_PROCESS_GROUP", 512, create=True),
        ):
            self.assertTrue(self.manager.open_isolated_window(project_id="p")["ok"])
        self.assertTrue(self.launch.call_args.kwargs["creationflags"] & 512)
        self.assertIn("--user-data-dir=" + self.profile, self.launch.call_args.args[0])
        self.assertTrue(self.manager.stop(project_id="p")["closedExternalWindow"])
        self.assertFalse(self.manager.close_isolated_window(project_id="p"))
        self.assertEqual([event[0] for event in events.mock_calls], ["tree", "profile"])
        self.terminate.assert_called_once_with(self.proc)
        self.cleanup.assert_called_once_with(self.profile)

    def test_releases_job_even_after_window_launcher_has_exited(self):
        job = Mock()
        with patch.object(preview, "WindowsProcessJob", return_value=job) as attach:
            self.assertTrue(self.manager.open_isolated_window(project_id="p")["ok"])
        attach.assert_called_once_with(self.proc)
        self.proc.poll.return_value = 0
        self.assertFalse(self.manager._is_ext_window_alive(self.manager._state("p")))
        self.manager.stop(project_id="p")
        job.close.assert_called_once_with()
        self.cleanup.assert_called_once_with(self.profile)

    def test_failed_termination_retains_ownership_and_blocks_replacement(self):
        with patch.object(preview.sys, "platform", "linux"):
            self.assertTrue(self.manager.open_isolated_window(project_id="p")["ok"])
        self.assertTrue(self.launch.call_args.kwargs["start_new_session"])
        self.terminate.return_value = (False, None)
        self.assertFalse(self.manager.open_isolated_window(project_id="p")["ok"])
        self.launch.assert_called_once()
        self.cleanup.assert_not_called()
        self.terminate.return_value = (True, 0)
        self.assertTrue(self.manager.close_isolated_window(project_id="p"))
        self.cleanup.assert_called_once_with(self.profile)

    def test_launch_failure_cleans_profile_and_never_signals_a_process(self):
        self.launch.side_effect = OSError("launch unavailable")
        result = self.manager.open_isolated_window(project_id="p")
        self.assertFalse(result["ok"])
        self.cleanup.assert_called_once_with(self.profile)
        self.terminate.assert_not_called()

    def test_already_exited_window_retries_locked_profile_on_stop(self):
        self.assertTrue(self.manager.open_isolated_window(project_id="p")["ok"])
        self.proc.poll.return_value = 0
        self.cleanup.side_effect = [(False, "locked"), (True, "")]
        self.assertFalse(self.manager._is_ext_window_alive(self.manager._state("p")))
        self.manager.stop(project_id="p")
        self.assertEqual(self.cleanup.call_count, 2)
        self.assertFalse(self.manager._state("p").external_window_profile)
