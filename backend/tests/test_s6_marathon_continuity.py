"""Stage 6 regression tests: 10-turn cross-engine marathon continuity & SFX ergonomics guards."""

from __future__ import annotations

import unittest

from gas.engines.sfx2d.synth import normalize_sfx_spec
from gas.evals.marathon_harness import run_ten_turn_marathon


class TestStage6MarathonAndErgonomics(unittest.TestCase):
    def test_ten_turn_cross_engine_marathon_passes(self) -> None:
        report = run_ten_turn_marathon()
        self.assertTrue(report["passed"], report)
        self.assertEqual(report["turnsPassed"], 10)
        self.assertEqual(report["turnsTotal"], 10)
        names = [t["name"] for t in report["turns"]]
        self.assertIn("cold_restart_recovery", names)
        self.assertIn("post_restart_undo_conflict_and_rollback", names)
        self.assertIn("godot4_cas_undo_and_cross_project_isolation", names)
        self.assertIn("diagnostics_redaction_and_final_audit", names)

    def test_sfx_ergonomic_aliases_normalize_and_still_guard_invalid_inputs(self) -> None:
        spec = normalize_sfx_spec(
            {
                "title": "JumpBeep",
                "voices": [
                    {
                        "type": "sawtooth",
                        "freqStart": 300,
                        "freqEnd": 700,
                        "duration": 0.2,
                        "delay": 0.02,
                        "volume": 0.7,
                        "attack": 0.01,
                        "decay": 0.04,
                        "sustain": 0.5,
                        "release": 0.05,
                    },
                    {
                        "wave": "white_noise",
                        "frequency": 500,
                        "duration": 0.05,
                    },
                ],
            }
        )
        v0, v1 = spec["voices"]
        self.assertEqual(v0["waveform"], "saw")
        self.assertEqual(v0["startHz"], 300.0)
        self.assertEqual(v0["endHz"], 700.0)
        self.assertEqual(v0["durationSec"], 0.2)
        self.assertEqual(v0["startSec"], 0.02)
        self.assertEqual(v0["gain"], 0.7)
        self.assertEqual(v1["waveform"], "noise")
        self.assertEqual(v1["startHz"], 500.0)
        self.assertEqual(v1["endHz"], 500.0)

        with self.assertRaises(ValueError):
            normalize_sfx_spec({"title": "Bad", "voices": [{"waveform": "sine", "unknownKey": 1}]})
        with self.assertRaises(ValueError):
            normalize_sfx_spec({"title": "OutOfRange", "voices": [{"waveform": "sine", "freqStart": 99999}]})


if __name__ == "__main__":
    unittest.main()
