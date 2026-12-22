import subprocess, tempfile, unittest
from pathlib import Path
from gas.engines.base_upgrader import BaseUpgrader
from gas.engines.evolution_watchdog import EvolutionWatchdog, IntentSpec
from gas.engines.local_fleet import LocalFleetManager
from gas.engines.overlay_loader import OverlayManager


def _git(repo: Path, *args: str) -> str:
    r = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True)
    return r.stdout.strip()


class TestEvolutionPhase3(unittest.TestCase):
    def _init_repo(self, tmp: str):
        repo = Path(tmp) / "repo"
        data = Path(tmp) / "data"
        repo.mkdir()
        _git(repo, "init", "-b", "base")
        _git(repo, "config", "user.email", "test@gamecraft.local")
        _git(repo, "config", "user.name", "GameCraft Test")
        (repo / "shared.txt").write_text("line1=base\n", encoding="utf-8")
        (repo / "base.txt").write_text("v0.10\n", encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-m", "base v0.10")
        _git(repo, "checkout", "-b", "user/evolution")
        wd = EvolutionWatchdog(repo, data, base_version="0.10")
        fm = LocalFleetManager(data)
        ov = OverlayManager(data)
        return repo, wd, fm, ov

    def test_overlay_manager_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            ov = OverlayManager(Path(tmp))
            ov.save_overlay("neon_theme", "css", "body { accent-color: cyan; }", title="霓虹主题")
            self.assertIn("accent-color: cyan", ov.get_combined_css())
            ov.toggle_overlay("neon_theme", False)
            self.assertEqual(ov.get_combined_css(), "")
            ov.toggle_overlay("neon_theme", True)
            self.assertIn("neon_theme", ov.get_combined_css())
            ov.delete_overlay("neon_theme")
            self.assertEqual(ov.list_overlays(), [])

    def test_clean_base_upgrade_preserves_user_commits(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, wd, fm, ov = self._init_repo(tmp)
            ov.save_overlay("my_skin", "css", ".x{color:red}")
            (repo / "user_mod.txt").write_text("custom feature\n", encoding="utf-8")
            _git(repo, "add", "user_mod.txt")
            _git(repo, "commit", "-m", "user mod")

            _git(repo, "checkout", "base")
            (repo / "base.txt").write_text("v0.11\n", encoding="utf-8")
            _git(repo, "add", "base.txt")
            _git(repo, "commit", "-m", "base v0.11")
            _git(repo, "checkout", "user/evolution")

            upg = BaseUpgrader(repo, wd, fm, ov)
            plan = upg.plan_upgrade("base")
            self.assertTrue(plan["ok"])
            self.assertEqual(plan["riskLevel"], "low")
            res = upg.upgrade_base("base")
            self.assertTrue(res["ok"])
            self.assertEqual(res["stage"], "auto_rebase_clean")
            self.assertEqual((repo / "base.txt").read_text(encoding="utf-8"), "v0.11\n")
            self.assertEqual((repo / "user_mod.txt").read_text(encoding="utf-8"), "custom feature\n")

    def test_conflict_intent_replay_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, wd, fm, ov = self._init_repo(tmp)
            snap = wd.create_snapshot("定制 shared 参数", ["shared.txt"], intent=IntentSpec(goal="保留 user_flag=true"))
            (repo / "shared.txt").write_text("line1=user_flag\n", encoding="utf-8")
            wd.mark_healthy(snap["snapshot_id"])
            _git(repo, "add", "shared.txt")
            _git(repo, "commit", "-m", "user shared mod")

            _git(repo, "checkout", "base")
            (repo / "shared.txt").write_text("line1=base_v011\n", encoding="utf-8")
            _git(repo, "add", "shared.txt")
            _git(repo, "commit", "-m", "base shared update")
            _git(repo, "checkout", "user/evolution")

            # 1) Failing resolver -> safe rollback to preHead
            upg_fail = BaseUpgrader(repo, wd, fm, ov, conflict_resolver=lambda c, i, t: (False, "模拟融合失败"))
            r_fail = upg_fail.upgrade_base("base")
            self.assertFalse(r_fail["ok"])
            self.assertTrue(r_fail["rolledBack"])
            self.assertEqual(r_fail["conflictFiles"], ["shared.txt"])
            self.assertEqual((repo / "shared.txt").read_text(encoding="utf-8"), "line1=user_flag\n")

            # 2) Succeeding Intent Replay resolver -> merges both!
            seen_intents = []
            def ok_resolver(cfiles, intents, tref):
                seen_intents.extend(intents)
                (repo / "shared.txt").write_text("line1=base_v011+user_flag\n", encoding="utf-8")
                return True, "merged by intent"

            upg_ok = BaseUpgrader(repo, wd, fm, ov, conflict_resolver=ok_resolver)
            r_ok = upg_ok.upgrade_base("base")
            self.assertTrue(r_ok["ok"])
            self.assertEqual(r_ok["stage"], "intent_replay_merged")
            self.assertEqual(len(seen_intents), 1)
            self.assertEqual((repo / "shared.txt").read_text(encoding="utf-8"), "line1=base_v011+user_flag\n")


if __name__ == "__main__":
    unittest.main()
