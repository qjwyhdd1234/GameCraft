"""Shell-free, allowlisted, secret-scrubbed, project-scoped command execution sandbox."""

from __future__ import annotations

import asyncio
import codecs
import os
import re
import shutil
import signal
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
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
_ALLOWED_NPM_READONLY: frozenset[str] = frozenset({"test", "ls", "outdated"})


class SandboxPolicyError(PermissionError):
    """Raised when a requested command violates sandbox allowlist, eval ban, or read-only rules."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _normalize_exe_name(raw_exe: str) -> str:
    base = Path(str(raw_exe or "").strip()).name.lower()
    for suf in (".exe", ".cmd", ".bat"):
        if base.endswith(suf):
            base = base[: -len(suf)]
    return base


def scrub_secret_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Return a clean child environment stripped of API keys, tokens, and credentials."""
    src = base_env if base_env is not None else os.environ
    cleaned: dict[str, str] = {}
    for k, v in src.items():
        if _SECRET_ENV_RE.search(k):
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


def classify_command_policy(
    argv: list[str],
    *,
    extra_allowed_executables: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Validate `argv` against allowlist & anti-eval rules, returning `{exe, readOnly, reason}`."""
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

    # Block inline code evaluation flags on python / node to preserve deterministic dev-tool boundary
    if exe in ("python", "python3"):
        if any(flag in rest_lower for flag in ("-c", "--command")) or not (len(rest) >= 2 and rest[0] == "-m"):
            raise SandboxPolicyError(
                "EVAL_FORBIDDEN",
                f"沙箱仅允许 `{exe} -m <unittest|pytest|py_compile|json.tool> ...`，禁止内联 `-c` 或任意脚本执行。",
            )
        mod = rest[1].strip()
        if mod not in _ALLOWED_PYTHON_MODULES:
            raise SandboxPolicyError("COMMAND_NOT_ALLOWED", f"python -m 模块 '{mod}' 不在允许列表内。")
        return {"exe": exe, "argv": clean_argv, "readOnly": mod in ("unittest", "pytest", "json.tool")}

    if exe == "node":
        if any(flag in rest_lower for flag in ("-e", "--eval", "-p", "--print")):
            raise SandboxPolicyError("EVAL_FORBIDDEN", "沙箱禁止 `node -e/-p` 内联求值。")
        if rest and rest[0] in ("-v", "--version"):
            return {"exe": exe, "argv": clean_argv, "readOnly": True}
        # Allow running project-local node_modules tool binaries (e.g. ./node_modules/typescript/bin/tsc)
        if rest and ("typescript/bin/tsc" in rest[0].replace("\\", "/") or "vitest/vitest.mjs" in rest[0].replace("\\", "/")):
            is_ro = "--noemit" in rest_lower or "run" in rest_lower
            return {"exe": exe, "argv": clean_argv, "readOnly": is_ro}
        raise SandboxPolicyError("COMMAND_NOT_ALLOWED", "沙箱仅允许通过 node 调用 --version 或工程内 tsc/vitest。")

    if exe == "git":
        # Find subcommand skipping global safe flags like -C? Reject -C to prevent escaping cwd!
        if "-c" in rest_lower or "--git-dir" in rest_lower or "--work-tree" in rest_lower:
            raise SandboxPolicyError("COMMAND_FORBIDDEN", "沙箱禁止 git -C / --git-dir / --work-tree 覆盖目录。")
        sub = rest_lower[0] if rest_lower else ""
        if sub in _READONLY_GIT_SUBCOMMANDS:
            if sub == "branch" and any(f in rest_lower[1:] for f in ("-d", "-D", "-m", "-M", "-f")):
                return {"exe": exe, "argv": clean_argv, "readOnly": False}
            return {"exe": exe, "argv": clean_argv, "readOnly": True}
        raise SandboxPolicyError("COMMAND_NOT_ALLOWED", f"git 子命令 '{sub}' 不在只读检查白名单内。")

    if exe in ("pytest", "luau-analyze", "selene"):
        return {"exe": exe, "argv": clean_argv, "readOnly": True}

    if exe == "tsc":
        return {"exe": exe, "argv": clean_argv, "readOnly": "--noemit" in rest_lower}

    if exe == "vitest":
        return {"exe": exe, "argv": clean_argv, "readOnly": True}

    if exe == "eslint":
        return {"exe": exe, "argv": clean_argv, "readOnly": "--fix" not in rest_lower}

    if exe in ("prettier", "stylua"):
        return {"exe": exe, "argv": clean_argv, "readOnly": "--check" in rest_lower}

    if exe in ("npm", "pnpm"):
        sub = rest_lower[0] if rest_lower else ""
        if sub in _ALLOWED_NPM_READONLY:
            return {"exe": exe, "argv": clean_argv, "readOnly": True}
        if sub == "run" and len(rest_lower) >= 2 and rest_lower[1] in ("typecheck", "lint", "test", "test:ui"):
            return {"exe": exe, "argv": clean_argv, "readOnly": True}
        return {"exe": exe, "argv": clean_argv, "readOnly": False}

    return {"exe": exe, "argv": clean_argv, "readOnly": False}


def _truncate_text(raw: bytes, limit: int = MAX_OUTPUT_CHARS) -> tuple[str, bool]:
    txt = raw.decode("utf-8", errors="replace")
    if len(txt) > limit:
        return txt[:limit], True
    return txt, False


def _kill_process(proc: asyncio.subprocess.Process, *, hard: bool) -> None:
    """Terminate or kill a subprocess (and its process group on POSIX when available)."""
    if os.name != "nt" and proc.pid:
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

    # Resolve executable safely (keep exact explicit path if it's sys.executable or exists, else PATH lookup)
    exe_token = policy["argv"][0]
    if Path(exe_token).is_file():
        resolved_exe = exe_token
    else:
        found = shutil.which(exe_token)
        if not found:
            raise SandboxPolicyError("EXECUTABLE_NOT_FOUND", f"未在本机找到可执行文件：{exe_token}")
        resolved_exe = found

    kwargs: dict[str, Any] = {
        "cwd": str(cwd),
        "stdin": asyncio.subprocess.DEVNULL,
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
        "env": scrub_secret_env(),
    }
    if os.name == "nt" and _NO_WINDOW:
        kwargs["creationflags"] = _NO_WINDOW
    elif os.name != "nt":
        kwargs["start_new_session"] = True

    t0 = time.perf_counter()
    proc = await asyncio.create_subprocess_exec(resolved_exe, *policy["argv"][1:], **kwargs)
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
            _kill_process(proc, hard=False)
            _, pending = await asyncio.wait(pending, timeout=2.0)
            if pending:
                _kill_process(proc, hard=True)
                _, pending = await asyncio.wait(pending, timeout=2.0)
            if pending:
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
    except asyncio.CancelledError:
        _kill_process(proc, hard=True)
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
