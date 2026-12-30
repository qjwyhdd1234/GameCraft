"""Shell-free, allowlisted, secret-scrubbed, project-scoped command execution sandbox."""

from __future__ import annotations

import asyncio
import codecs
import json
import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path, PureWindowsPath
from typing import Any

DEFAULT_TIMEOUT_SEC = 30.0
MAX_TIMEOUT_SEC = 120.0
MAX_OUTPUT_CHARS = 24_000
MAX_ARGS = 64
_READ_CHUNK_BYTES = 4096

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

_SECRET_ENV_RE = re.compile(
    r"(api[_-]?key|token|secret|password|passwd|credential|auth|cookie|private[_-]?key|openai_|anthropic_|gemini_|google_api|aws_secret|github_token|gh_token)",
    re.IGNORECASE,
)

_FORBIDDEN_EXECUTABLES: frozenset[str] = frozenset(
    {
        "cmd",
        "powershell",
        "pwsh",
        "sh",
        "bash",
        "zsh",
        "fish",
        "wsl",
        "rm",
        "rmdir",
        "del",
        "erase",
        "format",
        "diskpart",
        "reg",
        "regedit",
        "shutdown",
        "reboot",
        "curl",
        "wget",
        "ssh",
        "scp",
        "nc",
        "netcat",
        "sudo",
        "su",
        "chmod",
        "chown",
        "icacls",
        "taskkill",
        "kill",
        "pkill",
    }
)

ALLOWED_EXECUTABLES: frozenset[str] = frozenset(
    {
        "git",
        "python",
        "python3",
        "pytest",
        "node",
        "npm",
        "npx",
        "pnpm",
        "tsc",
        "vitest",
        "vite",
        "eslint",
        "prettier",
        "luau-analyze",
        "selene",
        "stylua",
        "rojo",
        "godot",
        "godot4",
        "cargo",
    }
)

_READONLY_GIT_SUBCOMMANDS: frozenset[str] = frozenset(
    {"status", "diff", "log", "show", "rev-parse", "branch", "ls-files", "grep"}
)
_ALLOWED_PYTHON_MODULES: frozenset[str] = frozenset({"unittest", "pytest", "py_compile", "json.tool"})
_NODE_TOOLS = {
    "tsc": "node_modules/typescript/bin/tsc",
    "vitest": "node_modules/vitest/vitest.mjs",
}
_VERSION_ARGS = (["-v"], ["--version"])
_NPM_PACKAGES = {
    "npm": ("npm",), "npx": ("npm",), "pnpm": ("pnpm",),
    "tsc": ("typescript",), "vitest": ("vitest",), "vite": ("vite",),
    "eslint": ("eslint",), "prettier": ("prettier",),
}


class SandboxPolicyError(PermissionError):
    """Raised when a requested command violates sandbox allowlist, eval ban, or read-only rules."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _normalize_exe_name(raw_exe: str) -> str:
    # Existing in-process callers pass the exact interpreter path. Never authorize a
    # different path by basename, or treat a frozen GameCraft binary as Python.
    if raw_exe == sys.executable and Path(raw_exe).is_absolute() and not getattr(sys, "frozen", False):
        return "python"
    if not re.fullmatch(r"[a-z0-9_+-]+(?:\.exe)?", raw_exe, re.I | re.ASCII):
        raise SandboxPolicyError("COMMAND_FORBIDDEN", "仅允许可执行文件名，禁止指定路径或批处理脚本。")
    return raw_exe.lower().removesuffix(".exe")


def scrub_secret_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Return a clean child environment stripped of API keys, tokens, and credentials."""
    src = base_env if base_env is not None else os.environ
    cleaned: dict[str, str] = {}
    for k, v in src.items():
        if _SECRET_ENV_RE.search(k) or k.upper() in {"NODE_OPTIONS", "NODE_PATH"}:
            continue
        cleaned[k] = v
    cleaned["PYTHONUTF8"] = "1"
    cleaned["CI"] = "1"
    return cleaned


def resolve_sandbox_cwd(project_root: Path, rel_cwd: str | None = None) -> Path:
    root_res = project_root.resolve()
    if not rel_cwd or str(rel_cwd).strip() in ("", "."):
        return root_res
    raw = str(rel_cwd).strip()
    if "\x00" in raw:
        raise SandboxPolicyError("PATH_OUT_OF_SCOPE", "工作目录包含非法字符。")
    p = Path(raw)
    if p.is_absolute():
        raise SandboxPolicyError("PATH_OUT_OF_SCOPE", f"禁止工程外绝对工作目录：{raw}")
    cand = (root_res / p).resolve()
    if not cand.is_relative_to(root_res):
        raise SandboxPolicyError("PATH_OUT_OF_SCOPE", f"工作目录越界（超出工程根目录）：{raw}")
    if not cand.is_dir():
        raise SandboxPolicyError("DIR_NOT_FOUND", f"工作目录不存在：{raw}")
    return cand


def _node_entry(argv: list[str]) -> tuple[str, list[str]]:
    """Return a fixed project entrypoint and arguments. Never use npx to fetch or select code."""
    args = argv[1:]
    if _normalize_exe_name(argv[0]) == "npx":
        if args[:1] == ["--no-install"]:
            args = args[1:]
        if args and args[0] in _NODE_TOOLS:
            return _NODE_TOOLS[args[0]], args[1:]
    elif args:
        if args[0].split("=", 1)[0] in ("-e", "--eval", "-p", "--print"):
            raise SandboxPolicyError("EVAL_FORBIDDEN", "沙箱禁止 node 内联求值。")
        entry = args[0].replace("\\", "/").removeprefix("./")
        if entry in _NODE_TOOLS.values():
            return entry, args[1:]
    raise SandboxPolicyError("COMMAND_NOT_ALLOWED", "仅允许版本查询或工程内已安装的 tsc/vitest。")


def _git_read_only(args: list[str]) -> bool:
    for arg in args:
        flag = arg.lower().split("=", 1)[0]
        if (flag in {"-c", "--git-dir", "--work-tree", "--output", "--ext-diff", "--textconv"}
                or (flag.startswith("--no-") and "--no-index".startswith(flag))):
            raise SandboxPolicyError("COMMAND_FORBIDDEN", "禁止 Git 更改目录、外部执行、重定向或越界比较。")
    sub = args[0] if args else ""
    if sub not in _READONLY_GIT_SUBCOMMANDS:
        raise SandboxPolicyError("COMMAND_NOT_ALLOWED", f"git 子命令 '{sub}' 不在只读检查白名单内。")
    if sub == "diff":
        # Git can implicitly select no-index mode for out-of-tree operands.
        for arg in args[1:]:
            path = PureWindowsPath(arg)
            if path.anchor or ".." in path.parts:
                raise SandboxPolicyError("PATH_OUT_OF_SCOPE", "git diff 只允许工程内相对路径。")
    if sub == "branch":
        return all(arg in {"-a", "-r", "-v", "-vv", "--all", "--remotes", "--list", "--show-current"}
                   for arg in args[1:])
    return True


def classify_command_policy(
    argv: list[str],
    *,
    extra_allowed_executables: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Validate the executable and arguments without consulting the filesystem."""
    if not isinstance(argv, list) or not argv:
        raise SandboxPolicyError("INVALID_ARGUMENT", "argv 必须为非空字符串数组。")
    if len(argv) > MAX_ARGS:
        raise SandboxPolicyError("INVALID_ARGUMENT", f"argv 参数个数超过上限 {MAX_ARGS}。")
    clean_argv: list[str] = []
    for i, tok in enumerate(argv):
        if not isinstance(tok, str) or "\x00" in tok or not tok.strip():
            raise SandboxPolicyError("INVALID_ARGUMENT", f"argv[{i}] 必须为非空安全字符串。")
        clean_argv.append(tok)

    raw_exe = clean_argv[0]
    exe = _normalize_exe_name(raw_exe)
    if exe in _FORBIDDEN_EXECUTABLES:
        raise SandboxPolicyError("COMMAND_FORBIDDEN", f"沙箱禁止执行 shell 或系统高危命令：{exe}")
    allowed = ALLOWED_EXECUTABLES | frozenset(_normalize_exe_name(x) for x in extra_allowed_executables)
    if exe not in allowed:
        raise SandboxPolicyError("COMMAND_NOT_ALLOWED", f"命令 '{exe}' 不在受控沙箱白名单内。")

    rest = clean_argv[1:]
    rest_lower = [a.lower() for a in rest]

    if exe in ("python", "python3"):
        if any(flag in rest_lower for flag in ("-c", "--command")) or len(rest) < 2 or rest[0] != "-m":
            raise SandboxPolicyError("EVAL_FORBIDDEN", "只允许 python -m 调用白名单模块。")
        mod = rest[1]
        if mod not in _ALLOWED_PYTHON_MODULES:
            raise SandboxPolicyError("COMMAND_NOT_ALLOWED", f"python -m 模块 '{mod}' 不在允许列表内。")
        # Keep the existing unittest contract. json.tool accepts an optional output file.
        read_only = mod == "unittest" or (mod == "json.tool" and len(rest) <= 3)
    elif exe in ("node", "npx"):
        read_only = rest in _VERSION_ARGS
        if not read_only:
            _node_entry(clean_argv)
    elif exe == "git":
        read_only = _git_read_only(rest)
    elif exe in ("npm", "pnpm"):
        read_only = rest in _VERSION_ARGS or (
            rest[:1] in (["ls"], ["outdated"])
            and all(re.fullmatch(r"--(?:depth=\d+|json|all|long|parseable|omit=dev)", arg) for arg in rest[1:])
        )
        if not read_only:
            # Package scripts run project code and may invoke a shell internally.
            # Only pass script names and literal arguments after a separator.
            args = rest
            if args[:1] in (["run"], ["run-script"]):
                args = args[1:]
            elif args[:1] != ["test"]:
                raise SandboxPolicyError("COMMAND_NOT_ALLOWED", "仅允许 npm/pnpm 查询或运行工程脚本。")
            if (not args or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.:-]*", args[0])
                    or (len(args) > 1 and args[1] != "--")
                    or any(not re.fullmatch(r"[a-zA-Z0-9_.:/@=,+-]+", arg) for arg in args[2:])):
                raise SandboxPolicyError("COMMAND_FORBIDDEN", "npm/pnpm 脚本参数不符合限制。")
    elif exe == "tsc":
        read_only = "--noemit" in rest_lower and not {"false", "--incremental", "--build", "-b"} & set(rest_lower)
    elif exe == "eslint":
        read_only = "--fix" not in rest_lower
    elif exe in ("prettier", "stylua"):
        read_only = "--check" in rest_lower and "--write" not in rest_lower
    else:
        read_only = exe in ("luau-analyze", "selene")
    return {"exe": exe, "argv": clean_argv, "readOnly": read_only}


def _package_entry(directory: Path, name: str, packages: tuple[str, ...]) -> Path | None:
    """Read a known package's bin mapping, never parse or execute the wrapper text."""
    for package in packages:
        try:
            base = (directory / "node_modules" / package).resolve(strict=True)
            manifest = (base / "package.json").resolve(strict=True)
            if not base.is_relative_to(directory) or not manifest.is_relative_to(base) or not manifest.is_file():
                continue
            data = json.loads(manifest.read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict) or data.get("name") != package:
                continue
            bins = data.get("bin")
            entry = bins.get(name) if isinstance(bins, dict) else bins
            if not isinstance(entry, str) or not entry or (isinstance(bins, str) and name != package):
                continue
            relative = PureWindowsPath(entry)
            if relative.anchor or ".." in relative.parts:
                continue
            target = (base / entry).resolve(strict=True)
            if (target.is_relative_to(base) and target.is_file()
                    and (target.suffix.lower() in {".js", ".cjs", ".mjs"} or target.name == "tsc")):
                return target
        except (OSError, ValueError, RuntimeError):
            continue
    return None


def resolve_host_tool(
    name: str,
    *,
    project_root: Path | None = None,
    override: Path | None = None,
    packages: tuple[str, ...] = (),
    extra_dirs: tuple[Path, ...] = (),
) -> list[str]:
    """Resolve an absolute host program without implicit cwd or PATHEXT searches.

    A known npm shim is only a locator for its installed package. Both the
    interpreter and entrypoint must be outside the project.
    """
    if override is not None:
        candidates = (override,)
    else:
        host_dirs = [Path(d.strip('"')) for d in os.get_exec_path() if d]
        dirs = [*extra_dirs, *host_dirs] if os.name == "nt" else [*host_dirs, *extra_dirs]
        native = name + ".exe" if os.name == "nt" else name
        names = (native, name + ".cmd") if packages else (native,)
        candidates = (d / filename for d in dirs for filename in names)
    for candidate in candidates:
        suffix = candidate.suffix.lower()
        if (not candidate.is_absolute() or suffix in {".bat", ".ps1"}
                or (project_root and candidate.is_relative_to(project_root))):
            continue
        try:
            path = candidate.resolve(strict=True)
            if not path.is_file() or path.parent == Path.cwd() or (project_root and path.is_relative_to(project_root)):
                continue
            if suffix == ".cmd" or path.suffix.lower() == ".cmd":
                if (not packages or path.suffix.lower() != ".cmd"
                        or candidate.stem.lower() != name or path.stem.lower() != name):
                    continue
                entry = _package_entry(path.parent, name, packages)
                if entry is None or (project_root and entry.is_relative_to(project_root)):
                    continue
                node = resolve_host_tool("node", project_root=project_root, extra_dirs=(path.parent,))
                return [*node, str(entry)]
            if path.suffix.lower() in {".bat", ".ps1"}:
                continue
            if os.name == "nt" and (suffix != ".exe" or path.suffix.lower() != ".exe"):
                continue
            if os.access(path, os.X_OK):
                # Keep the selected executable's path for virtual environments and symlinked CLIs.
                return [str(candidate)]
        except (OSError, RuntimeError, ValueError):
            continue
    raise FileNotFoundError(f"未找到可安全直接启动的本机工具：{name}")


def _resolve_command(policy: dict[str, Any], root: Path, cwd: Path) -> list[str]:
    exe, argv = policy["exe"], policy["argv"]
    args = argv[1:]
    if argv[0] == sys.executable and Path(argv[0]).is_absolute():
        return list(argv)
    if exe == "git" and args[0] == "diff":
        for arg in args[1:]:
            if not (cwd / arg).resolve().is_relative_to(root):
                raise SandboxPolicyError("PATH_OUT_OF_SCOPE", "git diff 只允许工程内相对路径。")
    if exe in ("npx", "node") and args not in _VERSION_ARGS:
        entry, args = _node_entry(argv)
        target = (cwd / entry).resolve()
        if not target.is_relative_to(root) or not target.match(entry):
            raise SandboxPolicyError("PATH_OUT_OF_SCOPE", "Node 工具必须位于工程内的指定安装路径。")
        if not target.is_file():
            raise SandboxPolicyError("EXECUTABLE_NOT_FOUND", "工程内未安装指定的 Node 工具。")
        exe, args = "node", [str(target), *args]
    try:
        base = resolve_host_tool(exe, project_root=root, packages=_NPM_PACKAGES.get(exe, ()))
    except FileNotFoundError as exc:
        raise SandboxPolicyError("EXECUTABLE_NOT_FOUND", str(exc)) from exc
    return [*base, *args]


class WindowsProcessJob:
    """Keep descendants addressable if the launcher exits before its pipes close."""

    def __init__(self, proc: asyncio.subprocess.Process | subprocess.Popen) -> None:
        self._job = None
        if os.name == "nt":
            try:
                self._attach(proc)
            except (AttributeError, ImportError, OSError):
                # Unavailable job API or transport. The caller still owns the child
                # and falls back to a bounded tree termination on timeout/cancel.
                pass

    def _attach(self, proc: asyncio.subprocess.Process | subprocess.Popen) -> None:
        # Use the handle owned by Popen, never reopen a potentially reused PID.
        transport = getattr(proc, "_transport", None)
        child = transport.get_extra_info("subprocess") if transport is not None else proc
        handle = getattr(child, "_handle", None)
        if not isinstance(handle, int):
            return
        import ctypes
        from ctypes.wintypes import BOOL, DWORD, HANDLE, LPCWSTR

        api = ctypes.WinDLL("kernel32")
        api.CreateJobObjectW.argtypes = (ctypes.c_void_p, LPCWSTR)
        api.CreateJobObjectW.restype = HANDLE
        api.AssignProcessToJobObject.argtypes = (HANDLE, HANDLE)
        api.AssignProcessToJobObject.restype = BOOL
        api.TerminateJobObject.argtypes = (HANDLE, DWORD)
        api.TerminateJobObject.restype = BOOL
        api.CloseHandle.argtypes = (HANDLE,)
        api.CloseHandle.restype = BOOL
        job = api.CreateJobObjectW(None, None)
        if job:
            if api.AssignProcessToJobObject(job, handle):
                self._api, self._job = api, job
            else:
                api.CloseHandle(job)  # e.g. a host which disallows nested jobs

    def close(self) -> bool:
        if self._job is None:
            return False
        job, self._job = self._job, None
        try:
            return bool(self._api.TerminateJobObject(job, 1))
        finally:
            self._api.CloseHandle(job)


def _taskkill_tree(pid: int) -> bool:
    system_root = Path(os.environ.get("SystemRoot", ""))
    if not system_root.is_absolute() or pid <= 0:
        return False
    try:
        result = subprocess.run(
            [str(system_root / "System32" / "taskkill.exe"), "/PID", str(pid), "/T", "/F"],
            shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=1.0, creationflags=_NO_WINDOW,
        )
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


async def _kill_process(proc: asyncio.subprocess.Process, job: WindowsProcessJob, *, hard: bool) -> None:
    if job.close():
        return
    if os.name == "nt":
        if proc.returncode is not None or (proc.pid and await asyncio.to_thread(_taskkill_tree, proc.pid)):
            return
    elif proc.pid:
        sig = getattr(signal, "SIGKILL", signal.SIGTERM) if hard else signal.SIGTERM
        try:
            os.killpg(proc.pid, sig)
            return
        except ProcessLookupError:
            return
        except Exception:
            pass
    try:
        if hard:
            proc.kill()
        else:
            proc.terminate()
    except ProcessLookupError:
        pass
    except Exception:
        pass


def _emit_chunk_safe(
    on_output_chunk: Callable[[str, str], None] | None,
    stream_name: str,
    chunk_text: str,
) -> None:
    if on_output_chunk is None or not chunk_text:
        return
    try:
        on_output_chunk(stream_name, chunk_text)
    except Exception:
        pass


async def _drain_stream(
    stream_name: str,
    stream: asyncio.StreamReader | None,
    collector: dict[str, Any],
    *,
    limit: int,
    on_output_chunk: Callable[[str, str], None] | None = None,
) -> None:
    if stream is None:
        return
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

    def _consume(text: str) -> None:
        if not text or collector["truncated"]:
            return
        remaining = limit - int(collector["chars"])
        if remaining <= 0:
            collector["truncated"] = True
            return
        if len(text) > remaining:
            piece = text[:remaining]
            if piece:
                collector["parts"].append(piece)
                collector["chars"] = int(collector["chars"]) + len(piece)
                _emit_chunk_safe(on_output_chunk, stream_name, piece)
            collector["truncated"] = True
            return
        collector["parts"].append(text)
        collector["chars"] = int(collector["chars"]) + len(text)
        _emit_chunk_safe(on_output_chunk, stream_name, text)

    while True:
        chunk = await stream.read(_READ_CHUNK_BYTES)
        if not chunk:
            break
        if collector["truncated"]:
            continue
        _consume(decoder.decode(chunk, final=False))

    if not collector["truncated"]:
        _consume(decoder.decode(b"", final=True))


async def run_sandboxed_command(
    *,
    project_root: Path,
    argv: list[str],
    rel_cwd: str | None = None,
    timeout_sec: float = DEFAULT_TIMEOUT_SEC,
    read_only_mode: bool = False,
    extra_allowed_executables: frozenset[str] = frozenset(),
    max_output_chars: int = MAX_OUTPUT_CHARS,
    on_output_chunk: Callable[[str, str], None] | None = None,
) -> dict[str, Any]:
    """Execute one strictly validated, shell-free command inside `project_root`."""
    policy = classify_command_policy(argv, extra_allowed_executables=extra_allowed_executables)
    if read_only_mode and not policy["readOnly"]:
        raise SandboxPolicyError(
            "READ_ONLY_DENIED",
            f"当前处于只读/非写入模式，命令 '{policy['exe']}' 属于可能修改工作区的构建命令，已拒绝执行。",
        )
    cwd = resolve_sandbox_cwd(project_root, rel_cwd)
    eff_timeout = max(1.0, min(MAX_TIMEOUT_SEC, float(timeout_sec or DEFAULT_TIMEOUT_SEC)))
    eff_limit = max(1, int(max_output_chars))

    command = _resolve_command(policy, project_root.resolve(), cwd)
    env = scrub_secret_env()
    if policy["readOnly"]:
        env.update(PYTHONDONTWRITEBYTECODE="1", GIT_OPTIONAL_LOCKS="0")

    kwargs: dict[str, Any] = {
        "cwd": str(cwd),
        "stdin": asyncio.subprocess.DEVNULL,
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
        "env": env,
    }
    if os.name == "nt" and _NO_WINDOW:
        kwargs["creationflags"] = _NO_WINDOW
    elif os.name != "nt":
        kwargs["start_new_session"] = True

    t0 = time.perf_counter()
    proc = await asyncio.create_subprocess_exec(*command, shell=False, **kwargs)
    job = WindowsProcessJob(proc)
    out_state: dict[str, Any] = {"parts": [], "chars": 0, "truncated": False}
    err_state: dict[str, Any] = {"parts": [], "chars": 0, "truncated": False}
    wait_task = asyncio.create_task(proc.wait())
    stdout_task = asyncio.create_task(
        _drain_stream("stdout", proc.stdout, out_state, limit=eff_limit, on_output_chunk=on_output_chunk)
    )
    stderr_task = asyncio.create_task(
        _drain_stream("stderr", proc.stderr, err_state, limit=eff_limit, on_output_chunk=on_output_chunk)
    )
    all_tasks = (wait_task, stdout_task, stderr_task)
    timed_out = False
    try:
        _, pending = await asyncio.wait(set(all_tasks), timeout=eff_timeout)
        if pending:
            timed_out = True
            await _kill_process(proc, job, hard=False)
            _, pending = await asyncio.wait(pending, timeout=2.0)
            if pending:
                await _kill_process(proc, job, hard=True)
                _, pending = await asyncio.wait(pending, timeout=2.0)
            if pending:
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
    except asyncio.CancelledError:
        await _kill_process(proc, job, hard=True)
        try:
            await asyncio.wait({wait_task}, timeout=1.0)
        except Exception:
            pass
        for task in all_tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*all_tasks, return_exceptions=True)
        raise
    finally:
        job.close()
        raw_transport = getattr(proc, "_transport", None)
        if raw_transport is not None:
            try:
                raw_transport.close()
            except Exception:
                pass

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    stdout_txt = "".join(out_state["parts"])
    stderr_txt = "".join(err_state["parts"])
    out_trunc = bool(out_state["truncated"])
    err_trunc = bool(err_state["truncated"])
    exit_code = int(proc.returncode) if proc.returncode is not None else -1

    return {
        "exe": policy["exe"],
        "argv": policy["argv"],
        "cwd": cwd.relative_to(project_root.resolve()).as_posix() or ".",
        "readOnly": bool(policy["readOnly"]),
        "exitCode": exit_code,
        "timedOut": timed_out,
        "durationMs": elapsed_ms,
        "stdout": stdout_txt,
        "stderr": stderr_txt,
        "truncated": bool(out_trunc or err_trunc),
    }
