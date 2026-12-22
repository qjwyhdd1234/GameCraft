"""Bounded local text tools. The host supplies the authorized root and write gate."""

import hashlib
import json
import os
import re
import secrets
import stat
from contextlib import ExitStack, suppress
from pathlib import Path

SCHEMAS: dict[str, str] = {
    "project.list": "{path?: relative directory, default '.'} -> entries[{path,type}], truncated",
    "project.read": "{path} -> content, version (existing UTF-8 project text, max 32 KiB)",
    "project.create": "{path, content} only on explicit user request, new .lua/.luau/.txt in existing directory, max 32 KiB",
    "project.patch": "{path, baseVersion: read.version, oldText, newText} unique exact replacement, 8 KiB each",
    "project.check": "{path, version?} verify UTF-8, version if given and JSON syntax for .json; no execution",
    "project.undo": "{undoToken} reverse one unchanged create or patch in this project/session",
}

_LIMIT = 32 * 1024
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


def _require(condition, message="Invalid project tool arguments"):
    if not condition:
        raise _Denied(message)


def _hash(*values):
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def _allowed(part):
    return (
        bool(part)
        and part.isprintable()
        and part == part.strip()
        and not part.startswith(".")
        and not _PRIVATE.search(part)
        and not _SECRET.search(part)
        and "\\" not in part
        and ":" not in part
    )


def _directory(stack, root, parts, data):
    # Walk beneath the host root using pinned descriptors, never following a link.
    parent = None
    for item in [root, *parts]:
        parent = os.open(item, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        stack.callback(os.close, parent)
        _require(
            not data.exists() or not os.path.samestat(os.fstat(parent), data.stat()), "Private runtime data"
        )
    return parent


def _list(directory, parts):
    entries = []
    with os.scandir(directory) as items:
        for i, item in enumerate(items):
            if i >= 400 or len(entries) >= 100:
                return entries, True
            if not _allowed(item.name):
                continue
            info = item.stat(follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                kind = "directory"
            elif (
                stat.S_ISREG(info.st_mode)
                and info.st_nlink == 1
                and Path(item.name).suffix.lower() in _TEXT
                and info.st_size <= _LIMIT
            ):
                kind = "file"
            else:
                continue
            entries.append({"path": "/".join([*parts, item.name]), "type": kind})
    return entries, False


def _validate(content):
    _require(
        len(content.encode()) <= _LIMIT and "\0" not in content and not _SECRET.search(content),
        "Oversized, binary or sensitive content",
    )


def _version(info, content):
    # Include file identity to detect external replacements even with identical text.
    return _hash(info.st_dev, info.st_ino, info.st_mtime_ns, info.st_mode, content)


def _read(directory, filename, lock=None):
    info = os.stat(filename, dir_fd=directory, follow_symlinks=False)
    _require(
        stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= _LIMIT,
        "Expected a small regular file without links",
    )
    fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        if lock is not None:
            import fcntl

            held = os.dup(fd)
            lock.callback(os.close, held)
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        content = stream.read(_LIMIT + 1).decode()
        current = os.stat(filename, dir_fd=directory, follow_symlinks=False)
        _require(
            os.path.samestat(info, os.fstat(fd))
            and os.path.samestat(info, current)
            and info.st_ctime_ns == current.st_ctime_ns,
            "File changed during read",
        )
        _validate(content)
        return content, _version(info, content), info.st_mode & 0o777


def _record(folder, token, scope):
    _require(re.fullmatch("project_[a-f0-9]{32}", token))
    try:
        fd = os.open(token, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        _require(stat.S_ISREG(os.fstat(fd).st_mode))
        record = json.loads(stream.read(_LIMIT * 8))
    _require(record["scope"] == scope, "Different project or session")
    return record


def _prepare(folder, token, record):
    # Exclusive creation reserves the call even across crashes. Never resend on ambiguity.
    fd = os.open(token, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600, dir_fd=folder)
    with os.fdopen(fd, "w") as stream:
        json.dump(record, stream)
        stream.flush()
        os.fsync(fd)
    os.fsync(folder)


def _ok(summary, mutated=False, **data):
    return dict(ok=True, summary=summary, verified=True, mutated=mutated, **data)


def _snapshot(directory, filename, stack=None):
    try:
        return _read(directory, filename, stack)
    except FileNotFoundError:
        return None, None, 0o600


def _stage(directory, content, mode, stack):
    _validate(content)
    temp = ".gc-" + secrets.token_hex(16)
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


def _write(name, args, ctx, pending, stack):
    root, data = ctx["root"], ctx["dataDir"]
    create, undo = name == "project.create", name == "project.undo"
    fields = {
        "project.create": {"path", "content"},
        "project.undo": {"undoToken"},
        "project.patch": {"path", "baseVersion", "oldText", "newText"},
    }
    _require(args.keys() == fields[name])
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
    _require(os.fstat(folder).st_mode & 0o077 == 0, "Operation storage must be private")
    previous = _record(folder, token, scope)
    _require(not previous or previous["digest"] == digest, "Call ID already used with different arguments")
    original = {}
    if undo:
        original = _record(folder, args["undoToken"], scope)
        _require(original and original["tool"] in ("project.create", "project.patch"), "Invalid undo token")
        path = original["path"]
    else:
        path = args["path"]
    parts = _parts(path)
    filename = parts[-1]
    suffix = Path(filename).suffix.lower()
    _require(suffix in ({".lua", ".luau", ".txt"} if create else _TEXT), "Unsupported project file")
    directory = _directory(stack, root, parts[:-1], data)
    content, version, mode = _snapshot(directory, filename, stack)
    receipt = {"path": path, **({} if undo else {"undoToken": token})}
    archive = token + ".saved"
    if previous:
        _require(ctx["context_ok"](), "Project context changed")
        _require(previous["after"] == version, "Prior result not at current version; not retried")
        if version is None:
            _require(_read(folder, archive)[1] == previous["baseVersion"], "Unconfirmed undo")
        return _ok("Verified prior operation without writing", version=version, replayed=True, **receipt)

    # A verified restoration may be the base for the next undo in a multi-edit run.
    def restoration(v):
        return "project_" + _hash("restored", scope, path, v)[:32]

    restored = _record(folder, restoration(version), scope) if version else None
    logical = restored["version"] if restored else version
    if create:
        _require(content is None, "Path already exists")
        _require(args["content"].strip(), "Provide explicit file content")
        updated = args["content"]
    elif undo:
        _require(version and original["after"] == logical, "Undo conflict; file has changed")
        updated = original["before"]
    else:
        _require(args["baseVersion"] == version, "Version conflict; read again")
        old, new = args["oldText"], args["newText"]
        _require(old and new and old != new and max(len(old.encode()), len(new.encode())) <= 8192)
        _require(
            content.find(old) >= 0 and content.find(old) == content.rfind(old),
            "oldText must match exactly once",
        )
        updated = content.replace(old, new, 1)

    temp, after = (None, None) if updated is None else _stage(directory, updated, mode, stack)
    _prepare(
        folder,
        token,
        dict(
            scope=scope,
            digest=digest,
            tool=name,
            path=path,
            before=content,
            baseVersion=version,
            logical=logical,
            after=after,
        ),
    )
    if create:
        _require(os.fstat(folder).st_dev == os.fstat(directory).st_dev, "Undo requires same-volume storage")
    if undo and after:
        _prepare(folder, restoration(after), dict(scope=scope, version=original["logical"]))
    _require(ctx["context_ok"](), "Project context changed")
    live = _directory(stack, root, parts[:-1], data)
    if temp:
        _require(_read(live, temp)[1] == after, "Staged file changed")
    _require(
        os.path.samestat(os.fstat(directory), os.fstat(live)) and _snapshot(live, filename)[1] == version,
        "File changed before commit",
    )
    if create:
        # Atomic publication without overwriting even a racing creator.
        os.link(temp, filename, src_dir_fd=live, dst_dir_fd=live, follow_symlinks=False)
    elif updated is None:
        os.rename(filename, archive, src_dir_fd=live, dst_dir_fd=folder)
    else:
        os.replace(temp, filename, src_dir_fd=live, dst_dir_fd=live)
    pending.update(receipt, mutated=True, status="unknown")
    if create:
        os.unlink(temp, dir_fd=live)
    os.fsync(live)
    if updated is None:
        os.fsync(folder)
        _require(_read(folder, archive)[1] == version, "Archive conflict")
    actual, observed, _ = _snapshot(live, filename)
    _require(actual == updated and observed == after, "Readback conflict")
    return _ok(f"{name} verified", mutated=True, baseVersion=version, version=after, **receipt)


def _parts(path):
    parts = path.split("/")
    _require(
        len(path) <= 512 and len(parts) <= 24 and all(map(_allowed, parts)),
        "Invalid or private relative path",
    )
    return parts


def _invoke(name, args, ctx, pending):
    _require(
        name in SCHEMAS
        and isinstance(args, dict)
        and len(args) <= 4
        and all(isinstance(v, str) and len(v) <= _LIMIT for v in args.values())
    )
    root, data = ctx["root"], ctx["dataDir"]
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
        if name in ("project.create", "project.patch", "project.undo"):
            return _write(name, args, ctx, pending, stack)
        _require(args.keys() <= ({"path", "version"} if name == "project.check" else {"path"}))
        listing = name == "project.list"
        path = args.get("path", "." if listing else "")
        parts = [] if listing and path == "." else _parts(path)
        directory = _directory(stack, root, parts if listing else parts[:-1], data)
        if listing:
            entries, truncated = _list(directory, parts)
            _require(active(), "Project context changed")
            return _ok(f"Listed {len(entries)} entries", entries=entries, truncated=truncated)
        filename = parts[-1]
        suffix = Path(filename).suffix.lower()
        _require(suffix in _TEXT, "Unsupported project file")
        content, version, _ = _read(directory, filename)
        _require(active(), "Project context changed")
        if name == "project.read":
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
    try:
        return _invoke(name, args, ctx, pending)
    except _Denied as exc:
        summary = str(exc)
    except json.JSONDecodeError:
        summary = "Invalid JSON"
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):
        summary = "Project file or operation unavailable"
    return dict(ok=False, summary=summary, verified=False, **pending)
