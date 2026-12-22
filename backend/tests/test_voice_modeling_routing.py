"""Lightweight voice/natural-language intent routing for local modeling preview & 3D Gizmo."""
import unittest

from gas.engines.voice_navigation import (
    VOICE_MUTATING_WORKBENCH_ACTIONS,
    VOICE_VIEW_ACTIONS,
    match_navigation,
)


class VoiceModelingRoutingTests(unittest.TestCase):
    def test_new_actions_registered_in_allowlist(self):
        # Only pure view action ('gizmo') stays in the voice allowlist; all
        # mutating/guarded modeling actions must stay blocked from direct voice UI.
        self.assertIn("gizmo", VOICE_VIEW_ACTIONS)
        mutating = {
            "model_add_part",
            "model_ground_snap",
            "model_duplicate_part",
            "model_mirror_part",
            "model_undo",
            "model_redo",
            "model_add_socket",
            "load_studio_target",
        }
        self.assertTrue(mutating.isdisjoint(VOICE_VIEW_ACTIONS))
        self.assertTrue(mutating.issubset(VOICE_MUTATING_WORKBENCH_ACTIONS))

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

    def test_creative_prompts_never_select_local_templates(self):
        for phrase in ("来个木屋", "生成栅栏", "营地篝火", "来个路灯", "生成岩石", "魔法森林配色", "木屋预设"):
            self.assertIsNone(match_navigation(phrase), phrase)

    def test_direct_modeling_helpers_routing(self):
        # Mutating/guarded modeling utterances must NEVER bypass the backend Agent
        # via local navigation shortcuts.
        phrases = (
            "加个方块",
            "新增球体",
            "添加圆柱",
            "来个圆锥",
            "加个斜坡",
            "贴地对齐",
            "复制当前部件",
            "X轴镜像",
            "加个挂点",
            "撤销建模",
            "重做建模",
        )
        for phrase in phrases:
            with self.subTest(phrase=phrase):
                self.assertIsNone(match_navigation(phrase))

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
