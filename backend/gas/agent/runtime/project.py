"""Bounded local text tools. The host supplies the authorized root and write gate."""

import ctypes
import difflib
import fnmatch
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import sys
import threading
import time
from contextlib import ExitStack, suppress
from pathlib import Path

from .contracts import digest as operation_digest

try:
    import fcntl as _fcntl
except ImportError:
    _fcntl = None

try:
    import msvcrt as _msvcrt
except ImportError:
    _msvcrt = None

_WIN_LOCK_GUARD = threading.Lock()
_WIN_PATH_LOCKS: dict[str, threading.Lock] = {}
_WIN_RESERVED = re.compile(r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\..*)?$", re.I)
_FILE_ATTRIBUTE_REPARSE_POINT = 0x0400


def _use_posix_dirfd() -> bool:
    return (
        os.name != "nt"
        and _fcntl is not None
        and hasattr(os, "O_DIRECTORY")
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "O_NONBLOCK")
    )


def _is_reparse_or_link(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        isjunction = getattr(os.path, "isjunction", None)
        if callable(isjunction) and isjunction(str(path)):
            return True
        info = os.lstat(path)
        attrs = getattr(info, "st_file_attributes", 0)
        if attrs & _FILE_ATTRIBUTE_REPARSE_POINT:
            return True
    except FileNotFoundError:
        return False
    return False


def _win_lock_path(storage: Path, key: str, stack: ExitStack) -> None:
    norm = os.path.normcase(key)
    with _WIN_LOCK_GUARD:
        tlock = _WIN_PATH_LOCKS.setdefault(norm, threading.Lock())
    _require(tlock.acquire(timeout=10.0), "Project file is busy")
    stack.callback(tlock.release)
    lock_file = storage / (".lock-" + _hash(norm)[:32])
    _require(not _is_reparse_or_link(lock_file), "Private lock path unavailable")
    if _msvcrt is not None:
        fd = os.open(str(lock_file), os.O_CREAT | os.O_RDWR | getattr(os, "O_BINARY", 0), 0o600)
        stream = os.fdopen(fd, "r+b")
        locked = False
        try:
            stream.seek(0)
            if os.fstat(fd).st_size == 0:
                stream.write(b"\0")
                stream.flush()
            stream.seek(0)
            deadline = time.monotonic() + 10.0
            while True:
                try:
                    _msvcrt.locking(fd, _msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise _Denied("Project file is busy")
                    time.sleep(0.02)
        except BaseException:
            stream.close()
            raise

        def _unlock() -> None:
            try:
                if locked:
                    with suppress(OSError):
                        stream.seek(0)
                        _msvcrt.locking(fd, _msvcrt.LK_UNLCK, 1)
            finally:
                with suppress(OSError):
                    stream.close()

        stack.callback(_unlock)
    else:
        # Fallback cross-process exclusive lockfile when simulating Windows mode without msvcrt.
        gate = storage / (".lock-" + _hash(norm)[:32] + ".excl")
        deadline = time.monotonic() + 10.0
        lfd = None
        while True:
            try:
                lfd = os.open(str(gate), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                break
            except FileExistsError:
                if time.monotonic() >= deadline:
                    raise _Denied("Project file is busy")
                time.sleep(0.02)
        with os.fdopen(lfd, "wb") as lf:
            lf.write(str(os.getpid()).encode("ascii"))

        def _release_gate() -> None:
            with suppress(FileNotFoundError, OSError):
                os.unlink(str(gate))

        stack.callback(_release_gate)

SCHEMAS: dict[str, str] = {
    "project.list": "{path?: relative directory, default '.'} -> entries[{path,type}], truncated",
    "project.read": "{path} -> content, version (existing UTF-8 project text, max 32 KiB)",
    "project.read_range": "{path, startLine?:1, endLine?:200, maxChars?:16000, cursor?} -> paged lines/chars for large project files (up to 512 KiB)",
    "project.read_many": "{paths: string[] (1..4), startLine?:1, endLine?:200, maxChars?:16000} -> sequential multi-file read within shared JSON budget",
    "project.search": "{query, path?:'dir or single relative file (default .)', glob?:'*.js', regex?:bool, caseSensitive?:bool, maxResults?:50} -> matches[{path,line,column,preview}], fileVersions[path] for up to 8 matching files",
    "project.create": "{path, content} create a new text/code file (Roblox: .lua/.luau/.txt; Web/Mini: .js/.mjs/.ts/.html/.css/.json/.svg/.glsl/.txt/.md), max 32 KiB",
    "project.patch": "{path,baseVersion,oldText,newText,startLine?:int,endLine?:int} "
                     "unique exact match in 1-based inclusive range, 32 KiB each. Use read.version or search.fileVersions[path]",
    "project.replace_file": "{path, baseVersion: read.version, content} replace an existing file atomically with version guard (max 32 KiB); prefer for full-file rewrites",
    "project.check": "{path, version?} verify UTF-8, version if given and JSON syntax for .json; no execution",
    "project.undo": "{undoToken} reverse one unchanged create or patch in this project/session",
    "project.stage": "{items:[{op:'create'|'replace'|'patch',path,content?|oldText?,newText?,baseVersion?,expectedAbsent?}] (1..8, <=192 KiB total),stageId?,manifestDigest?} stage multi-file changes in isolation without modifying project files",
    "project.stage_info": "{stageId,cursor?} inspect staged changes, digests and live conflicts",
    "project.commit_stage": "{stageId,manifestDigest} re-verify versions, lock in deterministic order, write recovery log and apply staged changes with reverse rollback on failure",
    "project.discard_stage": "{stageId} discard an uncommitted stage without touching project files",
}

_STAGE_MAX_FILES = 8
_STAGE_MAX_TOTAL_BYTES = 192 * 1024
_STAGE_TTL_SEC = 1800
_STAGE_ID_RE = re.compile(r"^stage_[a-f0-9]{24}$")
_PROCESS_BOOT_ID = secrets.token_hex(12)

_WIN_REPLACEFILE_IGNORE_MERGE_ERRORS = 0x00000002
_WIN_REPLACEFILE_IGNORE_ACL_ERRORS = 0x00000004
_DARWIN_RENAME_SWAP = 0x00000002
_LINUX_RENAME_EXCHANGE = 2
_LINUX_AT_FDCWD = -100


def _sha256_file(path: Path, max_bytes: int = 512 * 1024) -> tuple[str | None, int | None, bytes | None]:
    """Return `(sha256_hex, size_bytes, raw_bytes)` for a regular non-link file, or `(None, None, None)`."""
    try:
        if _is_reparse_or_link(path):
            return None, None, None
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > max_bytes:
            return None, None, None
        with path.open("rb") as stream:
            raw = stream.read(max_bytes + 1)
        if len(raw) > max_bytes:
            return None, None, None
        return hashlib.sha256(raw).hexdigest(), len(raw), raw
    except OSError:
        return None, None, None


def _preserve_conflict_copy(
    data_dir: Path,
    rel_path: str,
    raw_bytes: bytes | None,
    *,
    tag: str = "conflict",
) -> str:
    """Save an irreplaceable third-party version inside `<dataDir>/.project-conflicts`."""
    if raw_bytes is None:
        return ""
    try:
        folder = Path(data_dir) / ".project-conflicts"
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", rel_path.replace("/", "__"))[:80]
        target = folder / f"{safe_name}.{tag}.{secrets.token_hex(6)}"
        fd = os.open(str(target), os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw_bytes)
            stream.flush()
            os.fsync(stream.fileno())
        return str(target)
    except OSError:
        return ""


def _win32_replace_file(src: Path, dst: Path, backup_path: Path) -> None:
    """Call Win32 ReplaceFileW so `dst`'s exact pre-swap contents land atomically in `backup_path`."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    replace_fn = kernel32.ReplaceFileW
    replace_fn.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    replace_fn.restype = ctypes.c_int
    flags = _WIN_REPLACEFILE_IGNORE_MERGE_ERRORS | _WIN_REPLACEFILE_IGNORE_ACL_ERRORS
    ok = replace_fn(str(dst), str(src), str(backup_path), flags, None, None)
    if not ok:
        err = ctypes.get_last_error()
        raise OSError(err, f"ReplaceFileW failed (winerror={err})", str(dst))


def _darwin_rename_swap(src: Path, dst: Path) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    fn = getattr(libc, "renamex_np", None)
    if fn is None:
        raise _ProjectError("PROTECTED_PUBLISH_UNSUPPORTED", "renamex_np unavailable on this macOS runtime.")
    fn.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    fn.restype = ctypes.c_int
    res = fn(os.fsencode(src), os.fsencode(dst), _DARWIN_RENAME_SWAP)
    if res != 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), str(dst))


def _linux_rename_exchange(src: Path, dst: Path) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    fn = getattr(libc, "renameat2", None)
    if fn is None:
        raise _ProjectError("PROTECTED_PUBLISH_UNSUPPORTED", "renameat2 unavailable on this Linux runtime.")
    fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    fn.restype = ctypes.c_int
    res = fn(_LINUX_AT_FDCWD, os.fsencode(src), _LINUX_AT_FDCWD, os.fsencode(dst), _LINUX_RENAME_EXCHANGE)
    if res != 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), str(dst))


def _dir_entry_lstat(directory, name: str):
    """Cross-platform `lstat` supporting both POSIX dir_fd (`int`) and Windows `Path`."""
    if _use_posix_dirfd():
        return os.lstat(name, dir_fd=directory)
    return os.lstat(directory / name)


def _dir_path_verified(root: Path, rel_parts: list[str], directory) -> Path:
    """Return a verified filesystem `Path` for `directory` (`int` dir_fd on POSIX or `Path` on Windows)."""
    if not _use_posix_dirfd():
        return Path(directory)
    dir_path = root.joinpath(*rel_parts)
    _require(not _is_reparse_or_link(dir_path), "Symlink directory not allowed")
    fd_stat = os.fstat(directory)
    path_stat = os.lstat(dir_path)
    _require(os.path.samestat(fd_stat, path_stat), "Project directory changed before commit")
    return dir_path


def _protected_replace(src: Path, dst: Path, backup_path: Path) -> dict:
    """Atomically swap `src` into `dst` while capturing the exact replaced `dst` into `backup_path`.

    Never falls back to blind `os.replace` overwriting on unsupported platforms.
    """
    _require(not _is_reparse_or_link(dst), "Symlink or junction rejected")
    _require(not _is_reparse_or_link(src), "Staged symlink rejected")
    with suppress(FileNotFoundError):
        os.unlink(str(backup_path))
    if sys.platform == "win32":
        _win32_replace_file(src, dst, backup_path)
        return {"primitive": "win32_ReplaceFileW", "backupPath": str(backup_path)}
    if sys.platform == "darwin":
        _darwin_rename_swap(src, dst)
        # After atomic swap, `src` holds the exact original contents that lived at `dst`.
        os.replace(str(src), str(backup_path))
        return {"primitive": "darwin_renamex_np_swap", "backupPath": str(backup_path)}
    if sys.platform.startswith("linux"):
        _linux_rename_exchange(src, dst)
        os.replace(str(src), str(backup_path))
        return {"primitive": "linux_renameat2_exchange", "backupPath": str(backup_path)}
    raise _ProjectError(
        "PROTECTED_PUBLISH_UNSUPPORTED",
        f"Protected atomic replacement is unavailable on platform '{sys.platform}'.",
    )


def _protected_swap_with_verification(
    *,
    src: Path,
    dst: Path,
    backup_path: Path,
    expected_before_sha256: str,
    expected_after_sha256: str,
    data_dir: Path,
    rel_path: str,
    max_bytes: int = 512 * 1024,
) -> dict:
    """Execute `_protected_replace` and immediately verify the exact captured original file.

    If an independent writer modified or replaced `dst` in the nanosecond window before swap,
    `backup_path` contains the exact artist/user version: we immediately restore it to `dst`
    and preserve a conflict copy if a second concurrent edit occurred during the swap-back.
    """
    meta = _protected_replace(src, dst, backup_path)
    actual_before_sha, _actual_before_bytes, backup_raw = _sha256_file(backup_path, max_bytes=max_bytes)
    if actual_before_sha == expected_before_sha256:
        return {"ok": True, "conflict": False, **meta, "backupSha256": actual_before_sha}

    # Concurrent external save detected! `backup_path` holds the exact external version.
    # Restore it immediately into `dst` while capturing whatever is in `dst` now.
    restore_check = dst.parent / (".gc-rbchk-" + secrets.token_hex(8))
    conflict_copies: list[str] = []
    restored = False
    try:
        _protected_replace(backup_path, dst, restore_check)
        rb_sha, _rb_bytes, rb_raw = _sha256_file(restore_check, max_bytes=max_bytes)
        if rb_sha == expected_after_sha256:
            # Clean swap-back: external version is back at `dst`, only our AI bytes were displaced.
            restored = True
            with suppress(FileNotFoundError, OSError):
                os.unlink(str(restore_check))
        else:
            # A SECOND external save happened between swap and swap-back!
            # Preserve both copies so ZERO user content can ever be lost.
            c1 = _preserve_conflict_copy(data_dir, rel_path, backup_raw, tag="ext_v1")
            c2 = _preserve_conflict_copy(data_dir, rel_path, rb_raw, tag="ext_v2")
            conflict_copies = [p for p in (c1, c2) if p]
            with suppress(FileNotFoundError, OSError):
                os.unlink(str(restore_check))
    except BaseException:
        # Leave `backup_path` on disk and also copy it into `.project-conflicts`.
        c_keep = _preserve_conflict_copy(data_dir, rel_path, backup_raw, tag="ext_preserved")
        if c_keep:
            conflict_copies.append(c_keep)
        return {
            "ok": False,
            "conflict": True,
            "restored": False,
            "partial": True,
            "conflictCopies": conflict_copies,
            "actualBeforeSha256": actual_before_sha,
            **meta,
        }
    return {
        "ok": False,
        "conflict": True,
        "restored": restored,
        "partial": not restored,
        "conflictCopies": conflict_copies,
        "actualBeforeSha256": actual_before_sha,
        **meta,
    }


def _effective_boot_id(ctx: dict | None) -> str:
    if isinstance(ctx, dict):
        raw = str(ctx.get("scopeBootId") or "").strip()
        if raw:
            return raw
    return _PROCESS_BOOT_ID


def _file_identity(info: os.stat_result) -> dict[str, int]:
    return {
        "st_dev": int(info.st_dev),
        "st_ino": int(info.st_ino),
        "st_mode": int(info.st_mode),
        "st_mtime_ns": int(info.st_mtime_ns),
        "st_size": int(info.st_size),
    }


def _require_stage_epoch_match(manifest: dict, ctx: dict, *, op_name: str) -> None:
    cur_boot = _effective_boot_id(ctx)
    man_boot = manifest.get("scopeBootId")
    if man_boot and man_boot != cur_boot:
        raise _ProjectError(
            "SCOPE_CHANGED",
            f"Stage '{manifest.get('stageId')}' belongs to a previous process boot and cannot be used for {op_name}.",
        )
    cur_epoch = int(ctx.get("scopeEpoch") or 0)
    man_epoch = manifest.get("scopeEpoch")
    if man_epoch is not None and int(man_epoch) != cur_epoch:
        raise _ProjectError(
            "EPOCH_STALE",
            f"Stage '{manifest.get('stageId')}' epoch ({man_epoch}) does not match active scopeEpoch ({cur_epoch}) for {op_name}.",
        )


def _invalidate_after_stage_change(ctx: dict, root: Path) -> None:
    """Best-effort invalidation of revision marker and Web preview after stage publish/rollback."""
    ctx["_sourceRevisionDirty"] = True
    if _web_project(ctx):
        try:
            from .web import emit_web_preview_event

            emit_web_preview_event(str(ctx.get("projectId") or ""), "source_changed", root=root)
        except Exception:
            pass

_LIMIT = 32 * 1024
_WEB_FILE_LIMIT = 64 * 1024
_RANGE_LIMIT = 512 * 1024
_SEARCH_MAX_FILES = 300
_SEARCH_MAX_FILE_BYTES = 256 * 1024
_TEXT = {
    ".lua",
    ".luau",
    ".json",
    ".md",
    ".txt",
    ".csv",
    ".py",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".css",
    ".html",
    ".cs",
    ".gd",
    ".toml",
    ".yaml",
    ".yml",
}
_WEB_TEXT = _TEXT | {".mjs", ".cjs", ".svg", ".glsl", ".vert", ".frag"}


_WEB_CREATE_EXTENSIONS = frozenset({
    ".js", ".mjs", ".cjs", ".ts", ".tsx", ".html", ".css", ".json",
    ".svg", ".glsl", ".vert", ".frag", ".txt", ".md",
})
_GODOT_CREATE_EXTENSIONS = frozenset({".gd", ".tscn", ".tres"})
_SCRIPT_CREATE_EXTENSIONS = frozenset({".lua", ".luau", ".txt"})


def create_extensions(ctx):
    if str(ctx.get("engineKind") or "").strip().lower() == "godot":
        return _SCRIPT_CREATE_EXTENSIONS | _GODOT_CREATE_EXTENSIONS
    return _WEB_CREATE_EXTENSIONS if _web_project(ctx) else _SCRIPT_CREATE_EXTENSIONS


def _web_project(ctx):
    return str(ctx.get("engineKind") or "roblox").strip().lower() in ("web", "mini_wx", "mini_tt")


def _text_types(ctx):
    if str(ctx.get("engineKind") or "").strip().lower() == "godot":
        return _TEXT | _GODOT_CREATE_EXTENSIONS
    return _WEB_TEXT if _web_project(ctx) else _TEXT


_PRIVATE = re.compile(
    r"secret|credential|password|passwd|token|api[_.-]?key|private[_.-]?key|service[_.-]?account|id_(rsa|ed25519)|"
    r"(^|[._-])(env|auth|keys?|cookies?|config|settings|keystore|pem|p12|pfx|netrc)([._-]|$)|"
    r"^(node_modules|__pycache__|venv|vendor|package(-lock)?\.json|setup\.py|pyproject\.toml)$",
    re.I,
)
_SECRET = re.compile(
    r"-----BEGIN [^\n]*PRIVATE KEY|\.ROBLOSECURITY|(?:Bearer|Basic)\s+[A-Za-z0-9_./+=-]{8,}|://[^/\s]+:[^/\s]+@|"
    r"(?:sk-|gh[pousr]_|github_pat_|AIza|AKIA|ASIA|xox[baprs]-)[\w-]{12,}|"
    r"(?:password|passwd|secret|token|api[_ -]?key|access[_ -]?key|private[_ -]?key|"
    r"authorization|credential|cookie|client[_ -]?secret|webhook)s?['\"]?\s*[:=]",
    re.I,
)


class _Denied(Exception):
    pass


class _ProjectError(_Denied):
    def __init__(self, error_code: str, message: str, hint: str = "") -> None:
        super().__init__(message)
        self.error_code = error_code
        self.hint = hint


def _require(condition, message="Invalid project tool arguments"):
    if not condition:
        raise _Denied(message)


def _hash(*values):
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def _allowed(part):
    if not (
        bool(part)
        and part.isprintable()
        and part == part.strip()
        and not part.startswith(".")
        and not _PRIVATE.search(part)
        and not _SECRET.search(part)
        and "\\" not in part
        and ":" not in part
    ):
        return False
    if not _use_posix_dirfd() and (part.endswith(".") or _WIN_RESERVED.match(part)):
        return False
    return True


def _win_directory(root, parts, data):
    _require(not _is_reparse_or_link(root) and root.is_dir(), "Project directory unavailable")
    root_resolved = root.resolve(strict=True)
    data_stat = data.stat() if data.exists() else None
    cur = root
    for item in [None, *parts]:
        if item is not None:
            cur = cur / item
            _require(not _is_reparse_or_link(cur), "Symlink or junction rejected")
            _require(cur.is_dir(), "Project directory unavailable")
            _require(cur.resolve(strict=True).is_relative_to(root_resolved), "Path escapes project root")
        if data_stat is not None:
            _require(not os.path.samestat(os.lstat(cur), data_stat), "Private runtime data")
    return cur


def _directory(stack, root, parts, data):
    if not _use_posix_dirfd():
        return _win_directory(root, parts, data)
    # Walk beneath the host root using pinned descriptors, never following a link.
    parent = None
    for item in [root, *parts]:
        parent = os.open(item, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        stack.callback(os.close, parent)
        _require(
            not data.exists() or not os.path.samestat(os.fstat(parent), data.stat()), "Private runtime data"
        )
    return parent


def _list(directory, parts, text_types=_TEXT):
    use_posix = _use_posix_dirfd()
    entries = []
    with os.scandir(directory) as items:
        for i, item in enumerate(items):
            if i >= 400 or len(entries) >= 100:
                return entries, True
            if not _allowed(item.name):
                continue
            if not use_posix and _is_reparse_or_link(Path(item.path)):
                continue
            # Windows DirEntry.stat() returns st_nlink=0 from FindFirstFileW; os.lstat() gets the real link count.
            info = item.stat(follow_symlinks=False) if use_posix else os.lstat(item.path)
            if stat.S_ISDIR(info.st_mode):
                kind = "directory"
            elif (
                stat.S_ISREG(info.st_mode)
                and info.st_nlink == 1
                and Path(item.name).suffix.lower() in text_types
                and info.st_size <= (_WEB_FILE_LIMIT if text_types is _WEB_TEXT else _LIMIT)
            ):
                kind = "file"
            else:
                continue
            entries.append({"path": "/".join([*parts, item.name]), "type": kind})
    return entries, False


def _validate(content, max_bytes=_LIMIT):
    size = len(content.encode())
    _require(size <= max_bytes, f"CONTENT_TOO_LARGE: {size} UTF-8 bytes, limit {max_bytes}.")
    _require("\0" not in content, "BINARY_CONTENT: UTF-8 text without NUL required.")
    _require(not _SECRET.search(content), "SENSITIVE_CONTENT: potential credential detected.")


def _version(info, content):
    # Include file identity to detect external replacements even with identical text.
    return _hash(info.st_dev, info.st_ino, info.st_mtime_ns, info.st_mode, content)


def _read(directory, filename, lock=None, lock_storage=None, max_bytes=_LIMIT):
    if not _use_posix_dirfd():
        child = directory / filename
        _require(not _is_reparse_or_link(child), "Symlink or junction rejected")
        info = os.lstat(child)
        _require(
            stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= max_bytes,
            "Expected a small regular file without links",
        )
        _require(
            child.resolve(strict=True).is_relative_to(directory.resolve(strict=True)),
            "Path escapes project directory",
        )
        if lock is not None and lock_storage is not None:
            _win_lock_path(lock_storage, str(child.resolve(strict=True)), lock)
        fd = os.open(str(child), os.O_RDONLY | getattr(os, "O_BINARY", 0))
        with os.fdopen(fd, "rb") as stream:
            content = stream.read(max_bytes + 1).decode("utf-8")
            current = os.lstat(child)
            _require(
                os.path.samestat(info, os.fstat(fd))
                and os.path.samestat(info, current)
                and info.st_ctime_ns == current.st_ctime_ns,
                "File changed during read",
            )
            _validate(content, max_bytes=max_bytes)
            return content, _version(info, content), info.st_mode & 0o777
    info = os.stat(filename, dir_fd=directory, follow_symlinks=False)
    _require(
        stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= max_bytes,
        "Expected a small regular file without links",
    )
    fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        if lock is not None:
            held = os.dup(fd)
            lock.callback(os.close, held)
            _fcntl.flock(held, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
        content = stream.read(max_bytes + 1).decode()
        current = os.stat(filename, dir_fd=directory, follow_symlinks=False)
        _require(
            os.path.samestat(info, os.fstat(fd))
            and os.path.samestat(info, current)
            and info.st_ctime_ns == current.st_ctime_ns,
            "File changed during read",
        )
        _validate(content, max_bytes=max_bytes)
        return content, _version(info, content), info.st_mode & 0o777


def _record(folder, token, scope):
    _require(re.fullmatch("project_[a-f0-9]{32}", token))
    if not _use_posix_dirfd():
        target = folder / token
        _require(not _is_reparse_or_link(target), "Symlink or junction rejected")
        try:
            fd = os.open(str(target), os.O_RDONLY | getattr(os, "O_BINARY", 0))
        except FileNotFoundError:
            return None
        with os.fdopen(fd, "rb") as stream:
            _require(stat.S_ISREG(os.fstat(fd).st_mode))
            record = json.loads(stream.read(_WEB_FILE_LIMIT * 8))
        _require(record["scope"] == scope, "Different project or session")
        return record
    try:
        fd = os.open(token, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        _require(stat.S_ISREG(os.fstat(fd).st_mode))
        record = json.loads(stream.read(_WEB_FILE_LIMIT * 8))
    _require(record["scope"] == scope, "Different project or session")
    return record


def _prepare(folder, token, record):
    # Exclusive creation reserves the call even across crashes. Never resend on ambiguity.
    if not _use_posix_dirfd():
        target = folder / token
        _require(not _is_reparse_or_link(target), "Symlink or junction rejected")
        fd = os.open(str(target), os.O_CREAT | os.O_WRONLY | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(record, stream)
            stream.flush()
            os.fsync(fd)
        return
    fd = os.open(token, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600, dir_fd=folder)
    with os.fdopen(fd, "w") as stream:
        json.dump(record, stream)
        stream.flush()
        os.fsync(fd)
    os.fsync(folder)


def _ok(summary, mutated=False, **data):
    return dict(ok=True, summary=summary, verified=True, mutated=mutated, **data)


def _snapshot(directory, filename, stack=None, lock_storage=None, *, max_bytes=_LIMIT):
    try:
        return _read(directory, filename, stack, lock_storage=lock_storage, max_bytes=max_bytes)
    except FileNotFoundError:
        return None, None, 0o600


def _remove_created_file_with_archive(
    *,
    live_file: Path,
    archive_file: Path,
    expected_version: str | None,
    max_bytes: int,
) -> None:
    """Undo a created file when the private journal is on another volume.

    ``os.rename`` is atomic only within one volume.  The old implementation
    rejected a perfectly valid project whenever the project and GameCraft data
    directories lived on different Windows drives.  Copying a verified backup
    to the journal volume, then re-checking the live file before unlinking it,
    preserves the no-overwrite and readback guarantees without pretending that
    a cross-volume rename is atomic.
    """
    _require(not _is_reparse_or_link(live_file), "Symlink or junction rejected")
    _require(not _is_reparse_or_link(archive_file), "Archive path unavailable")
    before, observed, _ = _snapshot(live_file.parent, live_file.name, max_bytes=max_bytes)
    _require(before is not None and observed == expected_version, "File changed before undo")
    archive_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    shutil.copyfile(str(live_file), str(archive_file))
    copied, _copied_version, _ = _snapshot(archive_file.parent, archive_file.name, max_bytes=max_bytes)
    # The archive has a new inode and therefore a different file version.  Its
    # content and byte-level identity are what must match the live snapshot.
    _require(copied == before, "Archive readback conflict")
    current, current_version, _ = _snapshot(live_file.parent, live_file.name, max_bytes=max_bytes)
    _require(current == before and current_version == observed, "File changed during undo")
    os.unlink(str(live_file))


def _stage(directory, content, mode, stack, *, max_bytes=_LIMIT):
    _validate(content, max_bytes=max_bytes)
    temp = ".gc-" + secrets.token_hex(16)
    if not _use_posix_dirfd():
        target = directory / temp
        fd = os.open(
            str(target),
            os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0),
            0o600,
        )
        identity = os.fstat(fd)

        def cleanup():
            with suppress(FileNotFoundError):
                if os.path.samestat(identity, os.lstat(target)):
                    os.unlink(str(target))

        stack.callback(cleanup)
        with os.fdopen(fd, "wb") as stream:
            stream.write(content.encode("utf-8"))
            stream.flush()
            os.fsync(fd)
            return temp, _version(os.fstat(fd), content)

    fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=directory)

    identity = os.fstat(fd)

    def cleanup():
        with suppress(FileNotFoundError):
            if os.path.samestat(identity, os.stat(temp, dir_fd=directory, follow_symlinks=False)):
                os.unlink(temp, dir_fd=directory)

    stack.callback(cleanup)
    with os.fdopen(fd, "wb") as stream:
        stream.write(content.encode())
        stream.flush()
        os.fchmod(fd, mode)
        os.fsync(fd)
        return temp, _version(os.fstat(fd), content)


def _build_write_change_metadata(op, path, before_text, after_text, base_version, version, written_bytes):
    # Include line terminators: changing only the final LF is still a write.
    old_lines = (before_text or "").splitlines(keepends=True)
    new_lines = (after_text or "").splitlines(keepends=True)
    old_bytes = len((before_text or "").encode("utf-8"))
    # Strip unchanged edges in linear time before aligning interior hunks.
    start, old_end, new_end = 0, len(old_lines), len(new_lines)
    while start < min(old_end, new_end) and old_lines[start] == new_lines[start]:
        start += 1
    while min(old_end, new_end) > start and old_lines[old_end-1] == new_lines[new_end-1]:
        old_end -= 1
        new_end -= 1
    a, b = old_lines[start:old_end], new_lines[start:new_end]
    span = max(len(a), len(b))
    first_changed = start + 1 if span else None
    last_changed = start + span if span else None
    if not a or not b:
        changed_count = span
    elif len(a) * len(b) <= 1_000_000:
        # Count replacements once. A shifted matching suffix is not an edit.
        changes = difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
        changed_count = sum(max(i2-i1, j2-j1) for tag, i1, i2, j1, j2 in changes if tag != "equal")
    elif set(a).isdisjoint(b):
        changed_count = span
    else:
        # Bound work under the project lock for large, repetitive diffs.
        # Report the envelope only, never pass off its size as an exact count.
        changed_count = None
    if before_text is None:
        if new_lines:
            changed_lines_str = f"L1-L{len(new_lines)} (+{len(new_lines)} lines)"
        else:
            changed_lines_str = "0 lines (empty file)"
    elif changed_count is None:
        changed_lines_str = f"L{first_changed}-L{last_changed} (change span, count unknown)"
    elif changed_count == 0:
        changed_lines_str = "no line changes"
    elif first_changed == last_changed:
        changed_lines_str = f"L{first_changed} (1 line changed)"
    else:
        changed_lines_str = f"L{first_changed}-L{last_changed} ({changed_count} lines changed)"
    if len(changed_lines_str) > 160:
        changed_lines_str = changed_lines_str[:157] + "..."
    summary = {
        "op": op,
        "path": path,
        "baseVersion": base_version,
        "version": version,
        "oldLineCount": len(old_lines),
        "newLineCount": len(new_lines),
        "oldBytes": old_bytes,
        "newBytes": written_bytes,
        "firstChangedLine": first_changed,
        "lastChangedLine": last_changed,
        "changedLineCount": changed_count,
    }
    return changed_lines_str, summary


def _patch_span(content, old, args):
    """Return a unique exact offset within the requested inclusive lines, never search beyond them."""
    lo, hi = 0, len(content)
    if "startLine" in args or "endLine" in args:
        lines = content.splitlines(keepends=True)
        height = len(old.splitlines())
        first = args.get("startLine")
        last = args.get("endLine")
        if first is None:
            first = last - height + 1
        if last is None:
            last = first + height - 1
        if first < 1 or last > len(lines):
            return -1
        lo = sum(map(len, lines[:first - 1]))
        hi = lo + sum(map(len, lines[first - 1:last]))
    pos = content.find(old, lo, hi)
    return pos if pos == content.rfind(old, lo, hi) else -1


def _patch_conflict(content, version, args, *, stale=False):
    """Use the authorized snapshot, not a second read that could race a save."""
    lines = content.splitlines()
    focus = args.get("startLine") or args.get("endLine")
    if focus is None:
        # For a missing unanchored match, locate a surviving line or prefix.
        old = args["oldText"]
        fragments = [old, *old.splitlines()[:4], old[:24], old[:8]]
        offset = next((pos for part in fragments if part.strip() and (pos := content.find(part)) >= 0), 0)
        focus = _line_number_at(content, offset)
    first = max(1, min(focus, len(lines)) - 3)
    last = min(len(lines), first + 6)
    rows = []
    for number in range(first, last + 1):
        line = lines[number - 1]
        rows.append(f"{number}: {line[:240]}" + ("…" if len(line) > 240 else ""))
    code = "VERSION_CONFLICT" if stale else "PATCH_MISMATCH"
    return dict(ok=False, verified=False, mutated=False, status="conflict", code=code, errorCode=code,
                path=args["path"], version=version,
                summary=("Version conflict; file unchanged" if stale else
                         "oldText must match exactly once in the requested range; file unchanged"),
                data=dict(path=args["path"], version=version, startLine=first, endLine=last,
                          totalLines=len(lines), contextExcerpt="\n".join(rows)))


def _write(name, args, ctx, pending, stack):
    use_posix = _use_posix_dirfd()
    root, data = ctx["root"], ctx["dataDir"]
    create, undo, replace_file = name == "project.create", name == "project.undo", name == "project.replace_file"
    fields = {
        "project.create": {"path", "content"},
        "project.undo": {"undoToken"},
        "project.patch": {"path", "baseVersion", "oldText", "newText"},
        "project.replace_file": {"path", "baseVersion", "content"},
    }
    optional = {"startLine", "endLine"} if name == "project.patch" else set()
    _require(args.keys() - optional == fields[name])
    _require(ctx.get("mode", "agent") == "agent", "Read-only context")
    ids = [ctx[k] for k in ("projectId", "sessionId", "runId", "callId")]
    _require(all(x is not None and str(x).strip() for x in ids), "Missing operation identifiers")
    info = root.stat()
    scope = _hash(str(root), info.st_dev, info.st_ino, *ids[:2])
    token = "project_" + _hash(scope, *ids[2:])[:32]
    digest = _hash(name, args)
    storage = data / ".project-ops"
    storage.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder = _directory(stack, storage, [], data)
    if use_posix:
        _require(os.fstat(folder).st_mode & 0o077 == 0, "Operation storage must be private")
    previous = _record(folder, token, scope)
    _require(not previous or previous["digest"] == digest, "Call ID already used with different arguments")
    original = {}
    if undo:
        original = _record(folder, args["undoToken"], scope)
        _require(
            original and original["tool"] in ("project.create", "project.patch", "project.replace_file", "project.commit_stage", "operation.recover"),
            "Invalid undo token",
        )
        if original["tool"] == "project.commit_stage":
            return _undo_committed_stage(original, args["undoToken"], token, digest, scope, ctx, folder, storage, pending, stack)
        path = original["path"]
    else:
        path = args["path"]
    parts = _parts(path)
    filename = parts[-1]
    suffix = Path(filename).suffix.lower()
    text_types = _text_types(ctx)
    limit = _WEB_FILE_LIMIT if _web_project(ctx) else _LIMIT
    if create:
        _require(suffix in create_extensions(ctx), "Unsupported project file")
        if _web_project(ctx):
            _require(args["content"].strip(), "Provide explicit file content")
            _validate(args["content"], max_bytes=limit)
            if len(parts) > 1:
                cur_dir = root
                for seg in parts[:-1]:
                    cur_dir = cur_dir / seg
                    _require(not _is_reparse_or_link(cur_dir), "Symlink directory not allowed")
                    if not cur_dir.exists():
                        cur_dir.mkdir(exist_ok=True)
    else:
        _require(suffix in text_types, "Unsupported project file")
    directory = _directory(stack, root, parts[:-1], data)
    if not use_posix:
        _win_lock_path(storage, str((directory / filename).resolve(strict=False)), stack)
    content, version, mode = _snapshot(directory, filename, stack if use_posix else None, max_bytes=limit)
    receipt = {"path": path, **({} if undo else {"undoToken": token})}
    archive = token + ".saved"
    if previous:
        _require(ctx["context_ok"](), "Project context changed")
        _require(previous["after"] == version, "Prior result not at current version; not retried")
        if version is None:
            _require(_read(folder, archive, max_bytes=limit)[1] == previous["baseVersion"], "Unconfirmed undo")
        if not undo:
            # The version was checked above. Reconstruct the original receipt
            # from the journal and disk without writing or granting a new undo.
            base = previous["baseVersion"]
            size = len(content.encode("utf-8"))
            lines, summary = _build_write_change_metadata(
                name, path, previous["before"], content, base, version, size
            )
            receipt.update(baseVersion=base, writtenBytes=size, changedLines=lines, changeSummary=summary)
        return _ok("Verified prior operation without writing", version=version, replayed=True, **receipt)

    # A verified restoration may be the base for the next undo in a multi-edit run.
    def restoration(v):
        return "project_" + _hash("restored", scope, path, v)[:32]

    restored = _record(folder, restoration(version), scope) if version else None
    logical = restored["version"] if restored else version
    patch_meta = None
    if create:
        _require(content is None, "Path already exists")
        _require(args["content"].strip(), "Provide explicit file content")
        updated = args["content"]
    elif undo:
        if not (version and original["after"] == logical):
            current_snap = _snapshot_raw(directory, filename, max_bytes=limit)
            diag = _build_conflict_diagnostics(
                original,
                current_snap,
                path=path,
                scope="operation",
                operation_id="",
                max_bytes=limit,
            )
            return {
                "ok": False,
                "verified": False,
                "mutated": False,
                "status": "conflict",
                "errorCode": "UNDO_CONFLICT",
                "summary": "撤回冲突：文件已被修改，当前版本保持不变。",
                "conflictDiagnostics": diag,
            }
        updated = original["before"]
    elif replace_file:
        _require(content is not None, "Path does not exist; use project.create")
        _require(args["baseVersion"] == version, "Version conflict; read again")
        _require(args["content"].strip(), "Provide explicit file content")
        _validate(args["content"], max_bytes=limit)
        _require(args["content"] != content, "content must differ from existing file")
        updated = args["content"]
    else:
        _require(content is not None, "Path does not exist; use project.create")
        if args["baseVersion"] != version:
            _require(ctx["context_ok"](), "Project context changed")
            return _patch_conflict(content, version, args, stale=True)
        old, new = args["oldText"], args["newText"]
        _require(bool(old) and bool(new), "oldText and newText must be non-empty strings")
        # Range and batch reads expose LF. Map only an unambiguous LF edit into
        # a uniformly CRLF source, after the strict version check above.
        rest = content.replace("\r\n", "")
        if "\r\n" in content and "\r" not in rest and "\n" not in rest:
            if "\n" in old and "\r" not in old:
                old = old.replace("\n", "\r\n")
            if "\n" in new and "\r" not in new:
                new = new.replace("\n", "\r\n")
        _require(old != new, "newText must differ from oldText")
        _require(
            max(len(old.encode()), len(new.encode())) <= _LIMIT,
            f"oldText/newText exceeds {_LIMIT} byte limit; split into smaller patches or modules",
        )
        start = _patch_span(content, old, args)
        if start < 0:
            _require(ctx["context_ok"](), "Project context changed")
            return _patch_conflict(content, version, args)
        updated = content[:start] + new + content[start + len(old):]
        patch_meta = _build_patch_meta(content, updated, old, new, start=start)

    temp, after = (None, None) if updated is None else _stage(directory, updated, mode, stack, max_bytes=limit)
    record_payload = dict(
        scope=scope,
        digest=digest,
        tool=name,
        path=path,
        before=content,
        baseVersion=version,
        logical=logical,
        after=after,
    )
    if patch_meta is not None:
        record_payload["patchMeta"] = patch_meta
    _prepare(folder, token, record_payload)
    if not undo and ctx.get("_recordWriteProof"):
        ctx["_recordWriteProof"]({"before":version,"after":after})
    if undo and after:
        _prepare(folder, restoration(after), dict(scope=scope, version=original["logical"]))
    _require(ctx["context_ok"](), "Project context changed")
    live = _directory(stack, root, parts[:-1], data)
    if temp:
        _require(_read(live, temp, max_bytes=limit)[1] == after, "Staged file changed")
    dir_stat = os.fstat(directory) if use_posix else os.lstat(directory)
    live_stat = os.fstat(live) if use_posix else os.lstat(live)
    _require(
        os.path.samestat(dir_stat, live_stat) and _snapshot(live, filename, max_bytes=limit)[1] == version,
        "File changed before commit",
    )
    written_bytes = len(updated.encode("utf-8")) if isinstance(updated, str) else 0
    if use_posix:
        if create:
            # Atomic publication without overwriting even a racing creator.
            os.link(temp, filename, src_dir_fd=live, dst_dir_fd=live, follow_symlinks=False)
        elif updated is None:
            os.rename(filename, archive, src_dir_fd=live, dst_dir_fd=folder)
        else:
            live_path = _dir_path_verified(root, parts[:-1], live)
            backup_path = live_path / (".gc-bak-" + secrets.token_hex(8))
            try:
                swap_res = _protected_swap_with_verification(
                    src=live_path / temp,
                    dst=live_path / filename,
                    backup_path=backup_path,
                    expected_before_sha256=hashlib.sha256(content.encode("utf-8")).hexdigest(),
                    expected_after_sha256=hashlib.sha256(updated.encode("utf-8")).hexdigest(),
                    data_dir=data,
                    rel_path=path,
                    max_bytes=limit,
                )
            finally:
                with suppress(FileNotFoundError, OSError):
                    if backup_path.exists():
                        os.unlink(str(backup_path))
            if not swap_res.get("ok"):
                if swap_res.get("partial"):
                    pending.update(receipt, mutated=True, status="partial")
                raise _ProjectError(
                    "STAGING_CONFLICT",
                    f"External modification detected during commit of {path}; preserved external content.",
                )
        pending.update(receipt, mutated=True, status="unknown")
        if create:
            os.unlink(temp, dir_fd=live)
        os.fsync(live)
        if updated is None:
            os.fsync(folder)
            _require(_read(folder, archive, max_bytes=limit)[1] == version, "Archive conflict")
    else:
        src_temp = str(live / temp) if temp else None
        dst_file = str(live / filename)
        dst_archive = str(folder / archive)
        cross_volume_undo = False
        if create:
            _require(not _is_reparse_or_link(live / filename), "Symlink or junction rejected")
            # Atomic publication without overwriting even a racing creator.
            os.link(src_temp, dst_file)
        elif updated is None:
            _require(not _is_reparse_or_link(live / filename), "Symlink or junction rejected")
            folder_stat = os.lstat(folder)
            live_dir_stat = os.lstat(live)
            if folder_stat.st_dev == live_dir_stat.st_dev:
                os.rename(dst_file, dst_archive)
            else:
                cross_volume_undo = True
                _remove_created_file_with_archive(
                    live_file=Path(dst_file),
                    archive_file=Path(dst_archive),
                    expected_version=version,
                    max_bytes=limit,
                )
        else:
            _require(not _is_reparse_or_link(live / filename), "Symlink or junction rejected")
            backup_path = live / (".gc-bak-" + secrets.token_hex(8))
            try:
                swap_res = _protected_swap_with_verification(
                    src=Path(src_temp),
                    dst=Path(dst_file),
                    backup_path=backup_path,
                    expected_before_sha256=hashlib.sha256(content.encode("utf-8")).hexdigest(),
                    expected_after_sha256=hashlib.sha256(updated.encode("utf-8")).hexdigest(),
                    data_dir=data,
                    rel_path=path,
                    max_bytes=limit,
                )
            finally:
                with suppress(FileNotFoundError, OSError):
                    if backup_path.exists():
                        os.unlink(str(backup_path))
            if not swap_res.get("ok"):
                if swap_res.get("partial"):
                    pending.update(receipt, mutated=True, status="partial")
                raise _ProjectError(
                    "STAGING_CONFLICT",
                    f"External modification detected during commit of {path}; preserved external content.",
                )
        pending.update(receipt, mutated=True, status="unknown")
        if create:
            os.unlink(src_temp)
        if updated is None:
            archived, archived_version, _ = _snapshot(folder, archive, max_bytes=limit)
            if cross_volume_undo:
                _require(archived == content, "Archive conflict")
            else:
                _require(archived_version == version, "Archive conflict")
    actual, observed, _ = _snapshot(live, filename, max_bytes=limit)
    _require(actual == updated and observed == after, "Readback conflict")
    extra_readback = {}
    if undo:
        if actual is None:
            extra_readback["readback"] = {"path": path, "restoredAction": "deleted", "version": None}
        else:
            changed_preview = ""
            if isinstance(content, str):
                old_lines = content.splitlines()
                new_lines = actual.splitlines()
                diffs = []
                for idx in range(max(len(old_lines), len(new_lines))):
                    ol = old_lines[idx] if idx < len(old_lines) else None
                    nl = new_lines[idx] if idx < len(new_lines) else None
                    if ol != nl:
                        diffs.append(f"L{idx + 1}: {nl if nl is not None else '<removed>'}")
                        if len(diffs) >= 6:
                            break
                changed_preview = "\n".join(diffs)[:400]
            extra_readback["readback"] = {
                "path": path,
                "restoredAction": "restored",
                "version": after,
                **({"changedLines": changed_preview} if changed_preview else {}),
            }
    else:
        changed_lines_meta, change_summary_meta = _build_write_change_metadata(
            name, path, content, actual, version, after, written_bytes
        )
        extra_readback["changedLines"] = changed_lines_meta
        extra_readback["changeSummary"] = change_summary_meta
    return _ok(
        f"{name} verified",
        mutated=True,
        baseVersion=version,
        version=after,
        writtenBytes=written_bytes,
        **receipt,
        **extra_readback,
    )


def _parts(path):
    parts = path.split("/")
    _require(
        len(path) <= 512 and len(parts) <= 24 and all(map(_allowed, parts)),
        "Invalid or private relative path",
    )
    return parts


_MAX_RANGE_JSON_CHARS = 28000


def _json_encoded_len(text: str) -> int:
    return len(json.dumps(text, ensure_ascii=False)) - 2


def _slice_by_char_and_json_budget(text: str, char_budget: int, json_budget: int) -> str:
    chunk = text[: max(1, char_budget)]
    if _json_encoded_len(chunk) <= json_budget:
        return chunk
    lo, hi = 1, len(chunk)
    best = 1
    while lo <= hi:
        mid = (lo + hi) // 2
        if _json_encoded_len(chunk[:mid]) <= json_budget:
            best = mid
            lo = mid + 1
        else:
            hi = mid - 1
    return chunk[:best]


def _read_range(directory, filename, path, args, active, *, json_budget: int | None = None, text_types=_TEXT):
    suffix = Path(filename).suffix.lower()
    _require(suffix in text_types, "Unsupported project file")
    start_raw = args.get("startLine", 1)
    end_raw = args.get("endLine", None)
    max_chars_raw = args.get("maxChars", 16000)
    cursor_raw = args.get("cursor", None)
    _require(
        type(start_raw) is int and start_raw >= 1,
        "startLine must be a positive integer",
    )
    _require(
        end_raw is None or (type(end_raw) is int and end_raw >= start_raw),
        "endLine must be an integer >= startLine",
    )
    _require(
        type(max_chars_raw) is int and 1 <= max_chars_raw <= 32000,
        "maxChars must be an integer in 1..32000",
    )
    _require(
        cursor_raw is None or isinstance(cursor_raw, str),
        "cursor must be a string",
    )
    content, version, _ = _read(directory, filename, max_bytes=_RANGE_LIMIT)
    _require(active(), "Project context changed")
    lines = content.splitlines()
    total_lines = len(lines)
    if total_lines == 0:
        _require(not cursor_raw, "Invalid cursor for empty file")
        return _ok(
            "Read empty file",
            path=path,
            version=version,
            startLine=1,
            endLine=0,
            totalLines=0,
            charOffset=0,
            content="",
            truncated=False,
            eof=True,
            nextStartLine=None,
            nextCursor=None,
        )

    start_line = start_raw
    start_char_offset = 0
    if cursor_raw is not None and cursor_raw.strip() != "":
        parts = cursor_raw.strip().split(":")
        _require(
            len(parts) == 4 and parts[0] == "v1" and parts[2].isdigit() and parts[3].isdigit(),
            f"Invalid cursor format: {cursor_raw}",
        )
        _, cur_ver, cur_line_str, cur_off_str = parts
        _require(cur_ver == version, "File changed since cursor was issued; please re-read from startLine")
        start_line = int(cur_line_str)
        start_char_offset = int(cur_off_str)
        _require(1 <= start_line <= total_lines, f"Cursor line {start_line} out of bounds (totalLines={total_lines})")
        line_len = len(lines[start_line - 1])
        _require(
            (start_char_offset == 0 and line_len == 0) or (0 <= start_char_offset < line_len),
            f"Cursor charOffset {start_char_offset} out of bounds for line {start_line} (len={line_len})",
        )
    else:
        _require(start_line <= total_lines, f"startLine {start_line} exceeds totalLines {total_lines}")

    if end_raw is not None:
        _require(end_raw >= start_line, "endLine must be >= cursor line")
        req_end = min(total_lines, end_raw)
    else:
        req_end = min(total_lines, start_line + 199)

    selected: list[str] = []
    used_chars = 0
    used_json_chars = 0
    actual_end = start_line - 1
    hit_char_cap = False
    next_cursor: str | None = None
    next_start: int | None = None
    cur_off = start_char_offset
    # Keep every Web/Mini range response safely under summarize()'s 12k JSON limit (even with long paths / CJK / escapes).
    # Let the existing versioned line/offset cursor describe any remaining text.
    if json_budget is None and text_types is _WEB_TEXT:
        json_budget = max(2000, 9500 - _json_encoded_len(path))
    for line_no in range(start_line, req_end + 1):
        full_line = lines[line_no - 1]
        line_text = full_line[cur_off:] if cur_off else full_line
        add_len = len(line_text) + (1 if selected else 0)
        add_json_len = _json_encoded_len(line_text) + (2 if selected else 0)
        eff_json_cap = _MAX_RANGE_JSON_CHARS if json_budget is None else max(1, min(_MAX_RANGE_JSON_CHARS, int(json_budget)))
        if selected and (
            used_chars + add_len > max_chars_raw
            or used_json_chars + add_json_len > eff_json_cap
        ):
            hit_char_cap = True
            next_start = line_no
            next_cursor = f"v1:{version}:{line_no}:0"
            break
        if not selected and (
            len(line_text) > max_chars_raw
            or _json_encoded_len(line_text) > eff_json_cap
        ):
            chunk = _slice_by_char_and_json_budget(line_text, max_chars_raw, eff_json_cap)
            selected.append(chunk)
            actual_end = line_no
            hit_char_cap = True
            next_off = cur_off + len(chunk)
            next_start = line_no
            next_cursor = f"v1:{version}:{line_no}:{next_off}"
            break
        selected.append(line_text)
        used_chars += add_len
        used_json_chars += add_json_len
        actual_end = line_no
        cur_off = 0

    if not hit_char_cap and actual_end < total_lines:
        next_start = actual_end + 1
        next_cursor = f"v1:{version}:{next_start}:0"
    truncated = next_cursor is not None
    return _ok(
        f"Read lines {start_line}-{actual_end} of {total_lines}",
        path=path,
        version=version,
        startLine=start_line,
        endLine=actual_end,
        totalLines=total_lines,
        charOffset=start_char_offset,
        content="\n".join(selected),
        truncated=truncated,
        eof=not truncated,
        nextStartLine=next_start,
        nextCursor=next_cursor,
    )


def _search_project(stack, root, data, args, active, text_types=_TEXT):
    query = args.get("query")
    _require(isinstance(query, str) and 1 <= len(query) <= 500, "query must be a non-empty string")
    rel_base = args.get("path", ".")
    _require(isinstance(rel_base, str) and len(rel_base) <= 512, "Invalid search path")
    glob_pat = args.get("glob", "")
    _require(isinstance(glob_pat, str) and len(glob_pat) <= 128, "Invalid glob pattern")
    use_regex = args.get("regex", False)
    case_sensitive = args.get("caseSensitive", False)
    max_results = args.get("maxResults", 50)
    _require(type(use_regex) is bool and type(case_sensitive) is bool, "regex and caseSensitive must be boolean")
    _require(type(max_results) is int and 1 <= max_results <= 100, "maxResults must be an integer in 1..100")

    flags = 0 if case_sensitive else re.IGNORECASE
    try:
        pattern = re.compile(query if use_regex else re.escape(query), flags)
    except re.error as exc:
        raise _ProjectError("INVALID_REGEX", f"Invalid regex: {exc}", "Fix regex syntax or set regex=false.")

    base_parts = [] if rel_base == "." else _parts(rel_base)
    use_posix = _use_posix_dirfd()

    matches: list[dict] = []
    files_scanned = 0
    truncated = False

    # Keep the exact identity read alongside each match. Never re-stat a newer
    # file and associate its version with text from an older snapshot.
    file_versions: dict[str, str] = {}

    def _scan_content(rel_posix: str, content: str, version: str) -> None:
        nonlocal truncated
        for idx, line in enumerate(content.splitlines(), 1):
            m = pattern.search(line)
            if not m:
                continue
            if len(file_versions) < 8 and len(rel_posix) <= 256:
                file_versions[rel_posix] = version
            matches.append(
                {
                    "path": rel_posix,
                    "line": idx,
                    "column": m.start() + 1,
                    "preview": line.strip()[:240],
                }
            )
            if len(matches) >= max_results:
                truncated = True
                return

    def _walk(dir_handle, parts):
        nonlocal files_scanned, truncated
        if len(matches) >= max_results or files_scanned >= _SEARCH_MAX_FILES or len(parts) >= 12:
            truncated = True
            return
        with os.scandir(dir_handle) as items:
            entries = sorted(items, key=lambda e: e.name)
        for item in entries:
            if len(matches) >= max_results or files_scanned >= _SEARCH_MAX_FILES:
                truncated = True
                return
            if not _allowed(item.name):
                continue
            if not use_posix and _is_reparse_or_link(Path(item.path)):
                continue
            try:
                info = item.stat(follow_symlinks=False) if use_posix else os.lstat(item.path)
            except OSError:
                continue
            rel_parts = [*parts, item.name]
            rel_posix = "/".join(rel_parts)
            if stat.S_ISDIR(info.st_mode):
                try:
                    with ExitStack() as sub_stack:
                        sub_dir = _directory(sub_stack, root, rel_parts, data)
                        _walk(sub_dir, rel_parts)
                except (_Denied, OSError):
                    continue
            elif (
                stat.S_ISREG(info.st_mode)
                and info.st_nlink == 1
                and Path(item.name).suffix.lower() in text_types
                and info.st_size <= _SEARCH_MAX_FILE_BYTES
            ):
                if glob_pat and not (fnmatch.fnmatch(item.name, glob_pat) or fnmatch.fnmatch(rel_posix, glob_pat)):
                    continue
                files_scanned += 1
                try:
                    content, version, _ = _read(dir_handle, item.name, max_bytes=_SEARCH_MAX_FILE_BYTES)
                except (_Denied, OSError, UnicodeDecodeError):
                    continue
                _scan_content(rel_posix, content, version)

    # Resolve an explicit single file or directory beneath its validated parent.
    # Never widen to adjacent files or the whole project on an invalid path.
    is_file = False
    parent = None
    leaf = ""
    if base_parts:
        try:
            parent = _directory(stack, root, base_parts[:-1], data)
        except FileNotFoundError:
            raise _ProjectError(
                "NOT_FOUND",
                f"Search parent directory for '{rel_base}' not found.",
                "Verify the relative path via project.list before retrying.",
            )
        except NotADirectoryError:
            raise _ProjectError(
                "INVALID_PATH",
                f"Search path '{rel_base}' traverses a non-directory segment.",
                "Pass a valid relative file or directory path.",
            )
        leaf = base_parts[-1]
        if not use_posix and _is_reparse_or_link(parent / leaf):
            raise _ProjectError(
                "ACCESS_DENIED",
                f"Search path '{rel_base}' is a symbolic link or reparse point.",
                "Use a regular project file or directory path.",
            )
        try:
            info = os.stat(leaf, dir_fd=parent, follow_symlinks=False) if use_posix else os.lstat(parent / leaf)
        except FileNotFoundError:
            raise _ProjectError(
                "NOT_FOUND",
                f"Search path '{rel_base}' not found.",
                "Check the exact relative path with project.list or search its parent directory.",
            )
        if stat.S_ISLNK(info.st_mode):
            raise _ProjectError(
                "ACCESS_DENIED",
                f"Search path '{rel_base}' is a symbolic link.",
                "Use a regular project file or directory path.",
            )
        is_file = stat.S_ISREG(info.st_mode)
        if is_file:
            if info.st_nlink != 1:
                raise _ProjectError(
                    "ACCESS_DENIED",
                    f"Search path '{rel_base}' has multiple hard links.",
                    "Use a standard single-link project file.",
                )
            if Path(leaf).suffix.lower() not in text_types:
                raise _ProjectError(
                    "UNSUPPORTED_FILE",
                    f"Unsupported search file '{rel_base}'.",
                    f"Allowed text extensions: {', '.join(sorted(text_types))}.",
                )
            if info.st_size > _SEARCH_MAX_FILE_BYTES:
                raise _ProjectError(
                    "FILE_TOO_LARGE",
                    f"Search file '{rel_base}' exceeds {_SEARCH_MAX_FILE_BYTES} bytes.",
                    "Use project.read_range to inspect large files in slices.",
                )
    if is_file and parent is not None:
        if not glob_pat or fnmatch.fnmatch(leaf, glob_pat) or fnmatch.fnmatch(rel_base, glob_pat):
            try:
                content, version, _ = _read(parent, leaf, max_bytes=_SEARCH_MAX_FILE_BYTES)
            except UnicodeDecodeError:
                raise _ProjectError(
                    "UNSUPPORTED_FILE",
                    f"Search file '{rel_base}' is not valid UTF-8 text.",
                    "Target a UTF-8 source file.",
                )
            files_scanned = 1
            _scan_content(rel_base, content, version)
    else:
        start_dir = _directory(stack, root, base_parts, data)
        _walk(start_dir, base_parts)
    _require(active(), "Project context changed")
    return _ok(
        f"Found {len(matches)} matches across {files_scanned} files",
        query=query,
        path=rel_base,
        matches=matches,
        fileVersions=file_versions,
        totalMatches=len(matches),
        filesScanned=files_scanned,
        truncated=truncated,
    )


def _classify_read_error(exc: Exception) -> str:
    msg = str(exc).lower()
    if isinstance(exc, FileNotFoundError) or "not found" in msg or "no such file" in msg:
        return "NOT_FOUND"
    if "unsupported" in msg:
        return "UNSUPPORTED_FILE"
    if "symlink" in msg or "secret" in msg or "outside" in msg or "unauthorized" in msg or "invalid path" in msg:
        return "ACCESS_DENIED"
    return "READ_ERROR"


def _read_many(stack, root, data, args, active, text_types=_TEXT):
    _require(args.keys() <= {"paths", "startLine", "endLine", "maxChars"})
    paths = args.get("paths")
    _require(
        isinstance(paths, list) and 1 <= len(paths) <= 4 and all(isinstance(p, str) and bool(p.strip()) for p in paths),
        "paths must be a list of 1..4 non-empty file paths",
    )
    start_raw = args.get("startLine", 1)
    end_raw = args.get("endLine", None)
    max_chars_raw = args.get("maxChars", 16000)
    _require(type(start_raw) is int and start_raw >= 1, "startLine must be a positive integer")
    _require(end_raw is None or (type(end_raw) is int and end_raw >= start_raw), "endLine must be an integer >= startLine")
    _require(type(max_chars_raw) is int and 1 <= max_chars_raw <= 32000, "maxChars must be an integer in 1..32000")

    budget_cap = 9500 if text_types is _WEB_TEXT else (_MAX_RANGE_JSON_CHARS - 600)
    remaining_json = budget_cap
    items: list[dict[str, Any]] = []
    ok_count = 0
    fail_count = 0

    for index, p in enumerate(paths):
        _require(active(), "Project context changed")
        item_overhead = 260 + _json_encoded_len(p)
        # Reserve room for each still-unread file and its cursor. A short
        # file donates its unused share to the rest of this batch.
        reserve = sum(260 + _json_encoded_len(q) for q in paths[index:])
        avail_json = (remaining_json - reserve) // (len(paths) - index)
        if avail_json <= 32:
            fail_count += 1
            items.append(
                {
                    "path": p,
                    "ok": False,
                    "revision": None,
                    "content": "",
                    "truncated": False,
                    "nextCursor": None,
                    "eof": False,
                    "errorCode": "BUDGET_EXCEEDED",
                    "error": "Shared JSON response budget exhausted",
                }
            )
            continue
        item_char_cap = min(max_chars_raw, avail_json)
        try:
            parts = _parts(p)
            directory = _directory(stack, root, parts[:-1], data)
            sub_args: dict[str, Any] = {"path": p, "startLine": start_raw, "maxChars": item_char_cap}
            if end_raw is not None:
                sub_args["endLine"] = end_raw
            res = _read_range(directory, parts[-1], p, sub_args, active, json_budget=avail_json, text_types=text_types)
            d = res.get("data") if isinstance(res.get("data"), dict) else res
            content_str = str(d.get("content") or "")
            remaining_json -= _json_encoded_len(content_str) + item_overhead
            ok_count += 1
            items.append(
                {
                    "path": p,
                    "ok": True,
                    "revision": d.get("version"),
                    "content": content_str,
                    "truncated": bool(d.get("truncated", False)),
                    "nextCursor": d.get("nextCursor"),
                    "eof": bool(d.get("eof", False)),
                    "startLine": d.get("startLine"),
                    "endLine": d.get("endLine"),
                    "totalLines": d.get("totalLines"),
                    "errorCode": None,
                    "error": None,
                }
            )
        except (_Denied, OSError, ValueError, TypeError) as exc:
            fail_count += 1
            items.append(
                {
                    "path": p,
                    "ok": False,
                    "revision": None,
                    "content": "",
                    "truncated": False,
                    "nextCursor": None,
                    "eof": False,
                    "errorCode": _classify_read_error(exc),
                    "error": str(exc),
                }
            )

    _require(active(), "Project context changed")
    if ok_count == 0:
        return {
            "ok": False,
            "mutated": False,
            "verified": False,
            "status": "rejected",
            "summary": f"Failed to read all {len(paths)} files",
            "data": {"items": items, "succeeded": 0, "failed": fail_count, "budgetChars": budget_cap},
        }
    status = "partial" if fail_count > 0 else "ok"
    res = _ok(
        f"Read {ok_count}/{len(paths)} files" + (" (partial)" if fail_count else ""),
        items=items,
        succeeded=ok_count,
        failed=fail_count,
        budgetChars=budget_cap,
    )
    res["status"] = status
    return res


def _stage_storage_dir(stack, data: Path) -> Path:
    use_posix = _use_posix_dirfd()
    storage = data / ".project-stages"
    storage.mkdir(mode=0o700, parents=True, exist_ok=True)
    _require(not _is_reparse_or_link(storage), "Private stage storage unavailable")
    if use_posix:
        fd = _directory(stack, storage, [], data)
        _require(os.fstat(fd).st_mode & 0o077 == 0, "Stage storage must be private")
    return storage


def _stage_file_write_atomic(storage: Path, stage_id: str, manifest: dict) -> None:
    _require(bool(_STAGE_ID_RE.fullmatch(stage_id)), "Invalid stageId")
    target = storage / f"{stage_id}.json"
    _require(not _is_reparse_or_link(target), "Symlink or junction rejected")
    tmp = storage / f".{stage_id}.{secrets.token_hex(6)}.tmp"
    raw = json.dumps(manifest, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    fd = os.open(str(tmp), os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(str(tmp), str(target))
    except BaseException:
        with suppress(OSError):
            os.unlink(str(tmp))
        raise


def _stage_file_load(storage: Path, stage_id: str, scope: str) -> dict:
    _require(isinstance(stage_id, str) and bool(_STAGE_ID_RE.fullmatch(stage_id)), "Invalid stageId")
    target = storage / f"{stage_id}.json"
    _require(not _is_reparse_or_link(target), "Symlink or junction rejected")
    try:
        fd = os.open(str(target), os.O_RDONLY | getattr(os, "O_BINARY", 0))
    except FileNotFoundError:
        raise _ProjectError("NOT_FOUND", f"Stage '{stage_id}' not found.")
    with os.fdopen(fd, "rb") as stream:
        _require(stat.S_ISREG(os.fstat(fd).st_mode))
        manifest = json.loads(stream.read(_STAGE_MAX_TOTAL_BYTES * 8))
    _require(isinstance(manifest, dict) and manifest.get("scope") == scope, "Different project or session")
    return manifest


def _stage_scope(ctx: dict) -> tuple[str, list]:
    root = ctx["root"]
    ids = [ctx.get(k) for k in ("projectId", "sessionId")]
    _require(all(x is not None and str(x).strip() for x in ids), "Missing project or session identifier")
    info = root.stat()
    return _hash(str(root), info.st_dev, info.st_ino, *ids[:2]), ids


def _stage_manifest_digest(items: list[dict]) -> str:
    canonical = sorted(
        [
            {
                "op": it["op"],
                "path": it["path"],
                "beforeVersion": it.get("beforeVersion"),
                "afterDigest": it["afterDigest"],
                "bytes": it["bytes"],
            }
            for it in items
        ],
        key=lambda x: x["path"],
    )
    return _hash("stage_manifest_v1", canonical)


def _stage_allowed_ext(op: str, filename: str, ctx: dict) -> bool:
    suffix = Path(filename).suffix.lower()
    if op == "create":
        return suffix in create_extensions(ctx)
    return suffix in _text_types(ctx)


def _apply_crlf_safe_patch(content: str, old: str, new: str) -> str:
    _require(bool(old) and bool(new), "oldText and newText must be non-empty strings")
    rest = content.replace("\r\n", "")
    if "\r\n" in content and "\r" not in rest and "\n" not in rest:
        if "\n" in old and "\r" not in old:
            old = old.replace("\n", "\r\n")
        if "\n" in new and "\r" not in new:
            new = new.replace("\n", "\r\n")
    _require(old != new, "newText must differ from oldText")
    _require(
        max(len(old.encode()), len(new.encode())) <= _LIMIT,
        f"oldText/newText exceeds {_LIMIT} byte limit; split into smaller patches or modules",
    )
    _require(
        content.find(old) >= 0 and content.find(old) == content.rfind(old),
        "oldText must match exactly once",
    )
    return content.replace(old, new, 1)


def _read_live_for_stage(root: Path, data: Path, path: str, limit: int) -> tuple[str | None, str | None, int]:
    parts = _parts(path)
    with ExitStack() as sub:
        try:
            parent = _directory(sub, root, parts[:-1], data)
        except FileNotFoundError:
            return None, None, 0o600
        return _snapshot(parent, parts[-1], max_bytes=limit)


def verified_batch_diff_detail(ctx, token, path):
    """Read one small text delta while the exact committed file remains current.

    Never relaxes the version guard. Returns a structured dict so callers can
    distinguish a missing/invalid batch record from a historical batch whose
    target file has since moved to a newer version.
    """
    try:
        root, data = ctx["root"], ctx["dataDir"]
        scope, _ = _stage_scope(ctx)
        _require(ctx["context_ok"]() and isinstance(path, str) and bool(path))
        _parts(path)
        _require(Path(path).suffix.lower() in _text_types(ctx))
        with ExitStack() as stack:
            folder = _directory(stack, data / ".project-ops", [], data)
            original = _record(folder, token, scope)
            _require(original and original.get("tool") == "project.commit_stage")
            rows = [x for x in original["items"] if x.get("path") == path]
            _require(len(rows) == 1 and rows[0].get("op") in ("patch", "replace"))
            before = rows[0]["beforeContent"]
            expected_after = rows[0].get("afterVersion")
            limit = _WEB_FILE_LIMIT if _web_project(ctx) else _LIMIT
            _require(isinstance(before, str))
            _validate(before, max_bytes=limit)
            now, version, _ = _read_live_for_stage(root, data, path, limit)
            if now is None or not version:
                return {
                    "ok": False,
                    "code": "batch_diff_unavailable",
                    "staleBatchQuery": False,
                    "path": path,
                    "diff": None,
                }
            if version != expected_after:
                return {
                    "ok": False,
                    "code": "batch_diff_stale",
                    "errorCode": "STALE_BATCH_VERSION_MISMATCH",
                    "staleBatchQuery": True,
                    "staleReason": "superseded_by_newer_version",
                    "path": path,
                    "expectedBatchAfterVersion": str(expected_after or ""),
                    "currentVersion": str(version),
                    "applicableScope": "historical_batch_pre_current_write",
                    "needsReverify": True,
                    "diff": None,
                }
            _validate(now, max_bytes=limit)
            # Bound the diff work and output. Never return full file snapshots or private handles.
            _require(max(before.count("\n"), now.count("\n")) <= 5000)
            lines = list(difflib.unified_diff(before.splitlines(), now.splitlines(), n=0, lineterm=""))
            _require(2 < len(lines) <= 64)
            delta = "\n".join(lines[2:])
            _require(0 < len(delta) <= 4000 and ctx["context_ok"]())
            _validate(delta, max_bytes=8192)
            return {
                "ok": True,
                "staleBatchQuery": False,
                "path": path,
                "version": version,
                "diff": {"path": path, "version": version, "diffPreview": delta},
            }
    except (_Denied, OSError, ValueError, KeyError, TypeError, AttributeError):
        return {
            "ok": False,
            "code": "batch_diff_unavailable",
            "staleBatchQuery": False,
            "path": path if isinstance(path, str) else "",
            "diff": None,
        }


def verified_batch_diff(ctx, token, path):
    """Read one small text delta only while the exact committed file remains current."""
    detail = verified_batch_diff_detail(ctx, token, path)
    return detail["diff"] if detail.get("ok") else None


def _ownership_matches(item: dict, cur_ver: str | None, *, live_ident: dict | None = None) -> bool:
    """Return True only when the live file provably matches this batch's AI-written artifact.

    For `op == "create"`, content match alone is insufficient: when `afterIdentity` was recorded,
    `st_dev`/`st_ino` must also match so an externally deleted-and-recreated file is preserved.
    """
    expected_after_ver = item.get("afterVersion")
    expected_staged_ver = item.get("expectedAfterVersion")
    after_ident = item.get("afterIdentity")
    if item.get("op") == "create" and isinstance(after_ident, dict):
        if not isinstance(live_ident, dict):
            return False
        if (
            live_ident.get("st_dev") != after_ident.get("st_dev")
            or live_ident.get("st_ino") != after_ident.get("st_ino")
        ):
            return False
    # Matching bytes cannot establish ownership of a replacement file. The
    # pre-publish version includes identity and is durable before the swap.
    return bool(cur_ver and cur_ver == (expected_after_ver or expected_staged_ver))


def _remove_interrupted_create_link(directory, filename, item):
    """Finish only the temp unlink interrupted between link() and unlink()."""
    temp = item.get("publishTemp")
    if item.get("publishState") != "publishing" or not isinstance(temp, str) or not re.fullmatch(r"\.gc-[a-f0-9]{32}", temp):
        return
    try:
        staged = _dir_entry_lstat(directory, temp)
        target = _dir_entry_lstat(directory, filename)
    except FileNotFoundError:
        return
    # Never weaken the normal no-hardlinks read guard. Only drop our private
    # alias of the exact staged inode. Read back the actual bytes afterwards.
    if (not stat.S_ISREG(staged.st_mode) or staged.st_nlink != 2 or target.st_nlink != 2
            or not os.path.samestat(staged, target)
            or _version(staged, item["afterContent"]) != item.get("expectedAfterVersion")):
        return
    if _use_posix_dirfd():
        os.unlink(temp, dir_fd=directory)
        os.fsync(directory)
    else:
        os.unlink(str(directory / temp))


def _revert_applied_items(
    applied_items: list[dict],
    *,
    root: Path,
    data: Path,
    limit: int,
    ctx: dict,
    reason_prefix: str = "external_modification_during_rollback",
) -> tuple[list[dict], list[dict], list[dict]]:
    """Reverse-order rollback that only touches files still matching this batch's AI artifact.

    Returns `(rolled_back, conflicts, read_errors)`.
    - `conflicts`: live file differs from our AI artifact (third-party edit preserved).
    - `read_errors`: I/O error prevented confirming/restoring ownership (state must be `unknown`).
    """
    rolled_back: list[dict] = []
    conflicts: list[dict] = []
    read_errors: list[dict] = []
    use_posix = _use_posix_dirfd()
    for item in reversed(applied_items):
        p = item["path"]
        parts = _parts(p)
        try:
            with ExitStack() as rev_stack:
                live_dir = _directory(rev_stack, root, parts[:-1], data)
                if item["op"] == "create":
                    _remove_interrupted_create_link(live_dir, parts[-1], item)
                cur_content, cur_ver, _ = _snapshot(live_dir, parts[-1], max_bytes=limit)
                live_ident = None
                if cur_ver is not None:
                    with suppress(OSError):
                        live_ident = _file_identity(_dir_entry_lstat(live_dir, parts[-1]))
                if item["op"] == "create" and cur_ver is None:
                    rolled_back.append({"path": p, "restoredAction": "already_absent", "version": None})
                    continue
                if item["op"] != "create" and cur_content == item.get("beforeContent") and cur_ver in (
                    item.get("beforeVersion"),
                    item.get("restoredVersion"),
                ):
                    rolled_back.append({"path": p, "restoredAction": "already_original", "version": cur_ver})
                    continue
                if not _ownership_matches(item, cur_ver, live_ident=live_ident):
                    conflicts.append(
                        {
                            "path": p,
                            "reason": reason_prefix,
                            "expectedVersion": item.get("afterVersion") or item.get("expectedAfterVersion"),
                            "actualVersion": cur_ver,
                        }
                    )
                    continue
                if item["op"] == "create":
                    _, re_ver, _ = _snapshot(live_dir, parts[-1], max_bytes=limit)
                    re_ident = None
                    if re_ver is not None:
                        with suppress(OSError):
                            re_ident = _file_identity(_dir_entry_lstat(live_dir, parts[-1]))
                    if not _ownership_matches(item, re_ver, live_ident=re_ident):
                        conflicts.append(
                            {
                                "path": p,
                                "reason": reason_prefix,
                                "expectedVersion": item.get("afterVersion") or item.get("expectedAfterVersion"),
                                "actualVersion": re_ver,
                            }
                        )
                        continue
                    if use_posix:
                        os.unlink(parts[-1], dir_fd=live_dir)
                        os.fsync(live_dir)
                    else:
                        target_file = live_dir / parts[-1]
                        _require(not _is_reparse_or_link(target_file), "Symlink or junction rejected")
                        os.unlink(str(target_file))
                    _, check_ver, _ = _snapshot(live_dir, parts[-1], max_bytes=limit)
                    _require(check_ver is None, "Rollback readback conflict")
                    rolled_back.append({"path": p, "restoredAction": "deleted", "version": None})
                else:
                    before_text = item["beforeContent"]
                    temp, restored_ver = _stage(live_dir, before_text, item.get("mode", 0o600), rev_stack, max_bytes=limit)
                    expected_after_sha = hashlib.sha256((cur_content or "").encode("utf-8")).hexdigest()
                    before_sha = hashlib.sha256(before_text.encode("utf-8")).hexdigest()
                    live_dir_path = _dir_path_verified(root, parts[:-1], live_dir)
                    backup_path = live_dir_path / (".gc-rbbak-" + secrets.token_hex(8))
                    try:
                        swap_res = _protected_swap_with_verification(
                            src=live_dir_path / temp,
                            dst=live_dir_path / parts[-1],
                            backup_path=backup_path,
                            expected_before_sha256=expected_after_sha,
                            expected_after_sha256=before_sha,
                            data_dir=data,
                            rel_path=p,
                            max_bytes=limit,
                        )
                    finally:
                        with suppress(FileNotFoundError, OSError):
                            if backup_path.exists():
                                os.unlink(str(backup_path))
                    if not swap_res.get("ok"):
                        conflicts.append(
                            {
                                "path": p,
                                "reason": reason_prefix,
                                "conflictCopies": swap_res.get("conflictCopies") or [],
                            }
                        )
                        continue
                    actual_text, actual_ver, _ = _snapshot(live_dir, parts[-1], max_bytes=limit)
                    _require(actual_text == before_text and actual_ver == restored_ver, "Rollback readback conflict")
                    item["restoredVersion"] = actual_ver
                    item["publishState"] = "rolled_back"
                    rolled_back.append({"path": p, "restoredAction": "restored", "version": actual_ver})
        except Exception as exc:
            read_errors.append({"path": p, "reason": "rollback_read_error", "error": str(exc)[:180]})
    return rolled_back, conflicts, read_errors


def reconcile_pending_stage_journals(
    data_dir: Path,
    root: Path,
    *,
    project_id: str = "",
    session_id: str = "",
    run_id: str = "",
    stage_id: str = "",
    operation_id: str = "",
    fingerprint: str = "",
    engine_kind: str = "web",
) -> list[dict]:
    """Reconcile interrupted commit journals bound to explicit project/session/run/stage identity.

    Never scans unrelated projects, never overwrites third-party edits, and refuses recreated files.
    """
    storage = Path(data_dir) / ".project-stages"
    if not storage.is_dir() or _is_reparse_or_link(storage):
        return []
    limit = _WEB_FILE_LIMIT if str(engine_kind).lower() in ("web", "mini_wx", "mini_tt") else _LIMIT
    root_path = Path(root).resolve()
    root_stat = root_path.stat()
    expected_root_ident = (str(root_path), int(root_stat.st_dev), int(root_stat.st_ino))
    reports: list[dict] = []
    ctx = {"projectId": project_id, "sessionId": session_id, "engineKind": engine_kind, "root": root_path, "dataDir": Path(data_dir)}
    if stage_id and not _STAGE_ID_RE.fullmatch(stage_id):
        return []
    entries = [storage / f"{stage_id}.json"] if stage_id else sorted(storage.glob("stage_*.json"))
    for entry in entries:
        if not entry.is_file() or _is_reparse_or_link(entry):
            continue
        try:
            manifest = json.loads(entry.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(manifest, dict):
            continue
        if project_id and manifest.get("projectId") != project_id:
            continue
        if session_id and manifest.get("sessionId") != session_id:
            continue
        if run_id and manifest.get("runId") != run_id:
            continue
        man_root_id = manifest.get("rootIdentity")
        if man_root_id != list(expected_root_ident):
            continue
        sid_val = entry.stem
        if not _STAGE_ID_RE.fullmatch(sid_val) or manifest.get("stageId") != sid_val:
            continue
        state = str(manifest.get("state") or "")
        if state not in ("committing", "publishing", "rolling_back", "unknown"):
            continue
        # A pre-upgrade sent operation may lack its stageId. Never attribute
        # other pending manifests from the same run to this operation.
        if operation_id:
            if manifest.get("commitOperationId", operation_id) != operation_id:
                continue
            args = {"stageId": sid_val, "manifestDigest": manifest.get("manifestDigest")}
            if operation_digest(["project.commit_stage", args]) != fingerprint:
                continue
            try:
                if _stage_manifest_digest(manifest["items"]) != args["manifestDigest"]:
                    continue
            except (KeyError, TypeError):
                continue
        candidates = [
            it
            for it in (manifest.get("items") or [])
            if isinstance(it, dict) and (it.get("published") or it.get("applied") or it.get("publishState") in ("publishing", "published", "verified"))
        ]
        rolled_back, conflicts, read_errors = _revert_applied_items(
            candidates,
            root=root_path,
            data=Path(data_dir),
            limit=limit,
            ctx=ctx,
            reason_prefix="external_modification_during_recovery",
        )
        final_state = "unknown" if read_errors else ("partial" if conflicts else "rolled_back")
        manifest["state"] = final_state
        manifest["rolledBack"] = rolled_back
        manifest["conflicts"] = conflicts + read_errors
        manifest["reconciledAt"] = time.time()
        try:
            _stage_file_write_atomic(storage, sid_val, manifest)
        except Exception:
            pass
        if rolled_back:
            _invalidate_after_stage_change(ctx, root_path)
        reports.append(
            {
                "stageId": sid_val,
                "previousState": state,
                "state": final_state,
                "rolledBack": rolled_back,
                "conflicts": conflicts,
                "readErrors": read_errors,
                "retryable": final_state == "unknown",
                "affectedFiles": sorted({*(e["path"] for e in read_errors), *(c["path"] for c in conflicts)}),
            }
        )
    return reports


def _undo_committed_stage(original, undo_token, token, digest, scope, ctx, folder, storage, pending, stack):
    root, data = ctx["root"], ctx["dataDir"]
    limit = _WEB_FILE_LIMIT if _web_project(ctx) else _LIMIT
    items = list(original.get("items") or [])
    _require(items, "Empty committed stage record")
    _require(ctx["context_ok"](), "Project context changed")
    use_posix = _use_posix_dirfd()
    if not use_posix:
        for p in sorted(it["path"] for it in items):
            parts = _parts(p)
            _win_lock_path(storage, str((root.joinpath(*parts)).resolve(strict=False)), stack)
    else:
        for p in sorted(it["path"] for it in items):
            parts = _parts(p)
            with suppress(FileNotFoundError):
                parent = _directory(stack, root, parts[:-1], data)
                _snapshot(parent, parts[-1], stack, max_bytes=limit)
    rolled_back, conflicts, read_errors = _revert_applied_items(
        items,
        root=root,
        data=data,
        limit=limit,
        ctx=ctx,
        reason_prefix="external_modification_before_undo",
    )
    all_issues = conflicts + read_errors
    if rolled_back:
        pending["mutated"] = True
        _invalidate_after_stage_change(ctx, root)
    _prepare(
        folder,
        token,
        dict(
            scope=scope,
            digest=digest,
            tool="project.undo",
            path=",".join(it["path"] for it in items),
            targetUndoToken=undo_token,
            rolledBack=rolled_back,
            conflicts=all_issues,
        ),
    )
    if read_errors:
        return {
            "ok": False,
            "verified": False,
            "mutated": True,
            "status": "unknown",
            "errorCode": "UNKNOWN_COMMIT",
            "summary": f"批量撤销状态未知：已恢复 {len(rolled_back)} 项，{len(read_errors)} 项无法确认读回。",
            "rolledBack": rolled_back,
            "conflicts": all_issues,
            "affectedFiles": [e["path"] for e in read_errors],
        }
    if conflicts:
        status = "partial" if rolled_back else "conflict"
        return {
            "ok": False,
            "verified": False,
            "mutated": bool(rolled_back),
            "status": status,
            "errorCode": "STAGING_CONFLICT",
            "summary": f"批量撤销部分完成：已恢复 {len(rolled_back)} 项，保留 {len(conflicts)} 项冲突文件。",
            "rolledBack": rolled_back,
            "conflicts": conflicts,
        }
    return _ok(
        f"project.undo verified ({len(rolled_back)} files)",
        mutated=True,
        rolledBack=rolled_back,
        conflicts=[],
        readback={"path": ",".join(r["path"] for r in rolled_back), "restoredAction": "batch_restored"},
    )


def _file_write_denial(ctx, paths, *, preview=False):
    """Recheck live restrictions without changing the approved tool arguments."""
    from .authz import is_read_only, locked_project_path

    target = ""
    if ctx.get("worker"):
        code, reason = "worker_forbidden", "后台工作任务无权暂存、提交或恢复文件。"
    elif not preview and (is_read_only(ctx) or ctx.get("readOnly") is True):
        code, reason = "read_only", "当前为只读模式，禁止写入。"
    else:
        target = locked_project_path(ctx, paths)
        if not target:
            return None
        code, reason = "locked", f"目标已锁定，禁止修改：{target}"
    return dict(ok=False, verified=False, mutated=False, status="rejected",
                code=code, errorCode=code.upper(), target=target, summary=reason)


def _stage_paths(items: list[dict]) -> list[str]:
    paths = []
    for item in items:
        _require(isinstance(item, dict), "Each stage item must be an object")
        path = item.get("path")
        _require(isinstance(path, str) and bool(path.strip()), "Each stage item requires a relative path")
        _parts(path)
        paths.append(path)
    return paths


def _stage_op(name: str, args: dict, ctx: dict, pending: dict, stack: ExitStack) -> dict:
    root, data = ctx["root"], ctx["dataDir"]
    use_posix = _use_posix_dirfd()
    limit = _WEB_FILE_LIMIT if _web_project(ctx) else _LIMIT
    scope, _ids = _stage_scope(ctx)
    scope_epoch = int(ctx.get("scopeEpoch") or 0)
    storage = _stage_storage_dir(stack, data)

    if name == "project.stage_info":
        _require(args.keys() <= {"stageId", "cursor"})
        stage_id = args.get("stageId")
        manifest = _stage_file_load(storage, stage_id, scope)
        cursor_raw = args.get("cursor")
        offset = 0
        if cursor_raw is not None and str(cursor_raw).strip() != "":
            _require(str(cursor_raw).isdigit(), "Invalid cursor")
            offset = int(str(cursor_raw))
        items = list(manifest.get("items") or [])
        _require(0 <= offset <= len(items), "Cursor out of bounds")
        page = items[offset : offset + 4]
        changes = []
        conflicts = list(manifest.get("conflicts") or [])
        for it in page:
            _, live_ver, _ = _read_live_for_stage(root, data, it["path"], limit)
            if manifest.get("state") == "prepared" and live_ver != it.get("beforeVersion"):
                conflicts.append(
                    {
                        "path": it["path"],
                        "reason": "stale_base_version",
                        "expectedVersion": it.get("beforeVersion"),
                        "actualVersion": live_ver,
                    }
                )
            changes.append(
                {
                    "op": it["op"],
                    "path": it["path"],
                    "beforeVersion": it.get("beforeVersion"),
                    "afterDigest": it["afterDigest"],
                    "bytes": it["bytes"],
                    "applied": bool(it.get("applied", False)),
                }
            )
        next_cursor = str(offset + len(page)) if offset + len(page) < len(items) else None
        return _ok(
            f"Stage {stage_id} ({manifest.get('state')}, {len(items)} files)",
            stageId=stage_id,
            state=manifest.get("state"),
            manifestDigest=manifest.get("manifestDigest"),
            scopeEpoch=manifest.get("scopeEpoch", scope_epoch),
            expiresAt=manifest.get("expiresAt"),
            changes=changes,
            conflicts=conflicts,
            totalFiles=len(items),
            nextCursor=next_cursor,
        )

    _require(ctx.get("mode", "agent") == "agent", "Read-only context")
    _require(not ctx.get("worker"), "Worker cannot modify staged files")
    _require(ctx["context_ok"](), "Project context changed")

    if name == "project.discard_stage":
        _require(args.keys() == {"stageId"})
        stage_id = args.get("stageId")
        manifest = _stage_file_load(storage, stage_id, scope)
        if manifest.get("state") in ("committing", "rolling_back"):
            raise _ProjectError("STAGING_CONFLICT", "Cannot discard a stage while commit or rollback is in progress.")
        target = storage / f"{stage_id}.json"
        with suppress(FileNotFoundError):
            os.unlink(str(target))
        return _ok(f"Discarded stage {stage_id}", mutated=False, stageId=stage_id, discarded=True)

    if name == "project.stage":
        _require(args.keys() <= {"items", "stageId", "manifestDigest"})
        raw_items = args.get("items")
        _require(isinstance(raw_items, list) and 1 <= len(raw_items) <= _STAGE_MAX_FILES, "items must contain 1..8 entries")
        existing_stage_id = args.get("stageId")
        existing_digest = args.get("manifestDigest")
        if existing_stage_id:
            _require(bool(existing_digest), "Appending to a stage requires manifestDigest")
            manifest = _stage_file_load(storage, existing_stage_id, scope)
            _require_stage_epoch_match(manifest, ctx, op_name="project.stage")
            if manifest.get("state") != "prepared":
                raise _ProjectError("STAGING_CONFLICT", f"Stage '{existing_stage_id}' is in state '{manifest.get('state')}' and cannot accept new items.")
            if manifest.get("manifestDigest") != existing_digest:
                raise _ProjectError("STAGING_CONFLICT", "manifestDigest mismatch for stage append.")
            if time.time() > float(manifest.get("expiresAt") or 0):
                raise _ProjectError("STALE_REVISION", "Stage has expired; create a new stage.")
            stage_id = existing_stage_id
            staged_items = manifest.get("items")
            _require(isinstance(staged_items, list) and 1 <= len(staged_items) <= _STAGE_MAX_FILES,
                     "Invalid staged item list")
            _require(_stage_manifest_digest(staged_items) == existing_digest, "Invalid stage manifest")
        else:
            stage_id = "stage_" + secrets.token_hex(12)
            staged_items = []

        # An append republishes the whole manifest, including earlier members.
        paths = _stage_paths(staged_items + raw_items)
        if blocked := _file_write_denial(ctx, paths):
            return blocked
        seen_paths = {it["path"].casefold() for it in staged_items}
        total_bytes = sum(int(it.get("bytes") or 0) for it in staged_items)
        conflicts: list[dict] = []

        for entry in raw_items:
            canon_path = entry["path"]
            op = str(entry.get("op") or "").strip().lower()
            _require(op in ("create", "replace", "patch"), "Stage op must be create, replace, or patch")
            if canon_path.casefold() in seen_paths:
                raise _ProjectError("STAGING_CONFLICT", f"Duplicate or case-colliding path in stage: {canon_path}")
            _require(_stage_allowed_ext(op, canon_path, ctx), f"Unsupported project file: {canon_path}")
            live_content, live_version, live_mode = _read_live_for_stage(root, data, canon_path, limit)
            if op == "create":
                if live_content is not None:
                    conflicts.append({"path": canon_path, "reason": "already_exists", "actualVersion": live_version})
                    continue
                if "expectedAbsent" in entry and entry["expectedAbsent"] is not True:
                    raise _ProjectError("STAGING_CONFLICT", f"create requires expectedAbsent=true: {canon_path}")
                after_content = entry.get("content")
                _require(isinstance(after_content, str) and bool(after_content.strip()), "Provide explicit file content")
                _validate(after_content, max_bytes=limit)
            elif op == "replace":
                if live_content is None:
                    conflicts.append({"path": canon_path, "reason": "not_found"})
                    continue
                base_ver = entry.get("baseVersion")
                if base_ver != live_version:
                    conflicts.append({"path": canon_path, "reason": "stale_base_version", "expectedVersion": base_ver, "actualVersion": live_version})
                    continue
                after_content = entry.get("content")
                _require(isinstance(after_content, str) and bool(after_content.strip()), "Provide explicit file content")
                _validate(after_content, max_bytes=limit)
                _require(after_content != live_content, f"content must differ from existing file: {canon_path}")
            else:
                if live_content is None:
                    conflicts.append({"path": canon_path, "reason": "not_found"})
                    continue
                base_ver = entry.get("baseVersion")
                if base_ver != live_version:
                    conflicts.append({"path": canon_path, "reason": "stale_base_version", "expectedVersion": base_ver, "actualVersion": live_version})
                    continue
                old_text = entry.get("oldText")
                new_text = entry.get("newText")
                _require(isinstance(old_text, str) and isinstance(new_text, str), "patch requires oldText and newText")
                after_content = _apply_crlf_safe_patch(live_content, old_text, new_text)
                _validate(after_content, max_bytes=limit)

            item_bytes = len(after_content.encode("utf-8"))
            if len(staged_items) + 1 > _STAGE_MAX_FILES:
                raise _ProjectError("CONTENT_TOO_LARGE", f"Stage exceeds maximum {_STAGE_MAX_FILES} files.")
            if total_bytes + item_bytes > _STAGE_MAX_TOTAL_BYTES:
                raise _ProjectError("CONTENT_TOO_LARGE", f"Stage exceeds maximum {_STAGE_MAX_TOTAL_BYTES} UTF-8 bytes.")
            total_bytes += item_bytes
            seen_paths.add(canon_path.casefold())
            staged_items.append(
                {
                    "op": op,
                    "path": canon_path,
                    "beforeVersion": live_version,
                    "beforeContent": live_content,
                    "afterContent": after_content,
                    "afterDigest": _hash(after_content),
                    "bytes": item_bytes,
                    "mode": live_mode if live_content is not None else 0o600,
                    "applied": False,
                    "afterVersion": None,
                }
            )

        if conflicts:
            return {
                "ok": False,
                "verified": False,
                "mutated": False,
                "status": "conflict",
                "errorCode": "STAGING_CONFLICT",
                "summary": f"Stage rejected due to {len(conflicts)} conflict(s).",
                "conflicts": conflicts,
            }

        manifest_digest = _stage_manifest_digest(staged_items)
        now = time.time()
        manifest = {
            "stageId": stage_id,
            "scope": scope,
            "projectId": ctx.get("projectId"),
            "sessionId": ctx.get("sessionId"),
            "scopeEpoch": scope_epoch,
            "scopeBootId": _effective_boot_id(ctx),
            "state": "prepared",
            "manifestDigest": manifest_digest,
            "createdAt": now,
            "expiresAt": now + _STAGE_TTL_SEC,
            "totalBytes": total_bytes,
            "items": staged_items,
            "conflicts": [],
            "rolledBack": [],
            "operationId": str(ctx.get("callId") or ""),
        }
        if blocked := _file_write_denial(ctx, paths):
            return blocked
        _stage_file_write_atomic(storage, stage_id, manifest)
        return _ok(
            f"Staged {len(staged_items)} file(s) ({total_bytes} bytes); project untouched",
            mutated=False,
            staged=True,
            stageId=stage_id,
            manifestDigest=manifest_digest,
            scopeEpoch=scope_epoch,
            expiresAt=manifest["expiresAt"],
            totalBytes=total_bytes,
            changes=[
                {
                    "op": it["op"],
                    "path": it["path"],
                    "beforeVersion": it.get("beforeVersion"),
                    "afterDigest": it["afterDigest"],
                    "bytes": it["bytes"],
                }
                for it in staged_items
            ],
            conflicts=[],
        )

    # project.commit_stage
    _require(args.keys() == {"stageId", "manifestDigest"})
    stage_id = args.get("stageId")
    req_digest = args.get("manifestDigest")
    manifest = _stage_file_load(storage, stage_id, scope)
    _require_stage_epoch_match(manifest, ctx, op_name="project.commit_stage")
    state = str(manifest.get("state") or "")
    if state == "committed":
        _require(manifest.get("manifestDigest") == req_digest, "manifestDigest mismatch")
        return _ok(
            f"Verified prior committed stage {stage_id} without rewriting",
            mutated=False,
            replayed=True,
            stageId=stage_id,
            manifestDigest=manifest.get("manifestDigest"),
            status="committed",
            changes=manifest.get("committedChanges") or [],
            undoToken=manifest.get("undoToken"),
        )
    if state != "prepared":
        raise _ProjectError("STAGING_CONFLICT", f"Stage '{stage_id}' is in state '{state}' and cannot be committed.")
    if manifest.get("manifestDigest") != req_digest:
        raise _ProjectError("STAGING_CONFLICT", "manifestDigest mismatch.")
    if time.time() > float(manifest.get("expiresAt") or 0):
        raise _ProjectError("STALE_REVISION", "Stage has expired; create a new stage.")

    items = manifest.get("items")
    _require(isinstance(items, list) and 1 <= len(items) <= _STAGE_MAX_FILES, "Invalid staged item list")
    paths = _stage_paths(items)
    _require(_stage_manifest_digest(items) == req_digest, "Invalid stage manifest")
    if blocked := _file_write_denial(ctx, paths):
        return blocked
    claim = ctx.get("_claimStagePaths")
    if claim:
        blocked_path = claim(stage_id, paths)
        if blocked_path:
            return dict(ok=False, verified=False, mutated=False, status="conflict",
                        code="WRITE_RECONCILIATION_REQUIRED", target=blocked_path,
                        summary=f"请先用 project.read 核对 {blocked_path} 的未确认写入。本批未发布。")
    # Acquire per-file locks in deterministic sorted path order.
    op_storage = data / ".project-ops"
    op_storage.mkdir(mode=0o700, parents=True, exist_ok=True)
    op_folder = _directory(stack, op_storage, [], data)
    ids = [ctx[k] for k in ("projectId", "sessionId", "runId", "callId")]
    _require(all(x is not None and str(x).strip() for x in ids), "Missing operation identifiers")
    info = root.stat()
    op_scope = _hash(str(root), info.st_dev, info.st_ino, *ids[:2])
    commit_token = "project_" + _hash(op_scope, *ids[2:])[:32]
    commit_digest = _hash(name, args)

    sorted_items = sorted(items, key=lambda it: it["path"])
    if not use_posix:
        for it in sorted_items:
            parts = _parts(it["path"])
            _win_lock_path(op_storage, str((root.joinpath(*parts)).resolve(strict=False)), stack)

    # Full pre-validation before ANY write occurs.
    pre_conflicts: list[dict] = []
    for it in sorted_items:
        _require(ctx["context_ok"](), "Project context changed")
        _, live_ver, _ = _read_live_for_stage(root, data, it["path"], limit)
        if it["op"] == "create":
            if live_ver is not None:
                pre_conflicts.append({"path": it["path"], "reason": "already_exists", "actualVersion": live_ver})
        elif live_ver != it.get("beforeVersion"):
            pre_conflicts.append(
                {
                    "path": it["path"],
                    "reason": "stale_base_version",
                    "expectedVersion": it.get("beforeVersion"),
                    "actualVersion": live_ver,
                }
            )
    if pre_conflicts:
        manifest["conflicts"] = pre_conflicts
        _stage_file_write_atomic(storage, stage_id, manifest)
        return {
            "ok": False,
            "verified": False,
            "mutated": False,
            "status": "conflict",
            "errorCode": "STAGING_CONFLICT",
            "summary": f"Commit aborted before writing: {len(pre_conflicts)} conflict(s).",
            "stageId": stage_id,
            "conflicts": pre_conflicts,
        }

    if blocked := _file_write_denial(ctx, paths):
        return blocked
    # Transition to committing and fsync recovery log BEFORE first replacement.
    root_resolved = root.resolve()
    root_stat = root_resolved.stat()
    manifest["state"] = "committing"
    manifest["runId"] = str(ctx.get("runId") or "")
    manifest["commitOperationId"] = str(ctx["callId"])
    manifest["rootIdentity"] = [str(root_resolved), int(root_stat.st_dev), int(root_stat.st_ino)]
    manifest["undoToken"] = commit_token
    _stage_file_write_atomic(storage, stage_id, manifest)

    rollback_candidates: list[dict] = []
    verified_items: list[dict] = []
    failed_path = ""
    fail_error = ""
    conflict_before_publish: dict | None = None
    partial_swap_conflict = False
    try:
        for it in sorted_items:
            _require(ctx["context_ok"](), "Project context changed")
            _require_stage_epoch_match(manifest, ctx, op_name="project.commit_stage")
            if blocked := _file_write_denial(ctx, paths):
                raise _ProjectError(blocked["errorCode"], blocked["summary"])
            parts = _parts(it["path"])
            filename = parts[-1]
            if it["op"] == "create" and len(parts) > 1:
                cur_dir = root
                for seg in parts[:-1]:
                    cur_dir = cur_dir / seg
                    _require(not _is_reparse_or_link(cur_dir), "Symlink directory not allowed")
                    if not cur_dir.exists():
                        cur_dir.mkdir(exist_ok=True)
            with ExitStack() as item_stack:
                live_dir = _directory(item_stack, root, parts[:-1], data)
                pre_content, pre_ver, _ = _snapshot(live_dir, filename, max_bytes=limit)
                if it["op"] == "create":
                    _require(pre_ver is None, f"File created concurrently: {it['path']}")
                else:
                    _require(pre_ver == it.get("beforeVersion"), f"File changed before commit: {it['path']}")
                before_ident = None
                if it["op"] != "create":
                    with suppress(OSError):
                        before_ident = _file_identity(_dir_entry_lstat(live_dir, filename))

                temp, staged_ver = _stage(live_dir, it["afterContent"], it.get("mode", 0o600), item_stack, max_bytes=limit)

                it["publishState"] = "publishing"
                if it["op"] == "create":
                    it["publishTemp"] = temp
                it["beforeIdentity"] = before_ident
                it["expectedAfterVersion"] = staged_ver
                it["expectedAfterDigest"] = _hash(it["afterContent"])
                if ctx.get("_recordStageProof"):
                    ctx["_recordStageProof"](it["path"], {"before": pre_ver, "after": staged_ver})
                manifest["state"] = "publishing"
                _stage_file_write_atomic(storage, stage_id, manifest)

                _require(ctx["context_ok"](), "Project context changed")
                _require_stage_epoch_match(manifest, ctx, op_name="project.commit_stage")
                fin_content, fin_ver, _ = _snapshot(live_dir, filename, max_bytes=limit)
                if it["op"] == "create":
                    if fin_ver is not None:
                        conflict_before_publish = {
                            "path": it["path"],
                            "reason": "external_creation_before_publish",
                            "expectedVersion": None,
                            "actualVersion": fin_ver,
                        }
                        raise _ProjectError("STAGING_CONFLICT", f"File created concurrently before publish: {it['path']}")
                else:
                    fin_ident = None
                    with suppress(OSError):
                        fin_ident = _file_identity(_dir_entry_lstat(live_dir, filename))
                    ident_changed = bool(before_ident and fin_ident and before_ident["st_ino"] != fin_ident["st_ino"])
                    if fin_ver != it.get("beforeVersion") or fin_content != it.get("beforeContent") or ident_changed:
                        conflict_before_publish = {
                            "path": it["path"],
                            "reason": "external_modification_before_publish",
                            "expectedVersion": it.get("beforeVersion"),
                            "actualVersion": fin_ver,
                        }
                        raise _ProjectError("STAGING_CONFLICT", f"File modified externally before publish: {it['path']}")

                # A lock change after preflight must use the normal rollback path.
                if blocked := _file_write_denial(ctx, paths):
                    raise _ProjectError(blocked["errorCode"], blocked["summary"])
                # A link/swap may have taken effect even when it raises. Treat
                # that target as uncertain until rollback checks its version.
                rollback_candidates.append(it)
                pending["mutated"] = True
                if it["op"] == "create":
                    if use_posix:
                        os.link(temp, filename, src_dir_fd=live_dir, dst_dir_fd=live_dir, follow_symlinks=False)
                        os.unlink(temp, dir_fd=live_dir)
                        os.fsync(live_dir)
                    else:
                        dst = live_dir / filename
                        _require(not _is_reparse_or_link(dst), "Symlink or junction rejected")
                        os.link(str(live_dir / temp), str(dst))
                        os.unlink(str(live_dir / temp))
                    with suppress(OSError):
                        it["afterIdentity"] = _file_identity(_dir_entry_lstat(live_dir, filename))
                else:
                    live_dir_path = _dir_path_verified(root, parts[:-1], live_dir)
                    dst = live_dir_path / filename
                    _require(not _is_reparse_or_link(dst), "Symlink or junction rejected")
                    backup_path = live_dir_path / (".gc-stgbak-" + secrets.token_hex(8))
                    before_sha = hashlib.sha256((it.get("beforeContent") or "").encode("utf-8")).hexdigest()
                    after_sha = hashlib.sha256(it["afterContent"].encode("utf-8")).hexdigest()
                    try:
                        swap_res = _protected_swap_with_verification(
                            src=live_dir_path / temp,
                            dst=dst,
                            backup_path=backup_path,
                            expected_before_sha256=before_sha,
                            expected_after_sha256=after_sha,
                            data_dir=data,
                            rel_path=it["path"],
                            max_bytes=limit,
                        )
                    finally:
                        with suppress(FileNotFoundError, OSError):
                            if backup_path.exists():
                                os.unlink(str(backup_path))
                    if not swap_res.get("ok"):
                        rollback_candidates.pop()  # Protected swap handled its own conflict.
                        conflict_before_publish = {
                            "path": it["path"],
                            "reason": "external_modification_during_protected_swap",
                            "restored": bool(swap_res.get("restored")),
                            "conflictCopies": swap_res.get("conflictCopies") or [],
                        }
                        if swap_res.get("partial"):
                            partial_swap_conflict = True
                        raise _ProjectError("STAGING_CONFLICT", f"External modification detected during commit of {it['path']}; external version preserved.")
                    if use_posix:
                        os.fsync(live_dir)

                it["published"] = True
                it["publishState"] = "published"
                _stage_file_write_atomic(storage, stage_id, manifest)

                actual, observed, _ = _snapshot(live_dir, filename, max_bytes=limit)
                _require(actual == it["afterContent"] and observed == staged_ver, f"Readback conflict: {it['path']}")
                it["applied"] = True
                it["verified"] = True
                it["publishState"] = "verified"
                it["afterVersion"] = observed
                verified_items.append(it)
                _stage_file_write_atomic(storage, stage_id, manifest)
    except BaseException as exc:
        failed_path = it["path"] if "it" in locals() else ""
        fail_error = str(exc)[:240]
        manifest["state"] = "rolling_back"
        _stage_file_write_atomic(storage, stage_id, manifest)
        rolled_back, rb_conflicts, read_errors = _revert_applied_items(
            rollback_candidates,
            root=root,
            data=data,
            limit=limit,
            ctx=ctx,
        )
        all_conflicts = list(rb_conflicts)
        if conflict_before_publish is not None:
            all_conflicts.append(conflict_before_publish)
        if read_errors:
            final_state = "unknown"
            mutated_out = True
            pending["mutated"] = True
        elif rb_conflicts or partial_swap_conflict:
            final_state = "partial"
            mutated_out = True
            pending["mutated"] = True
        else:
            final_state = "conflict" if conflict_before_publish is not None else "rolled_back"
            mutated_out = False
            pending["mutated"] = False
        manifest["state"] = final_state
        manifest["rolledBack"] = rolled_back
        manifest["conflicts"] = all_conflicts
        manifest["readErrors"] = read_errors
        manifest["failedPath"] = failed_path
        manifest["failError"] = fail_error
        _stage_file_write_atomic(storage, stage_id, manifest)
        _invalidate_after_stage_change(ctx, root)
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        err_code = (
            "UNKNOWN_COMMIT"
            if final_state == "unknown"
            else ("STAGING_CONFLICT" if all_conflicts else "COMMIT_ROLLED_BACK")
        )
        affected = sorted(
            {
                *(e["path"] for e in read_errors),
                *(c["path"] for c in rb_conflicts),
                *([conflict_before_publish["path"]] if (conflict_before_publish and partial_swap_conflict) else []),
            }
        )
        return {
            "ok": False,
            "verified": False,
            "mutated": mutated_out,
            "status": final_state,
            "errorCode": err_code,
            **({"code": blocked["code"], "target": blocked["target"]} if blocked and not mutated_out else {}),
            "summary": (
                (blocked["summary"] + " " if blocked else "")
                + f"Stage commit failed at '{failed_path}'; "
                + (
                    f"state unknown for {len(read_errors)} file(s); reconciliation required."
                    if final_state == "unknown"
                    else f"rolled back {len(rolled_back)} file(s)"
                    + (f", preserved {len(all_conflicts)} conflict(s)." if all_conflicts else ".")
                )
            ),
            "stageId": stage_id,
            "failedPath": failed_path,
            "rolledBack": rolled_back,
            "conflicts": all_conflicts,
            "readErrors": read_errors,
            "affectedFiles": affected,
        }

    committed_changes = [
        {
            "op": it["op"],
            "path": it["path"],
            "beforeVersion": it.get("beforeVersion"),
            "version": it.get("afterVersion"),
            "afterDigest": it["afterDigest"],
            "bytes": it["bytes"],
        }
        for it in sorted_items
    ]
    total_written_bytes = sum(int(ch.get("bytes") or 0) for ch in committed_changes)
    _prepare(
        op_folder,
        commit_token,
        dict(
            scope=op_scope,
            digest=commit_digest,
            tool="project.commit_stage",
            path=",".join(it["path"] for it in sorted_items),
            items=[
                {
                    "op": it["op"],
                    "path": it["path"],
                    "beforeVersion": it.get("beforeVersion"),
                    "beforeContent": it.get("beforeContent"),
                    "afterVersion": it.get("afterVersion"),
                    "afterIdentity": it.get("afterIdentity"),
                    "mode": it.get("mode", 0o600),
                }
                for it in sorted_items
            ],
        ),
    )
    manifest["state"] = "committed"
    manifest["committedChanges"] = committed_changes
    _stage_file_write_atomic(storage, stage_id, manifest)
    _invalidate_after_stage_change(ctx, root)
    return _ok(
        f"project.commit_stage verified ({len(committed_changes)} files)",
        mutated=True,
        status="committed",
        stageId=stage_id,
        manifestDigest=req_digest,
        changes=committed_changes,
        changedPaths=[ch["path"] for ch in committed_changes],
        writtenBytes=total_written_bytes,
        undoToken=commit_token,
        conflicts=[],
    )


_RECOVERY_TTL_SEC = 1800
_RECOVERY_PLAN_ID_RE = re.compile(r"^rec_[a-f0-9]{24}$")


def _detect_newline_style(text: str) -> str:
    if not text:
        return "none"
    has_crlf = "\r\n" in text
    rest = text.replace("\r\n", "")
    has_lf = "\n" in rest
    has_cr = "\r" in rest
    kinds = sum((has_crlf, has_lf, has_cr))
    if kinds == 0:
        return "none"
    if kinds > 1:
        return "mixed"
    if has_crlf:
        return "crlf"
    if has_lf:
        return "lf"
    return "cr"


def _line_number_at(text: str, offset: int) -> int:
    prefix = text[: max(0, offset)]
    return prefix.count("\n") + prefix.replace("\r\n", "").count("\r") + 1


def _bounded_context_lines(text: str, *, from_end: bool, max_lines: int = 2, max_chars: int = 240) -> str:
    lines = text.splitlines(keepends=True)
    chunk = "".join(lines[-max_lines:] if from_end else lines[:max_lines])
    if len(chunk) > max_chars:
        chunk = chunk[-max_chars:] if from_end else chunk[:max_chars]
    return chunk


def _build_patch_meta(before: str, after: str, old: str, new: str, *, start=None) -> dict:
    """Minimal trusted reverse-patch metadata stored inside private .project-ops record."""
    if start is None:
        start = before.find(old)
    end_before = start + len(old)
    end_after = start + len(new)
    return {
        "version": 1,
        "oldText": old,
        "newText": new,
        "startOffset": start,
        "endOffsetBefore": end_before,
        "endOffsetAfter": end_after,
        "lineStart": _line_number_at(before, start),
        "lineEndBefore": _line_number_at(before, max(start, end_before - 1)),
        "lineEndAfter": _line_number_at(after, max(start, end_after - 1)),
        "contextBefore": _bounded_context_lines(before[:start], from_end=True),
        "contextAfter": _bounded_context_lines(before[end_before:], from_end=False),
        "newlineStyleBefore": _detect_newline_style(before),
        "newlineStyleAfter": _detect_newline_style(after),
        "encoding": "utf-8",
        "hasBomBefore": before.startswith("\ufeff"),
        "hasBomAfter": after.startswith("\ufeff"),
        "beforeSha256": hashlib.sha256(before.encode("utf-8")).hexdigest(),
        "afterSha256": hashlib.sha256(after.encode("utf-8")).hexdigest(),
        "beforeBytes": len(before.encode("utf-8")),
        "afterBytes": len(after.encode("utf-8")),
    }


def _snapshot_raw(directory, filename, *, max_bytes=_LIMIT) -> dict:
    """Read raw bytes safely without following symlinks and classify missing/encoding errors."""
    try:
        if not _use_posix_dirfd():
            child = directory / filename
            if _is_reparse_or_link(child):
                return {"exists": True, "ok": False, "error": "file_unavailable", "version": None}
            info = os.lstat(child)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                return {"exists": True, "ok": False, "error": "file_unavailable", "version": None}
            if info.st_size > max_bytes:
                return {"exists": True, "ok": False, "error": "file_too_large", "version": None}
            if not child.resolve(strict=True).is_relative_to(directory.resolve(strict=True)):
                return {"exists": True, "ok": False, "error": "file_unavailable", "version": None}
            fd = os.open(str(child), os.O_RDONLY | getattr(os, "O_BINARY", 0))
            with os.fdopen(fd, "rb") as stream:
                raw = stream.read(max_bytes + 1)
                current = os.lstat(child)
                if not (
                    os.path.samestat(info, os.fstat(fd))
                    and os.path.samestat(info, current)
                    and info.st_ctime_ns == current.st_ctime_ns
                ):
                    return {"exists": True, "ok": False, "error": "file_changed_during_read", "version": None}
        else:
            info = os.stat(filename, dir_fd=directory, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                return {"exists": True, "ok": False, "error": "file_unavailable", "version": None}
            if info.st_size > max_bytes:
                return {"exists": True, "ok": False, "error": "file_too_large", "version": None}
            fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, "rb") as stream:
                raw = stream.read(max_bytes + 1)
                current = os.stat(filename, dir_fd=directory, follow_symlinks=False)
                if not (
                    os.path.samestat(info, os.fstat(fd))
                    and os.path.samestat(info, current)
                    and info.st_ctime_ns == current.st_ctime_ns
                ):
                    return {"exists": True, "ok": False, "error": "file_changed_during_read", "version": None}
    except FileNotFoundError:
        return {"exists": False, "ok": False, "error": "file_missing", "version": None}
    except OSError:
        return {"exists": True, "ok": False, "error": "file_unavailable", "version": None}

    if len(raw) > max_bytes:
        return {"exists": True, "ok": False, "error": "file_too_large", "version": None}
    if b"\x00" in raw:
        return {"exists": True, "ok": False, "error": "encoding_mismatch", "version": None}
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return {"exists": True, "ok": False, "error": "encoding_mismatch", "version": None}
    if text.encode("utf-8") != raw:
        return {"exists": True, "ok": False, "error": "encoding_mismatch", "version": None}
    return {
        "exists": True,
        "ok": True,
        "rawBytes": raw,
        "content": text,
        "version": _version(info, text),
        "mode": info.st_mode & 0o777,
    }


def _safe_diff_line(line: str, limit: int = 160) -> str:
    cleaned = line.rstrip("\r\n")
    if _SECRET.search(cleaned):
        return "<redacted sensitive line>"
    if len(cleaned) > limit:
        return cleaned[: limit - 3] + "..."
    return cleaned


def _build_compact_unified_diff(path: str, z_text: str, z_prime_text: str, *, max_chars: int = 1200) -> str:
    z_lines = [(_safe_diff_line(ln) + "\n") for ln in z_text.splitlines(keepends=True)]
    zp_lines = [(_safe_diff_line(ln) + "\n") for ln in z_prime_text.splitlines(keepends=True)]
    diff_lines = list(
        difflib.unified_diff(
            z_lines,
            zp_lines,
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
            n=1,
        )
    )
    rendered = "".join(diff_lines)
    if len(rendered) > max_chars:
        rendered = rendered[: max_chars - 16] + "\n...<truncated>"
    return rendered


def _compute_three_way_partial_recovery(
    original: dict,
    current_snap: dict,
    *,
    path: str,
    max_bytes: int = _LIMIT,
) -> dict:
    """Strict X/Y/Z three-way analysis for a single-file text project.patch.

    Never mutates disk. Refuses on missing baseline, non-single text patch,
    encoding/newline/BOM mismatch, ambiguous location, or overlapping edits.
    """
    tool_name = str(original.get("tool") or "")
    if tool_name != "project.patch":
        return {
            "trustedDiffAvailable": False,
            "partialRecoveryEligible": False,
            "overlapDetected": False,
            "cannotRecoverReason": "non_single_text_patch",
        }

    before = original.get("before")
    patch_meta = original.get("patchMeta")
    has_meta = isinstance(before, str) and isinstance(patch_meta, dict) and patch_meta.get("version") == 1
    if not has_meta:
        return {
            "trustedDiffAvailable": False,
            "partialRecoveryEligible": False,
            "overlapDetected": False,
            "cannotRecoverReason": "missing_trusted_baseline",
        }

    old_text = patch_meta.get("oldText")
    new_text = patch_meta.get("newText")
    start = patch_meta.get("startOffset")
    before_sha = patch_meta.get("beforeSha256")
    after_sha = patch_meta.get("afterSha256")
    if not (
        isinstance(old_text, str)
        and bool(old_text)
        and isinstance(new_text, str)
        and bool(new_text)
        and old_text != new_text
        and type(start) is int
        and start >= 0
        and isinstance(before_sha, str)
        and isinstance(after_sha, str)
    ):
        return {
            "trustedDiffAvailable": False,
            "partialRecoveryEligible": False,
            "overlapDetected": False,
            "cannotRecoverReason": "missing_trusted_baseline",
        }

    if hashlib.sha256(before.encode("utf-8")).hexdigest() != before_sha:
        return {
            "trustedDiffAvailable": False,
            "partialRecoveryEligible": False,
            "overlapDetected": False,
            "cannotRecoverReason": "missing_trusted_baseline",
        }
    end_before = start + len(old_text)
    if before[start:end_before] != old_text:
        return {
            "trustedDiffAvailable": False,
            "partialRecoveryEligible": False,
            "overlapDetected": False,
            "cannotRecoverReason": "missing_trusted_baseline",
        }
    if before.find(old_text) != before.rfind(old_text):
        return {
            "trustedDiffAvailable": False,
            "partialRecoveryEligible": False,
            "overlapDetected": False,
            "cannotRecoverReason": "ambiguous_patch_location",
        }

    y_text = before[:start] + new_text + before[end_before:]
    if hashlib.sha256(y_text.encode("utf-8")).hexdigest() != after_sha:
        return {
            "trustedDiffAvailable": False,
            "partialRecoveryEligible": False,
            "overlapDetected": False,
            "cannotRecoverReason": "missing_trusted_baseline",
        }

    if not current_snap.get("exists"):
        return {
            "trustedDiffAvailable": True,
            "partialRecoveryEligible": False,
            "overlapDetected": False,
            "cannotRecoverReason": "file_missing",
        }
    if not current_snap.get("ok"):
        return {
            "trustedDiffAvailable": True,
            "partialRecoveryEligible": False,
            "overlapDetected": False,
            "cannotRecoverReason": str(current_snap.get("error") or "encoding_mismatch"),
        }

    z_text = current_snap["content"]
    raw_z = current_snap["rawBytes"]
    if raw_z != z_text.encode("utf-8"):
        return {
            "trustedDiffAvailable": True,
            "partialRecoveryEligible": False,
            "overlapDetected": False,
            "cannotRecoverReason": "encoding_mismatch",
        }

    has_bom_x = bool(patch_meta.get("hasBomBefore", before.startswith("\ufeff")))
    has_bom_y = bool(patch_meta.get("hasBomAfter", y_text.startswith("\ufeff")))
    has_bom_z = z_text.startswith("\ufeff")
    if not (has_bom_x == has_bom_y == has_bom_z):
        return {
            "trustedDiffAvailable": True,
            "partialRecoveryEligible": False,
            "overlapDetected": False,
            "cannotRecoverReason": "encoding_mismatch",
        }

    nl_x = str(patch_meta.get("newlineStyleBefore") or _detect_newline_style(before))
    nl_y = str(patch_meta.get("newlineStyleAfter") or _detect_newline_style(y_text))
    nl_z = _detect_newline_style(z_text)
    if (
        "mixed" in (nl_x, nl_y, nl_z)
        or "cr" in (nl_x, nl_y, nl_z)
        or nl_x != nl_y
        or (nl_y != "none" and nl_z != "none" and nl_y != nl_z)
        or (nl_y == "crlf" and nl_z != "crlf")
    ):
        return {
            "trustedDiffAvailable": True,
            "partialRecoveryEligible": False,
            "overlapDetected": False,
            "cannotRecoverReason": "encoding_mismatch",
        }

    # Exact byte uniqueness of AI-written newText in Z.
    new_hits = z_text.count(new_text)
    if new_hits == 0:
        return {
            "trustedDiffAvailable": True,
            "partialRecoveryEligible": False,
            "overlapDetected": True,
            "cannotRecoverReason": "overlapping_manual_edit",
        }
    if new_hits > 1:
        return {
            "trustedDiffAvailable": True,
            "partialRecoveryEligible": False,
            "overlapDetected": False,
            "cannotRecoverReason": "ambiguous_patch_location",
        }

    # Exact minimal line-level hunk of AI patch (X -> Y).
    x_lines = before.splitlines(keepends=True)
    y_lines = y_text.splitlines(keepends=True)
    z_lines = z_text.splitlines(keepends=True)
    i1 = 0
    while i1 < min(len(x_lines), len(y_lines)) and x_lines[i1] == y_lines[i1]:
        i1 += 1
    x_end = len(x_lines)
    y_end = len(y_lines)
    while x_end > i1 and y_end > i1 and x_lines[x_end - 1] == y_lines[y_end - 1]:
        x_end -= 1
        y_end -= 1
    i2, j1, j2 = x_end, i1, y_end
    hunk_x = x_lines[i1:i2]
    hunk_y = y_lines[j1:j2]

    if hunk_y:
        line_hits = [
            idx
            for idx in range(len(z_lines) - len(hunk_y) + 1)
            if z_lines[idx : idx + len(hunk_y)] == hunk_y
        ]
        if len(line_hits) == 0:
            return {
                "trustedDiffAvailable": True,
                "partialRecoveryEligible": False,
                "overlapDetected": True,
                "cannotRecoverReason": "overlapping_manual_edit",
            }
        if len(line_hits) > 1:
            return {
                "trustedDiffAvailable": True,
                "partialRecoveryEligible": False,
                "overlapDetected": False,
                "cannotRecoverReason": "ambiguous_patch_location",
            }
    else:
        line_hits = []

    opcodes = difflib.SequenceMatcher(None, y_lines, z_lines, autojunk=False).get_opcodes()
    containing_equal = None
    if hunk_y:
        for tag, a1, a2, b1, b2 in opcodes:
            if tag == "equal" and a1 <= j1 and j2 <= a2:
                containing_equal = (a1, a2, b1, b2)
                break
        if containing_equal is None:
            return {
                "trustedDiffAvailable": True,
                "partialRecoveryEligible": False,
                "overlapDetected": True,
                "cannotRecoverReason": "overlapping_manual_edit",
            }
        a1, _a2, b1, _b2 = containing_equal
        z1 = b1 + (j1 - a1)
        z2 = b1 + (j2 - a1)
        if z1 != line_hits[0]:
            return {
                "trustedDiffAvailable": True,
                "partialRecoveryEligible": False,
                "overlapDetected": False,
                "cannotRecoverReason": "ambiguous_patch_location",
            }
    else:
        # Pure line deletion: require immediate neighboring lines to sit inside one equal block.
        req_lo = max(0, j1 - 1)
        req_hi = min(len(y_lines), j1 + 1)
        for tag, a1, a2, b1, b2 in opcodes:
            if tag == "equal" and a1 <= req_lo and req_hi <= a2:
                containing_equal = (a1, a2, b1, b2)
                break
        if containing_equal is None:
            return {
                "trustedDiffAvailable": True,
                "partialRecoveryEligible": False,
                "overlapDetected": True,
                "cannotRecoverReason": "overlapping_manual_edit",
            }
        a1, _a2, b1, _b2 = containing_equal
        z1 = b1 + (j1 - a1)
        z2 = z1

    z_prime_from_lines = "".join(z_lines[:z1] + hunk_x + z_lines[z2:])
    pos = z_text.find(new_text)
    z_prime_from_bytes = z_text[:pos] + old_text + z_text[pos + len(new_text) :]
    if z_prime_from_lines != z_prime_from_bytes:
        return {
            "trustedDiffAvailable": True,
            "partialRecoveryEligible": False,
            "overlapDetected": True,
            "cannotRecoverReason": "overlapping_manual_edit",
        }

    z_prime = z_prime_from_bytes
    if z_prime == z_text:
        return {
            "trustedDiffAvailable": True,
            "partialRecoveryEligible": False,
            "overlapDetected": False,
            "cannotRecoverReason": "no_effective_change",
        }
    if len(z_prime.encode("utf-8")) > max_bytes:
        return {
            "trustedDiffAvailable": True,
            "partialRecoveryEligible": False,
            "overlapDetected": False,
            "cannotRecoverReason": "file_too_large",
        }
    if _SECRET.search(z_prime):
        return {
            "trustedDiffAvailable": True,
            "partialRecoveryEligible": False,
            "overlapDetected": False,
            "cannotRecoverReason": "contains_sensitive_content",
        }
    nl_zp = _detect_newline_style(z_prime)
    if nl_zp != nl_z:
        return {
            "trustedDiffAvailable": True,
            "partialRecoveryEligible": False,
            "overlapDetected": False,
            "cannotRecoverReason": "encoding_mismatch",
        }

    # Summarize preserved manual edits (Z vs Y) compactly without dumping whole file.
    preserved_edits: list[dict] = []
    for tag, a1, a2, b1, b2 in opcodes:
        if tag == "equal":
            continue
        if len(preserved_edits) >= 6:
            break
        added_preview = [_safe_diff_line(ln, 100) for ln in z_lines[b1:b2][:2]]
        preserved_edits.append(
            {
                "kind": tag,
                "lineStart": b1 + 1,
                "lineEnd": max(b1 + 1, b2),
                "lineCount": max(a2 - a1, b2 - b1),
                "preview": added_preview,
            }
        )

    candidate_digest = hashlib.sha256(z_prime.encode("utf-8")).hexdigest()
    diff_preview = _build_compact_unified_diff(path, z_text, z_prime)
    return {
        "trustedDiffAvailable": True,
        "partialRecoveryEligible": True,
        "overlapDetected": False,
        "cannotRecoverReason": None,
        "candidateContent": z_prime,
        "candidateDigest": candidate_digest,
        "diffPreview": diff_preview,
        "preservedManualEdits": preserved_edits,
        "revertedLineRange": {"start": z1 + 1, "end": max(z1 + 1, z2)},
        "baseVersion": current_snap["version"],
        "baseSha256": hashlib.sha256(raw_z).hexdigest(),
        "expectedAfterVersion": original.get("after"),
        "expectedAfterSha256": after_sha,
    }


def _build_conflict_diagnostics(
    original: dict,
    current_snap: dict,
    *,
    path: str,
    scope: str = "operation",
    operation_id: str = "",
    max_bytes: int = _LIMIT,
    subsequent_write_conflict: dict | None = None,
) -> dict:
    analysis = _compute_three_way_partial_recovery(original, current_snap, path=path, max_bytes=max_bytes)
    if subsequent_write_conflict:
        analysis = {
            **analysis,
            "partialRecoveryEligible": False,
            "overlapDetected": False,
            "cannotRecoverReason": "subsequent_ai_write_conflict",
        }
    cannot_reason = analysis.get("cannotRecoverReason")
    eligible = bool(analysis.get("partialRecoveryEligible"))
    needs_reread = bool(
        cannot_reason
        in (
            "file_missing",
            "overlapping_manual_edit",
            "ambiguous_patch_location",
            "encoding_mismatch",
            "subsequent_ai_write_conflict",
            "file_unavailable",
            "file_too_large",
            "file_changed_during_read",
        )
    )
    diag: dict = {
        "scope": scope,
        "target": path,
        "operationId": str(operation_id or ""),
        "versionMatches": False,
        "expectedAfterVersion": original.get("after"),
        "currentVersion": current_snap.get("version"),
        "hasHistoricalUndoRecord": True,
        "directUndoAvailable": False,
        "trustedDiffAvailable": bool(analysis.get("trustedDiffAvailable")),
        "partialRecoveryEligible": eligible,
        "overlapDetected": bool(analysis.get("overlapDetected")),
        "reason": str(cannot_reason or "manual_edit_non_overlapping"),
        "cannotRecoverReason": cannot_reason,
        "needsReread": needs_reread,
        "requiresUserConfirmation": eligible,
    }
    if subsequent_write_conflict:
        diag["subsequentWriteConflict"] = {
            "operationId": str(subsequent_write_conflict.get("operationId") or ""),
            "tool": str(subsequent_write_conflict.get("tool") or ""),
            "state": str(subsequent_write_conflict.get("state") or ""),
        }
    if eligible:
        diag["proposedDiffPreview"] = analysis["diffPreview"]
        diag["preservedManualEdits"] = analysis["preservedManualEdits"]
        diag["revertedLineRange"] = analysis["revertedLineRange"]
        diag["suggestedNextAction"] = {
            "tool": "operation.recover",
            "mode": "preview",
            "operationId": str(operation_id or ""),
            "note": "可先调用 operation.recover(mode='preview', operationId=...) 预览三方安全局部恢复差异并向用户确认，用户确认后再用 apply 模式写入独立可撤补偿操作。",
        }
    return diag


def _recovery_storage_dir(stack: ExitStack, data: Path) -> Path:
    use_posix = _use_posix_dirfd()
    storage = data / ".project-recovery"
    storage.mkdir(mode=0o700, parents=True, exist_ok=True)
    _require(not _is_reparse_or_link(storage), "Private recovery storage unavailable")
    if use_posix:
        fd = _directory(stack, storage, [], data)
        _require(os.fstat(fd).st_mode & 0o077 == 0, "Recovery storage must be private")
    return storage


def _recovery_plan_write_atomic(storage: Path, plan_id: str, plan: dict) -> None:
    _require(bool(_RECOVERY_PLAN_ID_RE.fullmatch(plan_id)), "Invalid recoveryPlanId")
    target = storage / f"{plan_id}.json"
    _require(not _is_reparse_or_link(target), "Symlink or junction rejected")
    tmp = storage / f".{plan_id}.{secrets.token_hex(6)}.tmp"
    raw = json.dumps(plan, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    fd = os.open(str(tmp), os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(str(tmp), str(target))
    except BaseException:
        with suppress(OSError):
            os.unlink(str(tmp))
        raise


def _recovery_plan_load(storage: Path, plan_id: str, scope: str) -> dict:
    _require(isinstance(plan_id, str) and bool(_RECOVERY_PLAN_ID_RE.fullmatch(plan_id)), "Invalid recoveryPlanId")
    target = storage / f"{plan_id}.json"
    _require(not _is_reparse_or_link(target), "Symlink or junction rejected")
    try:
        fd = os.open(str(target), os.O_RDONLY | getattr(os, "O_BINARY", 0))
    except FileNotFoundError:
        raise _ProjectError("recovery_plan_not_found", f"Recovery plan '{plan_id}' not found.")
    with os.fdopen(fd, "rb") as stream:
        _require(stat.S_ISREG(os.fstat(fd).st_mode))
        plan = json.loads(stream.read(128 * 1024))
    _require(isinstance(plan, dict) and plan.get("scope") == scope, "Different project or session")
    return plan


def diagnose_undo_conflict(
    ctx: dict,
    undo_token: str,
    *,
    operation_id: str = "",
    scope: str = "operation",
    subsequent_write_conflict: dict | None = None,
) -> dict:
    """Read-only conflict diagnostic for an undo token strictly scoped to project/session."""
    root = ctx["root"]
    data = ctx["dataDir"]
    limit = _WEB_FILE_LIMIT if _web_project(ctx) else _LIMIT
    ids = [ctx.get(k) for k in ("projectId", "sessionId")]
    if not all(x is not None and str(x).strip() for x in ids):
        return {
            "scope": scope,
            "target": "",
            "operationId": str(operation_id or ""),
            "versionMatches": False,
            "hasHistoricalUndoRecord": False,
            "directUndoAvailable": False,
            "trustedDiffAvailable": False,
            "partialRecoveryEligible": False,
            "overlapDetected": False,
            "reason": "unauthorized_or_missing_record",
            "cannotRecoverReason": "unauthorized_or_missing_record",
            "needsReread": True,
            "requiresUserConfirmation": False,
        }
    with ExitStack() as stack:
        try:
            info = root.stat()
            op_scope = _hash(str(root), info.st_dev, info.st_ino, *ids[:2])
            storage = data / ".project-ops"
            if not storage.is_dir():
                raise FileNotFoundError("no ops storage")
            folder = _directory(stack, storage, [], data)
            original = _record(folder, undo_token, op_scope)
            if not original:
                raise _Denied("Missing undo record")
            path = str(original.get("path") or "")
            if original.get("tool") == "project.commit_stage":
                return {
                    "scope": scope,
                    "target": path,
                    "operationId": str(operation_id or ""),
                    "versionMatches": False,
                    "expectedAfterVersion": None,
                    "currentVersion": None,
                    "hasHistoricalUndoRecord": True,
                    "directUndoAvailable": False,
                    "trustedDiffAvailable": False,
                    "partialRecoveryEligible": False,
                    "overlapDetected": False,
                    "reason": "non_single_text_patch",
                    "cannotRecoverReason": "non_single_text_patch",
                    "needsReread": True,
                    "requiresUserConfirmation": False,
                }
            parts = _parts(path)
            try:
                directory = _directory(stack, root, parts[:-1], data)
                current_snap = _snapshot_raw(directory, parts[-1], max_bytes=limit)
            except FileNotFoundError:
                current_snap = {"exists": False, "ok": False, "error": "file_missing", "version": None}
            return _build_conflict_diagnostics(
                original,
                current_snap,
                path=path,
                scope=scope,
                operation_id=operation_id,
                max_bytes=limit,
                subsequent_write_conflict=subsequent_write_conflict,
            )
        except (_Denied, OSError, ValueError, TypeError, KeyError):
            return {
                "scope": scope,
                "target": "",
                "operationId": str(operation_id or ""),
                "versionMatches": False,
                "hasHistoricalUndoRecord": False,
                "directUndoAvailable": False,
                "trustedDiffAvailable": False,
                "partialRecoveryEligible": False,
                "overlapDetected": False,
                "reason": "unauthorized_or_missing_record",
                "cannotRecoverReason": "unauthorized_or_missing_record",
                "needsReread": True,
                "requiresUserConfirmation": False,
            }


def preview_partial_recovery(
    ctx: dict,
    undo_token: str,
    *,
    operation_id: str,
    subsequent_write_conflict: dict | None = None,
) -> dict:
    """Compute X/Y/Z three-way recovery plan and issue a single-use recoveryPlanId (no file mutation)."""
    root = ctx["root"]
    data = ctx["dataDir"]
    limit = _WEB_FILE_LIMIT if _web_project(ctx) else _LIMIT
    active = ctx.get("context_ok")
    if callable(active) and not active():
        return {"ok": False, "verified": False, "mutated": False, "code": "context_changed", "summary": "工程或会话已变化，未生成恢复预览。"}
    ids = [ctx.get(k) for k in ("projectId", "sessionId")]
    if not all(x is not None and str(x).strip() for x in ids):
        return {"ok": False, "verified": False, "mutated": False, "code": "unauthorized_or_missing_record", "summary": "缺少工程或会话标识。"}

    with ExitStack() as stack:
        try:
            info = root.stat()
            op_scope = _hash(str(root), info.st_dev, info.st_ino, *ids[:2])
            op_storage = data / ".project-ops"
            op_storage.mkdir(mode=0o700, parents=True, exist_ok=True)
            folder = _directory(stack, op_storage, [], data)
            original = _record(folder, undo_token, op_scope)
            if not original:
                return {"ok": False, "verified": False, "mutated": False, "code": "unauthorized_or_missing_record", "summary": "未找到当前工程与会话下的可信操作记录。"}
            path = original.get("path")
            if original.get("tool") != "project.patch":
                diag = _build_conflict_diagnostics(
                    original,
                    {"exists": False, "ok": False, "error": "non_single_text_patch", "version": None},
                    path=str(path or ""),
                    scope="operation",
                    operation_id=operation_id,
                    max_bytes=limit,
                )
                return {
                    "ok": False,
                    "verified": False,
                    "mutated": False,
                    "code": "non_single_text_patch",
                    "summary": "仅支持单文件文本补丁（project.patch）的三方安全局部恢复，已保留当前文件不变。",
                    "conflictDiagnostics": diag,
                }
            _require(isinstance(path, str), "Invalid recovery target")
            parts = _parts(path)
            if blocked := _file_write_denial(ctx, [path], preview=True):
                return blocked
            try:
                directory = _directory(stack, root, parts[:-1], data)
                current_snap = _snapshot_raw(directory, parts[-1], max_bytes=limit)
            except FileNotFoundError:
                current_snap = {"exists": False, "ok": False, "error": "file_missing", "version": None}

            # If current version still matches AI write after-version, direct undo is available!
            if current_snap.get("ok") and current_snap.get("version") == original.get("after"):
                return {
                    "ok": False,
                    "verified": False,
                    "mutated": False,
                    "code": "direct_undo_available",
                    "summary": "当前文件未被手改，版本仍与 AI 写后一致，可直接使用 operation.undo 撤回。",
                    "target": path,
                    "versionMatches": True,
                }

            analysis = _compute_three_way_partial_recovery(original, current_snap, path=path, max_bytes=limit)
            if subsequent_write_conflict or not analysis.get("partialRecoveryEligible"):
                diag = _build_conflict_diagnostics(
                    original,
                    current_snap,
                    path=path,
                    scope="operation",
                    operation_id=operation_id,
                    max_bytes=limit,
                    subsequent_write_conflict=subsequent_write_conflict,
                )
                reason = str(diag.get("cannotRecoverReason") or "recovery_not_eligible")
                return {
                    "ok": False,
                    "verified": False,
                    "mutated": False,
                    "code": reason,
                    "target": path,
                    "summary": f"无法安全执行局部恢复（原因：{reason}），已逐字节保留当前文件。",
                    "conflictDiagnostics": diag,
                }

            rec_storage = _recovery_storage_dir(stack, data)
            plan_id = "rec_" + secrets.token_hex(12)
            now = time.time()
            expires_at = now + _RECOVERY_TTL_SEC
            plan = {
                "planId": plan_id,
                "scope": op_scope,
                "projectId": str(ctx["projectId"]),
                "sessionId": str(ctx["sessionId"]),
                "sourceOperationId": str(operation_id),
                "sourceUndoToken": undo_token,
                "path": path,
                "baseVersion": analysis["baseVersion"],
                "baseSha256": analysis["baseSha256"],
                "candidateDigest": analysis["candidateDigest"],
                "expectedAfterVersion": original.get("after"),
                "createdAt": now,
                "expiresAt": expires_at,
                "state": "previewed",
            }
            if blocked := _file_write_denial(ctx, [path], preview=True):
                return blocked
            _recovery_plan_write_atomic(rec_storage, plan_id, plan)
            return {
                "ok": True,
                "verified": True,
                "mutated": False,
                "status": "verified",
                "mode": "preview",
                "target": path,
                "sourceOperationId": str(operation_id),
                "recoveryPlanId": plan_id,
                "baseVersion": analysis["baseVersion"],
                "candidateDigest": analysis["candidateDigest"],
                "diffPreview": analysis["diffPreview"],
                "preservedManualEdits": analysis["preservedManualEdits"],
                "revertedLineRange": analysis["revertedLineRange"],
                "expiresAt": expires_at,
                "requiresUserConfirmation": True,
                "summary": (
                    f"已生成 {path} 的三方安全局部恢复预览（planId={plan_id}），"
                    "当前文件尚未修改。请向用户展示差异并确认后再调用 mode='apply'。"
                ),
            }
        except (_Denied, OSError, ValueError, TypeError, KeyError):
            return {
                "ok": False,
                "verified": False,
                "mutated": False,
                "code": "recovery_preview_unavailable",
                "summary": "恢复预览不可用，未修改任何文件。",
            }


def apply_partial_recovery(
    ctx: dict,
    plan_id: str,
    *,
    expected_operation_id: str = "",
    check_subsequent_conflict=None,
) -> dict:
    """Re-verify recovery plan under file lock and commit an independent undoable compensation op."""
    use_posix = _use_posix_dirfd()
    root = ctx["root"]
    data = ctx["dataDir"]
    limit = _WEB_FILE_LIMIT if _web_project(ctx) else _LIMIT
    active = ctx.get("context_ok")
    if callable(active) and not active():
        return {"ok": False, "verified": False, "mutated": False, "code": "context_changed", "summary": "工程或会话已变化，已取消局部恢复写入。"}
    ids = [ctx.get(k) for k in ("projectId", "sessionId", "runId", "callId")]
    if not all(x is not None and str(x).strip() for x in ids):
        return {"ok": False, "verified": False, "mutated": False, "code": "missing_operation_identifiers", "summary": "缺少操作标识，已取消局部恢复写入。"}

    with ExitStack() as stack:
        try:
            info = root.stat()
            op_scope = _hash(str(root), info.st_dev, info.st_ino, *ids[:2])
            rec_storage = _recovery_storage_dir(stack, data)
            plan = _recovery_plan_load(rec_storage, plan_id, op_scope)
            if (
                plan.get("projectId") != str(ctx["projectId"])
                or plan.get("sessionId") != str(ctx["sessionId"])
            ):
                return {"ok": False, "verified": False, "mutated": False, "code": "scope_mismatch", "summary": "恢复计划归属与当前工程或会话不匹配，已拒绝写入。"}
            source_op_id = str(plan.get("sourceOperationId") or "")
            if expected_operation_id and expected_operation_id != source_op_id:
                return {"ok": False, "verified": False, "mutated": False, "code": "operation_mismatch", "summary": "指定的 operationId 与恢复计划不匹配，已拒绝写入。"}

            path = plan.get("path")
            _require(isinstance(path, str), "Invalid recovery target")
            parts = _parts(path)
            filename = parts[-1]
            op_storage = data / ".project-ops"
            op_storage.mkdir(mode=0o700, parents=True, exist_ok=True)
            folder = _directory(stack, op_storage, [], data)
            if use_posix:
                _require(os.fstat(folder).st_mode & 0o077 == 0, "Operation storage must be private")

            # Deterministic compensation undo token keyed by (scope, plan_id) for crash-safe idempotency.
            comp_token = "project_" + _hash("recovery_apply", op_scope, plan_id)[:32]
            existing_comp = _record(folder, comp_token, op_scope)

            if not use_posix:
                directory = _directory(stack, root, parts[:-1], data)
                _win_lock_path(op_storage, str((directory / filename).resolve(strict=False)), stack)
            else:
                try:
                    directory = _directory(stack, root, parts[:-1], data)
                except FileNotFoundError:
                    return {"ok": False, "verified": False, "mutated": False, "code": "file_missing", "target": path, "summary": "目标文件已缺失，已取消恢复写入。"}

            # Idempotency check across replays AND process restarts!
            if plan.get("state") == "applied" or existing_comp is not None:
                live_snap = _snapshot_raw(directory, filename, max_bytes=limit)
                expected_after = (existing_comp or {}).get("after") or plan.get("appliedAfterVersion")
                if plan.get("state") != "applied" and existing_comp is not None:
                    plan["state"] = "applied"
                    plan["appliedUndoToken"] = comp_token
                    plan["appliedAfterVersion"] = existing_comp.get("after")
                    plan["appliedAt"] = plan.get("appliedAt") or time.time()
                    _recovery_plan_write_atomic(rec_storage, plan_id, plan)
                if live_snap.get("ok") and expected_after and live_snap.get("version") == expected_after:
                    return {
                        "ok": True,
                        "verified": True,
                        "mutated": False,
                        "replayed": True,
                        "alreadyApplied": True,
                        "status": "verified",
                        "mode": "apply",
                        "target": path,
                        "path": path,
                        "version": expected_after,
                        "recoveryPlanId": plan_id,
                        "compensatesOperationId": source_op_id,
                        "summary": f"恢复计划 {plan_id} 已应用且当前版本一致，未重复写入。",
                    }
                return {
                    "ok": False,
                    "verified": False,
                    "mutated": False,
                    "replayed": True,
                    "alreadyApplied": True,
                    "code": "recovery_plan_already_used",
                    "target": path,
                    "recoveryPlanId": plan_id,
                    "compensatesOperationId": source_op_id,
                    "summary": f"恢复计划 {plan_id} 已被使用，且当前文件版本已变化，拒绝重复应用。",
                }

            if blocked := _file_write_denial(ctx, [path]):
                return blocked
            if time.time() > float(plan.get("expiresAt") or 0):
                return {
                    "ok": False,
                    "verified": False,
                    "mutated": False,
                    "code": "recovery_plan_expired",
                    "target": path,
                    "recoveryPlanId": plan_id,
                    "summary": "恢复预览已过期，请重新执行 preview 并让用户确认。",
                }

            if callable(active) and not active():
                return {"ok": False, "verified": False, "mutated": False, "code": "context_changed", "summary": "工程或会话已变化，已取消局部恢复写入。"}

            # Acquire exclusive file lock on POSIX before reading & validating Z.
            if use_posix:
                try:
                    info_f = os.stat(filename, dir_fd=directory, follow_symlinks=False)
                    if not stat.S_ISREG(info_f.st_mode) or info_f.st_nlink != 1:
                        return {"ok": False, "verified": False, "mutated": False, "code": "file_unavailable", "target": path, "summary": "目标文件不可用，已取消恢复写入。"}
                    lock_fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
                    stack.callback(os.close, lock_fd)
                    _fcntl.flock(lock_fd, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
                except FileNotFoundError:
                    return {"ok": False, "verified": False, "mutated": False, "code": "file_missing", "target": path, "summary": "目标文件已缺失，已取消恢复写入。"}

            current_snap = _snapshot_raw(directory, filename, max_bytes=limit)
            if not current_snap.get("exists"):
                return {"ok": False, "verified": False, "mutated": False, "code": "file_missing", "target": path, "summary": "目标文件已缺失，已取消恢复写入。"}
            if not current_snap.get("ok"):
                return {"ok": False, "verified": False, "mutated": False, "code": str(current_snap.get("error") or "encoding_mismatch"), "target": path, "summary": "目标文件编码或状态异常，已保留当前文件。"}

            cur_version = current_snap["version"]
            cur_sha = hashlib.sha256(current_snap["rawBytes"]).hexdigest()
            if cur_version != plan.get("baseVersion") or cur_sha != plan.get("baseSha256"):
                return {
                    "ok": False,
                    "verified": False,
                    "mutated": False,
                    "code": "recovery_base_version_changed",
                    "target": path,
                    "recoveryPlanId": plan_id,
                    "expectedBaseVersion": plan.get("baseVersion"),
                    "currentVersion": cur_version,
                    "summary": "预览后文件再次发生变化，已拒绝应用旧恢复计划并保留当前文件。",
                }

            source_undo_token = str(plan.get("sourceUndoToken") or "")
            original = _record(folder, source_undo_token, op_scope)
            if not original or original.get("path") != path:
                return {"ok": False, "verified": False, "mutated": False, "code": "missing_trusted_baseline", "target": path, "summary": "源操作的可信基线已不存在，已取消恢复写入。"}

            sub_conflict = (
                check_subsequent_conflict(path, source_op_id)
                if callable(check_subsequent_conflict)
                else None
            )
            if sub_conflict:
                return {
                    "ok": False,
                    "verified": False,
                    "mutated": False,
                    "code": "subsequent_ai_write_conflict",
                    "target": path,
                    "summary": "源操作之后存在未撤回或状态未知的后续 AI 写入，已拒绝局部恢复。",
                }

            analysis = _compute_three_way_partial_recovery(original, current_snap, path=path, max_bytes=limit)
            if not analysis.get("partialRecoveryEligible"):
                reason = str(analysis.get("cannotRecoverReason") or "recovery_not_eligible")
                return {
                    "ok": False,
                    "verified": False,
                    "mutated": False,
                    "code": reason,
                    "target": path,
                    "summary": f"锁内复核未通过（原因：{reason}），已保留当前文件不变。",
                }
            if analysis["candidateDigest"] != plan.get("candidateDigest"):
                return {
                    "ok": False,
                    "verified": False,
                    "mutated": False,
                    "code": "recovery_candidate_mismatch",
                    "target": path,
                    "summary": "锁内重算的候选差异与预览不一致，已取消恢复写入。",
                }

            z_text = current_snap["content"]
            z_prime = analysis["candidateContent"]
            mode = current_snap["mode"]
            temp, after = _stage(directory, z_prime, mode, stack, max_bytes=limit)

            # Re-check context right before commit boundary!
            boundary_cb = ctx.get("_checkCommitBoundary")
            if callable(boundary_cb):
                abort = boundary_cb()
                if abort is not None:
                    return {
                        "ok": False,
                        "verified": False,
                        "mutated": False,
                        "code": str(abort.get("code") or "context_changed"),
                        "target": path,
                        "summary": str(abort.get("summary") or "工程或会话已变化，已取消局部恢复写入。"),
                    }
            if callable(active) and not active():
                return {"ok": False, "verified": False, "mutated": False, "code": "context_changed", "summary": "工程或会话已变化，已取消局部恢复写入。"}

            if blocked := _file_write_denial(ctx, [path]):
                return blocked
            comp_digest = _hash("operation.recover", plan_id, cur_version, analysis["candidateDigest"])
            _prepare(
                folder,
                comp_token,
                dict(
                    scope=op_scope,
                    digest=comp_digest,
                    tool="operation.recover",
                    path=path,
                    before=z_text,
                    baseVersion=cur_version,
                    logical=cur_version,
                    after=after,
                    afterSha256=analysis["candidateDigest"],
                    compensatesOperationId=source_op_id,
                    compensatesUndoToken=source_undo_token,
                    recoveryPlanId=plan_id,
                ),
            )

            live = _directory(stack, root, parts[:-1], data)
            _require(_read(live, temp, max_bytes=limit)[1] == after, "Staged file changed")
            dir_stat = os.fstat(directory) if use_posix else os.lstat(directory)
            live_stat = os.fstat(live) if use_posix else os.lstat(live)
            _require(
                os.path.samestat(dir_stat, live_stat) and _snapshot(live, filename, max_bytes=limit)[1] == cur_version,
                "File changed before commit",
            )

            if use_posix:
                live_path = _dir_path_verified(root, parts[:-1], live)
                backup_path = live_path / (".gc-recbak-" + secrets.token_hex(8))
                try:
                    swap_res = _protected_swap_with_verification(
                        src=live_path / temp,
                        dst=live_path / filename,
                        backup_path=backup_path,
                        expected_before_sha256=hashlib.sha256(z_text.encode("utf-8")).hexdigest(),
                        expected_after_sha256=hashlib.sha256(z_prime.encode("utf-8")).hexdigest(),
                        data_dir=data,
                        rel_path=path,
                        max_bytes=limit,
                    )
                finally:
                    with suppress(FileNotFoundError, OSError):
                        if backup_path.exists():
                            os.unlink(str(backup_path))
                if not swap_res.get("ok"):
                    return {
                        "ok": False,
                        "verified": False,
                        "mutated": bool(swap_res.get("partial")),
                        "status": "partial" if swap_res.get("partial") else "rejected",
                        "code": "STAGING_CONFLICT",
                        "target": path,
                        "summary": f"局部恢复写入期间检测到外部并发修改，已保留外部内容：{path}",
                    }
                os.fsync(live)
            else:
                src_temp = live / temp
                dst_file = live / filename
                _require(not _is_reparse_or_link(dst_file), "Symlink or junction rejected")
                backup_path = live / (".gc-recbak-" + secrets.token_hex(8))
                try:
                    swap_res = _protected_swap_with_verification(
                        src=src_temp,
                        dst=dst_file,
                        backup_path=backup_path,
                        expected_before_sha256=hashlib.sha256(z_text.encode("utf-8")).hexdigest(),
                        expected_after_sha256=hashlib.sha256(z_prime.encode("utf-8")).hexdigest(),
                        data_dir=data,
                        rel_path=path,
                        max_bytes=limit,
                    )
                finally:
                    with suppress(FileNotFoundError, OSError):
                        if backup_path.exists():
                            os.unlink(str(backup_path))
                if not swap_res.get("ok"):
                    return {
                        "ok": False,
                        "verified": False,
                        "mutated": bool(swap_res.get("partial")),
                        "status": "partial" if swap_res.get("partial") else "rejected",
                        "code": "STAGING_CONFLICT",
                        "target": path,
                        "summary": f"局部恢复写入期间检测到外部并发修改，已保留外部内容：{path}",
                    }

            actual, observed, _ = _snapshot(live, filename, max_bytes=limit)
            _require(actual == z_prime and observed == after, "Readback conflict")
            written_bytes = len(z_prime.encode("utf-8"))
            changed_lines_meta, change_summary_meta = _build_write_change_metadata(
                "operation.recover", path, z_text, actual, cur_version, after, written_bytes
            )

            plan["state"] = "applied"
            plan["appliedUndoToken"] = comp_token
            plan["appliedAfterVersion"] = after
            plan["appliedAt"] = time.time()
            plan["appliedOperationId"] = str(ctx.get("callId") or "")
            _recovery_plan_write_atomic(rec_storage, plan_id, plan)

            if _web_project(ctx):
                try:
                    from .web import emit_web_preview_event

                    emit_web_preview_event(str(ctx.get("projectId") or ""), "source_changed", root=root)
                except Exception:
                    pass

            return {
                "ok": True,
                "verified": True,
                "mutated": True,
                "status": "verified",
                "mode": "apply",
                "target": path,
                "path": path,
                "baseVersion": cur_version,
                "version": after,
                "writtenBytes": written_bytes,
                "changedLines": changed_lines_meta,
                "changeSummary": change_summary_meta,
                "diffPreview": analysis["diffPreview"],
                "preservedManualEdits": analysis["preservedManualEdits"],
                "revertedLineRange": analysis["revertedLineRange"],
                "recoveryPlanId": plan_id,
                "compensatesOperationId": source_op_id,
                "_internalUndoToken": comp_token,
                "summary": (
                    f"已核对完成 {path} 的局部补偿恢复（关联原操作 {source_op_id}），"
                    "全部人工修改已逐字节保留，且本笔补偿操作可独立撤回至人工编辑版。"
                ),
            }
        except _ProjectError as exc:
            return {
                "ok": False,
                "verified": False,
                "mutated": False,
                "code": exc.error_code,
                "summary": str(exc),
            }
        except (_Denied, OSError, ValueError, TypeError, KeyError) as exc:
            return {
                "ok": False,
                "verified": False,
                "mutated": False,
                "code": "recovery_apply_rejected",
                "summary": str(exc) or "局部恢复写入被拒绝，未修改文件。",
            }


def _invoke(name, args, ctx, pending):
    _require(name in SCHEMAS and isinstance(args, dict) and len(args) <= 6)
    if name == "project.patch":
        for key in ("oldText", "newText"):
            value = args.get(key)
            if isinstance(value, str):
                _require(len(value) <= _LIMIT and len(value.encode()) <= _LIMIT,
                         f"{key} exceeds {_LIMIT} byte limit; split into smaller patches or modules")
    web_content = _web_project(ctx) and name in ("project.create", "project.replace_file")
    limit = _WEB_FILE_LIMIT if web_content else _LIMIT
    if name in ("project.create", "project.replace_file"):
        value = args.get("content")
        if isinstance(value, str):
            size = len(value.encode())
            _require(size <= limit,
                     f"content exceeds {limit} byte limit ({size} UTF-8 bytes); split into smaller modules")
    if name not in ("project.read_range", "project.read_many", "project.search", "project.stage", "project.stage_info", "project.commit_stage", "project.discard_stage"):
        # Keep numeric anchors in the transaction digest, separate from text validation.
        text_args = args
        if name == "project.patch":
            anchors = {"startLine", "endLine"} & args.keys()
            _require(all(type(args[k]) is int and args[k] >= 1 for k in anchors),
                     "Line anchors must be positive integers")
            _require(args.get("startLine", 1) <= args.get("endLine", args.get("startLine", 1)),
                     "endLine must be >= startLine")
            text_args = {k: v for k, v in args.items() if k not in anchors}
        _require(
            len(text_args) <= 4
            and all(isinstance(v, str) and len(v) <= (limit if k == "content" else _LIMIT) for k, v in text_args.items())
        )
    root, data = ctx["root"], ctx["dataDir"]
    text_types = _text_types(ctx)
    active = ctx["context_ok"]
    _require(
        active()
        and root.is_absolute()
        and data.is_absolute()
        and root != root.parent
        and root != Path.home(),
        "Unauthorized project context",
    )
    with ExitStack() as stack:
        if name in ("project.stage", "project.stage_info", "project.commit_stage", "project.discard_stage"):
            return _stage_op(name, args, ctx, pending, stack)
        if name in ("project.create", "project.patch", "project.replace_file", "project.undo"):
            res = _write(name, args, ctx, pending, stack)
            if res.get("ok") and res.get("mutated") and _web_project(ctx):
                try:
                    from .web import emit_web_preview_event

                    emit_web_preview_event(str(ctx.get("projectId") or ""), "source_changed", root=root)
                except Exception:
                    pass
            return res
        if name == "project.search":
            _require(args.keys() <= {"query", "path", "glob", "regex", "caseSensitive", "maxResults"})
            return _search_project(stack, root, data, args, active, text_types)
        if name == "project.read_many":
            return _read_many(stack, root, data, args, active, text_types)
        if name == "project.read_range":
            _require(args.keys() <= {"path", "startLine", "endLine", "maxChars", "cursor"})
            path = args.get("path", "")
            _require(isinstance(path, str) and bool(path), "path is required")
            parts = _parts(path)
            directory = _directory(stack, root, parts[:-1], data)
            return _read_range(directory, parts[-1], path, args, active, text_types=text_types)
        _require(args.keys() <= ({"path", "version"} if name == "project.check" else {"path"}))
        listing = name == "project.list"
        path = args.get("path", "." if listing else "")
        parts = [] if listing and path == "." else _parts(path)
        directory = _directory(stack, root, parts if listing else parts[:-1], data)
        if listing:
            entries, truncated = _list(directory, parts, text_types)
            _require(active(), "Project context changed")
            return _ok(f"Listed {len(entries)} entries", entries=entries, truncated=truncated)
        filename = parts[-1]
        suffix = Path(filename).suffix.lower()
        _require(suffix in text_types, "Unsupported project file")
        content, version, _ = _read(directory, filename, max_bytes=_WEB_FILE_LIMIT if _web_project(ctx) else _LIMIT)
        _require(active(), "Project context changed")
        if name == "project.read":
            if _web_project(ctx) and (_json_encoded_len(content) > 10000 or len(content.encode()) > _LIMIT):
                page = _read_range(directory, filename, path, {}, active, text_types=text_types)
                _require(page.get("version") == version, "File changed during read")
                if page.get("nextCursor"):
                    page["summary"] += ". Continue via project.read_range(path, cursor=nextCursor)."
                return page
            return _ok("Read UTF-8 text", path=path, version=version, content=content)
        _require(args.get("version", version) == version, "Version conflict")
        if suffix == ".json":
            json.loads(content, parse_constant=lambda _: _require(False, "Invalid JSON number"))
        return _ok(
            "Checked JSON syntax" if suffix == ".json" else "Checked UTF-8 text only",
            path=path,
            version=version,
        )


async def invoke(agent, name, args, ctx) -> dict:
    """Only dispatch writes after host authorization. context_ok must recheck that grant."""
    pending = {"mutated": False}
    error_code = ""
    hint = ""
    try:
        if ctx.get("_parallelFileRead") and ctx.get("worker") and ctx.get("readOnly"):
            import asyncio
            from .readonly_worker import FILE_EXECUTOR, FILE_READS

            _require(name in FILE_READS)
            return await asyncio.get_running_loop().run_in_executor(FILE_EXECUTOR, _invoke, name, args, ctx, pending)
        return _invoke(name, args, ctx, pending)
    except _ProjectError as exc:
        summary = str(exc)
        error_code = exc.error_code
        hint = exc.hint
    except _Denied as exc:
        summary = str(exc)
        error_code = _classify_read_error(exc)
    except json.JSONDecodeError:
        summary = "Invalid JSON"
        error_code = "INVALID_JSON"
    except FileNotFoundError:
        summary = "Project file or directory not found"
        error_code = "NOT_FOUND"
        hint = "Check available relative paths with project.list."
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):
        summary = "Project file or operation unavailable"
        error_code = "OPERATION_UNAVAILABLE"
    out = dict(ok=False, summary=summary, verified=False, **pending)
    if error_code:
        out["errorCode"] = error_code
    if hint:
        out["hint"] = hint
    return out
