"""Scoped ZIP publication and compensating rollback. Never write through a redirect."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
import uuid

from .authz import locked_project_path


def stamp(p):
    if not p.exists():
        return None
    with p.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def checked(root, rel, ctx):
    p = root / rel
    if (not rel or ":" in rel or ".." in Path(rel).parts or not p.is_relative_to(root)
            or p == root or p.resolve() != p or p.is_symlink()
            or any(part.endswith((" ", ".")) or getattr(os.path, "isreserved", lambda v: False)(part)
                   for part in Path(rel).parts)):
        raise PermissionError
    for parent in p.parents:
        if parent == root:
            break
        if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
            raise PermissionError
    if (p.exists() and not p.is_file()) or locked_project_path(ctx, [rel]):
        raise PermissionError
    return p


def scope(ctx, root):
    return [str(root), ctx.get("projectId"), ctx.get("sessionId")]


def journal(ctx, token):
    if uuid.UUID(hex=token).hex != token:
        raise ValueError
    return Path(ctx["dataDir"]) / "archive-undo" / token


def publish(path, source, expected, wanted, guard):
    if wanted is None:
        guard()
        if stamp(path) != expected:
            raise PermissionError
        path.unlink()
        return
    path.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as fp:
        tmp = Path(fp.name)
        try:
            with source.open("rb") as src:
                shutil.copyfileobj(src, fp)
        except BaseException:
            fp.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        if stamp(tmp) != wanted:
            raise ValueError
        guard()
        if expected is None:
            # Atomic no-clobber for new paths, even when a second writer races us.
            if os.name == "nt":
                os.rename(tmp, path)
            else:
                os.link(tmp, path)
        else:
            if stamp(path) != expected:
                raise PermissionError
            tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def commit(root, ctx, folder, rows, cancel, *, undo=False):
    from .archive_tools import _check_commit_boundary, _err
    src, dst = ("new", "old") if undo else ("old", "new")
    applied = []
    dirs = set()
    rejected = None

    def guard():
        nonlocal rejected
        if cancel.is_set():
            raise InterruptedError
        rejected = _check_commit_boundary(ctx, "archive.extract")
        if rejected:
            raise InterruptedError
        checked(root, row["path"], ctx)

    try:
        for row in rows:
            p = checked(root, row["path"], ctx)
            if stamp(p) != row[src] or stamp(folder / row["id"] / dst) != row[dst]:
                raise PermissionError
        for row in rows:
            p = checked(root, row["path"], ctx)
            guard()
            dirs.update(d for d in p.parents if d.is_relative_to(root) and not d.exists())
            publish(p, folder / row["id"] / dst, row[src], row[dst], guard)
            applied.append(row)
            guard()
        for row in rows:
            if stamp(checked(root, row["path"], ctx)) != row[dst]:
                raise PermissionError
        if rows:
            guard()
    except Exception:
        failed = []
        for item in reversed(applied):
            try:
                p = checked(root, item["path"], ctx)
                publish(p, folder / item["id"] / src, item[dst], item[src],
                        lambda: checked(root, item["path"], ctx))
                if stamp(p) != item[src]:
                    raise ValueError
            except Exception:
                failed.append(item["path"])
        for d in sorted(dirs, key=lambda d: len(d.parts), reverse=True):
            try:
                d.rmdir()
            except OSError:
                pass
        if failed:
            result = _err("ARCHIVE_RECONCILE", "部分文件已变化，无法安全恢复，请核对现场。")
            result.update(status="unknown", mutated=True, paths=failed, requiresReconcile=True)
            return result
        return rejected or _err("UNDO_CONFLICT" if undo else "EXTRACT_FAILED",
                                "文件、授权或任务状态发生变化，操作已停止，未保留本次改动。")
    return None


def undo_sync(ctx, key, cancel):
    from .archive_tools import _err, _ok
    try:
        root = Path(ctx["root"]).resolve()
        if not isinstance(key, str) or not key.startswith("archiveundo:"):
            raise ValueError
        folder = journal(ctx, key.split(":", 1)[1])
        manifest = json.loads((folder / "manifest.json").read_text("utf-8"))
        if manifest["scope"] != scope(ctx, root) or any(
                item["id"] != str(i) for i, item in enumerate(manifest["files"])):
            raise ValueError
        error = commit(root, ctx, folder, manifest["files"], cancel, undo=True)
        if error:
            return error
        shutil.rmtree(folder, ignore_errors=True)
        return _ok("已核验并撤销解压。", {}, mutated=True)
    except (OSError, KeyError, ValueError, TypeError):
        return _err("UNDO_CONFLICT", "找不到当前工程的有效解压记录。")


async def settled(fn, *args, **kwargs):
    """A cancelled waiter must not let a writer escape the transaction lock."""
    cancel = threading.Event()
    task = asyncio.create_task(asyncio.to_thread(fn, *args, cancel=cancel, **kwargs))
    while True:
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            cancel.set()
            if task.done():
                return task.result()


async def undo(agent, name, args, ctx):
    return await settled(undo_sync, ctx, args["undoToken"])
