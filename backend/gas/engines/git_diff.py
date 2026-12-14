"""Orca-inspired structured Git diff engine for line-anchored AI review annotations."""

from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
from typing import Any

_HUNK_HEADER_RE = re.compile(r"^@@\s+-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s+@@(.*)$")
_TEXT_EXTS = frozenset(
    {
        ".luau", ".lua", ".py", ".ts", ".tsx", ".js", ".jsx", ".json", ".toml", ".yaml", ".yml",
        ".md", ".html", ".htm", ".css", ".txt", ".forma", ".sculta", ".rs", ".cs", ".gd", ".gdshader",
    }
)


def _run_git(root: Path, args: list[str], timeout: float = 12.0) -> tuple[int, str, str]:
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(root),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            text=True,
            encoding="utf-8",
            errors="replace",
            **kwargs,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except Exception as exc:
        return 1, "", str(exc)


def parse_unified_diff(raw_diff: str) -> list[dict[str, Any]]:
    """Parse git unified diff output into structured files, hunks, and exact old/new line numbers."""
    files: list[dict[str, Any]] = []
    cur_file: dict[str, Any] | None = None
    cur_hunk: dict[str, Any] | None = None
    old_ln = 0
    new_ln = 0

    for line in raw_diff.splitlines():
        if line.startswith("diff --git "):
            parts = line.split(" b/", 1)
            rel_path = parts[1].strip() if len(parts) == 2 else line[11:].strip()
            cur_file = {
                "path": rel_path,
                "status": "M",
                "additions": 0,
                "deletions": 0,
                "isBinary": False,
                "hunks": [],
            }
            files.append(cur_file)
            cur_hunk = None
            continue
        if cur_file is None:
            continue
        if line.startswith("new file mode"):
            cur_file["status"] = "A"
            continue
        if line.startswith("deleted file mode"):
            cur_file["status"] = "D"
            continue
        if line.startswith("Binary files ") or line.startswith("GIT binary patch"):
            cur_file["isBinary"] = True
            continue
        if line.startswith("+++ b/"):
            cur_file["path"] = line[6:].strip()
            continue
        if line.startswith("--- ") or line.startswith("+++ ") or line.startswith("index "):
            continue

        m = _HUNK_HEADER_RE.match(line)
        if m:
            old_ln = int(m.group(1))
            new_ln = int(m.group(3))
            cur_hunk = {"header": line, "lines": []}
            cur_file["hunks"].append(cur_hunk)
            continue

        if cur_hunk is None:
            continue
        if line.startswith("+"):
            cur_hunk["lines"].append({"kind": "add", "oldLine": None, "newLine": new_ln, "text": line[1:]})
            cur_file["additions"] += 1
            new_ln += 1
        elif line.startswith("-"):
            cur_hunk["lines"].append({"kind": "del", "oldLine": old_ln, "newLine": None, "text": line[1:]})
            cur_file["deletions"] += 1
            old_ln += 1
        elif line.startswith(" "):
            cur_hunk["lines"].append({"kind": "ctx", "oldLine": old_ln, "newLine": new_ln, "text": line[1:]})
            old_ln += 1
            new_ln += 1
        elif line.startswith("\\ No newline"):
            cur_hunk["lines"].append({"kind": "meta", "oldLine": None, "newLine": None, "text": line})

    return files


def inspect_workspace_git_diff(project_root: Path, *, max_files: int = 40) -> dict[str, Any]:
    """Return full structured unstaged + staged + untracked text diffs inside project_root."""
    rc_top, out_top, _ = _run_git(project_root, ["rev-parse", "--is-inside-work-tree"])
    if rc_top != 0 or out_top.strip().lower() != "true":
        return {"ok": True, "isGitRepo": False, "branch": "", "files": [], "totalAdditions": 0, "totalDeletions": 0}

    _, branch_out, _ = _run_git(project_root, ["branch", "--show-current"])
    branch = branch_out.strip() or "HEAD"

    # Diff working tree against HEAD (includes both staged and unstaged changes!)
    rc_diff, raw_diff, _ = _run_git(project_root, ["diff", "HEAD", "--unified=3", "--no-color"])
    if rc_diff != 0:
        # Fallback if repo has no commits yet
        _, raw_diff, _ = _run_git(project_root, ["diff", "--unified=3", "--no-color"])

    files = parse_unified_diff(raw_diff)
    seen_paths = {f["path"] for f in files}

    # Also include untracked text scripts (e.g. newly generated .luau/.py) so user can line-comment them!
    rc_st, out_st, _ = _run_git(project_root, ["-c", "core.quotepath=false", "status", "--porcelain=v1", "-uall"])
    if rc_st == 0:
        for row in out_st.splitlines():
            if not row.startswith("?? "):
                continue
            rel = row[3:].strip().strip('"')
            if not rel or rel in seen_paths:
                continue
            full = project_root / rel
            if not full.is_file() or full.suffix.lower() not in _TEXT_EXTS:
                continue
            try:
                sz = full.stat().st_size
                if sz > 90_000:
                    continue
                text_lines = full.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            capped = text_lines[:300]
            hunk_lines = [{"kind": "add", "oldLine": None, "newLine": i + 1, "text": ln} for i, ln in enumerate(capped)]
            files.append(
                {
                    "path": rel.replace("\\", "/"),
                    "status": "?",
                    "additions": len(capped),
                    "deletions": 0,
                    "isBinary": False,
                    "hunks": [{"header": f"@@ -0,0 +1,{len(capped)} @@ (新文件)", "lines": hunk_lines}],
                }
            )
            seen_paths.add(rel)
            if len(files) >= max_files:
                break

    files = files[:max_files]
    total_add = sum(int(f.get("additions") or 0) for f in files)
    total_del = sum(int(f.get("deletions") or 0) for f in files)
    return {
        "ok": True,
        "isGitRepo": True,
        "branch": branch,
        "files": files,
        "totalFiles": len(files),
        "totalAdditions": total_add,
        "totalDeletions": total_del,
    }
