"""Shell-free Godot 4 headless CLI detection, smoke verification, and hybrid MCP bridge probe."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from ..mcp_client.config import load_mcp_server_configs, sanitize_server_summary
from .project_io import lint_godot_project_static

_VERSION_RE = re.compile(r"\b(\d+)\.(\d+)(?:\.(\d+))?(?:[.\-A-Za-z0-9]*)?")
_DIAG_LINE_RE = re.compile(
    r"^\s*(?P<prefix>SCRIPT ERROR|Parse Error|USER ERROR|ERROR|WARNING):\s*(?P<msg>.*)$"
)
_RES_LOC_RE = re.compile(r"(res://[^\s:\"'()]+):(\d+)")
_WIN_ABS_RE = re.compile(r"[A-Za-z]:[\\/][^\s\"'`,;)]*")
_UNIX_ABS_RE = re.compile(
    r"(?<!\w)/(?:Users|home|private|var|tmp|opt|Volumes|mnt|root|Applications|Library)/[^\s\"'`,;)]*"
)

_MISSING_CLI_NOTE = (
    "本机未检测到 Godot 4 CLI，已完成静态工程与 res:// 断链体检；"
    "安装 Godot 4 或接入 Godot MCP 后可启用无头实机校验。"
)
_NON_GODOT4_NOTE = (
    "检测到非 Godot 4 版本 CLI，已跳过无头实机冒烟，仅完成静态工程与 res:// 断链体检；"
    "安装 Godot 4 或接入 Godot MCP 后可启用无头实机校验。"
)


def _scrub_host_paths(text: str, project_root: Path | None = None) -> str:
    out = str(text or "")
    if project_root is not None:
        try:
            root_res = Path(project_root).resolve()
            for variant in (str(project_root), str(root_res), root_res.as_posix()):
                if variant:
                    out = out.replace(variant, ".")
        except OSError:
            pass
    out = _WIN_ABS_RE.sub("<path>", out)
    out = _UNIX_ABS_RE.sub("<path>", out)
    return out


def _godot_env() -> dict[str, str]:
    # Allow only process/runtime settings, never the caller's provider credentials.
    allowed = {
        "PATH", "HOME", "USERPROFILE", "LANG", "LC_ALL", "LC_CTYPE", "TMP", "TEMP",
        "TMPDIR", "SYSTEMROOT", "WINDIR", "APPDATA", "LOCALAPPDATA", "XDG_RUNTIME_DIR",
        "GODOT_SILENCE_ROOT_WARNING", "GODOT_USER_HOME", "GODOT_PROJECT_MANAGER_CONFIG_DIR",
        "GODOT_DISABLE_LEAK_CHECKS", "GODOT_EDITOR_SETTINGS_DIR",
    }
    return {key: value for key, value in os.environ.items() if key.upper() in allowed}


def _candidate_cli_paths(explicit_path: str | None = None) -> list[str]:
    candidates: list[str] = []
    if explicit_path and str(explicit_path).strip():
        candidates.append(str(explicit_path).strip())
    env_bin = os.getenv("GODOT4_BIN")
    if env_bin and env_bin.strip():
        candidates.append(env_bin.strip())
    for name in ("godot4", "godot"):
        found = shutil.which(name)
        if found:
            candidates.append(found)

    # macOS standard app bundles
    candidates.extend(
        [
            "/Applications/Godot.app/Contents/MacOS/Godot",
            "/Applications/Godot_mono.app/Contents/MacOS/Godot",
        ]
    )

    # Windows common locations
    candidates.extend(
        [
            r"C:\Program Files\Godot\Godot.exe",
            r"C:\Program Files\Godot4\Godot.exe",
            r"C:\Program Files\Godot_mono\Godot.exe",
        ]
    )
    local_app = os.getenv("LOCALAPPDATA")
    if local_app:
        candidates.append(os.path.join(local_app, "Programs", "Godot", "Godot.exe"))
    user_profile = os.getenv("USERPROFILE")
    if user_profile:
        candidates.append(os.path.join(user_profile, "scoop", "apps", "godot", "current", "godot.exe"))

    seen: set[str] = set()
    unique: list[str] = []
    for cand in candidates:
        if cand and cand not in seen:
            seen.add(cand)
            unique.append(cand)
    return unique


def _probe_godot_binary(binary_path: str) -> dict[str, Any] | None:
    if not binary_path or not os.path.isfile(binary_path):
        return None
    if os.name != "nt" and not os.access(binary_path, os.X_OK):
        return None
    try:
        proc = subprocess.run(
            [binary_path, "--version"],
            shell=False,
            timeout=5,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_godot_env(),
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None

    output = (proc.stdout or proc.stderr or "").strip()
    if proc.returncode != 0 or not output:
        return None
    first_line = output.splitlines()[0].strip()
    m = _VERSION_RE.search(first_line)
    if not m:
        return None
    major = int(m.group(1))
    version = m.group(0)
    return {
        "installed": True,
        "path": binary_path,
        "version": version,
        "major": major,
        "isGodot4": major >= 4,
    }


def detect_godot4_cli(explicit_path: str | None = None) -> dict[str, Any]:
    """Probe for an installed Godot 4 CLI binary without using a shell.

    Returns: {"installed": bool, "path": str, "version": str | None, "major": int | None, "isGodot4": bool}
    """
    fallback_non4: dict[str, Any] | None = None
    explicit_clean = str(explicit_path).strip() if explicit_path else ""

    for idx, cand in enumerate(_candidate_cli_paths(explicit_path)):
        probed = _probe_godot_binary(cand)
        if probed is None:
            continue
        if probed["isGodot4"]:
            return probed
        # If caller explicitly asked for a specific binary, honor that probe directly.
        if explicit_clean and idx == 0:
            return probed
        if fallback_non4 is None:
            fallback_non4 = probed

    if fallback_non4 is not None:
        return fallback_non4

    return {
        "installed": False,
        "path": "",
        "version": None,
        "major": None,
        "isGodot4": False,
    }


def _parse_godot_diagnostics(output: str, project_root: Path) -> list[dict[str, Any]]:
    diagnostics: list[dict[str, Any]] = []
    lines = str(output or "").replace("\r\n", "\n").replace("\r", "\n").splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        m = _DIAG_LINE_RE.match(line)
        if not m:
            i += 1
            continue
        prefix = m.group("prefix")
        msg = m.group("msg").strip()
        severity = "warning" if prefix == "WARNING" else "error"
        kind_map = {
            "SCRIPT ERROR": "script_error",
            "Parse Error": "parse_error",
            "USER ERROR": "error",
            "ERROR": "error",
            "WARNING": "warning",
        }
        kind = kind_map.get(prefix, "error")

        file_rel: str | None = None
        line_no: int | None = None
        loc_m = _RES_LOC_RE.search(line)
        if loc_m:
            file_rel = loc_m.group(1).replace("res://", "", 1)
            line_no = int(loc_m.group(2))
        elif i + 1 < len(lines) and lines[i + 1].lstrip().startswith("at:"):
            next_line = lines[i + 1].strip()
            loc_m2 = _RES_LOC_RE.search(next_line)
            if loc_m2:
                file_rel = loc_m2.group(1).replace("res://", "", 1)
                line_no = int(loc_m2.group(2))
            i += 1

        diagnostics.append(
            {
                "severity": severity,
                "kind": kind,
                "message": _scrub_host_paths(f"{prefix}: {msg}", project_root),
                "file": file_rel,
                "line": line_no,
            }
        )
        i += 1
    return diagnostics


def _public_cli_info(cli: dict[str, Any]) -> dict[str, Any]:
    raw_path = str(cli.get("path") or "")
    return {
        "installed": bool(cli.get("installed")),
        "version": cli.get("version"),
        "major": cli.get("major"),
        "isGodot4": bool(cli.get("isGodot4")),
        "binaryName": os.path.basename(raw_path) if raw_path else "",
    }


def run_godot4_headless_check(
    project_root: Path,
    *,
    explicit_bin: str | None = None,
    timeout_sec: float = 25.0,
) -> dict[str, Any]:
    """Run static lint plus real Godot 4 headless --quit smoke test when CLI is installed."""
    root_res = Path(project_root).resolve()
    static_lint = lint_godot_project_static(root_res)
    static_ok = bool(static_lint.get("ok"))

    cli = detect_godot4_cli(explicit_path=explicit_bin)
    public_cli = _public_cli_info(cli)

    if not cli["installed"]:
        return {
            "ok": static_ok,
            "cliAvailable": False,
            "cliRan": False,
            "exitCode": None,
            "staticLint": static_lint,
            "diagnostics": [],
            "note": _MISSING_CLI_NOTE,
            "cli": public_cli,
        }

    if not cli["isGodot4"]:
        return {
            "ok": static_ok,
            "cliAvailable": False,
            "cliRan": False,
            "exitCode": None,
            "staticLint": static_lint,
            "diagnostics": [],
            "note": _NON_GODOT4_NOTE,
            "cli": public_cli,
        }

    bounded_timeout = max(1.0, min(120.0, float(timeout_sec)))
    cmd = [cli["path"], "--headless", "--path", str(root_res), "--quit"]
    try:
        proc = subprocess.run(
            cmd,
            shell=False,
            timeout=bounded_timeout,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_godot_env(),
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "cliAvailable": True,
            "cliRan": True,
            "exitCode": None,
            "staticLint": static_lint,
            "diagnostics": [
                {
                    "severity": "error",
                    "kind": "timeout",
                    "message": f"Godot 4 headless check timed out after {bounded_timeout:g}s.",
                    "file": None,
                    "line": None,
                }
            ],
            "note": "Godot 4 无头校验超时。",
            "cli": public_cli,
        }
    except OSError as exc:
        return {
            "ok": False,
            "cliAvailable": True,
            "cliRan": False,
            "exitCode": None,
            "staticLint": static_lint,
            "diagnostics": [
                {
                    "severity": "error",
                    "kind": "launch_error",
                    "message": _scrub_host_paths(str(exc), root_res),
                    "file": None,
                    "line": None,
                }
            ],
            "note": "Godot 4 CLI 启动失败。",
            "cli": public_cli,
        }

    combined = "\n".join(part for part in (proc.stdout or "", proc.stderr or "") if part)
    diagnostics = _parse_godot_diagnostics(combined, root_res)
    has_diag_errors = any(d["severity"] == "error" for d in diagnostics)
    exit_code = proc.returncode
    if exit_code and not has_diag_errors:
        message = (proc.stderr or combined).strip()[-2000:] or f"Godot exited with code {exit_code}"
        diagnostics.append({"severity": "error", "kind": "process_exit",
                            "message": _scrub_host_paths(message, root_res), "file": None, "line": None})
    ok = static_ok and exit_code == 0 and not has_diag_errors
    note = (
        "已完成静态体检与 Godot 4 无头实机冒烟校验。"
        if ok
        else "Godot 4 无头校验或静态体检发现问题，请查看 diagnostics 与 staticLint。"
    )
    return {
        "ok": ok,
        "cliAvailable": True,
        "cliRan": True,
        "exitCode": exit_code,
        "staticLint": static_lint,
        "diagnostics": diagnostics,
        "note": note,
        "cli": public_cli,
    }


def detect_godot_mcp_integration(
    data_dir: Path | None,
    project_root: Path | None,
) -> dict[str, Any]:
    """Detect externally configured MCP servers targeting Godot."""
    configs = load_mcp_server_configs(data_dir=data_dir, project_root=project_root)
    matched: list[dict[str, Any]] = []
    for cfg in configs.values():
        haystack = " ".join(
            [
                cfg.server_id,
                cfg.description,
                cfg.command,
            ]
        ).lower()
        if "godot" in haystack:
            matched.append(sanitize_server_summary(cfg))
    matched.sort(key=lambda item: str(item.get("serverId") or ""))
    return {
        "configured": bool(matched),
        "servers": matched,
    }
