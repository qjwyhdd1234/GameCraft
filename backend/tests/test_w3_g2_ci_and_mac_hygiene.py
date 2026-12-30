"""Regression tests for Wave 3 W3-G2: CI workflows, macOS packaging hygiene, transport version, and docs."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]


def _find_working_bash() -> str | None:
    """Return a real POSIX bash executable, avoiding Windows System32 WSL stub."""
    candidates: list[str] = []
    if os.name == "nt":
        git_exe = shutil.which("git")
        if git_exe:
            git_root = Path(git_exe).resolve().parent.parent
            for rel in ("bin/bash.exe", "usr/bin/bash.exe"):
                p = git_root / rel
                if p.is_file():
                    candidates.append(str(p))
        for fixed in (r"C:\Program Files\Git\bin\bash.exe", r"C:\Program Files\Git\usr\bin\bash.exe"):
            if Path(fixed).is_file():
                candidates.append(fixed)
    else:
        found = shutil.which("bash")
        if found:
            candidates.append(found)
    seen: set[str] = set()
    for cand in candidates:
        if cand in seen:
            continue
        seen.add(cand)
        try:
            probe = subprocess.run([cand, "-c", "exit 0"], text=True, capture_output=True, timeout=5)
            if probe.returncode == 0:
                return cand
        except OSError:
            continue
    return None


class TestW3G2CIAndMacHygiene(unittest.TestCase):
    def test_windows_compat_workflow_triggers_and_yaml(self) -> None:
        wf_path = REPO_ROOT / ".github" / "workflows" / "windows-compat.yml"
        data = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
        self.assertIsInstance(data, dict)
        # PyYAML 1.1 parses bare `on:` as boolean True.
        triggers = data.get("on", data.get(True))
        self.assertIsInstance(triggers, dict)
        self.assertIn("pull_request", triggers)
        self.assertIn("workflow_dispatch", triggers)
        self.assertIn("push", triggers)
        push_cfg = triggers["push"]
        self.assertIsInstance(push_cfg, dict)
        self.assertIn("main", push_cfg.get("branches", []))

    def test_build_macos_workflow_avoids_nested_venv(self) -> None:
        wf_path = REPO_ROOT / ".github" / "workflows" / "build-macos.yml"
        data = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
        self.assertIsInstance(data, dict)
        steps = data["jobs"]["build-macos-arm64"]["steps"]
        py_step = next(s for s in steps if s.get("name") == "Set up isolated Python environment")
        run_script = py_step["run"]
        self.assertIn("sys.prefix != sys.base_prefix", run_script)
        self.assertIn("GAMECRAFT_BASE_PYTHON", run_script)
        self.assertIn("GITHUB_ENV", run_script)
        bash_bin = _find_working_bash()
        if bash_bin:
            proc = subprocess.run([bash_bin, "-n"], input=run_script, text=True, capture_output=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_build_mac_app_strict_lf_and_bash_syntax(self) -> None:
        script_path = REPO_ROOT / "macos" / "build_mac_app.sh"
        raw = script_path.read_bytes()
        self.assertNotIn(b"\r", raw, "macos/build_mac_app.sh must use strict LF")
        bash_bin = _find_working_bash()
        if bash_bin:
            proc = subprocess.run([bash_bin, "-n", str(script_path)], text=True, capture_output=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)

    @unittest.skipIf(os.name == "nt", "macOS bash _resolve_base_python helper uses POSIX paths")
    def test_build_mac_app_resolves_base_python_and_avoids_nesting(self) -> None:
        script = (REPO_ROOT / "macos" / "build_mac_app.sh").read_text(encoding="utf-8")
        m = re.search(r"(_resolve_base_python\(\) \{.*?\n\})", script, flags=re.S)
        self.assertIsNotNone(m, "Missing _resolve_base_python helper in macos/build_mac_app.sh")
        fn_src = m.group(1)
        cmd = f"{fn_src}\n_resolve_base_python {json.dumps(sys.executable)}\n"
        bash_bin = _find_working_bash() or "bash"
        proc = subprocess.run([bash_bin, "-c", cmd], text=True, capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        resolved = proc.stdout.strip()
        self.assertTrue(resolved and Path(resolved).is_file(), f"Invalid resolved python: {resolved!r}")
        check = subprocess.run(
            [resolved, "-c", "import sys; print(sys.prefix == sys.base_prefix)"],
            text=True,
            capture_output=True,
        )
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertEqual(check.stdout.strip(), "True", f"Resolved python is still a venv: {resolved}")

    def test_build_mac_app_build_info_schema_matches_win_and_health(self) -> None:
        script = (REPO_ROOT / "macos" / "build_mac_app.sh").read_text(encoding="utf-8")
        m = re.search(
            r'("\$VENV_PY" -c "\nimport json, pathlib, sys.*?)\nADD_DATA_ARGS\+=\(--add-data "\$ROOT_DIR/build/build_info\.json:\."\)',
            script,
            flags=re.S,
        )
        self.assertIsNotNone(m, "Could not locate build_info.json writer snippet in macos/build_mac_app.sh")
        writer_block = m.group(1)
        if os.name == "nt":
            for key in ("'version'", "'buildSha'", "'buildDirty'", "'buildTime'", "'builtAt'", "'gitSha'", "'gitDirty'"):
                self.assertIn(key, writer_block)
            return
        expected_version = json.loads((REPO_ROOT / "version.json").read_text(encoding="utf-8"))["version"]
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            (tmp_root / "build").mkdir()
            (tmp_root / "version.json").write_text(json.dumps({"version": expected_version}), encoding="utf-8")
            env_script = (
                f"VENV_PY={json.dumps(sys.executable)}\n"
                f"ROOT_DIR={json.dumps(str(tmp_root))}\n"
                "GIT_SHA='deadbeef1234567890'\n"
                "GIT_DIRTY='1'\n"
                "BUILD_TIME='2026-12-30T11:00:00Z'\n"
                f"{writer_block}\n"
            )
            bash_bin = _find_working_bash() or "bash"
            proc = subprocess.run([bash_bin, "-c", env_script], text=True, capture_output=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads((tmp_root / "build" / "build_info.json").read_text(encoding="utf-8"))

        self.assertEqual(payload["version"], expected_version)
        self.assertEqual(payload["buildSha"], "deadbeef1234567890")
        self.assertEqual(payload["gitSha"], "deadbeef1234567890")
        self.assertIs(payload["buildDirty"], True)
        self.assertIs(payload["gitDirty"], True)
        self.assertEqual(payload["buildTime"], "2026-12-30T11:00:00Z")
        self.assertEqual(payload["builtAt"], "2026-12-30T11:00:00Z")

    def test_mcp_transport_client_info_uses_dynamic_version(self) -> None:
        from gas import __version__
        from gas.engines.mcp_client import transport

        expected_version = json.loads((REPO_ROOT / "version.json").read_text(encoding="utf-8"))["version"]
        self.assertEqual(transport.CLIENT_INFO["name"], "GameCraft")
        self.assertEqual(transport.CLIENT_INFO["version"], __version__)
        self.assertEqual(__version__, expected_version)
        src = (REPO_ROOT / "backend" / "gas" / "engines" / "mcp_client" / "transport.py").read_text(encoding="utf-8")
        self.assertNotIn(f'"{expected_version}"', src)
        self.assertIn("from ... import __version__", src)

    def test_docs_and_issue_templates_have_current_version_and_security_posture(self) -> None:
        expected_version = json.loads((REPO_ROOT / "version.json").read_text(encoding="utf-8"))["version"]
        tag = f"v{expected_version}"
        targets = [
            REPO_ROOT / "README.md",
            REPO_ROOT / "README.en.md",
            REPO_ROOT / "SECURITY.md",
            REPO_ROOT / ".github" / "ISSUE_TEMPLATE" / "bug_report.yml",
            REPO_ROOT / ".github" / "ISSUE_TEMPLATE" / "config.yml",
        ]
        for path in targets:
            text = path.read_text(encoding="utf-8")
            self.assertIn(tag, text, f"{path.name} missing current version {tag}")
            self.assertNotIn("v0.10.3", text, f"{path.name} still references stale v0.10.3")

        sec_text = (REPO_ROOT / "SECURITY.md").read_text(encoding="utf-8")
        self.assertIn("127.0.0.1", sec_text)
        self.assertIn("SHA-256", sec_text)
        self.assertIn("fail-closed", sec_text.lower())

    def test_gitignore_covers_build_and_packaging_artifacts(self) -> None:
        lines = {
            line.strip()
            for line in (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        }
        for pat in (".venv-mac/", "build/", "dist/", "*.spec", "release-assets/", "*.dmg", "tmp_*", ".ruff_cache/"):
            self.assertIn(pat, lines, f"Missing {pat} in .gitignore")

    def test_mac_launcher_and_bundle_policy_hygiene(self) -> None:
        launcher = REPO_ROOT / "macos" / "启动单窗一体版_Mac.command"
        self.assertNotIn(b"\r", launcher.read_bytes())
        text = launcher.read_text(encoding="utf-8")
        self.assertIn('if [ -d "$SCRIPT_DIR/electron" ]; then', text)
        self.assertIn('ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"', text)
        bash_bin = _find_working_bash()
        if bash_bin:
            proc = subprocess.run([bash_bin, "-n", str(launcher)], text=True, capture_output=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)

        pack_src = (REPO_ROOT / "macos" / "pack_mac_bundle.py").read_text(encoding="utf-8")
        self.assertIn("evolution/agent_runtime_policy.json", pack_src)


if __name__ == "__main__":
    unittest.main()
