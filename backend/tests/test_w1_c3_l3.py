"""Isolated L3 authorization, worktree command and immutable path regressions."""
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from gas.engines.control_plane import ControlPlaneHub, register_control_plane_routes
from gas.engines.evolution_runner import EvolutionRunner
from gas.engines.evolution_watchdog import (
    EvolutionWatchdog, audit_actual_changes, classify_change_risk, is_immutable_path,
)
from gas.engines.local_fleet import LocalFleetManager


class TestEvolutionBoundaries(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "repo"
        self.note = self.root / "knowledge" / "note.md"
        self.note.parent.mkdir(parents=True)
        self.note.write_text("before", encoding="utf-8")
        data = Path(temp.name) / "data"
        self.watchdog = EvolutionWatchdog(self.root, data)
        self.fleet = LocalFleetManager(data)
        granted = self.fleet.update_authorization(
            authorized=True, policy="confirm_all", allowed_executors=["cli:codex", "cli:aider"],
        )
        # Discovery stays offline and deliberately retains the original grant.
        self.available = ["cli:claude", "cli:codex", "cli:aider", "api:gemini", "cli:unregistered"]
        self.fleet.discover = Mock(return_value={"availableIds": self.available, "authorization": granted})
        self.runner = EvolutionRunner(self.root, self.watchdog, self.fleet)

    async def _pending(self):
        result = await self.runner.propose("update note", ["knowledge/note.md"])
        self.assertEqual(result["status"], "pending_confirm")
        self.assertEqual(result["proposal"]["executor_id"], "cli:codex")
        return result["proposal"]["proposal_id"]

    def test_immutable_boot_files_blocked_before_snapshot_and_merge(self):
        self.assertEqual(classify_change_risk(["knowledge/note.md"])["tier"], "light")
        self.assertTrue(audit_actual_changes(["knowledge/note.md"], "light")[0])
        for rel in ("backend/gas/data_paths.py", "backend/gas/__init__.py", "backend/gas/engines/__init__.py"):
            with self.subTest(rel=rel):
                self.assertTrue(is_immutable_path("./" + rel.upper().replace("/", "\\")))
                self.assertEqual(classify_change_risk([rel])["tier"], "blocked")
                self.assertFalse(audit_actual_changes([rel], "major")[0])
                with self.assertRaises(PermissionError):
                    self.watchdog.create_snapshot("blocked", [rel], tier="major")
                status = subprocess.CompletedProcess([], 0, stdout=f" M {rel}\0".encode())
                with patch("gas.engines.evolution_runner.subprocess.run", return_value=status) as run:
                    ok, reason = self.runner._merge_worktree_changes(self.root)
                    self.assertFalse(ok)
                    self.assertIn(rel, reason)
                    run.assert_called_once()
        self.assertEqual(self.watchdog.list_logs(), [])

    async def test_confirm_requires_current_grant_even_after_reload(self):
        pid = await self._pending()
        runner = EvolutionRunner(self.root, self.watchdog, self.fleet)
        before = runner.get_proposal(pid)
        self.fleet.update_authorization(authorized=False)
        for eid in ("", "cli:aider"):
            response = await runner.confirm(pid, executor_id=eid, wait=True)
            self.assertFalse(response["ok"])
            self.assertEqual(response["status"], "needs_authorization")
        self.assertEqual(runner.get_proposal(pid), before)
        self.assertNotIn(pid, runner._tasks)
        self.assertEqual(self.watchdog.list_logs(), [])

    async def test_override_and_saved_id_must_be_supported_allowed_and_available(self):
        pid = await self._pending()
        before = self.runner.get_proposal(pid)
        for eid, allowed in (
            ("cli:claude", ["cli:codex"]),
            ("cli:gemini", ["cli:codex", "cli:gemini"]),
            ("cli:unregistered", ["cli:codex", "cli:unregistered"]),
            ("api:gemini", ["cli:codex", "api:gemini"]),
            ("", ["cli:aider"]),
        ):
            with self.subTest(eid=eid):
                self.fleet.update_authorization(allowed_executors=allowed)
                result = await self.runner.confirm(pid, executor_id=eid, wait=True)
                self.assertFalse(result["ok"])
                self.assertEqual(result["status"], "no_executor")
                self.assertEqual(self.runner.get_proposal(pid), before)
                self.assertNotIn(pid, self.runner._tasks)
        self.assertEqual(self.watchdog.list_logs(), [])

    async def test_authorized_override_can_fall_back_to_another_allowed_cli(self):
        pid = await self._pending()
        calls = []

        def execute(prop, prompt):
            calls.append(prop.executor_id)
            if prop.executor_id == "cli:aider":
                return 1, "unavailable"
            self.note.write_text("after", encoding="utf-8")
            return 0, "updated"

        with patch.object(self.runner, "_invoke_executor", side_effect=execute):
            result = await self.runner.confirm(pid, executor_id="cli:aider", wait=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(calls, ["cli:aider", "cli:codex"])
        self.assertEqual(result["proposal"]["attempted_executors"], calls)
        self.assertEqual(self.note.read_text(encoding="utf-8"), "after")

    async def test_revocation_while_queued_stops_before_snapshot(self):
        pid = await self._pending()
        with patch.object(self.runner, "_invoke_executor") as invoke:
            async with self.runner._tx_lock:
                result = await self.runner.confirm(pid)
                self.assertEqual(result["status"], "running")
                self.fleet.update_authorization(authorized=False)
                self.fleet.discover.reset_mock()
            await self.runner._tasks[pid]
            self.fleet.discover.assert_not_called()
            invoke.assert_not_called()
        self.assertEqual(self.runner.get_proposal(pid)["status"], "failed")
        self.assertEqual(self.watchdog.list_logs(), [])

    async def test_revocation_during_discovery_prevents_confirmation(self):
        pid = await self._pending()

        def discover(force=False):
            self.fleet.update_authorization(authorized=False)
            return {"availableIds": self.available}

        self.fleet.discover.side_effect = discover
        result = await self.runner.confirm(pid, wait=True)
        self.assertFalse(result["ok"])
        self.assertEqual(self.runner.get_proposal(pid)["status"], "pending_confirm")
        self.assertNotIn(pid, self.runner._tasks)

    async def test_revoked_backup_is_not_attempted(self):
        pid = await self._pending()

        def fail_first(prop, prompt):
            self.fleet.update_authorization(allowed_executors=["cli:codex"])
            return 1, "unavailable"

        with patch.object(self.runner, "_invoke_executor", side_effect=fail_first) as invoke:
            result = await self.runner.confirm(pid, wait=True)
            invoke.assert_called_once()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["proposal"]["attempted_executors"], ["cli:codex"])
        self.assertIsNone(self.watchdog.get_status()["pendingVerifySnapshotId"])

    async def test_no_candidate_never_reuses_stored_id(self):
        pid = await self._pending()
        prop = self.runner._proposals[pid]
        self.available.clear()
        with patch.object(self.runner, "_invoke_executor", return_value=(0, "unexpected")) as invoke:
            rc, _ = await self.runner._run_with_fallback(prop, "edit", prop.touched_files)
            self.assertNotEqual(rc, 0)
            invoke.assert_not_called()
        self.assertEqual(prop.attempted_executors, [])

    async def test_unknown_cli_rejected_before_executable_lookup(self):
        pid = await self._pending()
        prop = self.runner._proposals[pid]
        (self.root / ".git").mkdir()
        self.fleet.update_authorization(allowed_executors=[])
        self.assertEqual(self.runner.pick_executor_chain(cli_only=True), ["cli:claude", "cli:codex", "cli:aider"])
        prop.executor_id = "cli:unregistered"
        with patch("gas.engines.evolution_runner.shutil.which") as which, \
                patch("gas.engines.evolution_runner.subprocess.run") as run:
            self.assertNotEqual(self.runner._invoke_executor(prop, "edit")[0], 0)
            which.assert_not_called()
            run.assert_not_called()

    async def test_aider_disables_auto_commits_in_isolated_worktree(self):
        pid = await self._pending()
        prop = self.runner._proposals[pid]
        prop.executor_id = "cli:aider"
        (self.root / ".git").mkdir()
        success = subprocess.CompletedProcess([], 0, stdout="done", stderr="")
        with patch("gas.engines.evolution_runner.shutil.which", return_value="aider") as which, \
                patch("gas.engines.evolution_runner.subprocess.run", return_value=success) as run, \
                patch.object(self.runner, "_merge_worktree_changes", return_value=(True, "")) as merge:
            self.assertEqual(self.runner._invoke_executor(prop, "edit note"), (0, "done"))
        which.assert_called_once_with("aider")
        launch = run.call_args_list[1]
        self.assertEqual(launch.args[0], ["aider", "--yes", "--no-auto-commits", "--message", "edit note"])
        self.assertNotEqual(launch.kwargs["cwd"], self.root)
        merge.assert_called_once_with(launch.kwargs["cwd"])

    async def test_revocation_during_worktree_setup_prevents_cli_launch(self):
        pid = await self._pending()
        prop = self.runner._proposals[pid]
        (self.root / ".git").mkdir()

        def prepare(command, **kwargs):
            self.fleet.update_authorization(allowed_executors=["cli:aider"])
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

        with patch("gas.engines.evolution_runner.shutil.which", return_value="codex"), \
                patch("gas.engines.evolution_runner.subprocess.run", side_effect=prepare) as run:
            rc, _ = self.runner._invoke_executor(prop, "edit")
        self.assertNotEqual(rc, 0)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0][:3], ["git", "worktree", "add"])

    async def test_control_plane_rejects_malformed_grants_and_overrides(self):
        app = FastAPI()
        app.state.evolution_runner = self.runner
        register_control_plane_routes(app, ControlPlaneHub(self.watchdog, self.fleet))
        pid = await self._pending()
        grant = self.fleet.get_authorization()
        with TestClient(app) as client:
            for payload in (
                {"authorized": "false"}, {"allowedExecutors": "cli:codex"},
                {"allowedExecutors": [""]}, {"allowedExecutors": ["cli:unregistered"]},
            ):
                with self.subTest(payload=payload):
                    self.assertEqual(client.post("/api/fleet/authorize", json=payload).status_code, 400)
            self.assertEqual(self.fleet.get_authorization(), grant)
            url = f"/api/evolution/proposals/{pid}/confirm"
            self.assertEqual(client.post(url, json={"executorId": False}).status_code, 400)
            valid = client.post("/api/fleet/authorize", json={"allowedExecutors": ["cli:aider", "api:gemini"]})
            self.assertEqual(valid.status_code, 200)
            self.assertEqual(client.post(url).json()["status"], "no_executor")
        self.assertEqual(self.runner.get_proposal(pid)["status"], "pending_confirm")
        self.assertNotIn(pid, self.runner._tasks)
