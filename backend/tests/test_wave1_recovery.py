"""Wave 1 audit regression tests: P0-01~04, P1-01/02/03/19."""
from __future__ import annotations

import ast
import asyncio
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from backend.gas.bootstrap_recovery import run_bootstrap_recovery
from backend.gas.engines.evolution_runner import EvolutionRunner
from backend.gas.engines.evolution_watchdog import EvolutionWatchdog


class _StubFleet:
    def __init__(self, ids: list[str]) -> None:
        self._ids = ids

    def discover(self, force: bool = False):
        return {"availableIds": list(self._ids), "authorization": {"allowedExecutors": list(self._ids)}}

    def get_authorization(self):
        return {"authorized": True, "autoApplyLight": False, "allowedExecutors": list(self._ids)}


class TestWave1Recovery(unittest.TestCase):
    def test_bootstrap_and_watchdog_count_each_launch_once(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root, data = Path(folder) / "repo", Path(folder) / "data"
            root.mkdir()
            target = root / "module.py"
            target.write_text("initial")
            watchdog = EvolutionWatchdog(root, data)
            snapshot = watchdog.create_snapshot("update", ["module.py"])
            target.write_text("candidate")
            watchdog.mark_healthy(snapshot["snapshot_id"])
            for count in range(2, 5):
                self.assertEqual(run_bootstrap_recovery(data)["action"], "noop")
                watchdog = EvolutionWatchdog(root, data)
                watchdog.check_and_recover_on_startup()
                self.assertEqual(watchdog.get_status()["bootCount"], count)
                self.assertEqual(target.read_text(), "candidate")
                watchdog.mark_boot_healthy()
            self.assertEqual(run_bootstrap_recovery(data)["action"], "noop")
            self.assertEqual(run_bootstrap_recovery(data)["action"], "noop")
            self.assertEqual(target.read_text(), "candidate")
            self.assertEqual(run_bootstrap_recovery(data)["action"], "rolled_back")
            restarted = EvolutionWatchdog(root, data)
            self.assertEqual(restarted.get_status()["bootCount"], 7)
            self.assertEqual(restarted.list_logs()[0]["status"], "rolled_back")
            self.assertEqual(target.read_text(), "initial")

    def test_restore_only_owned_versions_in_both_recovery_paths(self) -> None:
        for bootstrap in (False, True):
            with self.subTest(bootstrap=bootstrap), tempfile.TemporaryDirectory() as folder:
                root, data = Path(folder) / "repo", Path(folder) / "data"
                root.mkdir()
                files = ["edited", "added", "deleted", "untouched", "owned"]
                for name in files:
                    if name != "added":
                        (root / name).write_text("original")
                watchdog = EvolutionWatchdog(root, data)
                snapshot = watchdog.create_snapshot("merged", files, managed=True)["snapshot_id"]
                for name in ("edited", "added", "owned"):
                    (root / name).write_text("candidate")
                (root / "deleted").unlink()
                watchdog.record_post_change_files(snapshot, [])
                for name in ("edited", "added", "deleted", "untouched"):
                    (root / name).write_text("user")
                report = run_bootstrap_recovery(data) if bootstrap else watchdog.rollback(snapshot)["report"]
                self.assertEqual(report["status"], "partial_rollback")
                self.assertFalse(report["rolledBack"])
                for name in ("edited", "added", "deleted", "untouched"):
                    self.assertEqual((root / name).read_text(), "user")
                self.assertEqual((root / "owned").read_text(), "original")

    def test_interrupted_write_never_claims_an_unconfirmed_version(self) -> None:
        for content in ("initial", "candidate", "user edit"):
            with self.subTest(content=content), tempfile.TemporaryDirectory() as folder:
                root, data = Path(folder) / "repo", Path(folder) / "data"
                root.mkdir()
                target = root / "module.py"
                target.write_text("initial")
                watchdog = EvolutionWatchdog(root, data)
                snapshot = watchdog.create_snapshot("update", ["module.py"], managed=True)["snapshot_id"]
                watchdog.begin_write(snapshot, "module.py")
                target.write_text(content)
                report = run_bootstrap_recovery(data)
                self.assertEqual(report["rolledBack"], content == "initial")
                self.assertEqual(report["conflicts"], [] if content == "initial" else ["module.py"])
                self.assertEqual(target.read_text(), content)

    def test_verification_and_undo_preserve_later_edits(self) -> None:
        for case in ("during", "after", "timeout"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as folder:
                root, data = Path(folder) / "repo", Path(folder) / "data"
                root.mkdir()
                target = root / "module.py"
                target.write_text("initial")
                watchdog = EvolutionWatchdog(root, data)
                runner = EvolutionRunner(root, watchdog, _StubFleet(["cli:codex"]))
                def execute(proposal, prompt):
                    target.write_text("candidate")
                    if case == "timeout":
                        (watchdog.snapshots_dir / proposal.snapshot_id / "files/module.py").unlink()
                    return 0, "updated"
                def verify(files):
                    if case == "timeout":
                        raise TimeoutError("test timeout")
                    if case == "during":
                        target.write_text("user")
                    return case == "after", "verification"
                runner._invoke_executor = execute
                runner._verify_changes = verify
                proposal = asyncio.run(runner.propose("edit", ["module.py"]))["proposal"]
                result = asyncio.run(runner.confirm(proposal["proposal_id"], wait=True))
                if case == "after":
                    self.assertTrue(result["ok"])
                    target.write_text("user")
                    self.assertFalse(asyncio.run(runner.undo_last())["ok"])
                self.assertEqual(target.read_text(), "candidate" if case == "timeout" else "user")
                self.assertEqual(runner.get_proposal(proposal["proposal_id"])["status"], "recovery_failed")
                self.assertFalse(watchdog.get_status()["lastRecoveryReport"]["rolledBack"])

    def test_publication_keeps_factory_and_requires_matching_heartbeat(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root, data = Path(folder) / "repo", Path(folder) / "data"
            dist, factory = root / "frontend/dist", Path(folder) / "factory"
            dist.mkdir(parents=True)
            factory.mkdir()
            (factory / "index.html").write_text("factory")
            (dist / "index.html").write_text("<head></head>candidate")
            watchdog = EvolutionWatchdog(root, data)
            runner = EvolutionRunner(root, watchdog, _StubFleet([]), runtime_dist_dir=factory)
            snapshot = watchdog.create_snapshot("UI", ["frontend/src/App.tsx"])["snapshot_id"]
            self.assertTrue(runner._sync_frontend_dist())
            self.assertIn(snapshot, (watchdog.get_active_frontend_dist() / "index.html").read_text())
            self.assertFalse(watchdog.confirm_frontend("stale", {})["ok"])
            self.assertEqual(watchdog.mark_healthy()["pendingVerifySnapshotId"], snapshot)
            self.assertEqual(watchdog.confirm_frontend(snapshot, {})["activeSnapshotId"], snapshot)
            self.assertTrue(watchdog.rollback(snapshot)["ok"])
            self.assertIsNone(watchdog.get_active_frontend_dist())
            self.assertEqual((factory / "index.html").read_text(), "factory")

    def test_unrelated_error_cannot_revert_an_accepted_or_different_version(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "repo"
            root.mkdir()
            target = root / "module.py"
            target.write_text("initial")
            watchdog = EvolutionWatchdog(root, Path(folder) / "data")
            runner = EvolutionRunner(root, watchdog, _StubFleet([]))
            accepted = watchdog.create_snapshot("accepted", ["module.py"])["snapshot_id"]
            target.write_text("accepted")
            watchdog.mark_healthy(accepted)
            for identifier in ("", accepted):
                self.assertFalse(asyncio.run(runner.report_fatal_error("late", "", identifier))["rolledBack"])
            pending = watchdog.create_snapshot("candidate", ["module.py"])["snapshot_id"]
            target.write_text("candidate")
            watchdog.record_post_change_files(pending, [])
            self.assertFalse(asyncio.run(runner.report_fatal_error("late", "", accepted))["rolledBack"])
            self.assertEqual(target.read_text(), "candidate")
            self.assertTrue(asyncio.run(runner.report_fatal_error("failed", "", pending))["rolledBack"])
            self.assertEqual(target.read_text(), "accepted")

    def test_three_publications_keep_their_own_rollback_targets(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "repo"
            dist = root / "frontend/dist"
            dist.mkdir(parents=True)
            watchdog = EvolutionWatchdog(root, Path(folder) / "data")
            snapshots = []
            for number in range(3):
                snapshot = watchdog.create_snapshot("UI", ["frontend/src/App.tsx"])["snapshot_id"]
                snapshots.append(snapshot)
                (dist / "index.html").write_text(f"<head></head>version{number}")
                self.assertTrue(watchdog.publish_frontend_dist(dist)["ok"])
                watchdog.confirm_frontend(snapshot, {})
            for number in (2, 1, 0):
                self.assertEqual(watchdog.get_status()["activeSnapshotId"], snapshots[number])
                self.assertIn(f"version{number}", (watchdog.get_active_frontend_dist() / "index.html").read_text())
                self.assertTrue(watchdog.rollback(snapshots[number])["ok"])
            self.assertIsNone(watchdog.get_active_frontend_dist())
            self.assertIsNone(watchdog.get_status()["activeSnapshotId"])

    def test_p0_01_concurrent_user_edits_preserved_on_failure(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, data = Path(td) / "repo", Path(td) / "data"
            root.mkdir()
            for cmd in (["git", "init"], ["git", "config", "user.email", "t@t.com"], ["git", "config", "user.name", "t"]):
                subprocess.run(cmd, cwd=root, check=True, capture_output=True)
            (root / "a.py").write_text("x = 1\n", encoding="utf-8")
            (root / "notes.txt").write_text("old\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=root, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=root, check=True, capture_output=True)

            wd = EvolutionWatchdog(root, data, base_version="0.10.1")
            runner = EvolutionRunner(root, wd, _StubFleet(["cli:codex"]))

            def _fail(prop, prompt):
                (root / "a.py").write_text("x = 999\n", encoding="utf-8")
                (root / "notes.txt").write_text("user edited\n", encoding="utf-8")
                (root / "draft.txt").write_text("user draft\n", encoding="utf-8")
                return 1, "fail"

            runner._invoke_executor = _fail  # type: ignore[method-assign]
            p = asyncio.run(runner.propose(request="edit a.py", title="edit a", touched_files=["a.py"]))
            res = asyncio.run(runner.confirm(p["proposal"]["proposal_id"], wait=True))
            self.assertEqual(res["status"], "failed")
            self.assertEqual((root / "a.py").read_text(encoding="utf-8"), "x = 999\n")
            self.assertIsNone(wd.get_status()["pendingVerifySnapshotId"])
            self.assertEqual((root / "notes.txt").read_text(encoding="utf-8"), "user edited\n")
            self.assertEqual((root / "draft.txt").read_text(encoding="utf-8"), "user draft\n")

    def test_p0_02_complete_snapshot_and_missing_backup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, data = Path(td) / "repo", Path(td) / "data"
            root.mkdir()
            (root / "a.py").write_text("v = 1\n", encoding="utf-8")
            wd = EvolutionWatchdog(root, data, base_version="0.10.1")
            snap = wd.create_snapshot("add new", ["a.py"], tier="major")
            (root / "a.py").write_text("v = 2\n", encoding="utf-8")
            (root / "new.py").write_text("n = 1\n", encoding="utf-8")
            wd.record_post_change_files(snap["snapshot_id"], ["new.py"])
            rb = wd.rollback(snap["snapshot_id"], reason="undo")
            self.assertTrue(rb["rolledBack"])
            self.assertEqual((root / "a.py").read_text(encoding="utf-8"), "v = 1\n")
            self.assertFalse((root / "new.py").exists())

            snap2 = wd.create_snapshot("missing bk", ["a.py"], tier="major")
            (root / "a.py").write_text("v = 3\n", encoding="utf-8")
            (wd.snapshots_dir / snap2["snapshot_id"] / "files" / "a.py").unlink()
            rb2 = wd.rollback(snap2["snapshot_id"], reason="missing")
            self.assertFalse(rb2["rolledBack"])
            self.assertEqual(rb2["status"], "recovery_failed")
            self.assertIn("a.py", rb2["report"]["missingBackups"])
            self.assertEqual(wd._state.get("pendingVerifySnapshotId"), snap2["snapshot_id"])

    def test_p0_03_corrupt_manifest_safe_boot_and_bootstrap_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, data = Path(td) / "repo", Path(td) / "data"
            root.mkdir()
            (root / "a.py").write_text("ok = 1\n", encoding="utf-8")
            wd1 = EvolutionWatchdog(root, data, base_version="0.10.1")
            snap = wd1.create_snapshot("broken manifest", ["a.py"], tier="major")
            (wd1.snapshots_dir / snap["snapshot_id"] / "manifest.json").unlink()
            wd2 = EvolutionWatchdog(root, data, base_version="0.10.1")
            rep = wd2._state.get("lastRecoveryReport") or {}
            self.assertEqual(rep.get("status"), "recovery_failed")
            self.assertFalse(rep.get("rolledBack"))

            snap_ok = wd2.create_snapshot("valid pending", ["a.py"], tier="major")
            (root / "a.py").write_text("broken = True\n", encoding="utf-8")
            wd2.record_post_change_files(snap_ok["snapshot_id"], [])
            br = run_bootstrap_recovery(app_data_dir=data, project_root=root)
            self.assertTrue(br["ok"])
            self.assertEqual(br["action"], "rolled_back")
            self.assertEqual((root / "a.py").read_text(encoding="utf-8"), "ok = 1\n")

    def test_p0_04_frontend_ab_slot_rollback_and_missing_node_modules(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, data = Path(td) / "repo", Path(td) / "data"
            (root / "frontend" / "src").mkdir(parents=True)
            (root / "frontend" / "dist").mkdir(parents=True)
            (root / "frontend" / "src" / "App.tsx").write_text("v1", encoding="utf-8")
            (root / "frontend" / "dist" / "index.html").write_text("<h1>v1</h1>", encoding="utf-8")
            wd = EvolutionWatchdog(root, data, base_version="0.10.1")
            p1 = wd.publish_frontend_dist(root / "frontend" / "dist")
            self.assertTrue(p1["ok"])
            snap = wd.create_snapshot("fe update", ["frontend/src/App.tsx"], tier="major")
            (root / "frontend" / "dist" / "index.html").write_text("<h1>v2 broken</h1>", encoding="utf-8")
            p2 = wd.publish_frontend_dist(root / "frontend" / "dist")
            self.assertNotEqual(p1["slot"], p2["slot"])
            wd.rollback(snap["snapshot_id"], reason="boot fail", auto=True)
            active_dist = wd.get_active_frontend_dist()
            self.assertIsNotNone(active_dist)
            self.assertIn("v1", (active_dist / "index.html").read_text(encoding="utf-8"))

            runner = EvolutionRunner(root, wd, _StubFleet(["cli:codex"]))
            ok, msg = runner._verify_changes(["frontend/src/App.tsx"])
            self.assertFalse(ok)
            self.assertIn("node_modules", msg)

    def test_p1_02_03_19_frozen_python_executor_filter_and_spec(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, data = Path(td) / "repo", Path(td) / "data"
            root.mkdir()
            wd = EvolutionWatchdog(root, data, base_version="0.10.1")
            runner = EvolutionRunner(root, wd, _StubFleet(["local:ollama"]))
            self.assertEqual(runner.pick_executor(require_edit=True), "")

            with mock.patch.object(sys, "frozen", True, create=True), mock.patch.object(sys, "executable", "C:/Fake/GameCraft.exe"):
                py = runner._resolve_python_executable()
                self.assertNotEqual(py, "C:/Fake/GameCraft.exe")

        repo = Path(__file__).resolve().parents[2]
        script = (repo / "macos/build_mac_app.sh").read_text(encoding="utf-8")
        self.assertTrue((repo / "gamecraft_entry.py").is_file())
        self.assertIn('"$ROOT_DIR/gamecraft_entry.py"', script)
        self.assertIn('--paths "$ROOT_DIR/backend"', script)
        self.assertIn('"$ROOT_DIR/frontend/dist:frontend/dist"', script)
        if sys.platform == "darwin":
            subprocess.run(["bash", "-n", str(repo / "macos/build_mac_app.sh")], check=True)
        spec = repo / "GameCraft.spec"
        if spec.is_file():
            spec_src = spec.read_text(encoding="utf-8")
            ast.parse(spec_src)
            if sys.platform == "win32":
                self.assertIn("SPECPATH", spec_src)
            self.assertNotIn("E:/wb/game-agent-studio", spec_src)


    def test_recheck_p0_01_02_and_p1_01_03(self) -> None:
        import asyncio
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            for case in ("same-file-conflict", "extra-tracked", "new-user-note", "new-dir", "failed-restore"):
                root = base / case
                root.mkdir()
                def git(*a, _r=root): subprocess.run(["git", *a], cwd=_r, check=True, capture_output=True)
                git("init"); git("config", "user.email", "t@l"); git("config", "user.name", "T"); git("config", "core.autocrlf", "false")
                for f in ("a.py", "b.py"): (root / f).write_text("x=1\n", encoding="utf-8")
                git("add", "."); git("commit", "-m", "seed")
                wd = EvolutionWatchdog(root, base / f"{case}-d", base_version="0.10.1")
                r = EvolutionRunner(root, wd, _StubFleet(["cli:codex"]))
                def _run(prop, prompt, _c=case, _r=root, _w=wd, _rn=r, _g=git):
                    wt = base / f"{_c}-wt"
                    _g("worktree", "add", "--detach", str(wt), "HEAD")
                    (wt / "a.py").write_text("x=2\n", encoding="utf-8")
                    if _c == "same-file-conflict": (_r / "a.py").write_text("x=42\n", encoding="utf-8")
                    if _c == "extra-tracked": (wt / "b.py").write_text("x=3\n", encoding="utf-8")
                    if _c == "new-user-note": (_r / "draft.txt").write_text("note", encoding="utf-8")
                    if _c == "new-dir": (wt / "lib").mkdir(); (wt / "lib/test.py").write_text("x=4\n", encoding="utf-8")
                    ok, msg = _rn._merge_worktree_changes(wt)
                    if _c == "failed-restore": (_w.snapshots_dir / prop.snapshot_id / "files" / "a.py").unlink()
                    return (0 if ok else 1), str((ok, msg))
                r._invoke_executor = _run
                if case != "new-dir": r._verify_changes = lambda f: (False, "fail")
                pr = asyncio.run(r.propose(request="a", title="a", touched_files=["a.py"]))
                res = asyncio.run(r.confirm(pr["proposal"]["proposal_id"], wait=True))
                if case == "same-file-conflict":
                    self.assertEqual((res["status"], (root / "a.py").read_text().strip()), ("failed", "x=42"))
                elif case == "extra-tracked":
                    self.assertEqual((res["status"], (root / "b.py").read_text().strip()), ("rolled_back", "x=1"))
                elif case == "new-user-note":
                    self.assertEqual((res["status"], (root / "draft.txt").read_text().strip()), ("rolled_back", "note"))
                elif case == "new-dir":
                    self.assertEqual((res["status"], (root / "lib/test.py").read_text().strip()), ("applied", "x=4"))
                elif case == "failed-restore":
                    self.assertEqual(res["status"], "recovery_failed")

    def test_recheck_p1_01_builtin_slot_and_p1_02_cold_boot_counter(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            root, data = base / "repo", base / "data"
            root.mkdir()
            (root / "a.py").write_text("x=1\n", encoding="utf-8")
            wd = EvolutionWatchdog(root, data, base_version="0.10.1")
            d = base / "dist1"; d.mkdir(); (d / "index.html").write_text("v1", encoding="utf-8")
            s = wd.create_snapshot("fe1", ["frontend/src/App.tsx"])
            wd.publish_frontend_dist(d)
            self.assertTrue(wd.rollback(s["snapshot_id"]).get("ok"))
            self.assertIsNone(wd.get_active_frontend_slot())

            s2 = wd.create_snapshot("patch", ["a.py"])
            (root / "a.py").write_text("x=2\n", encoding="utf-8")
            wd.mark_healthy(s2["snapshot_id"])
            acts = [run_bootstrap_recovery(app_data_dir=data)["action"] for _ in range(3)]
            self.assertEqual(acts, ["noop", "noop", "rolled_back"])
            self.assertEqual((root / "a.py").read_text(encoding="utf-8").strip(), "x=1")

if __name__ == "__main__":
    unittest.main()
