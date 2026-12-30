"""W1-C2 host policy tests. Uses temporary fixtures and a Windows-only subprocess tree."""

from __future__ import annotations

import asyncio
import ctypes
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from gas.engines import forma_runner as forma, op_registry
from gas.engines.workspace_exec import runner


class CommandPolicyTests(unittest.TestCase):
    def test_command_names_are_not_paths_or_batch_files(self):
        for name in (
            "./pytest.bat", r".\pytest.exe", "dir/git", "/bin/git", r"C:\tools\node.exe",
            "C:git.exe", "git.cmd", "pytest.bat", "pytest.cmd.exe", " git",
        ):
            with self.subTest(name=name), self.assertRaises(runner.SandboxPolicyError):
                runner.classify_command_policy([name, "status"])
        for argv in (
            ["git.exe", "status", "--short"], ["git", "diff", "--stat", "--", "src/main.py"],
            ["npm", "ls", "--depth=0"], ["npx", "--version"],
            [sys.executable, "-m", "json.tool", "data.json"], ["node", "--version"],
        ):
            with self.subTest(argv=argv):
                policy = runner.classify_command_policy(argv)
                self.assertTrue(policy["readOnly"])
                self.assertEqual(policy["argv"], argv)

    def test_only_exact_local_tools_and_scoped_git_commands(self):
        for argv in (
            ["node", "--version", "script.js"], ["node", "other/typescript/bin/tsc"],
            ["node", "../node_modules/typescript/bin/tsc"], ["node", "node_modules/vitest/vitest.mjs.old"],
            ["npx"], ["npx", "--yes", "tsc"], ["npx", "other"], ["npx", "vitest@latest"],
            ["npm", "exec", "other"], ["pnpm", "dlx", "other"],
            ["npm", "run", "test", "--", "a&b"], ["npm", "test", "--", "%name%"],
            ["git", "diff", "--no-index", "a", "b"], ["git", "diff", "--no-ind", "a", "b"],
            ["git", "diff", "--", "../elsewhere", "src"], ["git", "diff", "a", r"C:\b"],
            ["git", "--work-tree=elsewhere", "status"],
        ):
            with self.subTest(argv=argv), self.assertRaises(runner.SandboxPolicyError):
                runner.classify_command_policy(argv)

    def test_script_commands_are_not_read_only(self):
        for argv in (
            ["pytest"], [sys.executable, "-m", "pytest", "-q"], ["vitest", "run"],
            ["node", "./node_modules/vitest/vitest.mjs", "run"], ["npx", "vitest", "run"],
            ["npm", "test"], ["npm", "run", "test"], ["pnpm", "run", "typecheck"],
            ["npm", "run", "lint"], ["git", "branch", "feature"],
        ):
            with self.subTest(argv=argv):
                self.assertFalse(runner.classify_command_policy(argv)["readOnly"])

    def test_job_retains_children_after_launcher_exit_and_releases_handle_once(self):
        api = Mock()
        api.CreateJobObjectW.return_value = 123
        proc = Mock(returncode=0)
        proc._transport.get_extra_info.return_value = SimpleNamespace(_handle=456)
        with patch.object(runner, "os", SimpleNamespace(name="nt")), \
                patch.object(ctypes, "WinDLL", create=True, return_value=api):
            job = runner.WindowsProcessJob(proc)
            self.assertTrue(job.close())
            self.assertFalse(job.close())
        api.AssignProcessToJobObject.assert_called_once_with(123, 456)
        api.TerminateJobObject.assert_called_once_with(123, 1)
        api.CloseHandle.assert_called_once_with(123)

    def test_tree_fallback_uses_system_program_and_bounded_wait(self):
        system = Path.cwd() / "fake-system"
        with patch.dict(os.environ, {"SystemRoot": str(system)}), \
                patch.object(runner.subprocess, "run", return_value=Mock(returncode=0)) as launch:
            self.assertTrue(runner._taskkill_tree(123))
            self.assertEqual(launch.call_args.args[0],
                             [str(system / "System32/taskkill.exe"), "/PID", "123", "/T", "/F"])
            self.assertFalse(launch.call_args.kwargs["shell"])
            self.assertLessEqual(launch.call_args.kwargs["timeout"], 2)
            launch.return_value.returncode = 1
            self.assertFalse(runner._taskkill_tree(123))


@unittest.skipUnless(os.name == "nt", "Windows Job Object lifecycle")
class WindowsProcessTreeTests(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_releases_descendant_holding_inherited_pipe(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            # The launcher exits while a short-lived child still owns the stdout pipe.
            (root / "test_child.py").write_text(
                "import subprocess, sys, unittest\n"
                "class Child(unittest.TestCase):\n"
                "    def test_child(self):\n"
                "        p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(12)'],"
                " creationflags=subprocess.CREATE_NO_WINDOW, stdout=sys.stdout, stderr=sys.stderr)\n"
                "        print(p.pid, flush=True)\n",
                encoding="utf-8",
            )
            result = await runner.run_sandboxed_command(
                project_root=root, argv=[sys.executable, "-m", "unittest", "test_child"], timeout_sec=2
            )
            self.assertTrue(result["timedOut"], result)
            pid = int(result["stdout"].strip())
            # Check the PID without sending a signal to it.
            import _winapi
            try:
                handle = _winapi.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
            except OSError as exc:
                self.assertEqual(exc.winerror, 87)  # no such process
            else:
                try:
                    self.assertEqual(_winapi.WaitForSingleObject(handle, 2000), _winapi.WAIT_OBJECT_0)
                finally:
                    _winapi.CloseHandle(handle)


class RunnerFixtures(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.project = base / "project"
        self.bin = base / "tools with spaces"
        self.project.mkdir()
        self.bin.mkdir()
        self.enterContext(patch.dict(os.environ, {"PATH": str(self.bin), "APPDATA": "",
                                                 "SCULTA_EXE": "", "FORMA_EXE": ""}))
        self.node = self.tool("node")
        self.process = Mock(stdout=None, stderr=None, returncode=0, wait=AsyncMock(return_value=0))
        self.spawn = self.enterContext(patch.object(asyncio, "create_subprocess_exec", return_value=self.process))

    def tool(self, name):
        path = self.bin / (name + (".exe" if os.name == "nt" else ""))
        path.touch()
        path.chmod(0o755)
        return path

    def package(self, name, command, entry):
        (self.bin / (command + ".cmd")).touch()
        package = self.bin / "node_modules" / name
        package.mkdir(parents=True, exist_ok=True)
        (package / "package.json").write_text(
            json.dumps({"name": name, "bin": {command: entry}}), encoding="utf-8",
        )
        return package / entry

    async def run_command(self, argv, **kwargs):
        return await runner.run_sandboxed_command(project_root=self.project, argv=argv, **kwargs)

    async def test_read_only_denial_precedes_resolution_and_launch(self):
        for argv in (["pytest"], ["npm", "run", "test"], ["npx", "vitest", "run"]):
            with self.subTest(argv=argv), self.assertRaises(runner.SandboxPolicyError) as rejected:
                await self.run_command(argv, read_only_mode=True)
            self.assertEqual(rejected.exception.code, "READ_ONLY_DENIED")
        self.spawn.assert_not_awaited()

    async def test_no_project_path_lookup_or_opaque_shim(self):
        (self.project / "git.exe").touch()
        (self.project / "git").touch(mode=0o755)
        (self.bin / "pytest.cmd").touch()
        (self.bin / "npm.cmd").touch()
        os.environ["PATH"] = os.pathsep.join((".", str(self.project), str(self.bin)))
        for argv in (["git", "status"], ["pytest"], ["npm", "run", "test"], ["npx", "tsc"]):
            with self.subTest(argv=argv), self.assertRaises(runner.SandboxPolicyError):
                await self.run_command(argv)
        self.spawn.assert_not_awaited()

    async def test_local_tool_is_pinned_to_selected_cwd_without_npx(self):
        cwd = self.project / "client"
        entry = cwd / "node_modules/typescript/bin/tsc"
        entry.parent.mkdir(parents=True)
        entry.touch()
        for argv in (["npx", "--no-install", "tsc", "--noEmit"],
                     ["node", r".\node_modules\typescript\bin\tsc", "--noEmit"]):
            with self.subTest(argv=argv):
                result = await self.run_command(argv, rel_cwd="client")
                self.assertEqual(result["argv"], argv)
                self.assertEqual(self.spawn.await_args.args, (str(self.node), str(entry), "--noEmit"))
                self.assertFalse(self.spawn.await_args.kwargs.get("shell", False))

    async def test_local_tool_cannot_resolve_outside_project(self):
        entry = self.project / "node_modules/vitest/vitest.mjs"
        entry.parent.mkdir(parents=True)
        outside = self.bin / "vitest.mjs"
        outside.touch()
        try:
            entry.symlink_to(outside)
        except OSError as exc:
            self.skipTest(f"Symlink creation unavailable: {exc}")
        for argv in (["node", "node_modules/vitest/vitest.mjs"], ["npx", "vitest"]):
            with self.subTest(argv=argv), self.assertRaises(runner.SandboxPolicyError):
                await self.run_command(argv)
        self.spawn.assert_not_awaited()

    async def test_npm_shim_is_replaced_by_node_and_cli(self):
        cli = self.package("npm", "npm", "bin/npm-cli.js")
        cli.parent.mkdir()
        cli.touch()
        await self.run_command(["npm", "run", "test"])
        self.assertEqual(self.spawn.await_args.args, (str(self.node), str(cli), "run", "test"))
        self.assertFalse(self.spawn.await_args.kwargs.get("shell", False))

    async def test_trusted_git_wins_over_project_and_read_only_disables_optional_locks(self):
        git = self.tool("git")
        (self.project / git.name).touch(mode=0o755)
        os.environ["PATH"] = os.pathsep.join((str(self.project), str(self.bin)))
        os.environ["NODE_OPTIONS"] = "fixture"
        result = await self.run_command(["git", "status", "--short"], read_only_mode=True)
        self.assertTrue(result["readOnly"])
        self.assertEqual(self.spawn.await_args.args, (str(git), "status", "--short"))
        env = self.spawn.await_args.kwargs["env"]
        self.assertEqual(env["GIT_OPTIONAL_LOCKS"], "0")
        self.assertNotIn("NODE_OPTIONS", env)

    async def test_no_launch_without_a_verified_entry_and_native_node(self):
        cli = self.package("npm", "npm", "bin/npm-cli.js")
        cli.parent.mkdir()
        with self.assertRaises(runner.SandboxPolicyError):
            await self.run_command(["npm", "test"])
        cli.touch()
        self.node.unlink()
        (self.bin / "node.cmd").touch()
        with self.assertRaises(runner.SandboxPolicyError):
            await self.run_command(["npm", "test"])
        self.spawn.assert_not_awaited()

    async def test_failed_job_assignment_uses_tree_fallback_before_parent_kill(self):
        api = Mock()
        api.CreateJobObjectW.return_value = 123
        api.AssignProcessToJobObject.return_value = False
        proc = Mock(returncode=None, pid=456)
        proc._transport.get_extra_info.return_value = SimpleNamespace(_handle=789)
        with patch.object(runner, "os", SimpleNamespace(name="nt")), \
                patch.object(ctypes, "WinDLL", create=True, return_value=api), \
                patch.object(runner, "_taskkill_tree", return_value=True) as tree:
            job = runner.WindowsProcessJob(proc)
            await runner._kill_process(proc, job, hard=True)
            tree.assert_called_once_with(456)
            proc.kill.assert_not_called()
            tree.return_value = False
            await runner._kill_process(proc, job, hard=True)
            proc.kill.assert_called_once_with()
        api.CloseHandle.assert_called_once_with(123)

    async def test_cancel_stops_job_and_propagates_cancellation(self):
        started = asyncio.Event()
        stopped = asyncio.Event()

        async def wait_for_stop():
            started.set()
            await stopped.wait()
            return -1

        self.process.wait.side_effect = wait_for_stop
        with patch.object(runner, "WindowsProcessJob") as job:
            job.return_value.close.side_effect = lambda: stopped.set() or True
            task = asyncio.create_task(self.run_command(["node", "--version"]))
            await asyncio.wait_for(started.wait(), timeout=2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(stopped.is_set())

    async def test_timeout_closes_job_even_if_only_pipes_are_pending(self):
        original_wait = asyncio.wait
        self.process.stdout = asyncio.StreamReader()
        self.process.stdout.feed_data(b"partial")

        async def expire(tasks, *, timeout):
            if timeout == 30.0:
                await asyncio.sleep(0)
                return set(), {task for task in tasks if not task.done()}
            return await original_wait(tasks, timeout=timeout)

        with patch.object(runner, "WindowsProcessJob") as job, patch.object(asyncio, "wait", expire):
            job.return_value.close.side_effect = lambda: self.process.stdout.feed_eof() or True
            result = await self.run_command(["node", "--version"])
        self.assertTrue(result["timedOut"])
        self.assertEqual(result["stdout"], "partial")
        self.assertTrue(self.process.stdout.at_eof())

    def test_sculta_and_legacy_forma_shims_use_verified_package_bin(self):
        for kind in ("sculta", "forma"):
            with self.subTest(kind=kind):
                name = kind + "-3d"
                cli = self.package(name, name, "./dist/cli.mjs")
                cli.parent.mkdir()
                cli.touch()
                with patch.dict(os.environ, {kind.upper() + "_EXE": str(self.bin / (name + ".cmd"))}):
                    self.assertEqual(forma.find_sculta_command(), ([str(self.node), str(cli)], kind))
                    self.assertEqual(forma.find_forma_command(), [str(self.node), str(cli)])

    def test_unsafe_sculta_launch_rejected_before_popen(self):
        wrapper = self.bin / "sculta.cmd"
        wrapper.touch()
        with patch.object(forma.subprocess, "Popen") as spawn:
            for override in ("./sculta.cmd", str(wrapper), str(self.project / "sculta.exe")):
                (self.project / "sculta.exe").touch(mode=0o755)
                with self.subTest(override=override), patch.dict(os.environ, {"SCULTA_EXE": override}):
                    with self.assertRaises((FileNotFoundError, PermissionError)):
                        forma.run_sculta_eval(self.project, code="fixture")
            escaped = self.package("sculta-3d", "sculta", "../outside.js")
            escaped.touch()
            with patch.dict(os.environ, {"SCULTA_EXE": str(wrapper)}):
                with self.assertRaises((FileNotFoundError, PermissionError)):
                    forma.run_sculta_eval(self.project, code="fixture")
            spawn.assert_not_called()

    def test_sculta_uses_direct_argv_for_paths_with_metacharacters(self):
        cli = self.package("sculta-3d", "sculta", "./cli.js")
        cli.touch()
        os.environ["SCULTA_EXE"] = str(self.bin / "sculta.cmd")
        source = self.project / "a & b% ^.sculta"
        source.touch()
        result = self.project / "image.png"
        result.write_bytes(b"fixture")
        proc = Mock(stdout=io.StringIO("ok"), stderr=io.StringIO(), returncode=0)
        proc.poll.return_value = 0
        with patch.object(forma.subprocess, "Popen", return_value=proc) as spawn:
            response = forma.run_sculta_eval(self.project, script_path=source.name, render_png=result.name)
        self.assertEqual(response["returncode"], 0)
        self.assertEqual(spawn.call_args.args[0][:3], [str(self.node), str(cli), "eval"])
        self.assertEqual(spawn.call_args.args[0][-1], str(source))
        self.assertFalse(spawn.call_args.kwargs.get("shell", False))

    def test_native_sculta_cancellation_cleans_tree_and_temp_file(self):
        os.environ["SCULTA_EXE"] = str(self.tool("sculta"))
        proc = Mock(stdout=io.StringIO(), stderr=io.StringIO(), returncode=None)
        proc.poll.return_value = None
        with patch.object(forma.subprocess, "Popen", return_value=proc) as spawn, \
                patch.object(op_registry, "is_current_op_cancelled", side_effect=[False, True]), \
                patch.object(op_registry, "terminate_process_tree") as stop, \
                patch.object(op_registry, "unregister_subprocess") as unregister:
            with self.assertRaises(op_registry.OperationCancelledError):
                forma.run_forma_eval(self.project, code="fixture")
        self.assertEqual(spawn.call_args.args[0][0], os.environ["SCULTA_EXE"])
        stop.assert_called_once_with(proc, timeout=2.0)
        unregister.assert_called_once_with(proc)
        self.assertFalse(Path(spawn.call_args.args[0][-1]).exists())

    def test_sculta_timeout_keeps_diagnosis_and_closes_job(self):
        os.environ["SCULTA_EXE"] = str(self.tool("sculta"))
        proc = Mock(stdout=io.StringIO("partial"), stderr=io.StringIO(), returncode=None)
        proc.poll.return_value = None
        with patch.object(forma.subprocess, "Popen", return_value=proc), \
                patch.object(forma, "WindowsProcessJob") as job, \
                patch.object(forma, "time", SimpleNamespace(monotonic=Mock(side_effect=[0, 10]))):
            result = forma.run_sculta_eval(self.project, code="fixture", timeout=5)
        job.return_value.close.assert_called_once_with()
        self.assertFalse(result["ok"])
        self.assertEqual(result["returncode"], 124)
        self.assertIn("partial", result["stdout"])
        self.assertEqual(result["diagnosis"]["errorKind"], "timeout")
