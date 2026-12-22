"""Regression checks for the Studio chat handoff. No live calls or simulated providers."""
import unittest

from gas.agent.domain_workflows import classify_workflow_domain
from gas.agent.studio_scene import live_scene_intent, validate_plan
from gas.agent.models import _studio_connection_blocked
from gas.agent.workflow import detect_cli_mutations
from gas.engines.intent_resolution import build_operation_receipt


class StudioSceneChatTests(unittest.TestCase):
    def test_live_forest_is_map_creation(self):
        for text in ("给我把实机画面里的场景变成一片梦幻的童话森林", "给我把实机的地图做一片森林，要布满细节"):
            self.assertTrue(live_scene_intent(text))
            self.assertEqual(classify_workflow_domain(text)["domain"], "map_level")

    def test_never_promote_offline_or_unrelated_requests(self):
        for text in ("给我做一棵树的模型", "在森林里造桥", "只做森林预览，不改实机", "实机森林怎么做？",
                     "在实机地图做森林效果图", "先别在实机造森林", "在实机森林里加木屋", "实机森林添加音效",
                     "不在实机里做森林", "先讨论在实机做一片森林", "Never build a forest in Studio"):
            self.assertFalse(live_scene_intent(text), text)

    def test_failed_command_does_not_trigger_save_or_fake_evidence(self):
        log = "无法连接 GameCraft 本地服务 (http://127.0.0.1:47890)：[Errno 1] Operation not permitted"
        self.assertTrue(_studio_connection_blocked("dreamcraft status", log))
        self.assertFalse(_studio_connection_blocked("cat unrelated.txt", log))
        event = dict(tool="command_execution", detail="dreamcraft scene-patch", ok=False, summary="dreamcraft capture")
        res = detect_cli_mutations([event], "已完成")
        self.assertFalse(res["studio_touched"])
        self.assertFalse(res["visual_verified"])

    def test_map_undo_receipt_requires_real_committed_batch(self):
        for status, changed, token, allowed in (
            ("committed", True, "maptx_e23770a9ee", True), ("committed", True, "last", False),
            ("cancelled", True, "maptx_e23770a9ee", False), ("committed", False, "maptx_e23770a9ee", False)
        ):
            receipt = build_operation_receipt(project_id="p", session_id="s", status=status, mutated=changed,
                                              undo_kind="map_batch", undo_token=token)
            self.assertEqual(receipt["undoToken"], token if allowed else None)

    def test_bad_plan_never_falls_back_to_template(self):
        for plan in ({}, dict(title="夜林", count=5, glowing=True, spacing=9, parts=[]),
                     dict(title="夜林", count=999, glowing=False, spacing=4, parts=[])):
            with self.assertRaises(ValueError):
                validate_plan(plan)
