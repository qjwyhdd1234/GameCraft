"""Tests for Stage 4A pure-Python Godot 4 engine, headless CLI runner, MCP probe, and HTTP routes."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from gas.api_stage4_godot import create_stage4_godot_router
from gas.engines.godot4 import (
    detect_godot4_cli,
    detect_godot_mcp_integration,
    inspect_godot_project,
    lint_godot_project_static,
    parse_tscn,
    patch_tscn_scene,
    read_tscn_scene,
    run_godot4_headless_check,
)

SAMPLE_PROJECT_GODOT = """; Engine configuration file.
config_version=5

[application]
config/name="StarRunner"
run/main_scene="res://scenes/main.tscn"
config/features=PackedStringArray("4.3", "Forward Plus")

[autoload]
GameState="*res://scripts/game_state.gd"

[display]
window/size/viewport_width=1280
window/size/viewport_height=720

[input]
move_left={
"deadzone": 0.5,
"events": [Object(InputEventKey,"keycode":65)]
}
jump={
"deadzone": 0.25,
"events": []
}
"""

SAMPLE_MAIN_TSCN = """[gd_scene load_steps=3 format=3 uid="uid://abc123"]

[ext_resource type="Script" path="res://scripts/main.gd" id="1_main"]
[ext_resource type="Texture2D" path="res://assets/hero.png" id="2_hero"]

[sub_resource type="RectangleShape2D" id="RectangleShape2D_1"]
size = Vector2(32, 64)

[node name="Main" type="Node2D"]
script = ExtResource("1_main")

[node name="Player" type="CharacterBody2D" parent="."]
position = Vector2(100, 200)
speed = 240.0

[node name="Sprite" type="Sprite2D" parent="Player"]
texture = ExtResource("2_hero")
region_rect = Rect2(
0, 0,
32, 32
)

[node name="Collider" type="CollisionShape2D" parent="Player"]
shape = SubResource("RectangleShape2D_1")

[connection signal="ready" from="Player" to="." method="_on_player_ready"]
"""


class _FakeConfigStore:
    def __init__(self, projects: dict[str, dict[str, str]]) -> None:
        self._projects = projects

    def get_project(self, project_id: str | None = None) -> dict[str, str] | None:
        if not project_id:
            return next(iter(self._projects.values()), None)
        return self._projects.get(project_id)


def _create_sample_project(root: Path, *, include_assets: bool = True) -> None:
    (root / "scenes").mkdir(parents=True, exist_ok=True)
    (root / "scripts").mkdir(parents=True, exist_ok=True)
    (root / "assets").mkdir(parents=True, exist_ok=True)
    (root / "project.godot").write_text(SAMPLE_PROJECT_GODOT, encoding="utf-8")
    (root / "scenes" / "main.tscn").write_text(SAMPLE_MAIN_TSCN, encoding="utf-8")
    (root / "scripts" / "main.gd").write_text(
        "extends Node2D\n\nvar speed := 100\n",
        encoding="utf-8",
    )
    (root / "scripts" / "game_state.gd").write_text(
        "extends Node\n\nvar score := 0\n",
        encoding="utf-8",
    )
    if include_assets:
        (root / "assets" / "hero.png").write_bytes(b"\x89PNG\r\n\x1a\n")


class TestGodot4ProjectIO(unittest.TestCase):
    def test_inspect_project_godot_and_skip_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _create_sample_project(root)
            for hidden in (".git", ".godot", ".gamecraft"):
                d = root / hidden
                d.mkdir(parents=True, exist_ok=True)
                (d / "ignored.tscn").write_text("[gd_scene format=3]\n", encoding="utf-8")
                (d / "ignored.gd").write_text("extends Node\n", encoding="utf-8")

            info = inspect_godot_project(root)
            self.assertTrue(info["ok"])
            self.assertTrue(info["isGodotProject"])
            proj = info["project"]
            self.assertEqual(proj["name"], "StarRunner")
            self.assertEqual(proj["mainScene"], "res://scenes/main.tscn")
            self.assertEqual(proj["features"], ["4.3", "Forward Plus"])
            self.assertEqual(proj["autoload"], {"GameState": "*res://scripts/game_state.gd"})
            self.assertEqual(proj["inputActions"], ["move_left", "jump"])
            self.assertEqual(proj["display"], {"viewportWidth": 1280, "viewportHeight": 720})
            self.assertEqual(info["scenes"], ["scenes/main.tscn"])
            self.assertEqual(info["scripts"], ["scripts/game_state.gd", "scripts/main.gd"])

    def test_inspect_missing_project_godot(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            info = inspect_godot_project(Path(td))
            self.assertTrue(info["ok"])
            self.assertFalse(info["isGodotProject"])
            self.assertFalse(info["project"]["exists"])

    def test_inspect_caps_enumerated_files_at_200(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "project.godot").write_text("[application]\nconfig/name=\"Many\"\n", encoding="utf-8")
            scenes_dir = root / "scenes"
            scenes_dir.mkdir()
            for i in range(215):
                (scenes_dir / f"s_{i:03d}.tscn").write_text("[gd_scene format=3]\n", encoding="utf-8")
            info = inspect_godot_project(root)
            self.assertEqual(len(info["scenes"]), 200)

    def test_parse_tscn_structure_and_script_ext_id(self) -> None:
        parsed = parse_tscn(SAMPLE_MAIN_TSCN)
        self.assertEqual(parsed["format"], 3)
        self.assertEqual(parsed["loadSteps"], 3)
        self.assertEqual(parsed["uid"], "uid://abc123")
        self.assertEqual(len(parsed["extResources"]), 2)
        self.assertEqual(len(parsed["subResources"]), 1)
        self.assertEqual(parsed["subResources"][0]["type"], "RectangleShape2D")

        by_path = {n["fullPath"]: n for n in parsed["nodes"]}
        self.assertIn(".", by_path)
        self.assertEqual(by_path["."]["name"], "Main")
        self.assertEqual(by_path["."]["scriptExtId"], "1_main")
        self.assertIn("Player", by_path)
        self.assertEqual(by_path["Player/Sprite"]["type"], "Sprite2D")
        self.assertIn("32, 32", by_path["Player/Sprite"]["properties"]["region_rect"])

    def test_patch_add_set_remove_and_lossless_connection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _create_sample_project(root)
            initial = read_tscn_scene(root, "scenes/main.tscn")
            self.assertTrue(initial["ok"])
            v0 = initial["version"]

            # add_node + nested child + set_properties
            res1 = patch_tscn_scene(
                root,
                "scenes/main.tscn",
                expected_version=v0,
                ops=[
                    {
                        "op": "add_node",
                        "name": "HUD",
                        "type": "CanvasLayer",
                        "properties": {"layer": 2, "visible": True},
                    },
                    {
                        "op": "add_node",
                        "name": "ScoreLabel",
                        "type": "Label",
                        "parent": "HUD",
                        "properties": {"text": '"Score: 0"'},
                    },
                    {
                        "op": "set_properties",
                        "fullPath": "Player",
                        "properties": {"speed": 360.0, "floor_snap_length": 4.0},
                    },
                ],
            )
            self.assertTrue(res1["ok"], res1)
            self.assertNotEqual(res1["version"], v0)
            by_fp = {n["fullPath"]: n for n in res1["nodes"]}
            self.assertIn("HUD", by_fp)
            self.assertEqual(by_fp["HUD"]["properties"]["layer"], "2")
            self.assertEqual(by_fp["HUD"]["properties"]["visible"], "true")
            self.assertIn("HUD/ScoreLabel", by_fp)
            self.assertEqual(by_fp["Player"]["properties"]["speed"], "360.0")
            self.assertEqual(by_fp["Player"]["properties"]["floor_snap_length"], "4.0")

            # Verify [connection] line preserved losslessly and placed after nodes
            raw = (root / "scenes" / "main.tscn").read_text(encoding="utf-8")
            self.assertIn('[connection signal="ready" from="Player" to="." method="_on_player_ready"]', raw)
            self.assertLess(raw.index('[node name="ScoreLabel"'), raw.index("[connection"))

            # remove_node removes HUD AND its child HUD/ScoreLabel
            res2 = patch_tscn_scene(
                root,
                "scenes/main.tscn",
                expected_version=res1["version"],
                ops=[{"op": "remove_node", "fullPath": "HUD"}],
            )
            self.assertTrue(res2["ok"], res2)
            fps = {n["fullPath"] for n in res2["nodes"]}
            self.assertNotIn("HUD", fps)
            self.assertNotIn("HUD/ScoreLabel", fps)
            self.assertIn("Player", fps)

    def test_patch_set_properties_replaces_multiline_and_refuses_remove_root(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _create_sample_project(root)
            res = patch_tscn_scene(
                root,
                "scenes/main.tscn",
                ops=[
                    {
                        "op": "set_properties",
                        "name": "Sprite",
                        "properties": {"region_rect": "Rect2(10, 10, 64, 64)"},
                    }
                ],
            )
            self.assertTrue(res["ok"], res)
            sprite = next(n for n in res["nodes"] if n["name"] == "Sprite")
            self.assertEqual(sprite["properties"]["region_rect"], "Rect2(10, 10, 64, 64)")

            # Attempting to remove root fails
            bad = patch_tscn_scene(
                root,
                "scenes/main.tscn",
                ops=[{"op": "remove_node", "fullPath": "."}],
            )
            self.assertFalse(bad["ok"])
            self.assertEqual(bad["code"], "CANNOT_REMOVE_ROOT")

    def test_patch_cas_version_conflict_leaves_file_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _create_sample_project(root)
            initial = read_tscn_scene(root, "scenes/main.tscn")
            before_text = (root / "scenes" / "main.tscn").read_text(encoding="utf-8")

            res = patch_tscn_scene(
                root,
                "scenes/main.tscn",
                expected_version="0000deadbeef0000",
                ops=[{"op": "add_node", "name": "Ghost", "type": "Node"}],
            )
            self.assertFalse(res["ok"])
            self.assertEqual(res["code"], "VERSION_CONFLICT")
            self.assertEqual(res["currentVersion"], initial["version"])
            self.assertEqual((root / "scenes" / "main.tscn").read_text(encoding="utf-8"), before_text)

    def test_static_lint_clean_project_passes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _create_sample_project(root, include_assets=True)
            report = lint_godot_project_static(root)
            self.assertTrue(report["ok"], report)
            self.assertEqual(report["errorCount"], 0)
            self.assertEqual(report["warningCount"], 0)
            self.assertEqual(report["errors"], [])
            self.assertEqual(report["warnings"], [])
            self.assertEqual(report["checkedScenes"], 1)
            self.assertEqual(report["checkedScripts"], 2)

    def test_static_lint_detects_missing_main_scene_broken_res_and_gd_warnings(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _create_sample_project(root, include_assets=False)
            # Break main_scene
            proj_txt = (root / "project.godot").read_text(encoding="utf-8")
            (root / "project.godot").write_text(
                proj_txt.replace("res://scenes/main.tscn", "res://scenes/missing.tscn"),
                encoding="utf-8",
            )
            # Script with missing preload/load, missing extends, mixed indentation
            (root / "scripts" / "broken.gd").write_text(
                'var a = preload("res://missing_scene.tscn")\n'
                "func f():\n"
                "\tvar b = load('res://missing_tex.png')\n"
                "    return b\n",
                encoding="utf-8",
            )
            report = lint_godot_project_static(root)
            self.assertFalse(report["ok"])
            codes = {(i["severity"], i["code"], i.get("resource")) for i in report["issues"]}
            self.assertIn(("error", "MISSING_MAIN_SCENE", "res://scenes/missing.tscn"), codes)
            self.assertIn(("error", "MISSING_RESOURCE", "res://assets/hero.png"), codes)
            self.assertIn(("error", "MISSING_RESOURCE", "res://missing_scene.tscn"), codes)
            self.assertIn(("error", "MISSING_RESOURCE", "res://missing_tex.png"), codes)
            self.assertIn(("warning", "MISSING_EXTENDS", None), codes)
            self.assertIn(("warning", "MIXED_INDENTATION", None), codes)

    def test_path_jail_rejects_traversal_absolute_and_symlink_escape(self) -> None:
        with tempfile.TemporaryDirectory() as td_proj, tempfile.TemporaryDirectory() as td_ext:
            root = Path(td_proj)
            ext = Path(td_ext)
            _create_sample_project(root)
            outside_scene = ext / "secret.tscn"
            outside_scene.write_text("[gd_scene format=3]\n", encoding="utf-8")
            link = root / "scenes" / "escape.tscn"
            link.symlink_to(outside_scene)

            for bad in ("../secret.tscn", "scenes/../../etc/passwd", str(outside_scene), "C:\\Windows\\foo.tscn"):
                r = read_tscn_scene(root, bad)
                self.assertFalse(r["ok"], bad)
                self.assertEqual(r["code"], "INVALID_PATH", bad)
                p = patch_tscn_scene(root, bad, ops=[{"op": "add_node", "name": "X", "type": "Node"}])
                self.assertFalse(p["ok"], bad)
                self.assertEqual(p["code"], "INVALID_PATH", bad)

            # Escaping symlink rejected and omitted from enumeration
            r_sym = read_tscn_scene(root, "scenes/escape.tscn")
            self.assertFalse(r_sym["ok"])
            self.assertEqual(r_sym["code"], "INVALID_PATH")
            info = inspect_godot_project(root)
            self.assertNotIn("scenes/escape.tscn", info["scenes"])


class TestGodot4CliAndMcp(unittest.TestCase):
    def test_detect_godot4_cli_versions_and_missing(self) -> None:
        # Missing binary
        with (
            patch("gas.engines.godot4.cli_runner.shutil.which", return_value=None),
            patch("gas.engines.godot4.cli_runner.os.path.isfile", return_value=False),
            patch.dict(os.environ, {"GODOT4_BIN": ""}, clear=False),
        ):
            res = detect_godot4_cli()
            self.assertEqual(
                res,
                {"installed": False, "path": "", "version": None, "major": None, "isGodot4": False},
            )

        # Godot 4.3 explicit
        fake_bin = "/usr/local/bin/godot4"
        mock_proc = MagicMock(stdout="4.3.stable.official.77dcf97d8\n", stderr="", returncode=0)
        with (
            patch("gas.engines.godot4.cli_runner.os.path.isfile", side_effect=lambda p: p == fake_bin),
            patch("gas.engines.godot4.cli_runner.os.access", return_value=True),
            patch("gas.engines.godot4.cli_runner.subprocess.run", return_value=mock_proc) as run_mock,
        ):
            res4 = detect_godot4_cli(explicit_path=fake_bin)
            self.assertTrue(res4["installed"])
            self.assertEqual(res4["path"], fake_bin)
            self.assertEqual(res4["version"], "4.3.stable.official.77dcf97d8")
            self.assertEqual(res4["major"], 4)
            self.assertTrue(res4["isGodot4"])
            self.assertFalse(run_mock.call_args.kwargs.get("shell", True))

        # Godot 3.5 explicit -> isGodot4=False
        mock_proc3 = MagicMock(stdout="3.5.3.stable.official.6c814135b\n", stderr="", returncode=0)
        with (
            patch("gas.engines.godot4.cli_runner.os.path.isfile", side_effect=lambda p: p == fake_bin),
            patch("gas.engines.godot4.cli_runner.os.access", return_value=True),
            patch("gas.engines.godot4.cli_runner.subprocess.run", return_value=mock_proc3),
        ):
            res3 = detect_godot4_cli(explicit_path=fake_bin)
            self.assertTrue(res3["installed"])
            self.assertEqual(res3["major"], 3)
            self.assertFalse(res3["isGodot4"])

    def test_headless_check_without_cli_is_honest(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _create_sample_project(root)
            with patch(
                "gas.engines.godot4.cli_runner.detect_godot4_cli",
                return_value={"installed": False, "path": "", "version": None, "major": None, "isGodot4": False},
            ):
                res = run_godot4_headless_check(root)
            self.assertTrue(res["ok"])
            self.assertFalse(res["cliAvailable"])
            self.assertFalse(res["cliRan"])
            self.assertEqual(res["diagnostics"], [])
            self.assertIn("未检测到 Godot 4 CLI", res["note"])
            self.assertTrue(res["staticLint"]["ok"])

    def test_headless_check_with_mock_cli_parses_diagnostics_and_scrubs_paths(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _create_sample_project(root)
            fake_cli = {
                "installed": True,
                "path": "/Users/dev/Applications/Godot.app/Contents/MacOS/Godot",
                "version": "4.3.stable.official",
                "major": 4,
                "isGodot4": True,
            }
            stderr = (
                f"SCRIPT ERROR: Parse Error: Unexpected token in {root}/scripts/main.gd\n"
                "   at: GDScript::reload (res://scripts/main.gd:12)\n"
                "ERROR: Failed to load resource /Users/dev/secret/missing.tres\n"
                "WARNING: Unused variable 'x'\n"
            )
            mock_proc = subprocess.CompletedProcess(
                args=[fake_cli["path"], "--headless"],
                returncode=1,
                stdout="",
                stderr=stderr,
            )
            with (
                patch("gas.engines.godot4.cli_runner.detect_godot4_cli", return_value=fake_cli),
                patch("gas.engines.godot4.cli_runner.subprocess.run", return_value=mock_proc) as run_mock,
            ):
                res = run_godot4_headless_check(root)

            # Ensure shell=False and headless --quit flags used
            call_args = run_mock.call_args
            self.assertFalse(call_args.kwargs.get("shell", True))
            cmd = call_args.args[0]
            self.assertIn("--headless", cmd)
            self.assertIn("--quit", cmd)

            self.assertFalse(res["ok"])
            self.assertTrue(res["cliAvailable"])
            self.assertTrue(res["cliRan"])
            self.assertEqual(res["exitCode"], 1)
            self.assertEqual(len(res["diagnostics"]), 3)
            self.assertEqual(res["diagnostics"][0]["kind"], "script_error")
            self.assertEqual(res["diagnostics"][0]["file"], "scripts/main.gd")
            self.assertEqual(res["diagnostics"][0]["line"], 12)
            self.assertEqual(res["diagnostics"][2]["severity"], "warning")

            # No host absolute paths leaked
            serialized = json.dumps(res, ensure_ascii=False)
            self.assertNotIn("/Users/dev", serialized)
            self.assertNotIn(str(root), serialized)

    def test_detect_godot_mcp_integration(self) -> None:
        with tempfile.TemporaryDirectory() as td_data, tempfile.TemporaryDirectory() as td_proj:
            data_dir = Path(td_data)
            proj_root = Path(td_proj)
            (data_dir / "mcp_servers.json").write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            "blender_local": {"command": "/usr/local/bin/blender-mcp", "description": "Blender helper"},
                            "godot_bridge": {
                                "command": "/Users/alice/bin/godot-mcp-server",
                                "args": ["--stdio"],
                                "env": {"GODOT_API_TOKEN": "super-secret-value-12345"},
                                "description": "External editor bridge",
                            },
                        }
                    }
                ),
                encoding="utf-8",
            )
            proj_cfg_dir = proj_root / ".gamecraft"
            proj_cfg_dir.mkdir(parents=True)
            (proj_cfg_dir / "mcp_servers.json").write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            "scene_helper": {
                                "command": "npx",
                                "args": ["some-mcp"],
                                "description": "Godot 4 live scene inspector",
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            res = detect_godot_mcp_integration(data_dir=data_dir, project_root=proj_root)
            self.assertTrue(res["configured"])
            ids = [s["serverId"] for s in res["servers"]]
            self.assertEqual(ids, ["godot_bridge", "scene_helper"])
            serialized = json.dumps(res, ensure_ascii=False)
            self.assertNotIn("super-secret-value-12345", serialized)
            self.assertNotIn("/Users/alice", serialized)


class TestStage4GodotHttpRoutes(unittest.TestCase):
    def _build_client(self, data_dir: Path, proj_root: Path) -> TestClient:
        app = FastAPI()
        store = _FakeConfigStore({"p1": {"id": "p1", "root": str(proj_root)}})
        app.include_router(create_stage4_godot_router(store, data_dir=data_dir))
        return TestClient(app)

    def test_four_http_routes_end_to_end_and_zero_path_leak(self) -> None:
        with tempfile.TemporaryDirectory() as td_data, tempfile.TemporaryDirectory() as td_proj:
            data_dir = Path(td_data)
            proj_root = Path(td_proj)
            _create_sample_project(proj_root)
            client = self._build_client(data_dir, proj_root)

            fake_cli = {
                "installed": True,
                "path": "/Users/bob/Applications/Godot.app/Contents/MacOS/Godot",
                "version": "4.3.stable.official",
                "major": 4,
                "isGodot4": True,
            }

            with patch("gas.api_stage4_godot.detect_godot4_cli", return_value=fake_cli):
                r_insp = client.get("/api/stage4/godot/inspect", params={"project_id": "p1"})
            self.assertEqual(r_insp.status_code, 200)
            body_insp = r_insp.json()
            self.assertTrue(body_insp["ok"])
            self.assertEqual(body_insp["projectId"], "p1")
            self.assertTrue(body_insp["isGodotProject"])
            self.assertEqual(body_insp["cli"]["binaryName"], "Godot")
            self.assertNotIn("path", body_insp["cli"])
            self.assertNotIn("/Users/bob", r_insp.text)
            self.assertNotIn(str(proj_root), r_insp.text)

            r_scene = client.get(
                "/api/stage4/godot/scene",
                params={"project_id": "p1", "path": "scenes/main.tscn"},
            )
            self.assertEqual(r_scene.status_code, 200)
            scene = r_scene.json()
            self.assertTrue(scene["ok"])
            version = scene["version"]
            self.assertNotIn(str(proj_root), r_scene.text)

            # Conflict returns 409
            r_conflict = client.post(
                "/api/stage4/godot/scene/patch",
                json={
                    "project_id": "p1",
                    "path": "scenes/main.tscn",
                    "expectedVersion": "wrongver",
                    "ops": [{"op": "add_node", "name": "Light", "type": "PointLight2D"}],
                },
            )
            self.assertEqual(r_conflict.status_code, 409)
            self.assertEqual(r_conflict.json()["code"], "VERSION_CONFLICT")

            # Valid patch returns 200
            r_patch = client.post(
                "/api/stage4/godot/scene/patch",
                json={
                    "project_id": "p1",
                    "path": "scenes/main.tscn",
                    "expectedVersion": version,
                    "ops": [{"op": "add_node", "name": "Light", "type": "PointLight2D"}],
                },
            )
            self.assertEqual(r_patch.status_code, 200)
            patched = r_patch.json()
            self.assertTrue(patched["ok"])
            self.assertIn("Light", {n["fullPath"] for n in patched["nodes"]})
            self.assertNotIn(str(proj_root), r_patch.text)

            # Verify endpoint runs headless check (mocked clean exit)
            mock_proc = subprocess.CompletedProcess(args=["godot4"], returncode=0, stdout="", stderr="")
            with (
                patch("gas.engines.godot4.cli_runner.detect_godot4_cli", return_value=fake_cli),
                patch("gas.engines.godot4.cli_runner.subprocess.run", return_value=mock_proc),
            ):
                r_verify = client.post("/api/stage4/godot/verify", json={"project_id": "p1"})
            self.assertEqual(r_verify.status_code, 200)
            vbody = r_verify.json()
            self.assertTrue(vbody["ok"])
            self.assertTrue(vbody["cliAvailable"])
            self.assertTrue(vbody["cliRan"])
            self.assertEqual(vbody["exitCode"], 0)
            self.assertNotIn("/Users/bob", r_verify.text)
            self.assertNotIn(str(proj_root), r_verify.text)

    def test_http_error_statuses(self) -> None:
        with tempfile.TemporaryDirectory() as td_data, tempfile.TemporaryDirectory() as td_proj:
            data_dir = Path(td_data)
            proj_root = Path(td_proj)
            _create_sample_project(proj_root)
            client = self._build_client(data_dir, proj_root)

            self.assertEqual(client.get("/api/stage4/godot/inspect?project_id=missing").status_code, 404)
            self.assertEqual(
                client.get("/api/stage4/godot/scene?project_id=p1&path=../outside.tscn").status_code,
                400,
            )
            self.assertEqual(
                client.get("/api/stage4/godot/scene?project_id=p1&path=scenes/nope.tscn").status_code,
                404,
            )


if __name__ == "__main__":
    unittest.main()
