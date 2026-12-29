"""Read freshness and cache dependency validation for the agent runtime.

Separates recovery `queryKey` from cache `resultKey` and provides a single
`lookup_or_execute` path shared by single-read and parallel `observe.calls`.
Whenever freshness cannot be proven against real disk state, reads bypass the
cache and execute directly.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import stat
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping

from .contracts import digest, infer_read_query_key

_FILE_ATTRIBUTE_REPARSE_POINT = 0x0400
_MAX_OBSERVE_BATCH = 4

# Clear, concise applicability guidance for Group G / model descriptions.
# Does not mutate tool schemas or trigger any implicit tool calls.
PARALLEL_READ_GUIDANCE: dict[str, str] = {
    "observe.calls": (
        "用于 1–4 个互不依赖的只读工具并发调用（如同时查 project.search、operation.history、"
        "task.inspect、project.read_range）。禁止混入写入工具或相互依赖的调用；保留原顺序、"
        "部分成功与单条错误/取消。"
    ),
    "project.read_many": (
        "用于 1–4 个已知项目相对路径的共享预算批量读取（支持同一 startLine/endLine/maxChars）。"
        "按输入顺序返回各文件 ok/version/content/errorCode，单个文件缺失不影响其他文件。"
    ),
}

# Live, volatile, and real-time tools that must never be served from read cache.
NON_CACHEABLE_READ_TOOLS: frozenset[str] = frozenset(
    {
        "playtest.output",
        "scene.capture",
        "task.inspect",
        "evidence.read",
        "web.status",
        "web.logs",
        "web.observe_frame",
        "operation.history",
        "memory.query",
        "memory.continuity",
    }
)

_FILE_READ_TOOLS: frozenset[str] = frozenset({"project.read", "project.read_range", "project.check"})
_MULTI_FILE_READ_TOOLS: frozenset[str] = frozenset({"project.read_many"})
_LIVE_DIR_TOOLS: frozenset[str] = frozenset({"project.list", "project.search", "web.inspect"})

_MAX_READ_BYTES = 64 * 1024
_MAX_RANGE_BYTES = 512 * 1024


def _version_hash(*values: Any) -> str:
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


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
    except OSError:
        return True
    return False


def _context_root(ctx: dict[str, Any]) -> Path | None:
    raw = ctx.get("root") or ctx.get("projectRoot")
    if not raw:
        return None
    try:
        p = Path(raw)
        if not p.is_absolute():
            return None
        resolved = p.resolve(strict=True)
        return resolved if resolved.is_dir() else None
    except OSError:
        return None


def _normalize_rel_path(rel_path: Any) -> str | None:
    if not isinstance(rel_path, str):
        return None
    cleaned = rel_path.strip()
    if not cleaned or "\0" in cleaned or "\\" in cleaned or ":" in cleaned:
        return None
    if cleaned.startswith("/") or len(cleaned) > 512:
        return None
    parts = cleaned.split("/")
    if len(parts) > 24 or any(not p or p in (".", "..") or p.startswith(".") for p in parts):
        return None
    return "/".join(parts)


def file_dependency_version(
    root: Path,
    rel_path: str,
    *,
    max_bytes: int = _MAX_RANGE_BYTES,
) -> str | None:
    """Compute a live disk identity + content version matching `project._version`.

    Detects content edits, same-length same-mtime replacements, renames, link
    swaps, permission changes, and delete/recreate. Returns `None` whenever
    freshness cannot be proven.
    """
    norm = _normalize_rel_path(rel_path)
    if norm is None:
        return None
    try:
        root_resolved = root.resolve(strict=True)
        cur = root_resolved
        for part in norm.split("/"):
            cur = cur / part
            if _is_reparse_or_link(cur):
                return None
        info = os.lstat(cur)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > max_bytes:
            return None
        resolved = cur.resolve(strict=True)
        if not resolved.is_relative_to(root_resolved):
            return None
        fd = os.open(str(cur), os.O_RDONLY | getattr(os, "O_BINARY", 0))
        with os.fdopen(fd, "rb") as stream:
            raw = stream.read(max_bytes + 1)
            if len(raw) > max_bytes:
                return None
            content = raw.decode("utf-8")
            finfo = os.fstat(fd)
            after = os.lstat(cur)
            if not (
                os.path.samestat(info, finfo)
                and os.path.samestat(info, after)
                and info.st_ctime_ns == after.st_ctime_ns
            ):
                return None
        return _version_hash(info.st_dev, info.st_ino, info.st_mtime_ns, info.st_mode, content)
    except (OSError, UnicodeDecodeError, ValueError):
        return None


def _file_strict_dependency_proof(
    root: Path,
    rel_path: str,
    *,
    max_bytes: int = _MAX_RANGE_BYTES,
) -> tuple[str, str, int, int, str] | None:
    """Stricter internal proof for cache validation (includes ctime_ns, size, raw sha256).

    Separate from `file_dependency_version`, which must stay hash-compatible with
    `project._version` for `searchHits` revalidation.
    """
    norm = _normalize_rel_path(rel_path)
    if norm is None:
        return None
    try:
        root_resolved = root.resolve(strict=True)
        cur = root_resolved
        for part in norm.split("/"):
            cur = cur / part
            if _is_reparse_or_link(cur):
                return None
        info = os.lstat(cur)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > max_bytes:
            return None
        resolved = cur.resolve(strict=True)
        if not resolved.is_relative_to(root_resolved):
            return None
        fd = os.open(str(cur), os.O_RDONLY | getattr(os, "O_BINARY", 0))
        with os.fdopen(fd, "rb") as stream:
            raw = stream.read(max_bytes + 1)
            if len(raw) > max_bytes:
                return None
            content = raw.decode("utf-8")
            finfo = os.fstat(fd)
            after = os.lstat(cur)
            if not (
                os.path.samestat(info, finfo)
                and os.path.samestat(info, after)
                and info.st_ctime_ns == after.st_ctime_ns
                and info.st_size == after.st_size
            ):
                return None
        ver = _version_hash(info.st_dev, info.st_ino, info.st_mtime_ns, info.st_mode, content)
        raw_sha = hashlib.sha256(raw).hexdigest()
        return (norm, ver, int(info.st_ctime_ns), int(info.st_size), raw_sha)
    except (OSError, UnicodeDecodeError, ValueError):
        return None


def compute_dependency_vector(
    tool: str,
    args: dict[str, Any] | None,
    ctx: dict[str, Any],
) -> tuple[Any, ...] | None:
    """Build a live dependency proof vector for a cacheable read.

    Returns `None` if the tool is volatile or freshness cannot be proven.
    """
    if tool in NON_CACHEABLE_READ_TOOLS or tool in _LIVE_DIR_TOOLS:
        # Live/volatile tools, directory listings, full-tree search, and
        # web.inspect must always execute live because freshness cannot be
        # proven cheaply without a full tree scan.
        return None
    safe_args = args if isinstance(args, dict) else {}
    root = _context_root(ctx)

    if tool in _FILE_READ_TOOLS:
        if root is None:
            # Explicit mock contexts without a filesystem root remain eligible
            # for scope-bound unit deduplication.
            return ("no_root",)
        rel_path = safe_args.get("path")
        max_bytes = _MAX_RANGE_BYTES if tool == "project.read_range" else _MAX_READ_BYTES
        proof = _file_strict_dependency_proof(root, rel_path, max_bytes=max_bytes) if isinstance(rel_path, str) else None
        if proof is None:
            return None
        norm, ver, ctime_ns, size_b, raw_sha = proof
        return ("file", str(root), norm, ver, ctime_ns, size_b, raw_sha)

    if tool in _MULTI_FILE_READ_TOOLS:
        if root is None:
            return ("no_root",)
        paths = safe_args.get("paths")
        if not isinstance(paths, list) or not (1 <= len(paths) <= 4):
            return None
        entries: list[tuple[str, str, int, int, str]] = []
        for p in paths:
            if not isinstance(p, str):
                return None
            proof = _file_strict_dependency_proof(root, p, max_bytes=_MAX_RANGE_BYTES)
            if proof is None:
                return None
            entries.append(proof)
        return (
            "files",
            str(root),
            tuple(entries),
            safe_args.get("startLine", 1),
            safe_args.get("endLine", None),
            safe_args.get("charOffset", 0),
            safe_args.get("maxChars", 16000),
        )

    return ("scope_bound",)


def build_query_key(
    tool: str,
    args: dict[str, Any] | None,
    ctx: dict[str, Any],
    result: dict[str, Any] | None = None,
) -> str:
    """Return the failure-recovery query identity (distinct from cache `resultKey`)."""
    return infer_read_query_key(tool, args or {}, ctx, result or {})


def _is_context_ok(ctx: dict[str, Any]) -> bool:
    ctx_ok = ctx.get("context_ok")
    if not callable(ctx_ok):
        return True
    try:
        return bool(ctx_ok())
    except Exception:
        return False


def _resolved_root_str(ctx: dict[str, Any]) -> str:
    root = _context_root(ctx)
    if root is not None:
        return str(root)
    raw = ctx.get("root") or ctx.get("projectRoot")
    return str(raw or "")


def _target_revision_sig(ctx: dict[str, Any]) -> str:
    for key in ("targetRevision", "expectedTargetVersion", "baseRevision", "expectedVersion"):
        val = ctx.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    return ""


def scope_signature(ctx: dict[str, Any]) -> tuple[Any, ...]:
    """Return the immutable scope tuple checked before cache hit and after async reads."""
    return (
        str(ctx.get("projectId") or ""),
        _resolved_root_str(ctx),
        str(ctx.get("sessionId") or ""),
        str(ctx.get("role") or ("worker" if ctx.get("worker") else "")),
        str(ctx.get("mode") or ""),
        bool(ctx.get("readOnly") or False),
        bool(ctx.get("previewOnly") or False),
        str(ctx.get("studioId") or ""),
        str(ctx.get("engineKind") or ""),
        int(ctx.get("scopeEpoch") or 0),
        int(ctx.get("expectedHighlightVersion") or 0),
        int(ctx.get("frameEpoch") or ctx.get("viewGeneration") or ctx.get("generation") or 0),
        str(ctx.get("permissionVersion") or ctx.get("authzVersion") or ""),
        _target_revision_sig(ctx),
        digest(ctx.get("sceneIdentity") or {}),
        digest(ctx.get("selection") or []),
        digest(ctx.get("sceneSelection") or []),
    )


def _base_slot_key(tool: str, args: dict[str, Any], ctx: dict[str, Any], *, read_only: bool) -> tuple[Any, ...]:
    return (
        str(tool),
        digest(args),
        str(ctx.get("projectId") or ""),
        _resolved_root_str(ctx),
        str(ctx.get("sessionId") or ""),
        str(ctx.get("role") or ("worker" if ctx.get("worker") else "")),
        str(ctx.get("mode") or ""),
        str(ctx.get("studioId") or ""),
        str(ctx.get("engineKind") or ""),
        int(ctx.get("scopeEpoch") or 0),
        str(ctx.get("permissionVersion") or ctx.get("authzVersion") or ""),
        _target_revision_sig(ctx),
        bool(read_only),
        digest(ctx.get("sceneIdentity") or {}),
        digest(ctx.get("selection") or []),
        digest(ctx.get("sceneSelection") or []),
    )


def build_result_key(
    tool: str,
    args: dict[str, Any] | None,
    ctx: dict[str, Any],
    *,
    reads_set: frozenset[str] | set[str],
    read_only: bool = False,
    dep_vector: tuple[Any, ...] | None = None,
) -> tuple[Any, ...] | None:
    """Build a strict cache `resultKey` combining exact args, scope, and live dependencies."""
    if tool not in reads_set or tool in NON_CACHEABLE_READ_TOOLS:
        return None
    safe_args = args if isinstance(args, dict) else {}
    deps = compute_dependency_vector(tool, safe_args, ctx) if dep_vector is None else dep_vector
    if deps is None:
        return None
    return (*_base_slot_key(tool, safe_args, ctx, read_only=read_only), deps)


def _clone_cached_result(raw: dict[str, Any]) -> dict[str, Any]:
    copied = copy.deepcopy(raw)
    copied["reusedObservation"] = True
    copied["cacheHit"] = True
    copied["revalidated"] = True
    summary = copied.get("summary")
    if summary and "复用本轮" not in str(summary):
        copied["summary"] = f"{summary}（复用本轮已核验只读结果）"
    return copied


def _drop_stale_entries_for_slot(
    cache: dict[tuple[Any, ...], dict[str, Any]],
    slot_prefix: tuple[Any, ...],
    keep_key: tuple[Any, ...] | None,
) -> bool:
    stale_keys = [k for k in cache if k[:-1] == slot_prefix and k != keep_key]
    for k in stale_keys:
        cache.pop(k, None)
    return bool(stale_keys)


def _has_uncertain_boundary(tool: str, res: dict[str, Any]) -> bool:
    if (
        res.get("encodingError") is True
        or res.get("boundaryUncertain") is True
        or res.get("invalidUtf8") is True
    ):
        return True
    if (
        tool in _FILE_READ_TOOLS
        and res.get("truncated") is True
        and res.get("eof") is not True
        and not res.get("nextCursor")
    ):
        return True
    return False


async def lookup_or_execute(
    cache: dict[tuple[Any, ...], dict[str, Any]],
    *,
    tool: str,
    args: dict[str, Any] | None,
    ctx: dict[str, Any],
    reads_set: frozenset[str] | set[str],
    read_only: bool,
    execute_fn: Callable[[], Awaitable[dict[str, Any]]],
    stats: dict[str, int] | None = None,
) -> tuple[dict[str, Any], bool, float, str]:
    """Single shared cache lookup/revalidate/execute path for single and parallel reads.

    Returns `(result, cache_hit, duration_sec, invalidated_reason)`.
    """
    safe_args = args if isinstance(args, dict) else {}
    context_active_before = _is_context_ok(ctx)
    scope_before = scope_signature(ctx)
    dep_before = (
        compute_dependency_vector(tool, safe_args, ctx)
        if (context_active_before and tool in reads_set and tool not in NON_CACHEABLE_READ_TOOLS)
        else None
    )
    slot_prefix = _base_slot_key(tool, safe_args, ctx, read_only=read_only)
    result_key = (
        build_result_key(
            tool,
            safe_args,
            ctx,
            reads_set=reads_set,
            read_only=read_only,
            dep_vector=dep_before,
        )
        if (context_active_before and dep_before is not None)
        else None
    )

    invalidated_reason = ""
    if context_active_before and result_key is not None and result_key in cache:
        if not _is_context_ok(ctx):
            _drop_stale_entries_for_slot(cache, slot_prefix, None)
            invalidated_reason = "scope_changed"
            if stats is not None:
                stats["invalidated"] = stats.get("invalidated", 0) + 1
        else:
            if stats is not None:
                stats["cacheHit"] = stats.get("cacheHit", 0) + 1
                stats["revalidated"] = stats.get("revalidated", 0) + 1
            return _clone_cached_result(cache[result_key]), True, 0.0, ""

    # Count actual cache lookups only. Live probes and unprovable dependencies
    # bypass memoization entirely and are not misses.
    if result_key is not None and stats is not None:
        stats["cacheMiss"] = stats.get("cacheMiss", 0) + 1

    if not context_active_before:
        _drop_stale_entries_for_slot(cache, slot_prefix, None)
        invalidated_reason = "scope_changed"
        if stats is not None:
            stats["invalidated"] = stats.get("invalidated", 0) + 1
    elif _drop_stale_entries_for_slot(cache, slot_prefix, result_key):
        invalidated_reason = "dependency_changed"
        if stats is not None:
            stats["invalidated"] = stats.get("invalidated", 0) + 1
    elif tool in NON_CACHEABLE_READ_TOOLS or tool in _LIVE_DIR_TOOLS:
        invalidated_reason = "non_cacheable"
    elif dep_before is None and tool in reads_set:
        invalidated_reason = "freshness_unproven"

    t0 = time.monotonic()
    res = await execute_fn()
    dur = round(time.monotonic() - t0, 3)

    if not isinstance(res, dict):
        return res, False, dur, invalidated_reason

    scope_after = scope_signature(ctx)
    active = _is_context_ok(ctx)

    if not active or scope_after != scope_before:
        _drop_stale_entries_for_slot(cache, slot_prefix, None)
        return res, False, dur, "scope_changed"

    if _has_uncertain_boundary(tool, res):
        _drop_stale_entries_for_slot(cache, slot_prefix, None)
        if stats is not None:
            stats["invalidated"] = stats.get("invalidated", 0) + 1
        return res, False, dur, "boundary_uncertain"

    if result_key is not None and res.get("ok") is True and res.get("verified") is True:
        dep_after = compute_dependency_vector(tool, safe_args, ctx)
        if dep_after == dep_before:
            cache[result_key] = copy.deepcopy(res)
            if stats is not None and dep_before != ("no_root",):
                stats["revalidated"] = stats.get("revalidated", 0) + 1
        else:
            invalidated_reason = "changed_during_read"
            if stats is not None:
                stats["invalidated"] = stats.get("invalidated", 0) + 1

    return res, False, dur, invalidated_reason


def validate_observe_batch(
    calls: Any,
    *,
    registry: Mapping[str, Any] | set[str] | frozenset[str],
    reads_set: frozenset[str] | set[str],
    max_calls: int = _MAX_OBSERVE_BATCH,
) -> tuple[bool, list[str], str]:
    """Validate an `observe.calls` batch strictly before dispatching any item.

    Rejects empty batches, oversized batches, malformed entries, nested
    `observe.calls`, unknown tools, and ANY non-read/write tool mixed into the batch.
    Returns `(ok, bad_tools, error_message)`.
    """
    if not isinstance(calls, list) or not calls:
        return False, [], "观察批量请求 calls 必须为非空数组。"
    if len(calls) > max_calls:
        return False, [], f"观察批量请求最多支持 {max_calls} 项（收到 {len(calls)} 项）。"
    bad_tools: list[str] = []
    for idx, item in enumerate(calls):
        if not isinstance(item, dict):
            bad_tools.append(f"#{idx}:invalid_item")
            continue
        tname = item.get("tool")
        targs = item.get("args", {})
        if not isinstance(tname, str) or not tname.strip():
            bad_tools.append(f"#{idx}:missing_tool")
            continue
        clean_tool = tname.strip()
        if not isinstance(targs, dict):
            bad_tools.append(f"{clean_tool}:invalid_args")
            continue
        if clean_tool == "observe.calls" or clean_tool not in registry or clean_tool not in reads_set:
            bad_tools.append(clean_tool)
    if bad_tools:
        return (
            False,
            bad_tools,
            f"观察批量请求仅允许只读工具，包含不可用或写操作工具：{', '.join(bad_tools)}",
        )
    return True, [], ""


async def execute_observe_batch(
    calls: list[dict[str, Any]],
    *,
    registry: Mapping[str, Any] | set[str] | frozenset[str],
    reads_set: frozenset[str] | set[str],
    read_only: bool,
    ctx: dict[str, Any],
    cache: dict[tuple[Any, ...], dict[str, Any]],
    execute_sub_fn: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]],
    stats: dict[str, int] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    max_calls: int = _MAX_OBSERVE_BATCH,
) -> tuple[bool, list[dict[str, Any]], str]:
    """Execute a validated read-only `observe.calls` batch concurrently, preserving order.

    Guarantees:
      - Rejects the entire batch without executing anything if any write/unknown tool is mixed in.
      - Runs valid items concurrently via `asyncio.gather(..., return_exceptions=True)`.
      - Preserves exact input order regardless of completion order.
      - Isolates partial failures (one error never hides or drops sibling results).
      - Handles cancellation gracefully without returning stale cached results.

    Returns `(batch_accepted, ordered_entries, rejection_reason)` where each entry has:
      `tool`, `args`, `result`, `cacheHit`, `durationSec`, `invalidatedReason`.
    """
    ok, bad_tools, reason = validate_observe_batch(
        calls, registry=registry, reads_set=reads_set, max_calls=max_calls
    )
    if not ok:
        return False, [], reason

    def _is_cancelled() -> bool:
        if not callable(cancel_check):
            return False
        try:
            return bool(cancel_check())
        except Exception:
            return True

    async def _run_one(item: dict[str, Any]) -> dict[str, Any]:
        tname = str(item["tool"]).strip()
        targs = dict(item.get("args") or {})
        if _is_cancelled():
            return {
                "tool": tname,
                "args": targs,
                "result": {
                    "ok": False,
                    "verified": False,
                    "mutated": False,
                    "status": "cancelled",
                    "errorCode": "cancelled",
                    "summary": "并行读取在派发前已取消。",
                },
                "cacheHit": False,
                "durationSec": 0.0,
                "invalidatedReason": "cancelled",
            }
        try:
            res, hit, dur, inv = await lookup_or_execute(
                cache,
                tool=tname,
                args=targs,
                ctx=ctx,
                reads_set=reads_set,
                read_only=read_only,
                execute_fn=lambda: execute_sub_fn(tname, targs),
                stats=stats,
            )
            if not isinstance(res, dict):
                res = {
                    "ok": False,
                    "verified": False,
                    "mutated": False,
                    "status": "error",
                    "errorCode": "invalid_result",
                    "summary": "工具返回格式无效。",
                }
            return {
                "tool": tname,
                "args": targs,
                "result": res,
                "cacheHit": bool(hit),
                "durationSec": dur,
                "invalidatedReason": inv,
            }
        except asyncio.CancelledError:
            return {
                "tool": tname,
                "args": targs,
                "result": {
                    "ok": False,
                    "verified": False,
                    "mutated": False,
                    "status": "cancelled",
                    "errorCode": "cancelled",
                    "summary": "并行读取已取消。",
                },
                "cacheHit": False,
                "durationSec": 0.0,
                "invalidatedReason": "cancelled",
            }
        except Exception as exc:
            return {
                "tool": tname,
                "args": targs,
                "result": {
                    "ok": False,
                    "verified": False,
                    "mutated": False,
                    "status": "error",
                    "errorCode": type(exc).__name__,
                    "error": str(exc)[:240],
                    "summary": f"并行读取失败：{type(exc).__name__}",
                },
                "cacheHit": False,
                "durationSec": 0.0,
                "invalidatedReason": "exception",
            }

    tasks = [asyncio.create_task(_run_one(c)) for c in calls]
    try:
        ordered = await asyncio.gather(*tasks)
    except asyncio.CancelledError:
        for t in tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    return True, list(ordered), ""
