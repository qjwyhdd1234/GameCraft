"""Lightweight voice/natural-language intent routing for local modeling preview & 3D Gizmo."""
import unittest

from gas.engines.voice_navigation import VOICE_VIEW_ACTIONS, match_navigation


class VoiceModelingRoutingTests(unittest.TestCase):
    def test_new_actions_registered_in_allowlist(self):
        expected = {
            "gizmo",
            "model_add_part",
            "model_prop_preset",
            "model_palette",
            "model_ground_snap",
            "model_duplicate_part",
            "model_mirror_part",
            "model_undo",
            "model_redo",
            "model_add_socket",
        }
        self.assertTrue(expected.issubset(VOICE_VIEW_ACTIONS))

    def test_gizmo_and_camera_fit_routing(self):
        cases = [
            ("切到移动操柄", ("ui.workbench_action", {"action": "gizmo", "mode": "translate"})),
            ("旋转操柄", ("ui.workbench_action", {"action": "gizmo", "mode": "rotate"})),
            ("缩放模式", ("ui.workbench_action", {"action": "gizmo", "mode": "scale"})),
            ("关闭操柄", ("ui.workbench_action", {"action": "gizmo", "mode": "off"})),
            ("取消操柄", ("ui.workbench_action", {"action": "gizmo", "mode": "off"})),
            ("适配视角", ("ui.workbench_action", {"action": "camera", "preset": "fit"})),
            ("聚焦模型", ("ui.workbench_action", {"action": "camera", "preset": "fit"})),
        ]
        for phrase, expected in cases:
            with self.subTest(phrase=phrase):
                self.assertEqual(match_navigation(phrase), expected)

    def test_prop_presets_and_palettes_routing(self):
        cases = [
            ("来个木屋", ("ui.workbench_action", {"action": "model_prop_preset", "preset": "cabin"})),
            ("生成栅栏", ("ui.workbench_action", {"action": "model_prop_preset", "preset": "fence"})),
            ("营地篝火", ("ui.workbench_action", {"action": "model_prop_preset", "preset": "campfire"})),
            ("来个路灯", ("ui.workbench_action", {"action": "model_prop_preset", "preset": "streetlamp"})),
            ("生成岩石", ("ui.workbench_action", {"action": "model_prop_preset", "preset": "boulder"})),
            ("营地配色", ("ui.workbench_action", {"action": "model_palette", "palette": "camp_warm"})),
            ("魔法森林配色", ("ui.workbench_action", {"action": "model_palette", "palette": "magic_forest"})),
            ("赛博霓虹配色", ("ui.workbench_action", {"action": "model_palette", "palette": "cyber_neon"})),
            ("雪原配色", ("ui.workbench_action", {"action": "model_palette", "palette": "snow_ruin"})),
        ]
        for phrase, expected in cases:
            with self.subTest(phrase=phrase):
                self.assertEqual(match_navigation(phrase), expected)

    def test_direct_modeling_helpers_routing(self):
        cases = [
            ("加个方块", ("ui.workbench_action", {"action": "model_add_part", "shape": "block"})),
            ("新增球体", ("ui.workbench_action", {"action": "model_add_part", "shape": "ball"})),
            ("添加圆柱", ("ui.workbench_action", {"action": "model_add_part", "shape": "cylinder"})),
            ("来个圆锥", ("ui.workbench_action", {"action": "model_add_part", "shape": "cone"})),
            ("加个斜坡", ("ui.workbench_action", {"action": "model_add_part", "shape": "wedge"})),
            ("贴地对齐", ("ui.workbench_action", {"action": "model_ground_snap"})),
            ("复制当前部件", ("ui.workbench_action", {"action": "model_duplicate_part"})),
            ("X轴镜像", ("ui.workbench_action", {"action": "model_mirror_part"})),
            ("加个挂点", ("ui.workbench_action", {"action": "model_add_socket"})),
            ("撤销建模", ("ui.workbench_action", {"action": "model_undo"})),
            ("重做建模", ("ui.workbench_action", {"action": "model_redo"})),
        ]
        for phrase, expected in cases:
            with self.subTest(phrase=phrase):
                self.assertEqual(match_navigation(phrase), expected)

    def test_safety_guards_reject_studio_writeback_code_tree_and_negations(self):
        blocked = [
            "生成木屋并写回实机",
            "生成木屋代码",
            "把木屋应用到实机",
            "在Studio里加个方块",
            "给这棵树加个方块",
            "别加方块",
            "不要生成木屋",
            "不要贴地对齐",
            "把移速调到24",
            "把跳跃高度改成12.5",
            "模型变大一点",
            "把树冠撑开一点",
        ]
        for phrase in blocked:
            with self.subTest(phrase=phrase):
                self.assertIsNone(match_navigation(phrase))


if __name__ == "__main__":
    unittest.main()
