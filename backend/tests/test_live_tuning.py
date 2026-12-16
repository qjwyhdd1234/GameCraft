from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from PIL import Image

from gas.engines.live_tuning import (
    TIME_OF_DAY_PRESETS,
    build_apply_lighting_luau,
    build_apply_studio_object_luau,
    build_apply_studio_ui_luau,
    build_list_studio_objects_luau,
    build_live_tuning_attr_luau,
    collect_showcase_media,
    get_progress_frame_path,
    list_evolutions,
    patch_luau_config_param,
    save_evolution_record,
    save_progress_frame_from_path,
    scan_project_configs,
)


class LiveTuningTests(unittest.TestCase):
    def test_scan_and_surgical_patch_luau_config(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = root / "src" / "ReplicatedStorage" / "CombatConfig.luau"
            cfg.parent.mkdir(parents=True, exist_ok=True)
            cfg.write_text(
                "-- Combat Config\n"
                "local Config = {}\n"
                "Config.WalkSpeed = 16 -- 玩家移动速度\n"
                "Config.JumpPower = 52.5 -- 跳跃高度\n"
                "Config.EnableCrit = true -- 是否开启暴击\n"
                "Config.AccentColor = Color3.fromRGB(255, 120, 40) -- 主题色\n"
                "return Config\n",
                encoding="utf-8",
            )

            found = scan_project_configs(root)
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0]["name"], "CombatConfig")
            params = {p["key"]: p for p in found[0]["params"]}
            self.assertEqual(params["WalkSpeed"]["value"], 16)
            self.assertEqual(params["WalkSpeed"]["label"], "玩家移动速度")
            self.assertEqual(params["JumpPower"]["value"], 52.5)
            self.assertIs(params["EnableCrit"]["value"], True)
            self.assertEqual(params["AccentColor"]["value"], "#ff7828")

            # Surgical number update preserves comment and formatting
            r1 = patch_luau_config_param(root, found[0]["path"], params["WalkSpeed"]["line"], "WalkSpeed", 24, "number")
            self.assertEqual(r1["oldValue"], 16)
            self.assertEqual(r1["newValue"], 24)
            self.assertIn("-- 玩家移动速度", r1["newLine"])

            # Surgical boolean & color update
            r2 = patch_luau_config_param(root, found[0]["path"], params["EnableCrit"]["line"], "EnableCrit", False, "boolean")
            self.assertIs(r2["newValue"], False)
            r3 = patch_luau_config_param(root, found[0]["path"], params["AccentColor"]["line"], "AccentColor", "#10b981", "color")
            self.assertEqual(r3["newValue"], "#10b981")

            updated = cfg.read_text(encoding="utf-8")
            self.assertIn("Config.WalkSpeed = 24 -- 玩家移动速度", updated)
            self.assertIn("Config.EnableCrit = false -- 是否开启暴击", updated)
            self.assertIn("Color3.fromRGB(16, 185, 129)", updated)

    def test_live_tuning_luau_generators_and_terrain_safety(self) -> None:
        attr_lua = build_live_tuning_attr_luau("CropConfig", "SeedCost", 25, "number")
        self.assertIn("LiveTuning", attr_lua)
        self.assertIn("CropConfig_SeedCost", attr_lua)

        light_lua = build_apply_lighting_luau(TIME_OF_DAY_PRESETS["golden"])
        self.assertIn("Lighting.ClockTime = 17.250", light_lua)
        self.assertIn("Atmosphere", light_lua)
        self.assertIn("BloomEffect", light_lua)

        list_lua = build_list_studio_objects_luau("Slime")
        self.assertIn('not inst:IsA("Terrain")', list_lua)

        obj_lua = build_apply_studio_object_luau("Workspace.HeroStatue", {"scale": 1.4, "snapToGround": True, "yawDeg": 90})
        self.assertIn("inst:ScaleTo(sc)", obj_lua)
        self.assertIn("snapToGround", obj_lua)

        ui_lua = build_apply_studio_ui_luau("MainHud", {"enabled": True, "scale": 1.15, "bgTransparency": 0.2})
        self.assertIn("UIScale", ui_lua)
        self.assertIn("MainHud", ui_lua)

    def test_collect_showcase_media_from_proofs_and_snapshots(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            p_webp = root / "docs" / "proof" / "attack_loop.webp"
            p_webp.parent.mkdir(parents=True, exist_ok=True)
            p_webp.write_bytes(b"RIFF....WEBP")
            items = collect_showcase_media(root, snapshots=[])
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["kind"], "motion_anim")
            self.assertTrue(items[0]["isAnimated"])

    def test_visual_evolution_progress_frame_and_before_after_store(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src_png = Path(td) / "step1.png"
            Image.new("RGB", (320, 180), (40, 120, 200)).save(src_png, format="PNG")
            pid = "test_evo_proj"
            url = save_progress_frame_from_path(pid, "evo_unit1", src_png, "before")
            self.assertTrue(url.startswith(f"/api/tuning/progress-frame/{pid}/"))
            fname = url.rsplit("/", 1)[-1]
            resolved = get_progress_frame_path(pid, fname)
            self.assertIsNotNone(resolved)
            self.assertTrue(resolved.is_file())
            # Path traversal must be rejected
            self.assertIsNone(get_progress_frame_path(pid, "../secret.jpg"))

            save_evolution_record(
                pid,
                {
                    "runId": "evo_unit1",
                    "title": "地图地形优化",
                    "kind": "map",
                    "beforeUrl": url,
                    "afterUrl": url,
                    "steps": [{"index": 0, "phase": "before", "label": "初始", "imageUrl": url}],
                },
            )
            evos = list_evolutions(pid)
            self.assertTrue(any(e.get("runId") == "evo_unit1" for e in evos))
            # Clean up test folder cleanly
            try:
                resolved.unlink()
                idx_p = resolved.parent / "evolutions.json"
                if idx_p.is_file():
                    idx_p.unlink()
                resolved.parent.rmdir()
            except OSError:
                pass


if __name__ == "__main__":
    unittest.main()
