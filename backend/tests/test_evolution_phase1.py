import tempfile
import unittest
from pathlib import Path

from gas.engines.evolution_watchdog import EvolutionWatchdog, IntentSpec, classify_change_risk
from gas.engines.local_fleet import LocalFleetManager


class TestEvolutionPhase1(unittest.TestCase):
    def test_risk_classification_and_immutable_guard(self):
        r_blocked = classify_change_risk(["backend/gas/engines/evolution_watchdog.py"], "修改看门狗")
        self.assertEqual(r_blocked["tier"], "blocked")

        r_light = classify_change_risk(["frontend/src/styles.css"], "微调按钮圆角")
        self.assertEqual(r_light["tier"], "light")
        self.assertFalse(r_light["requiresConfirmation"])

        r_major = classify_change_risk(["backend/gas/app.py", "frontend/src/App.tsx"], "新增路由")
        self.assertEqual(r_major["tier"], "major")
        self.assertTrue(r_major["requiresConfirmation"])

    def test_snapshot_rollback_and_crash_auto_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            data = Path(tmp) / "data"
            (root / "frontend/src").mkdir(parents=True)
            css = root / "frontend/src/styles.css"
            css.write_text("body { color: white; }", encoding="utf-8")

            wd = EvolutionWatchdog(project_root=root, data_dir=data, base_version="0.10")
            with self.assertRaises(PermissionError):
                wd.create_snapshot("hack watchdog", ["backend/gas/engines/evolution_watchdog.py"])

            snap = wd.create_snapshot(
                title="调整主题色",
                touched_files=["frontend/src/styles.css", "evolution/custom.css"],
                intent=IntentSpec(goal="柔和蓝色主题", layer="overlay"),
            )
            css.write_text("body { color: BROKEN; }", encoding="utf-8")
            (root / "evolution").mkdir(exist_ok=True)
            (root / "evolution/custom.css").write_text(".x{}", encoding="utf-8")
            wd.record_post_change_files(snap["snapshot_id"], [])

            # Simulate crash/hang before heartbeat -> next boot auto-rolls back!
            wd2 = EvolutionWatchdog(project_root=root, data_dir=data, base_version="0.10")
            self.assertEqual(css.read_text(encoding="utf-8"), "body { color: white; }")
            self.assertFalse((root / "evolution/custom.css").exists())
            st = wd2.get_status()
            self.assertIsNotNone(st["lastRecoveryReport"])
            self.assertTrue(st["lastRecoveryReport"]["auto"])
            self.assertEqual(st["lastRecoveryReport"]["snapshotId"], snap["snapshot_id"])

            # Healthy heartbeat marks snapshot applied and survives restart
            snap2 = wd2.create_snapshot(title="正常样式微调", touched_files=["frontend/src/styles.css"])
            css.write_text("body { color: #eef; }", encoding="utf-8")
            wd2.mark_healthy(snap2["snapshot_id"])
            wd3 = EvolutionWatchdog(project_root=root, data_dir=data, base_version="0.10")
            self.assertEqual(css.read_text(encoding="utf-8"), "body { color: #eef; }")

    def test_local_fleet_discovery_and_auth(self):
        with tempfile.TemporaryDirectory() as tmp:
            fm = LocalFleetManager(data_dir=Path(tmp), settings_provider=lambda: {"gemini_api_key": "dummy"})
            res = fm.discover(force=True)
            self.assertIn("api:gemini", res["availableIds"])
            auth = fm.update_authorization(authorized=True, policy="tiered", allowed_executors=["api:gemini"])
            self.assertTrue(auth["authorized"])
            self.assertEqual(auth["policy"], "tiered")
            self.assertEqual(fm.get_authorization()["allowedExecutors"], ["api:gemini"])


if __name__ == "__main__":
    unittest.main()
