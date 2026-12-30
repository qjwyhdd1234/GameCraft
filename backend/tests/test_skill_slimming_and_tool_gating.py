"""v0.10.5 Regression Suite: Compact Skill Cards, Lazy Section Loading & Tool Schema Gating."""

from __future__ import annotations

import asyncio
import tempfile
import time
import unittest
from pathlib import Path

from gas.agent.domain_workflows import _all_subtopic_clusters, _read_knowledge_file
from gas.agent.knowledge import (
    build_compact_skill_card,
    estimate_tokens,
    load_skill_section,
)
from gas.agent.model_strength import resolve_model_strength_profile
from gas.agent.tools import (
    LocalToolExecutor,
    estimate_tool_schemas_tokens,
    get_tool_schemas,
)


class TestSkillSlimmingAndToolGating(unittest.TestCase):
    def test_all_51_compact_cards_token_reduction_section5_and_latency(self) -> None:
        raw_total = 0
        card_total = 0
        latencies_ms: list[float] = []
        skill_count = 0

        for _cname, skills in _all_subtopic_clusters():
            for s in skills:
                skill_count += 1
                raw = _read_knowledge_file(s["file"])
                self.assertTrue(raw, f"Missing skill file: {s['file']}")
                raw_tok = estimate_tokens(raw)
                t0 = time.perf_counter()
                card = build_compact_skill_card(raw, skill_id=s["id"], tier="S3")
                latencies_ms.append((time.perf_counter() - t0) * 1000.0)
                card_tok = estimate_tokens(card)

                raw_total += raw_tok
                card_total += card_tok

                # Section 5 verification redlines MUST be preserved in 51/51 skills
                self.assertRegex(
                    card,
                    r"(?:五、|5[\.、]|验收|红线|反例|自检)",
                    f"Section 5 missing in compact card for {s['id']}",
                )
                # Section 6 sources MUST be stripped
                self.assertNotIn("## 六、参考来源", card, f"Section 6 leaked in {s['id']}")
                self.assertIn(f'skills.read(id="{s["id"]}"', card)
                self.assertNotIn("read_skill_section", card)

        self.assertEqual(skill_count, 51)
        reduction = 1.0 - (card_total / max(1, raw_total))
        self.assertGreaterEqual(
            reduction,
            0.40,
            f"Expected >=40% token reduction across 51 skills, got {reduction:.1%} ({raw_total} -> {card_total})",
        )
        latencies_ms.sort()
        p95_ms = latencies_ms[int(len(latencies_ms) * 0.95)]
        self.assertLess(p95_ms, 10.0, f"Compact card P95 latency {p95_ms:.2f}ms >= 10ms")

    def test_lazy_load_skill_section_and_executor(self) -> None:
        res_code = load_skill_section("spatial_3d_audio_attenuation_occlusion_reverb", "code")
        self.assertTrue(res_code.get("ok"), res_code)
        self.assertIn("```", res_code.get("content", ""))

        res_sec = load_skill_section("vehicles_mechs", "1")
        self.assertTrue(res_sec.get("ok"), res_sec)
        self.assertTrue(res_sec.get("availableSections"))

        res_full = load_skill_section("vehicles_mechs", "full")
        self.assertTrue(res_full.get("ok"), res_full)
        self.assertNotIn("## 六、参考来源", res_full.get("content", ""))

        # Execute via LocalToolExecutor
        with tempfile.TemporaryDirectory() as tmp:
            ex = LocalToolExecutor(None, Path(tmp), None, allow_studio=False)
            out = asyncio.run(
                ex._execute_inner(
                    "read_skill_section",
                    {"skill_id": "vehicles_mechs", "section": "code"},
                )
            )
            self.assertTrue(out.get("ok"), out)
            self.assertEqual(out.get("skillId"), "vehicles_mechs")

    def test_tool_schema_gating_by_strength_domain_and_stage(self) -> None:
        all_tools = get_tool_schemas(read_only=False, allow_studio=True, workflow_domain="")
        all_names = {t["name"] for t in all_tools}
        self.assertIn("read_skill_section", all_names)
        self.assertIn("studio_apply_scene_patch", all_names)

        # S1/S2 allowBatchMutations=False must prune studio_apply_scene_patch
        low_profile = resolve_model_strength_profile("gpt-4o-mini", "map_level")
        low_profile["allowBatchMutations"] = False
        low_tools = get_tool_schemas(
            read_only=False,
            allow_studio=True,
            workflow_domain="map_level",
            strength_profile=low_profile,
        )
        low_names = {t["name"] for t in low_tools}
        self.assertNotIn("studio_apply_scene_patch", low_names)
        self.assertIn("read_skill_section", low_names)

        # Domain labels do not prune the live model's capability catalog
        ui_tools = get_tool_schemas(read_only=False, allow_studio=True, workflow_domain="ui_hud")
        ui_names = {t["name"] for t in ui_tools}
        self.assertIn("model_part_sculpt", ui_names)
        self.assertIn("map_editor_action", ui_names)
        self.assertEqual(len(ui_tools), len(all_tools))

        # Historical pruning is available only through an explicit compatibility switch
        legacy_ui_tools = get_tool_schemas(
            read_only=False,
            allow_studio=True,
            workflow_domain="ui_hud",
            legacy_domain_filter=True,
        )
        legacy_ui_names = {t["name"] for t in legacy_ui_tools}
        self.assertNotIn("model_part_sculpt", legacy_ui_names)
        self.assertNotIn("map_editor_action", legacy_ui_names)
        self.assertLess(len(legacy_ui_tools), len(all_tools))

        # Verify stage pruning
        ver_tools = get_tool_schemas(
            read_only=False,
            allow_studio=True,
            workflow_domain="map_level",
            task_stage="verify",
        )
        ver_names = {t["name"] for t in ver_tools}
        self.assertNotIn("blender_run", ver_names)

        # Token estimation
        self.assertGreater(estimate_tool_schemas_tokens(all_tools), estimate_tool_schemas_tokens(legacy_ui_tools))


if __name__ == "__main__":
    unittest.main()
