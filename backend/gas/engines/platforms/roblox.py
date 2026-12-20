"""Roblox platform QA adapter:
1. Offline Luau static gate (selene + luau-lsp + stylua discovery, 1-click installer,
   and fast built-in zero-dep Luau syntax/security checker).
2. Anti-cheat Remote security audit (static OnServerEvent/OnServerInvoke inspection
   + live Roblox Studio Playtest hostile-payload fuzzer).
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any
import uuid

from ...config import APP_DATA_DIR, SNAPSHOTS_DIR
from ..op_registry import (
    OperationCancelledError,
    is_current_op_cancelled,
    raise_if_cancelled,
    register_subprocess,
    unregister_subprocess,
)
from ..proxy import create_async_http_client
from ..spatial_studio import _parse_console_diagnostics, _studio_has_client
from ..updater import _safe_extract_zip
from . import BasePlatformAdapter, render_multi_device_ui_sheet

TOOLS_DIR = APP_DATA_DIR / "tools"

_LUAU_SKIP_DIRS = frozenset(
    {
        ".git",
        ".tmp",
        "node_modules",
        "dist",
        "build",
        "assets",
        "Packages",
        "DevPackages",
        "ServerPackages",
        "__pycache__",
    }
)

_TOOL_RELEASES: dict[str, dict[str, Any]] = {
    "selene": {
        "repo": "Kampfkarren/selene",
        "win_patterns": ("windows", "win64", "x86_64-pc-windows"),
        "mac_arm_patterns": ("macos", "darwin", "aarch64-apple-darwin"),
        "mac_x64_patterns": ("macos", "darwin", "x86_64-apple-darwin"),
        "linux_patterns": ("linux", "x86_64-unknown-linux"),
    },
    "stylua": {
        "repo": "JohnnyMorganz/StyLua",
        "win_patterns": ("win64", "windows-x86_64", "windows"),
        "mac_arm_patterns": ("macos-aarch64", "macos-arm64", "macos-universal", "macos"),
        "mac_x64_patterns": ("macos-x86_64", "macos-universal", "macos"),
        "linux_patterns": ("linux-x86_64", "linux"),
    },
    "luau-lsp": {
        "repo": "JohnnyMorganz/luau-lsp",
        "win_patterns": ("win64", "windows"),
        "mac_arm_patterns": ("macos", "darwin"),
        "mac_x64_patterns": ("macos", "darwin"),
        "linux_patterns": ("linux",),
    },
}


# ---------------------------------------------------------------------------
# Tool Discovery & 1-Click Proxy-Aware Installer
# ---------------------------------------------------------------------------


def _tool_exe_name(name: str) -> str:
    return f"{name}.exe" if os.name == "nt" else name


def discover_luau_tools() -> dict[str, str | None]:
    """Locate selene, stylua, and luau-lsp across local tool dirs, GeminiBridge, Rokit, and PATH."""
    home = Path.home()
    search_dirs: list[Path] = [
        TOOLS_DIR,
        TOOLS_DIR / "bin",
        home / ".rokit" / "bin",
        home / ".aftman" / "bin",
        home / ".foreman" / "bin",
        home / ".cargo" / "bin",
    ]
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA") or ""
        if local_app:
            search_dirs.append(Path(local_app) / "GeminiBridge" / "install" / "bin")
            search_dirs.append(Path(local_app) / "Genex" / "tools")
    else:
        search_dirs.extend([Path("/opt/homebrew/bin"), Path("/usr/local/bin")])

    found: dict[str, str | None] = {}
    for name in ("selene", "luau-lsp", "stylua"):
        exe_name = _tool_exe_name(name)
        hit: str | None = None
        for d in search_dirs:
            cand = d / exe_name
            if cand.is_file():
                hit = str(cand)
                break
        if not hit:
            w = shutil.which(name) or shutil.which(exe_name)
            if w and Path(w).is_file():
                hit = w
        found[name] = hit
    return found


def _pick_release_asset(assets: list[dict[str, Any]], tool_name: str) -> dict[str, Any] | None:
    meta = _TOOL_RELEASES.get(tool_name) or {}
    arch = platform.machine().lower()
    if sys.platform == "win32":
        pats = meta.get("win_patterns") or ("win64", "windows")
    elif sys.platform == "darwin":
        pats = (
            meta.get("mac_arm_patterns")
            if ("arm" in arch or "aarch64" in arch)
            else meta.get("mac_x64_patterns")
        ) or ("macos",)
    else:
        pats = meta.get("linux_patterns") or ("linux",)

    zip_assets = [a for a in assets if str(a.get("name") or "").lower().endswith(".zip")]
    for pat in pats:
        for a in zip_assets:
            n = str(a.get("name") or "").lower()
            if pat in n and "musl" not in n:
                return a
    for pat in pats:
        for a in zip_assets:
            if pat in str(a.get("name") or "").lower():
                return a
    return None


async def install_luau_tools(tools: list[str] | None = None) -> dict[str, Any]:
    """Download missing Roblox Luau CLI checkers into APP_DATA_DIR/tools via configured proxy."""
    TOOLS_DIR.mkdir(parents=True, exist_ok=True)
    current = discover_luau_tools()
    wanted = [t for t in (tools or ["selene", "luau-lsp", "stylua"]) if t in _TOOL_RELEASES]
    to_install = [t for t in wanted if not current.get(t)]
    if not to_install:
        return {
            "ok": True,
            "platform": "roblox",
            "installed": [],
            "failed": [],
            "tools": current,
            "summary": "所有 Luau 离线检查工具均已就绪，无需重复安装。",
        }

    installed: list[str] = []
    failed: list[dict[str, str]] = []
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "DreamcraftStudio/1.0"}

    async with create_async_http_client(timeout=60.0) as client:
        for name in to_install:
            repo = _TOOL_RELEASES[name]["repo"]
            try:
                r = await client.get(f"https://api.github.com/repos/{repo}/releases/latest", headers=headers)
                r.raise_for_status()
                rel = r.json()
                asset = _pick_release_asset(rel.get("assets") or [], name)
                if not asset or not asset.get("browser_download_url"):
                    failed.append({"tool": name, "error": "未匹配到当前系统的安装包"})
                    continue

                dl_url = str(asset["browser_download_url"])
                with tempfile.TemporaryDirectory(prefix=f"gas_tool_{name}_") as td:
                    td_path = Path(td)
                    zip_path = td_path / f"{name}.zip"
                    async with client.stream("GET", dl_url, headers=headers) as resp:
                        resp.raise_for_status()
                        with open(zip_path, "wb") as fp:
                            async for chunk in resp.aiter_bytes(65536):
                                raise_if_cancelled()
                                fp.write(chunk)
                    extract_dir = td_path / "extracted"
                    extract_dir.mkdir(parents=True, exist_ok=True)
                    _safe_extract_zip(zip_path, extract_dir)

                    exe_target_name = _tool_exe_name(name)
                    found_bin: Path | None = None
                    for cand in extract_dir.rglob("*"):
                        if cand.is_file() and cand.name.lower() == exe_target_name.lower():
                            found_bin = cand
                            break
                    if not found_bin:
                        failed.append({"tool": name, "error": f"压缩包内未找到 {exe_target_name}"})
                        continue

                    dst = TOOLS_DIR / exe_target_name
                    shutil.copy2(found_bin, dst)
                    if os.name != "nt":
                        os.chmod(dst, 0o755)
                    installed.append(name)
            except Exception as exc:
                failed.append({"tool": name, "error": str(exc)[:200]})

    refreshed = discover_luau_tools()
    ok = len(failed) == 0 or len(installed) > 0
    parts = []
    if installed:
        parts.append(f"已安装：{', '.join(installed)}")
    if failed:
        parts.append("失败：" + "; ".join(f"{f['tool']}({f['error']})" for f in failed))
    return {
        "ok": ok,
        "platform": "roblox",
        "installed": installed,
        "failed": failed,
        "tools": refreshed,
        "summary": "；".join(parts) or "安装流程已完成。",
    }


# ---------------------------------------------------------------------------
# Fast Built-in Zero-Dependency Luau Static Pre-Checker
# ---------------------------------------------------------------------------


def _strip_luau_comments_and_strings(src: str) -> str:
    """Replace Luau comments & string literals with spaces while preserving line numbers."""
    out: list[str] = []
    i = 0
    n = len(src)
    while i < n:
        ch = src[i]
        # Line or block comment: -- or --[=[ ... ]=]
        if ch == "-" and i + 1 < n and src[i + 1] == "-":
            j = i + 2
            if j < n and src[j] == "[":
                k = j + 1
                while k < n and src[k] == "=":
                    k += 1
                if k < n and src[k] == "[":
                    eq = "=" * (k - j - 1)
                    close_tok = f"]{eq}]"
                    end_idx = src.find(close_tok, k + 1)
                    if end_idx == -1:
                        end_idx = n
                    else:
                        end_idx += len(close_tok)
                    for c in src[i:end_idx]:
                        out.append("\n" if c == "\n" else " ")
                    i = end_idx
                    continue
            # Single-line comment
            nl = src.find("\n", j)
            if nl == -1:
                out.append(" " * (n - i))
                break
            out.append(" " * (nl - i))
            out.append("\n")
            i = nl + 1
            continue

        # Long bracket string: [=[ ... ]=]
        if ch == "[":
            k = i + 1
            while k < n and src[k] == "=":
                k += 1
            if k < n and src[k] == "[":
                eq = "=" * (k - i - 1)
                close_tok = f"]{eq}]"
                end_idx = src.find(close_tok, k + 1)
                if end_idx == -1:
                    end_idx = n
                else:
                    end_idx += len(close_tok)
                for c in src[i:end_idx]:
                    out.append("\n" if c == "\n" else " ")
                i = end_idx
                continue

        # Quoted string or interpolated string `...`
        if ch in ('"', "'", "`"):
            quote = ch
            out.append(" ")
            i += 1
            while i < n:
                c = src[i]
                if c == "\\" and i + 1 < n:
                    out.append(" ")
                    out.append("\n" if src[i + 1] == "\n" else " ")
                    i += 2
                    continue
                if c == "\n":
                    out.append("\n")
                    i += 1
                    if quote != "`":
                        break
                    continue
                out.append(" ")
                i += 1
                if c == quote:
                    break
            continue

        out.append(ch)
        i += 1
    return "".join(out)


def _builtin_luau_lint(path: Path, rel_path: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    try:
        raw = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError as exc:
        return [{"tool": "builtin", "file": rel_path, "line": 1, "code": "read_error", "message": str(exc)}], []

    cleaned = _strip_luau_comments_and_strings(raw)

    # 1. Bracket balance (), [], {}
    bracket_stack: list[tuple[str, int]] = []
    pairs = {")": "(", "]": "[", "}": "{"}
    line_no = 1
    for ch in cleaned:
        if ch == "\n":
            line_no += 1
            continue
        if ch in "([{":
            bracket_stack.append((ch, line_no))
        elif ch in ")]}":
            if not bracket_stack or bracket_stack[-1][0] != pairs[ch]:
                errors.append(
                    {
                        "tool": "builtin",
                        "file": rel_path,
                        "line": line_no,
                        "code": "unmatched_bracket",
                        "message": f"语法错误：发现多余或不匹配的闭合括号 `{ch}`。",
                    }
                )
                break
            bracket_stack.pop()
    if bracket_stack and not errors:
        op, op_line = bracket_stack[-1]
        errors.append(
            {
                "tool": "builtin",
                "file": rel_path,
                "line": op_line,
                "code": "unclosed_bracket",
                "message": f"语法错误：第 {op_line} 行的 `{op}` 未闭合。",
            }
        )

    # 2. Block balance (function/if/for/while/do/repeat vs end/until), skipping inline if-then-else expressions
    # Strategy: count block-openers carefully (handle `if cond then expr else expr` ternary expressions in Luau!).
    token_re = re.compile(r"\b(?:function|if|then|else|elseif|for|while|do|repeat|until|end)\b|\(|\)|\{|\}|\[|\]|=|,|;")
    block_stack: list[tuple[str, int]] = []
    lines = cleaned.splitlines()
    for idx_l, line in enumerate(lines, start=1):
        # Detect inline Luau if-expression heuristic: `= if ... then ... else ...` or `(if ... then ... else ...)` or `return if ...`
        stripped_l = line.strip()
        # Mask Luau type annotations like `export type Foo = ...` or `:: (a: number) -> ()`
        if re.match(r"^(?:export\s+)?type\s+\w+", stripped_l):
            continue
        toks = list(token_re.finditer(line))
        # Track previous non-space char before `if` to identify expression `if`
        for ti, m in enumerate(toks):
            tok = m.group(0)
            if tok == "if":
                prefix = line[: m.start()].rstrip()
                prev_word_m = re.search(r"(\w+|[^\s])$", prefix)
                prev_tok = prev_word_m.group(1) if prev_word_m else ""
                is_expr_if = prev_tok in ("=", "(", ",", "{", "[", "return", "and", "or", "not", "+", "-", "*", "/", "..")
                if is_expr_if:
                    continue
                block_stack.append(("if", idx_l))
            elif tok == "function":
                # Skip Luau function type syntax like `() -> ()` (doesn't use `function` keyword anyway)
                block_stack.append(("function", idx_l))
            elif tok == "do":
                # `for ... do` and `while ... do` share a single block opened by `do`
                block_stack.append(("do", idx_l))
            elif tok == "repeat":
                block_stack.append(("repeat", idx_l))
            elif tok == "until":
                if block_stack and block_stack[-1][0] == "repeat":
                    block_stack.pop()
                else:
                    errors.append(
                        {
                            "tool": "builtin",
                            "file": rel_path,
                            "line": idx_l,
                            "code": "unexpected_until",
                            "message": "语法错误：出现未配对的 `until`。",
                        }
                    )
                    break
            elif tok == "end":
                if block_stack and block_stack[-1][0] in ("if", "function", "do"):
                    block_stack.pop()
                else:
                    errors.append(
                        {
                            "tool": "builtin",
                            "file": rel_path,
                            "line": idx_l,
                            "code": "unexpected_end",
                            "message": "语法错误：出现多余的 `end`。",
                        }
                    )
                    break

    if block_stack and not any(e["code"] in ("unexpected_end", "unexpected_until") for e in errors):
        kind, open_line = block_stack[-1]
        errors.append(
            {
                "tool": "builtin",
                "file": rel_path,
                "line": open_line,
                "code": "unclosed_block",
                "message": f"语法错误：第 {open_line} 行的 `{kind}` 代码块缺少配对闭合（`{'until' if kind == 'repeat' else 'end'}`）。",
            }
        )

    # 3. Dangerous backdoor / deopt patterns & deprecated globals
    for idx_l, line in enumerate(lines, start=1):
        if re.search(r"\b(?:loadstring|getfenv|setfenv)\s*\(", line):
            errors.append(
                {
                    "tool": "builtin",
                    "file": rel_path,
                    "line": idx_l,
                    "code": "dangerous_dynamic_exec",
                    "message": "安全阻断：禁止使用 `loadstring`/`getfenv`/`setfenv`（破坏 Luau 优化且存在后门风险）。",
                }
            )
        if re.search(r"\brequire\s*\(\s*\d{5,}\s*\)", line):
            warnings.append(
                {
                    "tool": "builtin",
                    "file": rel_path,
                    "line": idx_l,
                    "code": "numeric_require_id",
                    "message": "安全警告：检测到外部数字资产 ID `require(id)`，请确认来源可信。",
                }
            )
        if re.search(r"(?<![.\w:])(?:wait|spawn|delay)\s*\(", line):
            warnings.append(
                {
                    "tool": "builtin",
                    "file": rel_path,
                    "line": idx_l,
                    "code": "deprecated_global_task",
                    "message": "建议替换已废弃的全局 `wait/spawn/delay` 为 `task.wait/task.spawn/task.delay`。",
                }
            )

    # 4. ModuleScript missing top-level return warning
    low_name = path.name.lower()
    is_entry_script = ".server." in low_name or ".client." in low_name
    if not is_entry_script and cleaned.strip():
        if not re.search(r"\breturn\b", cleaned):
            warnings.append(
                {
                    "tool": "builtin",
                    "file": rel_path,
                    "line": max(1, len(lines)),
                    "code": "module_missing_return",
                    "message": "ModuleScript 未检测到 `return` 语句，Roblox `require()` 时会报 Module code did not return exactly one value。",
                }
            )

    return errors, warnings


# ---------------------------------------------------------------------------
# External Tool Runners (selene, luau-lsp, stylua)
# ---------------------------------------------------------------------------


def _run_subprocess_sync(cmd: list[str], cwd: Path, timeout: float = 25.0) -> tuple[int, str, str]:
    raise_if_cancelled()
    kwargs: dict[str, Any] = {
        "cwd": str(cwd),
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(cmd, **kwargs)
    register_subprocess(proc)
    try:
        import time
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if is_current_op_cancelled() or remaining <= 0:
                from ..op_registry import terminate_process_tree
                terminate_process_tree(proc, timeout=3.0)
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(cmd, timeout)
                raise OperationCancelledError("操作已手动停止")
            # A linter can fill both pipes before it exits. Drain while waiting
            # and retain the cancellation polling interval.
            try:
                out, err = proc.communicate(timeout=min(remaining, 0.08))
                return proc.returncode or 0, out or "", err or ""
            except subprocess.TimeoutExpired:
                continue
    finally:
        for pipe in (proc.stdout, proc.stderr):
            if pipe:
                pipe.close()
        unregister_subprocess(proc)


def _run_selene_sync(exe: str, project_root: Path, files: list[Path]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    rel_files = [f.relative_to(project_root).as_posix() for f in files]
    if not rel_files:
        return errors, warnings

    has_cfg = (project_root / "selene.toml").is_file()
    tmp_cfg: Path | None = None
    try:
        cmd = [exe, "--display-style", "json"]
        if not has_cfg:
            fd, tmp_name = tempfile.mkstemp(prefix="gas_selene_", suffix=".toml")
            os.close(fd)
            tmp_cfg = Path(tmp_name)
            tmp_cfg.write_text('std = "roblox"\n', encoding="utf-8")
            cmd.extend(["--config", str(tmp_cfg)])
        cmd.extend(rel_files)
        _, stdout, _ = _run_subprocess_sync(cmd, project_root, timeout=30.0)
        for line in stdout.splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if obj.get("type") != "Diagnostic":
                continue
            sev = str(obj.get("severity") or "Warning").lower()
            code = str(obj.get("code") or "selene")
            msg = str(obj.get("message") or "").strip()
            pl = obj.get("primary_label") or {}
            fname = str(pl.get("filename") or "").replace("\\", "/")
            span = pl.get("span") or {}
            line_num = int(span.get("start_line") or 0) + 1
            item = {
                "tool": "selene",
                "file": fname,
                "line": line_num,
                "code": code,
                "message": msg,
            }
            if sev == "error":
                errors.append(item)
            else:
                warnings.append(item)
    except Exception:
        pass
    finally:
        if tmp_cfg and tmp_cfg.exists():
            try:
                tmp_cfg.unlink()
            except OSError:
                pass
    return errors, warnings


def _run_luau_lsp_sync(exe: str, project_root: Path, files: list[Path]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    rel_files = [f.relative_to(project_root).as_posix() for f in files]
    if not rel_files:
        return errors, warnings
    try:
        cmd = [exe, "analyze"]
        sourcemap = project_root / "sourcemap.json"
        if sourcemap.is_file():
            cmd.append("--sourcemap=sourcemap.json")
        cmd.extend(rel_files)
        _, stdout, stderr = _run_subprocess_sync(cmd, project_root, timeout=30.0)
        combined = "\n".join([stdout, stderr])
        pat = re.compile(r"^(.+?)\((\d+),(\d+)\):\s*(TypeError|SyntaxError|Error|Warning)\s*:\s*(.+)$")
        for ln in combined.splitlines():
            m = pat.match(ln.strip())
            if not m:
                continue
            fname = m.group(1).replace("\\", "/")
            line_num = int(m.group(2))
            sev = m.group(4)
            msg = m.group(5).strip()
            item = {
                "tool": "luau-lsp",
                "file": fname,
                "line": line_num,
                "code": sev.lower(),
                "message": msg,
            }
            if "error" in sev.lower():
                errors.append(item)
            else:
                warnings.append(item)
    except Exception:
        pass
    return errors, warnings


def _run_stylua_sync(exe: str, project_root: Path, files: list[Path]) -> list[dict[str, Any]]:
    warnings: list[dict[str, Any]] = []
    rel_files = [f.relative_to(project_root).as_posix() for f in files]
    if not rel_files:
        return warnings
    try:
        rc, stdout, _ = _run_subprocess_sync([exe, "--check", *rel_files], project_root, timeout=20.0)
        if rc != 0:
            diff_files = sorted(set(re.findall(r"Diff in (.+?):", stdout)))
            for f in diff_files[:15]:
                warnings.append(
                    {
                        "tool": "stylua",
                        "file": f.replace("\\", "/"),
                        "line": 1,
                        "code": "formatting",
                        "message": "代码格式与 StyLua 规范存在差异（不影响运行）。",
                    }
                )
    except Exception:
        pass
    return warnings


def _collect_luau_files(
    project_root: Path,
    *,
    all_files: bool = False,
    changed_files: list[str] | None = None,
    limit: int = 160,
) -> list[Path]:
    root_res = project_root.resolve()
    if changed_files and not all_files:
        picked: list[Path] = []
        seen: set[str] = set()
        for raw in changed_files:
            clean = str(raw or "").strip().replace("\\", "/").lstrip("/")
            if not clean.lower().endswith((".luau", ".lua")):
                continue
            cand = (project_root / clean).resolve()
            if cand != root_res and root_res not in cand.parents:
                continue
            if cand.is_file() and str(cand).lower() not in seen:
                seen.add(str(cand).lower())
                picked.append(cand)
        if picked:
            return picked[:limit]

    scan_root = (project_root / "src") if (project_root / "src").is_dir() else project_root
    out: list[Path] = []
    for p in sorted(scan_root.rglob("*")):
        if len(out) >= limit:
            break
        if not p.is_file() or p.suffix.lower() not in (".luau", ".lua"):
            continue
        if any(part in _LUAU_SKIP_DIRS for part in p.relative_to(project_root).parts):
            continue
        out.append(p)
    return out


async def check_luau_scripts(
    project_root: Path,
    *,
    all_files: bool = False,
    changed_files: list[str] | None = None,
) -> dict[str, Any]:
    """Run offline Luau static gate (builtin + discovered selene / luau-lsp / stylua)."""
    project_root = Path(project_root).resolve()
    tools = discover_luau_tools()
    files = _collect_luau_files(project_root, all_files=all_files, changed_files=changed_files)
    missing = [k for k, v in tools.items() if not v]

    if not files:
        return {
            "ok": True,
            "passed": True,
            "platform": "roblox",
            "toolsUsed": ["builtin"],
            "availableTools": {k: bool(v) for k, v in tools.items()},
            "missingTools": missing,
            "checkedCount": 0,
            "errors": [],
            "warnings": [],
            "summary": "项目内暂未找到 `.luau` / `.lua` 脚本文件。",
            "fixPrompt": "",
        }

    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    tools_used = ["builtin"]

    def _run_all_sync() -> None:
        for f in files:
            raise_if_cancelled()
            rel = f.relative_to(project_root).as_posix()
            e, w = _builtin_luau_lint(f, rel)
            errors.extend(e)
            warnings.extend(w)

        if tools.get("selene"):
            raise_if_cancelled()
            tools_used.append("selene")
            e, w = _run_selene_sync(tools["selene"], project_root, files)
            errors.extend(e)
            warnings.extend(w)

        if tools.get("luau-lsp"):
            raise_if_cancelled()
            tools_used.append("luau-lsp")
            e, w = _run_luau_lsp_sync(tools["luau-lsp"], project_root, files)
            errors.extend(e)
            warnings.extend(w)

        if tools.get("stylua"):
            raise_if_cancelled()
            tools_used.append("stylua")
            warnings.extend(_run_stylua_sync(tools["stylua"], project_root, files))

    await asyncio.to_thread(_run_all_sync)

    # Deduplicate (file, line, code, message)
    def _dedupe(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        seen: set[tuple[str, int, str, str]] = set()
        out: list[dict[str, Any]] = []
        for it in items:
            key = (str(it.get("file", "")), int(it.get("line", 0)), str(it.get("code", "")), str(it.get("message", "")))
            if key in seen:
                continue
            seen.add(key)
            out.append(it)
        return out

    errors = _dedupe(errors)
    warnings = _dedupe(warnings)
    passed = len(errors) == 0

    summary = (
        f"Luau 离线静态门禁（{'+'.join(tools_used)}）：检查 {len(files)} 个脚本 · "
        + ("全部通过" if passed else f"阻断 {len(errors)} 处错误")
        + (f" · {len(warnings)} 条警告" if warnings else "")
    )

    fix_prompt = ""
    if errors or warnings:
        lines = []
        for e in errors[:15]:
            lines.append(f"- [ERROR][{e['tool']}] `{e['file']}:{e['line']}` ({e['code']}): {e['message']}")
        if not errors:
            for w in warnings[:10]:
                lines.append(f"- [WARN][{w['tool']}] `{w['file']}:{w['line']}` ({w['code']}): {w['message']}")
        fix_prompt = (
            "请修复以下 Luau 离线静态检查问题，修复后调用 `qa_check_scripts` 复验直至 0 Error：\n"
            + "\n".join(lines)
        )

    return {
        "ok": True,
        "passed": passed,
        "platform": "roblox",
        "toolsUsed": tools_used,
        "availableTools": {k: bool(v) for k, v in tools.items()},
        "missingTools": missing,
        "checkedCount": len(files),
        "errorCount": len(errors),
        "warningCount": len(warnings),
        "errors": errors[:80],
        "warnings": warnings[:80],
        "summary": summary,
        "fixPrompt": fix_prompt,
    }


# ---------------------------------------------------------------------------
# Anti-Cheat Remote Security Audit (Static + Live Studio Playtest Fuzzer)
# ---------------------------------------------------------------------------


def _extract_gas_json(raw: Any) -> dict[str, Any] | None:
    """Robustly extract @@GAS_JSON@@...@@END_GAS_JSON@@ or dict payload from StudioBridge.execute_luau."""
    candidates: list[str] = []
    if isinstance(raw, dict):
        if "ok" in raw or "remotes" in raw or "snapshot" in raw or "fuzzed" in raw:
            return raw
        for k in ("result", "output", "return_value"):
            val = raw.get(k)
            if isinstance(val, dict):
                return val
            if isinstance(val, str):
                candidates.append(val)
    elif isinstance(raw, str):
        candidates.append(raw)

    for text in candidates:
        m = re.search(r"@@GAS_JSON@@(.*)@@END_GAS_JSON@@", text, flags=re.DOTALL)
        if m:
            try:
                parsed = json.loads(m.group(1).strip())
                if isinstance(parsed, dict):
                    return parsed
            except ValueError:
                pass
        s = text.strip()
        if s.startswith("{") and s.endswith("}"):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, dict):
                    return parsed
            except ValueError:
                pass
    return None


def _static_security_audit(project_root: Path) -> list[dict[str, Any]]:
    """Static source audit of Roblox server RemoteEvent/RemoteFunction handlers."""
    files = _collect_luau_files(project_root, all_files=True, limit=200)
    findings: list[dict[str, Any]] = []

    handler_re = re.compile(
        r"([\w.\[\]\"']+)\s*\.\s*(OnServerEvent|OnServerInvoke)\s*(?::Connect\s*\(\s*function\s*\(([^)]*)\)|=\s*function\s*\(([^)]*)\))"
    )
    val_re = re.compile(r"\b(?:typeof|type|assert|tonumber|tostring|math\.clamp|IsA|validate|sanitize)\b", re.I)
    rate_re = re.compile(r"\b(?:os\.clock|tick|time|cooldown|debounce|ratelimit|last[A-Z]\w*|throttle)\b", re.I)
    mut_re = re.compile(
        r"\b(?:leaderstats|Coins|Cash|Money|Gold|Gems|Points|Currency|Score|Exp|XP|Health|TakeDamage|Give|AddItem|Purchase|Buy|Sell|Equip|Grant)\b",
        re.I,
    )
    nan_guard_re = re.compile(r"(?:~=|\bmath\.clamp\b|\bmath\.floor\b|\bmath\.abs\b|>\s*0|<=\s*\d+|\bisfinite\b)", re.I)

    for f in files:
        rel = f.relative_to(project_root).as_posix()
        low = rel.lower()
        # Focus on server or shared files that bind OnServerEvent / OnServerInvoke
        if ".client." in low:
            continue
        try:
            raw = f.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue

        lines = raw.splitlines()
        # Backdoor dynamic execution check
        for idx_l, ln in enumerate(lines, start=1):
            if re.search(r"\b(?:loadstring|getfenv|setfenv)\s*\(", ln):
                findings.append(
                    {
                        "source": "static",
                        "severity": "critical",
                        "code": "server_dynamic_code_exec",
                        "file": rel,
                        "line": idx_l,
                        "target": rel,
                        "message": "服务端代码包含 `loadstring`/`getfenv`/`setfenv`，极易被注入后门。",
                        "hint": "立即删除动态代码执行调用，改为显式白名单表分派。",
                    }
                )

        if "OnServerEvent" not in raw and "OnServerInvoke" not in raw:
            continue

        for m in handler_re.finditer(raw):
            remote_expr = m.group(1).strip()
            event_kind = m.group(2)
            params_raw = (m.group(3) if m.group(3) is not None else m.group(4)) or ""
            params = [p.strip().split(":")[0].strip() for p in params_raw.split(",") if p.strip()]
            line_no = raw[: m.start()].count("\n") + 1
            body_snippet = "\n".join(lines[line_no - 1 : min(len(lines), line_no + 45)])

            extra_params = [p for p in params[1:] if p and p != "_"]
            has_type_check = bool(val_re.search(body_snippet))
            has_rate_limit = bool(rate_re.search(body_snippet))
            mutates_economy = bool(mut_re.search(body_snippet))

            if extra_params and not has_type_check:
                findings.append(
                    {
                        "source": "static",
                        "severity": "high",
                        "code": "unvalidated_remote_args",
                        "file": rel,
                        "line": line_no,
                        "target": f"{remote_expr}.{event_kind}",
                        "message": f"Remote `{remote_expr}.{event_kind}` 接收客户端参数 ({', '.join(extra_params[:4])})，但缺少 `typeof()` 类型校验。",
                        "hint": "永远不要信任客户端传参：在服务端处理器开头强制校验 `typeof(arg)`、长度上限与合法值域。",
                    }
                )

            if mutates_economy and extra_params and not nan_guard_re.search(body_snippet):
                findings.append(
                    {
                        "source": "static",
                        "severity": "high",
                        "code": "unbounded_economy_mutation",
                        "file": rel,
                        "line": line_no,
                        "target": f"{remote_expr}.{event_kind}",
                        "message": f"Remote `{remote_expr}.{event_kind}` 涉及数值/经济/血量修改，但缺少负数/NaN/上限边界校验。",
                        "hint": "校验 `typeof(n) == 'number' and n == n and n > 0 and n < math.huge`，最好由服务端查表决定金额而非接收客户端数额。",
                    }
                )

            if mutates_economy and not has_rate_limit:
                findings.append(
                    {
                        "source": "static",
                        "severity": "medium",
                        "code": "missing_remote_ratelimit",
                        "file": rel,
                        "line": line_no,
                        "target": f"{remote_expr}.{event_kind}",
                        "message": f"Remote `{remote_expr}.{event_kind}` 涉及核心状态修改，但未检测到 `os.clock()` 冷却/限频保护。",
                        "hint": "按 `player.UserId` 记录上次调用时间并限频，防止外挂每秒百次刷包。",
                    }
                )

    return findings


_SERVER_SNAPSHOT_LUAU = r"""
local HttpService = game:GetService("HttpService")
local Players = game:GetService("Players")
local ReplicatedStorage = game:GetService("ReplicatedStorage")

local maxRemotes = __MAX_REMOTES__

local function isInternal(inst)
    local full = inst:GetFullName()
    if string.find(full, "DefaultChatSystemChatEvents", 1, true) then return true end
    if string.find(full, "RobloxReplicatedStorage", 1, true) then return true end
    if string.find(full, "TextChatService", 1, true) then return true end
    return false
end

local remotes = {}
local function scanRoot(root)
    if not root then return end
    for _, desc in ipairs(root:GetDescendants()) do
        if #remotes >= maxRemotes then break end
        if (desc:IsA("RemoteEvent") or desc:IsA("RemoteFunction") or desc:IsA("UnreliableRemoteEvent")) and not isInternal(desc) then
            table.insert(remotes, {
                name = desc.Name,
                className = desc.ClassName,
                fullName = desc:GetFullName(),
            })
        end
    end
end

scanRoot(ReplicatedStorage)
scanRoot(workspace)

local playersSnap = {}
for _, plr in ipairs(Players:GetPlayers()) do
    local pData = {
        name = plr.Name,
        userId = plr.UserId,
        leaderstats = {},
        attributes = {},
        backpackCount = 0,
        health = -1,
        walkSpeed = -1,
    }
    local ls = plr:FindFirstChild("leaderstats")
    if ls then
        for _, child in ipairs(ls:GetChildren()) do
            if child:IsA("IntValue") or child:IsA("NumberValue") then
                pData.leaderstats[child.Name] = child.Value
            end
        end
    end
    for k, v in pairs(plr:GetAttributes()) do
        if type(v) == "number" or type(v) == "boolean" or type(v) == "string" then
            pData.attributes[k] = v
        end
    end
    local bp = plr:FindFirstChildOfClass("Backpack")
    if bp then
        pData.backpackCount = #bp:GetChildren()
    end
    local char = plr.Character
    local hum = char and char:FindFirstChildOfClass("Humanoid")
    if hum then
        pData.health = hum.Health
        pData.walkSpeed = hum.WalkSpeed
    end
    table.insert(playersSnap, pData)
end

return "@@GAS_JSON@@" .. HttpService:JSONEncode({
    ok = true,
    remotes = remotes,
    players = playersSnap,
}) .. "@@END_GAS_JSON@@"
"""


_CLIENT_FUZZ_LUAU = r"""
local HttpService = game:GetService("HttpService")
local ReplicatedStorage = game:GetService("ReplicatedStorage")

local targets = HttpService:JSONDecode([==[__TARGETS_JSON__]==])
local fuzzed = {}

local function resolveByFullName(fullName)
    local cur = game
    for seg in string.gmatch(fullName, "[^%.]+") do
        if cur == game then
            local ok, svc = pcall(function() return game:GetService(seg) end)
            if ok and svc then
                cur = svc
            else
                cur = cur:FindFirstChild(seg)
            end
        else
            cur = cur:FindFirstChild(seg)
        end
        if not cur then return nil end
    end
    return cur
end

local payloads = {
    {"nil_arg", function(r, isFunc)
        if isFunc then return r:InvokeServer(nil) else r:FireServer(nil) end
    end},
    {"wrong_type_table", function(r, isFunc)
        local t = {__exploit = true, amount = 999999999}
        if isFunc then return r:InvokeServer(t, false, 123456) else r:FireServer(t, false, 123456) end
    end},
    {"negative_number", function(r, isFunc)
        if isFunc then return r:InvokeServer(-999999, -1) else r:FireServer(-999999, -1) end
    end},
    {"huge_inf", function(r, isFunc)
        if isFunc then return r:InvokeServer(math.huge, math.huge) else r:FireServer(math.huge, math.huge) end
    end},
    {"nan_number", function(r, isFunc)
        local nan = 0/0
        if isFunc then return r:InvokeServer(nan, nan) else r:FireServer(nan, nan) end
    end},
    {"oversized_string", function(r, isFunc)
        local big = string.rep("A", 8192)
        if isFunc then return r:InvokeServer(big) else r:FireServer(big) end
    end},
    {"foreign_instance", function(r, isFunc)
        if isFunc then return r:InvokeServer(workspace, game) else r:FireServer(workspace, game) end
    end},
    {"burst_flood_6x", function(r, isFunc)
        if isFunc then
            return r:InvokeServer(1)
        else
            for _ = 1, 6 do
                r:FireServer(1)
            end
        end
    end},
}

for _, info in ipairs(targets) do
    local inst = resolveByFullName(info.fullName)
    if inst and (inst:IsA("RemoteEvent") or inst:IsA("UnreliableRemoteEvent") or inst:IsA("RemoteFunction")) then
        local isFunc = inst:IsA("RemoteFunction")
        local entry = {
            fullName = info.fullName,
            className = inst.ClassName,
            sent = 0,
            invokeErrors = {},
            timedOut = false,
        }
        for _, p in ipairs(payloads) do
            local tag, fn = p[1], p[2]
            if isFunc then
                local done = false
                local okCall, errMsg = true, nil
                task.spawn(function()
                    okCall, errMsg = pcall(fn, inst, true)
                    done = true
                end)
                local t0 = os.clock()
                while not done and (os.clock() - t0) < 0.35 do
                    task.wait(0.03)
                end
                entry.sent += 1
                if not done then
                    entry.timedOut = true
                    break
                elseif not okCall and errMsg then
                    table.insert(entry.invokeErrors, tag .. ": " .. tostring(errMsg))
                end
            else
                pcall(fn, inst, false)
                entry.sent += 1
            end
        end
        table.insert(fuzzed, entry)
    end
end

return "@@GAS_JSON@@" .. HttpService:JSONEncode({
    ok = true,
    fuzzed = fuzzed,
}) .. "@@END_GAS_JSON@@"
"""


def _diff_player_snapshots(
    before_players: list[dict[str, Any]],
    after_players: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    before_map = {str(p.get("name") or p.get("userId")): p for p in before_players}
    for ap in after_players:
        key = str(ap.get("name") or ap.get("userId"))
        bp = before_map.get(key)
        if not bp:
            continue
        # Check leaderstats gains
        b_ls = bp.get("leaderstats") or {}
        a_ls = ap.get("leaderstats") or {}
        for stat_name, a_val in a_ls.items():
            b_val = b_ls.get(stat_name)
            if isinstance(a_val, (int, float)) and isinstance(b_val, (int, float)):
                if a_val != b_val:
                    delta = a_val - b_val
                    # Flag NaN / Inf or positive sudden gain from hostile fuzz packets
                    if (a_val != a_val) or abs(a_val) > 1e12 or delta > 0:
                        findings.append(
                            {
                                "source": "live",
                                "severity": "critical",
                                "code": "live_leaderstats_tampered",
                                "target": f"Player.{key}.leaderstats.{stat_name}",
                                "message": f"外挂恶意包导致玩家 `{key}` 的 `{stat_name}` 异常变化：{b_val} -> {a_val}！",
                                "hint": "检查对应 Remote 服务端处理器：禁止信任客户端数值，并拦截负数/NaN/Inf/高频刷包。",
                            }
                        )
        # Check numeric attribute gains
        b_attr = bp.get("attributes") or {}
        a_attr = ap.get("attributes") or {}
        for attr_name, a_val in a_attr.items():
            b_val = b_attr.get(attr_name)
            if isinstance(a_val, (int, float)) and isinstance(b_val, (int, float)):
                if a_val != b_val and ((a_val != a_val) or abs(a_val) > 1e12 or (a_val - b_val) > 0):
                    findings.append(
                        {
                            "source": "live",
                            "severity": "critical",
                            "code": "live_attribute_tampered",
                            "target": f"Player.{key}.Attribute.{attr_name}",
                            "message": f"外挂恶意包导致玩家属性 `{attr_name}` 异常变化：{b_val} -> {a_val}！",
                            "hint": "服务端写入玩家属性前必须严格校验权限、道具表与冷却时间。",
                        }
                    )
        # Check unexpected backpack item gain
        b_bp = int(bp.get("backpackCount") or 0)
        a_bp = int(ap.get("backpackCount") or 0)
        if a_bp > b_bp:
            findings.append(
                {
                    "source": "live",
                    "severity": "critical",
                    "code": "live_backpack_tampered",
                    "target": f"Player.{key}.Backpack",
                    "message": f"外挂恶意包使玩家背包凭空增加道具（{b_bp} -> {a_bp}）！",
                    "hint": "服务端发放工具/装备前必须校验拥有权、商店价格与防重入。",
                }
            )
    return findings


async def run_roblox_security_probe(
    bridge: Any,
    project_root: Path,
    *,
    max_remotes: int = 24,
    stop_after: bool = True,
    studio_id: str | None = None,
) -> dict[str, Any]:
    """Run static Remote audit + live Studio Playtest hostile-packet fuzzer when Studio is connected."""
    static_findings = await asyncio.to_thread(_static_security_audit, project_root)
    live_findings: list[dict[str, Any]] = []
    console_errors: list[str] = []
    fuzzed_remotes: list[dict[str, Any]] = []
    mode = "static_only"
    live_note = ""

    # Check live Studio connectivity with a tight timeout so offline Studio falls back to static_only fast
    studio_available = False
    if bridge is not None:
        try:
            studios = await asyncio.wait_for(
                bridge.list_studios(poll_attempts=1, poll_delay=0.15),
                timeout=4.5,
            )
            studio_available = bool(studios)
        except Exception:
            studio_available = False

    if studio_available:
        mode = "live+static"
        started_here = False
        try:
            st = await bridge.get_studio_state(studio_id=studio_id)
            if not _studio_has_client(st):
                await bridge.start_stop_play(True, studio_id=studio_id)
                started_here = True
                for _ in range(30):
                    await asyncio.sleep(0.5)
                    st2 = await bridge.get_studio_state(studio_id=studio_id)
                    if _studio_has_client(st2):
                        break
                await asyncio.sleep(1.0)

            pre_console_raw = await bridge.get_console_output(studio_id=studio_id)
            pre_errs, _, _ = _parse_console_diagnostics(pre_console_raw)
            pre_err_set = set(pre_errs)

            snap_code = _SERVER_SNAPSHOT_LUAU.replace("__MAX_REMOTES__", str(max(1, min(60, int(max_remotes)))))
            before_raw = await bridge.execute_luau(snap_code, studio_id=studio_id, datamodel_type="Server", timeout=25)
            before_snap = _extract_gas_json(before_raw) or {}
            remotes = before_snap.get("remotes") or []
            before_players = before_snap.get("players") or []

            if remotes:
                fuzz_code = _CLIENT_FUZZ_LUAU.replace(
                    "__TARGETS_JSON__", json.dumps(remotes, ensure_ascii=False)
                )
                fuzz_raw = await bridge.execute_luau(fuzz_code, studio_id=studio_id, datamodel_type="Client", timeout=35)
                fuzz_res = _extract_gas_json(fuzz_raw) or {}
                fuzzed_remotes = fuzz_res.get("fuzzed") or []

                # Surface any uncaught RemoteFunction server exception echoed to client
                for fr in fuzzed_remotes:
                    for ie in (fr.get("invokeErrors") or [])[:3]:
                        live_findings.append(
                            {
                                "source": "live",
                                "severity": "high",
                                "code": "live_remote_invoke_crash",
                                "target": str(fr.get("fullName") or ""),
                                "message": f"恶意包触发 RemoteFunction 服务端异常：`{fr.get('fullName')}` ({ie[:160]})",
                                "hint": "在服务端 OnServerInvoke 回调入口校验所有参数类型并优雅返回 nil/false，禁止抛出未捕获异常。",
                            }
                        )
                    if fr.get("timedOut"):
                        live_findings.append(
                            {
                                "source": "live",
                                "severity": "medium",
                                "code": "live_remote_invoke_hang",
                                "target": str(fr.get("fullName") or ""),
                                "message": f"RemoteFunction `{fr.get('fullName')}` 收到非法参数后挂起超时（>0.35s）。",
                                "hint": "非法参数应第一时间 return，避免占用服务端协程导致拒绝服务。",
                            }
                        )

                await asyncio.sleep(0.6)
                after_raw = await bridge.execute_luau(snap_code, studio_id=studio_id, datamodel_type="Server", timeout=25)
                after_snap = _extract_gas_json(after_raw) or {}
                after_players = after_snap.get("players") or []
                live_findings.extend(_diff_player_snapshots(before_players, after_players))

                post_console_raw = await bridge.get_console_output(studio_id=studio_id)
                post_errs, _, _ = _parse_console_diagnostics(post_console_raw)
                new_errs = [e for e in post_errs if e not in pre_err_set]
                console_errors = new_errs[:20]
                for ce in console_errors[:8]:
                    live_findings.append(
                        {
                            "source": "live",
                            "severity": "high",
                            "code": "live_server_console_error",
                            "target": "Studio Server Output",
                            "message": f"恶意包触发服务端运行时报错：{ce}",
                            "hint": "服务端 Remote 回调缺少空值/类型防线，请根据报错行补齐参数校验。",
                        }
                    )
            else:
                live_note = "实机 Playtest 中未发现公开 RemoteEvent/RemoteFunction。"
        except (asyncio.CancelledError, OperationCancelledError):
            raise
        except Exception as exc:
            live_note = f"实机压测中断（已保留静态审计结果）：{str(exc)[:180]}"
        finally:
            if started_here and stop_after:
                try:
                    await asyncio.wait_for(
                        asyncio.shield(bridge.start_stop_play(False, studio_id=studio_id)),
                        timeout=8.0,
                    )
                except Exception:
                    pass
    else:
        live_note = "未检测到运行中的 Roblox Studio，已完成静态源码防外挂审计；打开 Studio 后可运行实机 Remote 恶意包压测。"

    findings = [*live_findings, *static_findings]
    critical_or_high = sum(1 for f in findings if f.get("severity") in ("critical", "high"))
    medium_or_low = len(findings) - critical_or_high
    passed = critical_or_high == 0

    mode_label = "实机+静态双模" if mode == "live+static" else "离线静态模式"
    summary = (
        f"防外挂安全压测（{mode_label}）："
        + (f"实机压测 {len(fuzzed_remotes)} 个 Remote · " if mode == "live+static" else "")
        + ("安全通过" if passed else f"发现 {critical_or_high} 项高危漏洞")
        + (f" · {medium_or_low} 项中低风险" if medium_or_low else "")
        + (f"（{live_note}）" if live_note else "")
    )

    fix_prompt = ""
    if findings:
        lines = []
        for f in findings[:15]:
            loc = f" `{f['file']}:{f['line']}`" if f.get("file") else f" `{f.get('target', '')}`"
            lines.append(f"- [{str(f.get('severity', '')).upper()}]{loc}: {f.get('message', '')}")
        fix_prompt = (
            "请按 Roblox 服务端权威（Server Authority）原则修复以下防外挂安全漏洞，"
            "确保所有 Remote 入口具备类型校验、数值上下限/NaN 校验与限频，修复后调用 `qa_check_security` 复测：\n"
            + "\n".join(lines)
        )

    return {
        "ok": True,
        "passed": passed,
        "platform": "roblox",
        "mode": mode,
        "note": live_note,
        "remoteCount": len(fuzzed_remotes),
        "fuzzedRemotes": fuzzed_remotes,
        "highCount": critical_or_high,
        "mediumCount": medium_or_low,
        "findings": findings[:60],
        "staticFindings": static_findings[:40],
        "liveFindings": live_findings[:40],
        "consoleErrors": console_errors,
        "summary": summary,
        "fixPrompt": fix_prompt,
    }


# ---------------------------------------------------------------------------
# Multi-Screen Responsive UI QA (Desktop / iPhone Landscape / Portrait / iPad)
# ---------------------------------------------------------------------------

_UI_DEVICE_PROFILES = [
    {"id": "desktop", "name": "Desktop 16:9", "width": 1280, "height": 720, "insetTop": 36, "insetSide": 0, "insetBottom": 0, "isMobile": False},
    {"id": "phone_land", "name": "iPhone 横屏", "width": 844, "height": 390, "insetTop": 36, "insetSide": 44, "insetBottom": 21, "isMobile": True},
    {"id": "phone_port", "name": "iPhone 竖屏", "width": 390, "height": 844, "insetTop": 48, "insetSide": 12, "insetBottom": 28, "isMobile": True},
    {"id": "tablet", "name": "iPad 平板", "width": 1024, "height": 768, "insetTop": 36, "insetSide": 16, "insetBottom": 16, "isMobile": True},
]


def _static_ui_audit(project_root: Path) -> list[dict[str, Any]]:
    """Static source scan for common Roblox mobile/tablet UI pitfalls."""
    files = _collect_luau_files(project_root, all_files=True, limit=200)
    findings: list[dict[str, Any]] = []

    offset_re = re.compile(r"UDim2\.(?:fromOffset\s*\(\s*(\d+)\s*,\s*(\d+)\s*\)|new\s*\(\s*0\s*,\s*(\d+)\s*,\s*0\s*,\s*(\d+)\s*\))")
    tiny_btn_re = re.compile(r"(?:TextButton|ImageButton)")

    for f in files:
        raise_if_cancelled()
        rel = f.relative_to(project_root).as_posix()
        try:
            raw = f.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        if "ScreenGui" not in raw and "UDim2" not in raw and "StarterGui" not in raw and "PlayerGui" not in raw:
            continue

        lines = raw.splitlines()
        has_scale_guard = ("UIScale" in raw) or ("UISizeConstraint" in raw) or ("UIAspectRatioConstraint" in raw)

        if "Instance.new(\"ScreenGui\")" in raw or "Instance.new('ScreenGui')" in raw:
            if "ResetOnSpawn" not in raw:
                ln_no = next((i for i, l in enumerate(lines, 1) if "ScreenGui" in l), 1)
                findings.append(
                    {
                        "source": "static",
                        "severity": "medium",
                        "code": "screengui_reset_on_spawn_unspecified",
                        "device": "all",
                        "file": rel,
                        "line": ln_no,
                        "target": rel,
                        "message": "动态创建 `ScreenGui` 未显式设置 `ResetOnSpawn = false`，玩家重生时 HUD/弹窗可能丢失或闪烁。",
                        "hint": "对常驻 HUD/背包/设置界面显式设置 `gui.ResetOnSpawn = false`。",
                    }
                )

        if not has_scale_guard:
            for idx_l, ln in enumerate(lines, start=1):
                m = offset_re.search(ln)
                if not m:
                    continue
                px_x = int(m.group(1) or m.group(3) or 0)
                px_y = int(m.group(2) or m.group(4) or 0)
                if px_x >= 360 or px_y >= 360:
                    findings.append(
                        {
                            "source": "static",
                            "severity": "high",
                            "code": "fixed_pixel_ui_overflow",
                            "device": "iPhone 横屏/竖屏",
                            "file": rel,
                            "line": idx_l,
                            "target": f"{rel}:{idx_l}",
                            "message": f"纯像素尺寸 `({px_x}×{px_y}px)` 且缺少 `UIScale`/`UISizeConstraint`，在手机竖屏 (390px) 或横屏 (390px高) 必然越界裁切。",
                            "hint": "改用 Scale 相对尺寸 + `UIAspectRatioConstraint` / `UISizeConstraint` 或 `UIScale` 自动适配小屏。",
                        }
                    )
                    break

        if tiny_btn_re.search(raw):
            for idx_l, ln in enumerate(lines, start=1):
                m = offset_re.search(ln)
                if not m:
                    continue
                px_x = int(m.group(1) or m.group(3) or 0)
                px_y = int(m.group(2) or m.group(4) or 0)
                if (0 < px_x < 34 or 0 < px_y < 34) and ("Size" in ln):
                    findings.append(
                        {
                            "source": "static",
                            "severity": "medium",
                            "code": "tiny_touch_target",
                            "device": "手机触屏",
                            "file": rel,
                            "line": idx_l,
                            "target": f"{rel}:{idx_l}",
                            "message": f"疑似按钮尺寸过小（{px_x}×{px_y}px < 36px），移动端手指极难精准点中。",
                            "hint": "移动端可点击按钮建议不小于 42×42px。",
                        }
                    )
                    break

    return findings


_LIVE_UI_INSPECT_LUAU = r"""
local HttpService = game:GetService("HttpService")
local StarterGui = game:GetService("StarterGui")

local devices = HttpService:JSONDecode([==[__DEVICES_JSON__]==])
local results = {}

local function evalGuiTree(sg, vw, vh, insetTop, insetSide, insetBottom, isMobile)
    local rects = {}
    local issues = {}
    if sg.ResetOnSpawn then
        table.insert(issues, {
            severity = "medium",
            code = "screengui_reset_on_spawn",
            target = sg:GetFullName(),
            message = "ScreenGui `" .. sg.Name .. "` 的 ResetOnSpawn=true，角色重生会重置 UI 状态。",
            hint = "常驻 HUD 请将 ResetOnSpawn 设为 false。",
        })
    end

    local topButtons = {}
    local function walk(inst, px, py, pw, ph, depth)
        if depth > 6 then return end
        for _, child in ipairs(inst:GetChildren()) do
            if child:IsA("GuiObject") and child.Visible then
                local sz = child.Size
                local pos = child.Position
                local anc = child.AnchorPoint
                local w = sz.X.Scale * pw + sz.X.Offset
                local h = sz.Y.Scale * ph + sz.Y.Offset
                local ar = child:FindFirstChildOfClass("UIAspectRatioConstraint")
                if ar and ar.AspectRatio > 0 and h > 0 then
                    local targetW = h * ar.AspectRatio
                    if targetW < w then w = targetW else h = w / ar.AspectRatio end
                end
                local sc = child:FindFirstChildOfClass("UISizeConstraint")
                if sc then
                    w = math.clamp(w, sc.MinSize.X, sc.MaxSize.X)
                    h = math.clamp(h, sc.MinSize.Y, sc.MaxSize.Y)
                end
                local cx = px + pos.X.Scale * pw + pos.X.Offset - anc.X * w
                local cy = py + pos.Y.Scale * ph + pos.Y.Offset - anc.Y * h

                local sev = "ok"
                if w > 2 and h > 2 then
                    if cx < -3 or cy < -3 or (cx + w) > (vw + 3) or (cy + h) > (vh + 3) then
                        sev = "high"
                        table.insert(issues, {
                            severity = "high",
                            code = "ui_clipped_out_of_screen",
                            target = child:GetFullName(),
                            message = string.format("`%s` 超出屏幕边界（pos=%.0f,%.0f size=%.0f×%.0f，视口 %d×%d）。", child.Name, cx, cy, w, h, vw, vh),
                            hint = "改用 Scale 布局并配合 AnchorPoint 与 UISizeConstraint 防止小屏裁切。",
                        })
                    end
                    if child:IsA("GuiButton") then
                        if isMobile and (w < 38 or h < 38) then
                            if sev == "ok" then sev = "medium" end
                            table.insert(issues, {
                                severity = "medium",
                                code = "mobile_touch_target_too_small",
                                target = child:GetFullName(),
                                message = string.format("按钮 `%s` 在移动端仅 %.0f×%.0fpx（低于 38px 易误触）。", child.Name, w, h),
                                hint = "增大按钮尺寸到 >= 42×42px 或加 UISizeConstraint.MinSize。",
                            })
                        end
                        if sg.IgnoreGuiInset and cy < (insetTop - 2) then
                            if sev == "ok" then sev = "medium" end
                            table.insert(issues, {
                                severity = "medium",
                                code = "ui_collides_topbar_inset",
                                target = child:GetFullName(),
                                message = string.format("按钮 `%s` 落在顶部系统栏/刘海区（y=%.0f < %dpx）。", child.Name, cy, insetTop),
                                hint = "关闭 IgnoreGuiInset 或给顶部容器预留安全区 Padding。",
                            })
                        end
                        table.insert(topButtons, {name = child.Name, full = child:GetFullName(), x = cx, y = cy, w = w, h = h})
                    end
                    if #rects < 120 then
                        table.insert(rects, {name = child.Name, x = math.floor(cx), y = math.floor(cy), w = math.floor(w), h = math.floor(h), severity = sev})
                    end
                end
                if not child:IsA("ScrollingFrame") then
                    walk(child, cx, cy, math.max(1, w), math.max(1, h), depth + 1)
                end
            end
        end
    end

    local rootY = sg.IgnoreGuiInset and 0 or insetTop
    local rootH = math.max(1, vh - rootY)
    walk(sg, 0, rootY, vw, rootH, 1)

    -- Pairwise button overlap detection
    for i = 1, #topButtons do
        local a = topButtons[i]
        for j = i + 1, #topButtons do
            local b = topButtons[j]
            local ix1 = math.max(a.x, b.x)
            local iy1 = math.max(a.y, b.y)
            local ix2 = math.min(a.x + a.w, b.x + b.w)
            local iy2 = math.min(a.y + a.h, b.y + b.h)
            if ix2 > ix1 and iy2 > iy1 then
                local inter = (ix2 - ix1) * (iy2 - iy1)
                local minArea = math.max(1, math.min(a.w * a.h, b.w * b.h))
                if (inter / minArea) > 0.25 then
                    table.insert(issues, {
                        severity = "high",
                        code = "ui_buttons_overlapping",
                        target = a.full .. " <-> " .. b.full,
                        message = string.format("按钮 `%s` 与 `%s` 发生重叠（重叠率 %.0f%%）。", a.name, b.name, (inter / minArea) * 100),
                        hint = "使用 UIListLayout / UIGridLayout 自动排布或调整各分辨率下 AnchorPoint。",
                    })
                end
            end
        end
    end

    return rects, issues
end

local sgList = {}
for _, c in ipairs(StarterGui:GetChildren()) do
    if c:IsA("ScreenGui") and c.Enabled then
        table.insert(sgList, c)
    end
end

for _, dev in ipairs(devices) do
    local allRects = {}
    local allIssues = {}
    for _, sg in ipairs(sgList) do
        local r, iss = evalGuiTree(sg, dev.width, dev.height, dev.insetTop or 36, dev.insetSide or 0, dev.insetBottom or 0, dev.isMobile == true)
        for _, it in ipairs(r) do
            if #allRects < 120 then table.insert(allRects, it) end
        end
        for _, it in ipairs(iss) do
            if #allIssues < 40 then table.insert(allIssues, it) end
        end
    end
    table.insert(results, {
        id = dev.id,
        name = dev.name,
        width = dev.width,
        height = dev.height,
        insetTop = dev.insetTop,
        insetSide = dev.insetSide,
        insetBottom = dev.insetBottom,
        rectCount = #allRects,
        issueCount = #allIssues,
        rects = allRects,
        issues = allIssues,
    })
end

return "@@GAS_JSON@@" .. HttpService:JSONEncode({
    ok = true,
    screenGuiCount = #sgList,
    devices = results,
}) .. "@@END_GAS_JSON@@"
"""


async def run_roblox_ui_audit(
    bridge: Any,
    project_root: Path,
    *,
    project_id: str = "",
    studio_id: str | None = None,
) -> dict[str, Any]:
    """Run multi-screen (Desktop / iPhone Landscape / iPhone Portrait / iPad) responsive UI audit."""
    static_findings = await asyncio.to_thread(_static_ui_audit, project_root)
    live_findings: list[dict[str, Any]] = []
    devices: list[dict[str, Any]] = []
    screen_gui_count = 0
    mode = "static_only"
    note = ""
    snapshot_payload: dict[str, Any] | None = None

    studio_available = False
    if bridge is not None:
        try:
            studios = await asyncio.wait_for(
                bridge.list_studios(poll_attempts=1, poll_delay=0.15),
                timeout=4.5,
            )
            studio_available = bool(studios)
        except Exception:
            studio_available = False

    if studio_available:
        raise_if_cancelled()
        try:
            luau = _LIVE_UI_INSPECT_LUAU.replace("__DEVICES_JSON__", json.dumps(_UI_DEVICE_PROFILES, ensure_ascii=False))
            raw = await bridge.execute_luau(luau, studio_id=studio_id, datamodel_type="Edit", timeout=25)
            parsed = _extract_gas_json(raw) or {}
            if parsed.get("ok"):
                mode = "live+static"
                screen_gui_count = int(parsed.get("screenGuiCount") or 0)
                devices = parsed.get("devices") or []
                for dev in devices:
                    dname = str(dev.get("name") or dev.get("id") or "")
                    for iss in dev.get("issues") or []:
                        live_findings.append({**iss, "source": "live", "device": dname})
                if devices and project_id:
                    snap_id = f"snapui_{uuid.uuid4().hex[:10]}"
                    snap_dir = SNAPSHOTS_DIR / project_id
                    snap_dir.mkdir(parents=True, exist_ok=True)
                    sheet_path = snap_dir / f"{snap_id}.png"
                    await asyncio.to_thread(
                        render_multi_device_ui_sheet,
                        devices,
                        sheet_path,
                        title=f"MULTI-SCREEN UI QA · {screen_gui_count} ScreenGui (Desktop / iPhone / iPad)",
                    )
                    snapshot_payload = {
                        "snapshot_id": snap_id,
                        "title": f"多屏 UI 适配体检（{screen_gui_count} 个 ScreenGui · 4 端对照）",
                        "image_path": str(sheet_path),
                        "meta": {"uiAudit": {"screenGuiCount": screen_gui_count, "mode": mode}},
                        "regions": [],
                    }
                if screen_gui_count == 0:
                    note = "Studio StarterGui 中暂无常驻 ScreenGui（若 UI 由 LocalScript 运行时动态创建，已同步完成静态代码体检）。"
        except (asyncio.CancelledError, OperationCancelledError):
            raise
        except Exception as exc:
            note = f"实机 UI 采样失败（已保留静态 UI 审计）：{str(exc)[:160]}"
    else:
        note = "未检测到运行中的 Roblox Studio，已完成静态 UI 脚本审计；打开 Studio 后可生成 4 端分辨率布局体检图。"

    findings = [*live_findings, *static_findings]
    high_cnt = sum(1 for f in findings if f.get("severity") in ("critical", "high"))
    med_cnt = len(findings) - high_cnt
    passed = high_cnt == 0

    mode_label = "实机4屏+静态双模" if mode == "live+static" else "离线静态模式"
    summary = (
        f"多屏 UI 适配体检（{mode_label}）："
        + (f"检测 {screen_gui_count} 个 ScreenGui · 4 端分辨率 · " if mode == "live+static" else "")
        + ("全部适配通过" if passed else f"发现 {high_cnt} 处高危越界/重叠")
        + (f" · {med_cnt} 条建议" if med_cnt else "")
        + (f"（{note}）" if note else "")
    )

    fix_prompt = ""
    if findings:
        lines = []
        for f in findings[:15]:
            loc = f" `{f['file']}:{f['line']}`" if f.get("file") else f" `{f.get('target', '')}`"
            dev = f"[{f.get('device', 'all')}]" if f.get("device") else ""
            lines.append(f"- [{str(f.get('severity', '')).upper()}]{dev}{loc}: {f.get('message', '')}")
        fix_prompt = (
            "请修复以下移动端/平板/桌面多分辨率 UI 适配问题（保证 Desktop 1280×720、iPhone 横屏 844×390、iPhone 竖屏 390×844、iPad 1024×768 不裁切、不重叠且按钮 >= 42px），修复后调用 `qa_check_ui` 复验：\n"
            + "\n".join(lines)
        )

    return {
        "ok": True,
        "passed": passed,
        "platform": "roblox",
        "mode": mode,
        "note": note,
        "screenGuiCount": screen_gui_count,
        "devices": [
            {k: v for k, v in d.items() if k != "rects"}
            for d in devices
        ],
        "highCount": high_cnt,
        "mediumCount": med_cnt,
        "findings": findings[:60],
        "staticFindings": static_findings[:40],
        "liveFindings": live_findings[:40],
        "snapshotPayload": snapshot_payload,
        "summary": summary,
        "fixPrompt": fix_prompt,
    }


class RobloxPlatformAdapter(BasePlatformAdapter):
    platform_id = "roblox"
    display_name = "Roblox"
    script_extensions = (".luau", ".lua")

    async def check_scripts(
        self,
        project_root: Path,
        *,
        all_files: bool = False,
        changed_files: list[str] | None = None,
    ) -> dict[str, Any]:
        return await check_luau_scripts(project_root, all_files=all_files, changed_files=changed_files)

    async def install_script_tools(self, tools: list[str] | None = None) -> dict[str, Any]:
        return await install_luau_tools(tools=tools)

    async def check_security(
        self,
        bridge: Any,
        project_root: Path,
        *,
        max_remotes: int = 24,
        stop_after: bool = True,
        studio_id: str | None = None,
    ) -> dict[str, Any]:
        return await run_roblox_security_probe(
            bridge,
            project_root,
            max_remotes=max_remotes,
            stop_after=stop_after,
            studio_id=studio_id,
        )

    async def check_ui(
        self,
        bridge: Any,
        project_root: Path,
        *,
        project_id: str = "",
        studio_id: str | None = None,
    ) -> dict[str, Any]:
        return await run_roblox_ui_audit(
            bridge,
            project_root,
            project_id=project_id,
            studio_id=studio_id,
        )
