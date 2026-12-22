from __future__ import annotations

import unittest

from gas.agent.domain_workflows import (
    classify_workflow_domain,
    is_followup_confirmation_text,
)
from gas.agent.workflow import infer_verification_contract


class TestR24FollowupDomainInheritance(unittest.TestCase):
    def test_coordinate_confirmation_inherits_map_level_and_visual_gate(self) -> None:
        reply = "就是坐标 X=-18 左边那栋，确认执行"
        self.assertTrue(is_followup_confirmation_text(reply))

        # Direct prior_domain inheritance
        dom = classify_workflow_domain(reply, prior_domain="map_level")
        self.assertEqual(dom["domain"], "map_level")
        self.assertTrue(dom["inheritedFromPrior"])
        self.assertFalse(dom["skipWorkflowPrompt"])

        gate = infer_verification_contract(
            reply,
            mode="agent",
            studio_touched=True,
            code_touched_files=[],
            model_touched=False,
            has_picks=False,
            workflow_domain=dom["domain"],
        )
        self.assertEqual(gate["required"], "visual")

        # Fallback via prior_user_text (legacy session without meta.workflowDomain)
        prior_prompt = "左边那栋房子的窗户颜色太冷了，帮我改成暖黄色，然后在门口加一点提灯的光效，别改屋顶和右边房子"
        dom_from_text = classify_workflow_domain(reply, prior_user_text=prior_prompt)
        self.assertEqual(dom_from_text["domain"], "map_level")
        self.assertTrue(dom_from_text["inheritedFromPrior"])

    def test_short_confirm_phrases_inherit_prior_domain_and_subtrack(self) -> None:
        for phrase in ("确认执行", "就是左边那栋", "按方案来", "好的，继续", "(-18, 0, 5)"):
            self.assertTrue(is_followup_confirmation_text(phrase), f"Expected follow-up match for {phrase!r}")
            dom_map = classify_workflow_domain(phrase, prior_domain="map_level")
            self.assertEqual(dom_map["domain"], "map_level", phrase)
            self.assertTrue(dom_map["inheritedFromPrior"], phrase)

            # Must inherit the actual prior domain (not hardcode map_level)
            dom_char = classify_workflow_domain(
                phrase,
                prior_domain="character_outfit",
                prior_sub_track="humanoid_rigged",
            )
            self.assertEqual(dom_char["domain"], "character_outfit", phrase)
            self.assertEqual(dom_char["subTrack"], "humanoid_rigged", phrase)
            self.assertTrue(dom_char["inheritedFromPrior"], phrase)

    def test_explicit_domain_switch_overrides_inheritance(self) -> None:
        d_combat = classify_workflow_domain("确认，顺便加个血条和伤害系统", prior_domain="map_level")
        self.assertEqual(d_combat["domain"], "gameplay_system")
        self.assertFalse(d_combat["inheritedFromPrior"])

        d_cam = classify_workflow_domain("好，改做防穿墙弹簧臂相机", prior_domain="map_level")
        self.assertEqual(d_cam["domain"], "gameplay_system")
        self.assertFalse(d_cam["inheritedFromPrior"])

        d_ui = classify_workflow_domain("确认，顺便调整一下手机端按钮排版适配", prior_domain="map_level")
        self.assertEqual(d_ui["domain"], "ui_hud")
        self.assertFalse(d_ui["inheritedFromPrior"])

    def test_fresh_session_and_chatter_do_not_falsely_inherit(self) -> None:
        for phrase in ("就是坐标 X=-18 左边那栋，确认执行", "确认执行"):
            dom = classify_workflow_domain(phrase)
            self.assertEqual(dom["domain"], "gameplay_system", phrase)
            self.assertTrue(dom["skipWorkflowPrompt"], phrase)
            self.assertFalse(dom["inheritedFromPrior"], phrase)

        # Unrelated chatter must not inherit prior_domain
        chatter = classify_workflow_domain("你好", prior_domain="map_level")
        self.assertFalse(is_followup_confirmation_text("你好"))
        self.assertFalse(chatter["inheritedFromPrior"])
        self.assertTrue(chatter["skipWorkflowPrompt"])

        # Low-confidence prior_user_text must not lock subsequent confirmation turns
        low_prior = classify_workflow_domain("确认执行", prior_user_text="你好")
        self.assertFalse(low_prior["inheritedFromPrior"])
        self.assertTrue(low_prior["skipWorkflowPrompt"])

        # Direct infer_verification_contract fallback when workflow_domain is omitted
        gate = infer_verification_contract(
            "就是坐标 X=-18 左边那栋，确认执行",
            mode="agent",
            studio_touched=True,
            code_touched_files=[],
            model_touched=False,
            has_picks=False,
            workflow_domain="",
            prior_workflow_domain="map_level",
        )
        self.assertEqual(gate["required"], "visual")


if __name__ == "__main__":
    unittest.main()
