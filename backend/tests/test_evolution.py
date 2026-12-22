"""Unit tests for Batch 1 L3 Self-Evolution safety, boot-loop recovery, persistence & fallback."""
from __future__ import annotations
import asyncio, json, tempfile, unittest
from pathlib import Path

from gas.engines.evolution_watchdog import (
    BOOT_LOOP_THRESHOLD, IMMUTABLE_PROTECTED_PATHS, EvolutionWatchdog,
    audit_actual_changes, classify_change_risk, is_immutable_path, is_path_escaping, is_sensitive_path,
)
from gas.engines.evolution_runner import EvolutionRunner


class _FakeFleet:
    def __init__(self, available: list[str], policy: str = "tiered") -> None:
        self._available = list(available)
        self._policy = policy
    def get_authorization(self) -> dict:
        return {"authorized": True, "policy": self._policy, "allowedExecutors": list(self._available)}
    def discover(self, force: bool = False) -> dict:
        return {"availableIds": list(self._available), "authorization": self.get_authorization()}


class TestEvolutionBatch1(unittest.TestCase):
    def test_immutable_sensitive_and_escape_guards(self) -> None:
        for req in ("gamecraft_entry.py", "backend/gas/desktop.py", "backend/gas/config.py", "backend/gas/engines/updater.py", "GameCraft.spec"):
            self.assertIn(req, IMMUTABLE_PROTECTED_PATHS)
            self.assertTrue(is_immutable_path(req))
        self.assertTrue(is_immutable_path("backend/gas/engines/../desktop.py"))
        self.assertTrue(is_path_escaping("../outside.py"))
        self.assertTrue(is_path_escaping("C:/Windows/win.ini"))
        self.assertTrue(is_sensitive_path(".env"))
        self.assertTrue(is_sensitive_path("data/config.json"))
        self.assertTrue(is_sensitive_path("certs/private.pem"))
        self.assertEqual(classify_change_risk(["../escape.py"], "tweak")["tier"], "blocked")
        self.assertEqual(classify_change_risk(["config.json"], "tweak")["tier"], "blocked")

    def test_empty_voice_files_and_deps_require_confirmation(self) -> None:
        r_empty = classify_change_risk([], "优化界面交互")
        self.assertEqual(r_empty["tier"], "major")
        self.assertTrue(r_empty["requiresConfirmation"])
        r_dep = classify_change_risk(["frontend/package.json"], "add pkg")
        self.assertEqual(r_dep["tier"], "major")
        self.assertTrue(r_dep["requiresConfirmation"])
        r_light = classify_change_risk(["frontend/src/styles.css"], "调整圆角")
        self.assertEqual(r_light["tier"], "light")
        self.assertFalse(r_light["requiresConfirmation"])

    def test_post_execution_audit_actual_changes(self) -> None:
        self.assertFalse(audit_actual_changes(["backend/gas/desktop.py"], "major")[0])
        self.assertFalse(audit_actual_changes(["backend/gas/app.py"], "light")[0])
        self.assertTrue(audit_actual_changes(["frontend/src/styles.css", "knowledge/tips.md"], "light")[0])

    def test_boot_loop_auto_rollback_and_healthy_reset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, data = Path(tmp) / "repo", Path(tmp) / "data"
            target = root / "knowledge" / "note.md"
            target.parent.mkdir(parents=True)
            target.write_text("v1-stable", encoding="utf-8")

            wd1 = EvolutionWatchdog(project_root=root, data_dir=data)
            wd1.mark_boot_healthy()
            snap = wd1.create_snapshot("update note", ["knowledge/note.md"], tier="light")
            target.write_text("v2-bad-on-boot", encoding="utf-8")
            wd1.mark_healthy(snap["snapshot_id"])
            self.assertEqual(wd1.get_status()["consecutiveFailedBoots"], 0)

            wd2 = EvolutionWatchdog(project_root=root, data_dir=data)
            self.assertFalse(wd2.get_status()["bootRecoveryTriggered"])
            self.assertEqual(wd2.get_status()["consecutiveFailedBoots"], 0)

            incomplete = EvolutionWatchdog(project_root=root, data_dir=data)
            self.assertFalse(incomplete.get_status()["bootRecoveryTriggered"])
            self.assertEqual(incomplete.get_status()["consecutiveFailedBoots"], 1)
            self.assertEqual(target.read_text(), "v2-bad-on-boot")
            wd3 = EvolutionWatchdog(project_root=root, data_dir=data)
            self.assertTrue(wd3.get_status()["bootRecoveryTriggered"])
            self.assertEqual(wd3.get_status()["consecutiveFailedBoots"], 0)
            self.assertEqual(target.read_text(encoding="utf-8"), "v1-stable")
            self.assertGreaterEqual(BOOT_LOOP_THRESHOLD, 2)

    def test_proposal_persistence_fallback_and_syntax_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, data = Path(tmp) / "repo", Path(tmp) / "data"
            mod = root / "mod.py"
            root.mkdir()
            mod.write_text("X = 1\n", encoding="utf-8")
            wd = EvolutionWatchdog(project_root=root, data_dir=data)
            fleet = _FakeFleet(["cli:claude", "cli:codex"], policy="tiered")
            stages: list[str] = []

            async def _notify(action: str, payload: dict) -> dict:
                if action == "ui.evolution_progress":
                    stages.append(payload.get("stage", ""))
                return {"ok": True}

            runner = EvolutionRunner(project_root=root, watchdog=wd, fleet=fleet, notify_ui=_notify)

            def _fake_invoke(prop, prompt):
                if prop.executor_id == "cli:claude":
                    return 1, "claude rate limited"
                mod.write_text("X = 2\n", encoding="utf-8")
                return 0, "updated mod.py"

            runner._invoke_executor = _fake_invoke  # type: ignore[method-assign]
            res = asyncio.run(runner.propose("update X", touched_files=["mod.py"], auto_execute_if_allowed=False))
            pid = res["proposal"]["proposal_id"]
            asyncio.run(runner.confirm(pid, wait=True))
            p = runner.get_proposal(pid)
            self.assertEqual(p["status"], "applied")
            self.assertEqual(p["executor_id"], "cli:codex")
            self.assertEqual(p["attempted_executors"], ["cli:claude", "cli:codex"])
            self.assertIn("auditing", stages)
            self.assertEqual(mod.read_text(encoding="utf-8"), "X = 2\n")

            runner2 = EvolutionRunner(project_root=root, watchdog=wd, fleet=fleet)
            self.assertIsNotNone(runner2.get_proposal(pid))

            def _bad_syntax(prop, prompt):
                mod.write_text("def broken(:\n", encoding="utf-8")
                return 0, "wrote bad syntax"

            runner2._invoke_executor = _bad_syntax  # type: ignore[method-assign]
            res2 = asyncio.run(runner2.propose("break syntax", touched_files=["mod.py"], auto_execute_if_allowed=False))
            pid2 = res2["proposal"]["proposal_id"]
            asyncio.run(runner2.confirm(pid2, wait=True))
            self.assertEqual(runner2.get_proposal(pid2)["status"], "rolled_back")
            self.assertEqual(mod.read_text(encoding="utf-8"), "X = 2\n")


if __name__ == "__main__":
    unittest.main()
