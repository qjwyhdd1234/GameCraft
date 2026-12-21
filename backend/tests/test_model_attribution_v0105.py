"""v0.10.5 Regression Suite: Model Attribution, Fine-Grained Promotion Isolation & Ledger Rolling Cap."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from gas.agent.model_strength import (
    record_turn_outcome_to_ledger,
    resolve_capability_matrix,
    resolve_model_strength_profile,
)
from gas.engines.adaptive_builder import ModelExperienceLedger


class TestModelAttributionV0105(unittest.TestCase):
    def test_fine_grained_task_type_and_provider_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ldir = Path(tmp)
            # Record 4 clean passes on gameplay_system (dimension=code) under openai / roblox
            for _ in range(4):
                rec = record_turn_outcome_to_ledger(
                    model_name="gpt-4o",
                    domain="gameplay_system",
                    strategy="balanced_scaffold",
                    first_pass=True,
                    final_pass=True,
                    rework_count=0,
                    duration_sec=12.0,
                    ledger_dir=ldir,
                    provider="openai",
                    engine="roblox",
                    skill_ids=["combat_state_machines_hitboxes_juice"],
                    skill_mode="compact_card",
                    experience_tokens=1850,
                    tool_tokens=2900,
                )
                self.assertIsNotNone(rec)
                assert rec is not None
                self.assertEqual(rec["provider"], "openai")
                self.assertEqual(rec["engine"], "roblox")
                self.assertEqual(rec["skillIds"], ["combat_state_machines_hitboxes_juice"])
                self.assertEqual(rec["experienceTokens"], 1850)
                self.assertEqual(rec["toolTokens"], 2900)

            # 1) Same (model, provider, engine, gameplay_system) promotes with allow_auto_promote=True
            gp_prof = resolve_model_strength_profile(
                "gpt-4o",
                "gameplay_system",
                ledger_dir=ldir,
                allow_auto_promote=True,
                provider="openai",
                engine="roblox",
            )
            self.assertEqual(gp_prof["tier"], "S5_PLUS")

            # 2) Untested ui_hud (SAME 'code' dimension!) MUST NOT be auto-promoted
            ui_prof = resolve_model_strength_profile(
                "gpt-4o",
                "ui_hud",
                ledger_dir=ldir,
                allow_auto_promote=True,
                provider="openai",
                engine="roblox",
            )
            self.assertEqual(ui_prof["tier"], "S3")

            # 3) Different provider or different engine MUST stay isolated at S3
            other_prov = resolve_model_strength_profile(
                "gpt-4o",
                "gameplay_system",
                ledger_dir=ldir,
                allow_auto_promote=True,
                provider="openrouter",
                engine="roblox",
            )
            self.assertEqual(other_prov["tier"], "S3")

            other_eng = resolve_model_strength_profile(
                "gpt-4o",
                "gameplay_system",
                ledger_dir=ldir,
                allow_auto_promote=True,
                provider="openai",
                engine="godot",
            )
            self.assertEqual(other_eng["tier"], "S3")

            # 4) Backward compatibility: resolve_capability_matrix without task_type aggregates by dimension
            mat = resolve_capability_matrix("gpt-4o", ledger_dir=ldir, allow_auto_promote=True)
            self.assertEqual(mat["code"]["tier"], "S5_PLUS")
            self.assertEqual(mat["spatial"]["tier"], "S3")

    def test_ledger_rolling_cap_prevents_unbounded_growth(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger = ModelExperienceLedger(Path(tmp))
            # Seed beyond MAX_LEDGER_RECORDS and record one more
            base_recs = [
                {
                    "source": "verified",
                    "recordId": f"exp_{i}",
                    "modelId": "gpt-4o",
                    "provider": "openai",
                    "engine": "roblox",
                    "dimension": "code",
                    "taskType": "gameplay_system",
                    "strategy": "balanced_scaffold",
                    "firstPass": True,
                    "finalPass": True,
                    "reworkCount": 0,
                    "durationSec": 1.0,
                    "costUsd": 0.0,
                }
                for i in range(ModelExperienceLedger.MAX_LEDGER_RECORDS + 50)
            ]
            ledger._state["records"] = base_recs
            ledger.record(
                model_id="gpt-4o",
                dimension="code",
                task_type="gameplay_system",
                strategy="balanced_scaffold",
                first_pass=True,
                final_pass=True,
                rework_count=0,
                duration_sec=2.0,
                cost_usd=0.01,
                provider="openai",
                engine="roblox",
            )
            self.assertEqual(len(ledger._state["records"]), ModelExperienceLedger.MAX_LEDGER_RECORDS)
            # Oldest records dropped, newest retained
            self.assertEqual(ledger._state["records"][-1]["durationSec"], 2.0)


if __name__ == "__main__":
    unittest.main()
