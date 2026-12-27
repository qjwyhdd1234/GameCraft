"""Side-effect-free observation ledger and bounded summary for Group A.

Tracks three independent metrics across a turn (fixing the A/B/A/B alternating
repeat blind spot while never blocking any legitimate read):
  - `duplicateCalls`: repeated (scope, tool, canonical_args, result_fingerprint) calls.
  - `coveredCalls`: read calls whose exact scope/version/range/char interval is
    already covered by a prior equal-or-wider active verified observation.
  - `batchHasNewInfo`: per-batch boolean indicating whether at least one item
    contributed new information (a mixed batch of 3 duplicates + 1 new item
    records batchHasNewInfo=True WITHOUT clearing duplicateCalls/coveredCalls).

Also builds a strictly bounded, sanitized model view (`build_model_view()`)
controlled by `GAMECRAFT_OPT_OBS_SUMMARY` (enabled by default; set to `0` to
disable and fall back cleanly).

Integration contract for Group G (`loop.py`):
  - Construct one `ObservationLedger()` per turn (or pass `enabled=...`).
  - Single observation: `ledger.record(tool, args, res, step=step, scope_key=..., reused=...)`
  - Parallel batch (`observe.calls`): `ledger.record_batch(items, step=step, scope_key=..., batch_id=str(step))`
  - Write/undo/stage commit: `ledger.invalidate_path(path, reason="write")` / `invalidate_paths(...)` / `invalidate_all(reason="undo")`
  - External check before prompt build: `ledger.revalidate_against_root(ctx.get("root"))`
  - User steer / correction: `ledger.invalidate_on_user_steer(reason="user_steer")`
  - Target/editor/selection switch: `ledger.invalidate_on_target_switch(new_target=..., reason="target_switch")`
  - Model view injection: `view = ledger.build_model_view()` -> attach only when not `None`.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

from . import read_freshness
from .contracts import digest, normalize_target

ENV_OBS_SUMMARY_ENABLED = "GAMECRAFT_OPT_OBS_SUMMARY"

DEFAULT_MAX_STEPS = 8
DEFAULT_MAX_ENTRIES = 16
DEFAULT_MAX_CHARS = 1500

VALID_RESULT_STATES: frozenset[str] = frozenset(
    {
        "non_empty",
        "empty_page",
        "empty_authorized_scope",
        "partial",
        "error",
        "denied",
    }
)

_DISABLED_VALUES: frozenset[str] = frozenset({"0", "false", "off", "no"})

_SECRET_AND_INTERNAL_KEYS: frozenset[str] = frozenset(
    {
        "undoToken",
        "_internalUndoToken",
        "sourceUndoToken",
        "candidateContent",
        "before",
        "after",
        "_visualAttachment",
        "apiKey",
        "openaiApiKey",
        "authorization",
        "token",
        "secret",
    }
)

_OBS_NOISE_KEYS: frozenset[str] = frozenset(
    {
        "ts",
        "timestamp",
        "createdAt",
        "updatedAt",
        "capturedAt",
        "finishedAt",
        "startedAt",
        "at",
        "duration_sec",
        "durationSec",
        "elapsedSec",
        "latencyMs",
        "continuationRef",
        "continuationExpiresAt",
        "recoveryPlanId",
        "expiresAt",
        "callId",
        "requestId",
        "attemptId",
        "reusedObservation",
        "cacheHit",
        "revalidated",
        "compacted",
    }
)

_FILE_SLICE_TOOLS: frozenset[str] = frozenset({"project.read", "project.read_range", "project.read_many"})

_DENIED_CODES: frozenset[str] = frozenset(
    {
        "denied",
        "forbidden",
        "permission_denied",
        "unauthorized",
        "read_only",
        "worker_forbidden",
        "scope_mismatch",
        "cross_session_forbidden",
        "approval_required",
    }
)

_VOLATILE_TOOL_SET: frozenset[str] = read_freshness.NON_CACHEABLE_READ_TOOLS | frozenset(
    {"project.list", "project.search", "web.inspect"}
)

_RUNTIME_HANDLE_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:sess|session|task|run|call|appr|plan|cont|ev)_[A-Za-z0-9][A-Za-z0-9_-]*"
    r"|(?<![A-Za-z0-9])op_[0-9a-fA-F]{12,}"
    r"|(?<![A-Za-z0-9])project_[A-Za-z0-9_-]{8,}"
)
_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_POSIX_ABS_PATH_RE = re.compile(
    r"(?<!\w)/(?:Users|home|tmp|var|private|etc|opt|root|Volumes|mnt|srv)(?:/[^\s\"'`,;)]*)+"
)
_WIN_ABS_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9])[A-Za-z]:\\(?:[^\s\"'`,;)]+\\?)+"
    r"|(?<![A-Za-z0-9])[A-Za-z]:/(?:[^\s\"'`,;)]+/?)+"
)
_UNC_PATH_RE = re.compile(r"\\\\[A-Za-z0-9_.-]+\\[^\s\"'`,;)]+")
_TOKEN_LEAK_RE = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{12,}|Bearer\s+[A-Za-z0-9._-]+)\b", re.IGNORECASE)


def is_obs_summary_enabled(env: Mapping[str, str] | None = None) -> bool:
    """Return True unless `GAMECRAFT_OPT_OBS_SUMMARY` is explicitly disabled."""
    source = os.environ if env is None else env
    raw = source.get(ENV_OBS_SUMMARY_ENABLED)
    if raw is None:
        return True
    return str(raw).strip().lower() not in _DISABLED_VALUES


def sanitize_obs_text(text: Any, *, foreign_ids: Iterable[str] = (), max_len: int = 120) -> str:
    """Strip secrets, runtime handles, foreign IDs, and private absolute paths."""
    out = str(text or "")
    if not out:
        return ""
    for raw_id in foreign_ids or ():
        tok = str(raw_id or "").strip()
        if tok and len(tok) >= 4:
            out = out.replace(tok, "")
    out = _TOKEN_LEAK_RE.sub("[redacted]", out)
    out = _UNC_PATH_RE.sub("[path]", out)
    out = _WIN_ABS_PATH_RE.sub("[path]", out)
    out = _POSIX_ABS_PATH_RE.sub("[path]", out)
    out = _RUNTIME_HANDLE_RE.sub("", out)
    out = _UUID_RE.sub("", out)
    out = " ".join(out.split())
    if max_len > 0 and len(out) > max_len:
        out = out[: max_len - 1].rstrip() + "…"
    return out


def _strip_noise(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: _strip_noise(v)
            for k, v in value.items()
            if k not in _OBS_NOISE_KEYS and k not in _SECRET_AND_INTERNAL_KEYS
        }
    if isinstance(value, list):
        return [_strip_noise(item) for item in value]
    return value


def _short_version(raw: Any) -> str:
    val = str(raw or "").strip()
    if not val:
        return ""
    clean = sanitize_obs_text(val, max_len=32)
    if len(clean) > 20 and re.fullmatch(r"[0-9a-fA-F]{20,}", clean):
        return clean[:12]
    return clean[:24]


def _normalize_rel_path(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    cleaned = raw.strip().replace("\\", "/")
    if not cleaned:
        return ""
    if cleaned.startswith("/") or re.match(r"^[A-Za-z]:/", cleaned) or cleaned.startswith("//"):
        return ""
    if cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.strip("/")


def _tool_kind(tool: str) -> str:
    t = str(tool or "").strip()
    if t in ("project.read", "project.read_range"):
        return "file_slice"
    if t == "project.read_many":
        return "file_multi"
    if t == "project.search":
        return "search"
    if t == "project.list":
        return "directory"
    if t == "operation.history":
        return "history"
    if t.startswith("task."):
        return "task"
    if t.startswith("evidence."):
        return "evidence"
    if t.startswith("memory."):
        return "memory"
    if t in ("scene.capture", "playtest.output", "web.status", "web.logs", "web.observe_frame"):
        return "live_state"
    if t.startswith("web."):
        return "web"
    return "tool"


def sanitize_scope_label(
    tool: str,
    args: dict[str, Any] | None,
    res: dict[str, Any] | None,
    *,
    scope_key: str = "",
    foreign_ids: Iterable[str] = (),
) -> str:
    """Produce a short, non-sensitive scope label suitable for model views."""
    safe_args = args if isinstance(args, dict) else {}
    r = res if isinstance(res, dict) else {}
    data_obj = r.get("data") if isinstance(r.get("data"), dict) else {}

    explicit_scope = data_obj.get("queryScope") or r.get("queryScope")
    if isinstance(explicit_scope, str) and explicit_scope.strip():
        return sanitize_obs_text(explicit_scope, foreign_ids=foreign_ids, max_len=40)

    if tool == "operation.history":
        return "current_project_and_session"
    if tool in _FILE_SLICE_TOOLS:
        rel = _normalize_rel_path(r.get("path") or safe_args.get("path") or "")
        if rel:
            return sanitize_obs_text(rel, foreign_ids=foreign_ids, max_len=48)
        paths = safe_args.get("paths")
        if isinstance(paths, list) and paths:
            normed = [_normalize_rel_path(p) for p in paths[:4]]
            normed = [p for p in normed if p]
            if normed:
                return sanitize_obs_text(",".join(normed), foreign_ids=foreign_ids, max_len=48)
        return "project_files"
    if tool == "project.search":
        rel = _normalize_rel_path(safe_args.get("path") or "")
        return sanitize_obs_text(f"search:{rel or '.'}", foreign_ids=foreign_ids, max_len=40)
    if tool == "project.list":
        rel = _normalize_rel_path(safe_args.get("path") or "")
        return sanitize_obs_text(f"dir:{rel or '.'}", foreign_ids=foreign_ids, max_len=40)
    if tool.startswith("task.") or tool.startswith("evidence."):
        return "current_session"
    if tool.startswith("memory."):
        return "current_project_memory"
    if tool in ("scene.capture", "playtest.output", "web.status", "web.logs", "web.observe_frame"):
        return "live_runtime"
    if scope_key:
        # Never echo raw session/project IDs from scope_key.
        return "current_scope"
    return "current_scope"


def classify_result_state(tool: str, res: dict[str, Any] | None) -> str:
    """Classify a tool observation into one of the 6 contract result states."""
    if not isinstance(res, dict):
        return "error"
    data_obj = res.get("data") if isinstance(res.get("data"), dict) else {}

    explicit = data_obj.get("resultState") or res.get("resultState")
    if isinstance(explicit, str) and explicit in VALID_RESULT_STATES:
        # Never let a malformed explicit empty state mask ok=False.
        if res.get("ok") is False and explicit in ("non_empty", "empty_page", "empty_authorized_scope"):
            pass
        else:
            return explicit

    status = str(res.get("status") or "").strip().lower()
    err_code = str(res.get("errorCode") or res.get("code") or data_obj.get("errorCode") or "").strip().lower()

    if res.get("ok") is False or status in ("error", "failed", "rejected", "cancelled", "timeout"):
        if err_code in _DENIED_CODES or "forbidden" in err_code or "permission" in err_code or "denied" in err_code:
            return "denied"
        if status == "partial":
            return "partial"
        return "error"

    if status == "partial":
        return "partial"

    if tool == "project.read_many":
        items = res.get("items") if isinstance(res.get("items"), list) else data_obj.get("items")
        if isinstance(items, list):
            if not items:
                return "empty_page"
            ok_count = sum(1 for it in items if isinstance(it, dict) and it.get("ok") is True)
            fail_count = sum(1 for it in items if isinstance(it, dict) and it.get("ok") is False)
            if ok_count > 0 and fail_count > 0:
                return "partial"
            if fail_count > 0 and ok_count == 0:
                return "error"
            return "non_empty"

    if res.get("encodingError") is True or res.get("boundaryUncertain") is True:
        return "partial"

    if tool == "operation.history":
        ops = data_obj.get("operations") if isinstance(data_obj.get("operations"), list) else res.get("operations")
        if isinstance(ops, list) and len(ops) == 0:
            has_more = bool(data_obj.get("hasMore") if "hasMore" in data_obj else res.get("hasMore"))
            scope_exhausted = data_obj.get("scopeExhausted") if "scopeExhausted" in data_obj else res.get("scopeExhausted")
            if scope_exhausted is True or not has_more:
                return "empty_authorized_scope"
            return "empty_page"
        return "non_empty"

    if tool == "project.search":
        matches = res.get("matches") if isinstance(res.get("matches"), list) else data_obj.get("matches")
        total = res.get("totalMatches") if res.get("totalMatches") is not None else data_obj.get("totalMatches")
        if isinstance(matches, list) and len(matches) == 0:
            has_more = bool(res.get("hasMore") or data_obj.get("hasMore") or res.get("nextCursor") or data_obj.get("nextCursor"))
            if has_more or (isinstance(total, int) and total > 0):
                return "empty_page"
            return "empty_authorized_scope"
        if res.get("truncated") or res.get("nextCursor") or data_obj.get("nextCursor"):
            return "partial"
        return "non_empty"

    for list_key in ("entries", "files", "items", "events", "operations", "memories", "results"):
        val = res.get(list_key) if list_key in res else data_obj.get(list_key)
        if isinstance(val, list) and len(val) == 0:
            has_more = bool(
                res.get("hasMore")
                or data_obj.get("hasMore")
                or res.get("nextCursor")
                or data_obj.get("nextCursor")
                or res.get("hasOlder")
                or data_obj.get("hasOlder")
            )
            scope_exhausted = data_obj.get("scopeExhausted") if "scopeExhausted" in data_obj else res.get("scopeExhausted")
            if scope_exhausted is True and not has_more:
                return "empty_authorized_scope"
            return "empty_page"

    if tool in _FILE_SLICE_TOOLS:
        if res.get("truncated") is True and res.get("eof") is not True:
            return "partial"
        content = res.get("content")
        if isinstance(content, str) and content == "":
            eof = res.get("eof") is True
            has_next = bool(res.get("nextCursor") or data_obj.get("nextCursor"))
            return "empty_authorized_scope" if (eof and not has_next) else "empty_page"

    return "non_empty"


def _extract_next_page(res: dict[str, Any] | None) -> str | None:
    if not isinstance(res, dict):
        return None
    data_obj = res.get("data") if isinstance(res.get("data"), dict) else {}
    nc = res.get("nextCursor") if res.get("nextCursor") is not None else data_obj.get("nextCursor")
    if nc is not None and str(nc).strip():
        return sanitize_obs_text(f"cursor:{nc}", max_len=28)
    nsl = res.get("nextStartLine") if res.get("nextStartLine") is not None else data_obj.get("nextStartLine")
    if isinstance(nsl, int) and not isinstance(nsl, bool):
        return f"line:{nsl}"
    if res.get("hasMore") is True or data_obj.get("hasMore") is True:
        return "hasMore"
    if res.get("hasOlder") is True or data_obj.get("hasOlder") is True:
        prev = res.get("prevCursor") or data_obj.get("prevCursor")
        if prev is not None and str(prev).strip():
            return sanitize_obs_text(f"prev:{prev}", max_len=28)
        return "hasOlder"
    return None


def _build_coverage_label(tool: str, args: dict[str, Any] | None, res: dict[str, Any] | None) -> str:
    safe_args = args if isinstance(args, dict) else {}
    r = res if isinstance(res, dict) else {}
    data_obj = r.get("data") if isinstance(r.get("data"), dict) else {}
    if r.get("ok") is False:
        err = str(r.get("errorCode") or r.get("code") or data_obj.get("errorCode") or "error").strip()
        return sanitize_obs_text(f"err:{err}", max_len=36)

    if tool in ("project.read", "project.read_range"):
        s_line = r.get("startLine") if r.get("startLine") is not None else safe_args.get("startLine")
        e_line = r.get("endLine") if r.get("endLine") is not None else safe_args.get("endLine")
        c_off = r.get("charOffset") if r.get("charOffset") is not None else safe_args.get("charOffset")
        c_off_i = int(c_off) if isinstance(c_off, int) and not isinstance(c_off, bool) and c_off >= 0 else 0
        content = r.get("content")
        c_len = len(content) if isinstance(content, str) else r.get("returnedChars")
        eof = r.get("eof") is True
        if s_line is not None or e_line is not None:
            rng = f"L{s_line if s_line is not None else 1}-{e_line if e_line is not None else '?'}"
        else:
            rng = "full"
        if c_off_i or isinstance(c_len, int):
            rng = f"{rng}@{c_off_i}+{c_len if isinstance(c_len, int) else '?'}c"
        if eof:
            rng = f"{rng} eof"
        elif r.get("truncated"):
            rng = f"{rng} trunc"
        return rng[:40]

    if tool == "project.read_many":
        items = r.get("items") if isinstance(r.get("items"), list) else data_obj.get("items") or []
        ok_n = sum(1 for it in items if isinstance(it, dict) and it.get("ok") is True)
        return f"items:{ok_n}/{len(items)}"

    if tool == "operation.history":
        parts = []
        if "limit" in safe_args:
            parts.append(f"limit={safe_args['limit']}")
        if safe_args.get("undoableOnly"):
            parts.append("undoableOnly")
        cnt = data_obj.get("count")
        if isinstance(cnt, int) and not isinstance(cnt, bool):
            parts.append(f"n={cnt}")
        return " ".join(parts) or "recent"

    if tool == "project.search":
        total = r.get("totalMatches") if r.get("totalMatches") is not None else data_obj.get("totalMatches")
        if isinstance(total, int) and not isinstance(total, bool):
            return f"matches={total}"
        matches = r.get("matches") if isinstance(r.get("matches"), list) else []
        return f"matches={len(matches)}"

    if "cursor" in safe_args and safe_args["cursor"] is not None:
        return sanitize_obs_text(f"cursor:{safe_args['cursor']}", max_len=28)
    cnt = data_obj.get("returnedCount") or data_obj.get("count") or r.get("returned")
    if isinstance(cnt, int) and not isinstance(cnt, bool):
        return f"n={cnt}"
    return "page" if r.get("hasMore") or data_obj.get("hasMore") else "snapshot"


def _content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8", errors="replace")).hexdigest()[:16]


def _extract_slice_spec(tool: str, args: dict[str, Any] | None, res: dict[str, Any] | None) -> dict[str, Any] | None:
    """Extract verifiable slice coordinates for coverage comparison, or None if unproven."""
    if not isinstance(res, dict) or res.get("ok") is not True:
        return None
    if res.get("encodingError") is True or res.get("boundaryUncertain") is True or res.get("invalidUtf8") is True:
        return None
    safe_args = args if isinstance(args, dict) else {}
    rel_path = _normalize_rel_path(res.get("path") or safe_args.get("path") or "")
    version = str(res.get("version") or res.get("revision") or "").strip()
    if not rel_path or not version:
        return None

    content = res.get("content")
    has_content = isinstance(content, str)
    eof = res.get("eof") is True
    truncated = res.get("truncated") is True
    next_cursor = res.get("nextCursor")
    if truncated and not has_content and res.get("returnedChars") is None:
        return None

    c_off_raw = res.get("charOffset") if res.get("charOffset") is not None else safe_args.get("charOffset")
    c_off = int(c_off_raw) if isinstance(c_off_raw, int) and not isinstance(c_off_raw, bool) and c_off_raw >= 0 else 0

    c_len: int | None = None
    if has_content:
        c_len = len(content)
    elif isinstance(res.get("returnedChars"), int) and not isinstance(res.get("returnedChars"), bool):
        c_len = max(0, int(res["returnedChars"]))

    s_raw = res.get("startLine") if res.get("startLine") is not None else safe_args.get("startLine")
    e_raw = res.get("endLine") if res.get("endLine") is not None else safe_args.get("endLine")
    total_lines = res.get("totalLines") if isinstance(res.get("totalLines"), int) else None

    is_full = False
    if tool == "project.read" and s_raw is None and e_raw is None and c_off == 0 and not truncated:
        is_full = True
    elif eof and (s_raw in (None, 1)) and c_off == 0 and not truncated and not next_cursor:
        is_full = True

    s_line = int(s_raw) if isinstance(s_raw, int) and not isinstance(s_raw, bool) and s_raw >= 1 else (1 if is_full else None)
    e_line = int(e_raw) if isinstance(e_raw, int) and not isinstance(e_raw, bool) and e_raw >= 1 else total_lines

    char_bounded = bool(
        c_off > 0
        or truncated
        or bool(next_cursor)
        or safe_args.get("maxChars") is not None
        or (s_line is not None and e_line is not None and s_line == e_line)
    )
    if s_line is None and not is_full:
        return None
    if not is_full and e_line is None:
        return None
    if char_bounded and c_len is None:
        return None

    return {
        "path": rel_path,
        "version": version,
        "isFull": is_full,
        "startLine": s_line,
        "endLine": e_line,
        "charOffset": c_off,
        "charLen": c_len,
        "charEnd": (c_off + c_len) if c_len is not None else None,
        "charBounded": char_bounded,
        "eof": eof,
        "truncated": truncated,
        "nextCursor": str(next_cursor or ""),
        "contentHash": _content_hash(content) if has_content else "",
    }


def _slice_covers(existing: dict[str, Any], candidate: dict[str, Any]) -> bool:
    """Return True iff `existing` strictly or equally covers `candidate` on same path & version."""
    if existing["path"] != candidate["path"] or existing["version"] != candidate["version"]:
        return False
    if existing["isFull"] and not candidate["charBounded"]:
        return True
    if existing["isFull"] and candidate["isFull"]:
        return True
    if existing["isFull"] and candidate["charBounded"]:
        # Full non-truncated file read covers any bounded slice of the exact same version.
        if not existing["truncated"] and existing["charEnd"] is not None:
            if candidate["startLine"] == candidate["endLine"] and existing["startLine"] == existing["endLine"]:
                return (
                    existing["charOffset"] <= candidate["charOffset"]
                    and existing["charEnd"] >= (candidate["charEnd"] or 0)
                )
            # Only prove full-file covers multi-line char-bounded slice when line count is single or exact content hash matches
            if candidate["charOffset"] == 0 and (existing["charLen"] or 0) >= (candidate["charLen"] or 0):
                return True
        elif not existing["truncated"] and not candidate["truncated"]:
            return True
        return False

    ex_s, ex_e = existing["startLine"], existing["endLine"]
    ca_s, ca_e = candidate["startLine"], candidate["endLine"]
    if ex_s is None or ex_e is None or ca_s is None or ca_e is None:
        return False
    if not (ex_s <= ca_s and ca_e <= ex_e):
        return False

    # Same-line or char-offset / maxChars / truncated reads MUST prove char-interval coverage!
    if candidate["charBounded"] or existing["charBounded"]:
        if existing["charOffset"] == candidate["charOffset"] and existing["charEnd"] == candidate["charEnd"]:
            if existing["contentHash"] and candidate["contentHash"]:
                return existing["contentHash"] == candidate["contentHash"]
        # When both cover the exact same line bounds, compare [charOffset, charEnd)
        if ex_s == ca_s and ex_e == ca_e:
            ex_end = existing["charEnd"]
            ca_end = candidate["charEnd"]
            if ex_end is None or ca_end is None:
                return False
            if existing["charOffset"] <= candidate["charOffset"] and ex_end >= ca_end:
                # If existing is strictly larger (or equal), it covers candidate — NEVER the reverse!
                return True
            return False
        # Wider line range without truncation covers narrower sub-range only when existing wasn't truncated.
        return not existing["truncated"] and not candidate["truncated"] and candidate["charOffset"] == 0

    return True


def _canonical_result_fingerprint(
    tool: str,
    args: dict[str, Any] | None,
    res: dict[str, Any] | None,
    *,
    scope_key: str = "",
) -> tuple[Any, ...]:
    """Stable fingerprint distinguishing tool, scope, canonical args, and result content."""
    safe_args = args if isinstance(args, dict) else {}
    r = res if isinstance(res, dict) else {}
    data_obj = r.get("data") if isinstance(r.get("data"), dict) else {}
    ok_flag = bool(r.get("ok"))
    err_code = str(r.get("errorCode") or r.get("code") or data_obj.get("errorCode") or "").strip()
    result_state = classify_result_state(tool, r)
    rev = str(
        r.get("version")
        or r.get("sourceRevision")
        or r.get("versionId")
        or r.get("revision")
        or data_obj.get("version")
        or data_obj.get("sourceRevision")
        or ""
    ).strip()
    args_dig = digest(_strip_noise(safe_args))
    payload_hash_src: dict[str, Any] = {
        "ok": ok_flag,
        "status": r.get("status"),
        "resultState": result_state,
        "errorCode": err_code,
        "rev": rev,
    }
    if not ok_flag:
        payload_hash_src["summary"] = str(r.get("summary") or r.get("error") or "")[:240]
    else:
        for k in (
            "summary",
            "content",
            "matches",
            "fileVersions",
            "totalMatches",
            "files",
            "entries",
            "items",
            "events",
            "operations",
            "total",
            "count",
            "returned",
            "returnedCount",
            "totalEvents",
            "pageStartSeq",
            "pageEndSeq",
            "hasMore",
            "hasOlder",
            "hasNewer",
            "scopeExhausted",
            "queryScope",
            "filterApplied",
            "currentSessionUndoableCount",
            "nextCursor",
            "prevCursor",
            "receiptState",
            "receiptSummary",
            "lastRun",
            "currentRunId",
            "truncated",
            "eof",
            "startLine",
            "endLine",
            "charOffset",
            "totalLines",
            "lineCount",
            "returnedChars",
            "returnedLines",
            "frameGeneration",
            "generation",
        ):
            if k in r and r[k] is not None:
                payload_hash_src[k] = _strip_noise(r[k])
        if data_obj:
            payload_hash_src["data"] = _strip_noise(data_obj)
    return (
        str(scope_key or "").strip(),
        str(tool or "").strip(),
        args_dig,
        ok_flag,
        result_state,
        err_code,
        rev,
        digest(payload_hash_src),
    )


@dataclass
class ObservationRecord:
    """Bounded sanitized record retained for the model view."""

    kind: str
    observedAtStep: int
    scopeLabel: str
    coverage: str
    version: str
    resultState: str
    changedSince: str | None = None
    availableNextPage: str | None = None
    # Internal-only tracking fields (never emitted in build_model_view)
    _tool: str = field(default="", repr=False)
    _scope_key: str = field(default="", repr=False)
    _norm_path: str = field(default="", repr=False)
    _fingerprint: tuple[Any, ...] = field(default=(), repr=False)
    _slice_spec: dict[str, Any] | None = field(default=None, repr=False)
    _active: bool = field(default=True, repr=False)
    _target_key: str = field(default="", repr=False)
    _batch_id: str | None = field(default=None, repr=False)
    _is_stale_batch_query: bool = field(default=False, repr=False)

    def to_model_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "observedAtStep": self.observedAtStep,
            "scopeLabel": self.scopeLabel,
            "coverage": self.coverage,
            "version": self.version,
            "resultState": self.resultState,
            "changedSince": self.changedSince,
            "availableNextPage": self.availableNextPage,
        }


@dataclass
class ObservationOutcome:
    """Classification of a single recorded observation."""

    tool: str
    resultState: str
    isDuplicate: bool
    isCovered: bool
    hasNewInfo: bool
    reused: bool
    scopeLabel: str
    coverage: str
    version: str
    availableNextPage: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "resultState": self.resultState,
            "isDuplicate": self.isDuplicate,
            "isCovered": self.isCovered,
            "hasNewInfo": self.hasNewInfo,
            "reused": self.reused,
            "scopeLabel": self.scopeLabel,
            "coverage": self.coverage,
            "version": self.version,
            "availableNextPage": self.availableNextPage,
        }


@dataclass
class BatchObservationOutcome:
    """Classification of a batch of observations (preserving original item order)."""

    batchId: str | None
    batchHasNewInfo: bool
    duplicateCount: int
    coveredCount: int
    newInfoCount: int
    itemOutcomes: list[ObservationOutcome]

    def to_dict(self) -> dict[str, Any]:
        return {
            "batchId": self.batchId,
            "batchHasNewInfo": self.batchHasNewInfo,
            "duplicateCount": self.duplicateCount,
            "coveredCount": self.coveredCount,
            "newInfoCount": self.newInfoCount,
            "itemOutcomes": [o.to_dict() for o in self.itemOutcomes],
        }


class ObservationLedger:
    """Per-turn observation tracker with independent repeat/coverage/new-info metrics."""

    def __init__(
        self,
        *,
        max_steps: int = DEFAULT_MAX_STEPS,
        max_entries: int = DEFAULT_MAX_ENTRIES,
        max_chars: int = DEFAULT_MAX_CHARS,
        enabled: bool | None = None,
        foreign_ids: Iterable[str] = (),
    ) -> None:
        self.max_steps = max(1, int(max_steps))
        self.max_entries = max(1, int(max_entries))
        self.max_chars = max(200, int(max_chars))
        self._enabled = is_obs_summary_enabled() if enabled is None else bool(enabled)
        self._foreign_ids = tuple(str(x) for x in (foreign_ids or ()) if str(x or "").strip())

        self._records: list[ObservationRecord] = []
        self._active_fingerprints: set[tuple[Any, ...]] = set()
        self._active_slices: list[tuple[str, dict[str, Any]]] = []  # (scope_key, slice_spec)
        self._active_search_paths: dict[tuple[str, str], str] = {}  # (scope_key, path) -> version
        self._known_path_versions: dict[tuple[str, str], str] = {}  # (scope_key, path) -> short_version
        self._stale_batch_warnings: list[dict[str, Any]] = []
        self._last_step: int = 0
        self._active_target: str = ""

        # Independent counters (never cleared by mixed batches!)
        self.duplicate_calls: int = 0
        self.covered_calls: int = 0
        self.total_observations: int = 0
        self.new_info_calls: int = 0
        self.last_batch_has_new_info: bool | None = None
        self.last_batch_duplicate_count: int = 0
        self.last_batch_covered_count: int = 0
        self.last_batch_new_info_count: int = 0
        self.consecutive_no_new_info_batches: int = 0
        self.max_consecutive_no_new_info_batches: int = 0

    @property
    def enabled(self) -> bool:
        return self._enabled

    def _clear_matching_failures(self, tool: str, scope_key: str, norm_path: str, target_key: str) -> None:
        """A verified non-empty/valid success clears prior active error/denied for the EXACT same tool/scope/target."""
        for rec in self._records:
            if rec.resultState not in ("error", "denied"):
                continue
            if rec._tool != tool or rec._scope_key != scope_key:
                continue
            same_path = bool(norm_path and rec._norm_path == norm_path)
            same_target = bool(target_key and rec._target_key == target_key)
            if same_path or same_target or (not norm_path and not target_key and not rec._norm_path and not rec._target_key):
                rec.changedSince = "resolved"
                rec._active = False
                self._active_fingerprints.discard(rec._fingerprint)

    def _record_single_internal(
        self,
        tool: str,
        args: dict[str, Any] | None,
        result: dict[str, Any] | None,
        *,
        step: int,
        scope_key: str = "",
        reused: bool = False,
        batch_id: str | None = None,
        target: str = "",
    ) -> ObservationOutcome:
        safe_args = args if isinstance(args, dict) else {}
        r = result if isinstance(result, dict) else {}
        data_obj = r.get("data") if isinstance(r.get("data"), dict) else {}
        tname = str(tool or "").strip()
        skey = str(scope_key or "").strip()
        cur_step = max(0, int(step))
        if cur_step > self._last_step:
            self._last_step = cur_step

        result_state = classify_result_state(tname, r)
        scope_label = sanitize_scope_label(
            tname, safe_args, r, scope_key=skey, foreign_ids=self._foreign_ids
        )
        coverage = _build_coverage_label(tname, safe_args, r)
        raw_version = (
            r.get("version")
            or r.get("sourceRevision")
            or r.get("versionId")
            or r.get("revision")
            or data_obj.get("version")
            or data_obj.get("sourceRevision")
            or ""
        )
        version = _short_version(raw_version)
        next_page = _extract_next_page(r)

        norm_path = _normalize_rel_path(r.get("path") or safe_args.get("path") or "")
        target_key = normalize_target(
            target
            or norm_path
            or r.get("target")
            or data_obj.get("target")
            or safe_args.get("operationId")
            or safe_args.get("taskId")
            or safe_args.get("runId")
            or ""
        )

        # For project.read_many, evaluate sub-items independently so partial success
        # and mixed duplicate/new slices are tracked accurately.
        fp = _canonical_result_fingerprint(tname, safe_args, r, scope_key=skey)
        is_duplicate = fp in self._active_fingerprints
        is_covered = False
        slice_spec: dict[str, Any] | None = None

        if tname == "project.read_many" and isinstance(r.get("items"), list) and r.get("ok") is True:
            items = r["items"]
            if items:
                item_any_new = False
                item_all_covered = True
                for it in items:
                    if not isinstance(it, dict):
                        item_all_covered = False
                        continue
                    if it.get("ok") is not True:
                        item_all_covered = False
                        continue
                    sub_res = dict(it)
                    sub_res.setdefault("ok", True)
                    sub_res.setdefault("version", it.get("revision") or it.get("version"))
                    sub_spec = _extract_slice_spec("project.read_range", {"path": it.get("path")}, sub_res)
                    if sub_spec is None:
                        item_all_covered = False
                        item_any_new = True
                        continue
                    covered_sub = any(
                        ex_scope == skey and _slice_covers(ex_spec, sub_spec)
                        for ex_scope, ex_spec in self._active_slices
                    )
                    if not covered_sub:
                        item_all_covered = False
                        item_any_new = True
                        self._active_slices.append((skey, sub_spec))
                is_covered = is_duplicate or item_all_covered
                has_new = (not is_duplicate) and (item_any_new or not item_all_covered)
            else:
                is_covered = is_duplicate
                has_new = not is_duplicate
        elif tname in ("project.read", "project.read_range") and r.get("ok") is True:
            slice_spec = _extract_slice_spec(tname, safe_args, r)
            if slice_spec is not None:
                is_covered = is_duplicate or any(
                    ex_scope == skey and _slice_covers(ex_spec, slice_spec)
                    for ex_scope, ex_spec in self._active_slices
                )
            else:
                is_covered = is_duplicate
            has_new = not is_duplicate and not is_covered
        else:
            # Non-slice tools: exact fingerprint match only (never cross-tool).
            is_covered = is_duplicate
            has_new = not is_duplicate

        # Track search hit versions and verified known paths so the model sees confirmed facts & versions.
        if tname == "project.search" and r.get("ok") is True and isinstance(r.get("fileVersions"), dict):
            for sp, sv in r["fileVersions"].items():
                np = _normalize_rel_path(sp)
                if np and isinstance(sv, str) and sv:
                    self._active_search_paths[(skey, np)] = sv
                    short_sv = _short_version(sv)
                    if short_sv:
                        self._known_path_versions[(skey, np)] = short_sv
        elif tname == "project.read_many" and r.get("ok") is True and isinstance(r.get("items"), list):
            for it in r["items"]:
                if not isinstance(it, dict) or it.get("ok") is not True:
                    continue
                np = _normalize_rel_path(it.get("path") or "")
                short_iv = _short_version(it.get("version") or it.get("revision") or "")
                if np and short_iv:
                    self._known_path_versions[(skey, np)] = short_iv
        elif tname in ("project.read", "project.read_range") and r.get("ok") is True and norm_path and version:
            self._known_path_versions[(skey, norm_path)] = version

        is_stale_batch = bool(r.get("staleBatchQuery") is True or data_obj.get("staleBatchQuery") is True)
        if is_stale_batch:
            stale_code = sanitize_obs_text(
                r.get("errorCode") or data_obj.get("errorCode") or r.get("code") or "STALE_BATCH_VERSION_MISMATCH",
                foreign_ids=self._foreign_ids,
                max_len=36,
            )
            stale_entry: dict[str, Any] = {
                "scope": scope_label,
                "errorCode": stale_code,
                "expectedVer": _short_version(
                    r.get("expectedBatchAfterVersion") or data_obj.get("expectedBatchAfterVersion") or ""
                ),
                "currentVer": _short_version(r.get("currentVersion") or data_obj.get("currentVersion") or ""),
                "applicableScope": sanitize_obs_text(
                    r.get("applicableScope") or data_obj.get("applicableScope") or "historical_batch_pre_current_write",
                    foreign_ids=self._foreign_ids,
                    max_len=40,
                ),
                "needsReverify": bool(
                    r.get("needsReverify") if "needsReverify" in r else data_obj.get("needsReverify", True)
                ),
            }
            dedup_key = (stale_entry["scope"], stale_entry["errorCode"], stale_entry["expectedVer"], stale_entry["currentVer"])
            if not any(
                (w.get("scope"), w.get("errorCode"), w.get("expectedVer"), w.get("currentVer")) == dedup_key
                for w in self._stale_batch_warnings
            ):
                self._stale_batch_warnings.append(stale_entry)
                if len(self._stale_batch_warnings) > 8:
                    self._stale_batch_warnings.pop(0)

        # Update active lookup structures & counters (NEVER refuse any read!)
        if not is_duplicate:
            self._active_fingerprints.add(fp)
        if slice_spec is not None and not is_covered:
            self._active_slices.append((skey, slice_spec))

        # Only a verified non-error success clears an earlier failure for the exact same tool/scope/target.
        # Empty results (`empty_page`, `empty_authorized_scope`) NEVER mask an earlier error/denied.
        if r.get("ok") is True and result_state == "non_empty":
            self._clear_matching_failures(tname, skey, norm_path, target_key)

        self.total_observations += 1
        if is_duplicate:
            self.duplicate_calls += 1
        if is_covered:
            self.covered_calls += 1
        if has_new:
            self.new_info_calls += 1

        record = ObservationRecord(
            kind=_tool_kind(tname),
            observedAtStep=cur_step,
            scopeLabel=scope_label,
            coverage=coverage,
            version=version,
            resultState=result_state,
            changedSince=None,
            availableNextPage=next_page,
            _tool=tname,
            _scope_key=skey,
            _norm_path=norm_path,
            _fingerprint=fp,
            _slice_spec=slice_spec,
            _active=True,
            _target_key=target_key,
            _batch_id=batch_id,
            _is_stale_batch_query=is_stale_batch,
        )
        self._records.append(record)
        # Keep internal history bounded while preserving recent + active failure records.
        if len(self._records) > max(64, self.max_entries * 4):
            drop_idx = next(
                (i for i, rec in enumerate(self._records) if rec.resultState not in ("error", "denied") or not rec._active),
                0,
            )
            self._records.pop(drop_idx)

        return ObservationOutcome(
            tool=tname,
            resultState=result_state,
            isDuplicate=is_duplicate,
            isCovered=is_covered,
            hasNewInfo=has_new,
            reused=bool(reused or r.get("reusedObservation")),
            scopeLabel=scope_label,
            coverage=coverage,
            version=version,
            availableNextPage=next_page,
        )

    def _update_batch_stats(self, outcomes: list[ObservationOutcome]) -> BatchObservationOutcome:
        dup_n = sum(1 for o in outcomes if o.isDuplicate)
        cov_n = sum(1 for o in outcomes if o.isCovered)
        new_n = sum(1 for o in outcomes if o.hasNewInfo)
        has_new = new_n > 0

        self.last_batch_has_new_info = has_new
        self.last_batch_duplicate_count = dup_n
        self.last_batch_covered_count = cov_n
        self.last_batch_new_info_count = new_n

        if has_new:
            self.consecutive_no_new_info_batches = 0
        else:
            self.consecutive_no_new_info_batches += 1
            if self.consecutive_no_new_info_batches > self.max_consecutive_no_new_info_batches:
                self.max_consecutive_no_new_info_batches = self.consecutive_no_new_info_batches

        return BatchObservationOutcome(
            batchId=None,
            batchHasNewInfo=has_new,
            duplicateCount=dup_n,
            coveredCount=cov_n,
            newInfoCount=new_n,
            itemOutcomes=outcomes,
        )

    def record(
        self,
        tool: str,
        args: dict[str, Any] | None,
        result: dict[str, Any] | None,
        *,
        step: int,
        scope_key: str = "",
        reused: bool = False,
        batch_id: str | None = None,
        target: str = "",
    ) -> ObservationOutcome:
        """Record a single observation decision and update independent metrics."""
        outcome = self._record_single_internal(
            tool,
            args,
            result,
            step=step,
            scope_key=scope_key,
            reused=reused,
            batch_id=batch_id,
            target=target,
        )
        self._update_batch_stats([outcome])
        return outcome

    def record_batch(
        self,
        items: Iterable[dict[str, Any]],
        *,
        step: int,
        scope_key: str = "",
        batch_id: str | None = None,
    ) -> BatchObservationOutcome:
        """Record a parallel batch of observations preserving original order.

        Each item dict accepts: `tool`, `args`, `result`, and optional `reused`, `target`, `scope_key`.
        Mixed batches (e.g., 3 duplicates + 1 new item) set `batchHasNewInfo=True`
        while preserving `duplicateCount=3` and incrementing cumulative `duplicateCalls`.
        """
        outcomes: list[ObservationOutcome] = []
        for entry in items:
            if not isinstance(entry, dict):
                continue
            outcomes.append(
                self._record_single_internal(
                    str(entry.get("tool") or ""),
                    entry.get("args") if isinstance(entry.get("args"), dict) else {},
                    entry.get("result") if isinstance(entry.get("result"), dict) else {},
                    step=step,
                    scope_key=str(entry.get("scope_key") if entry.get("scope_key") is not None else scope_key),
                    reused=bool(entry.get("reused")),
                    batch_id=batch_id,
                    target=str(entry.get("target") or ""),
                )
            )
        batch_out = self._update_batch_stats(outcomes)
        batch_out.batchId = batch_id
        return batch_out

    def invalidate_path(self, path: str, *, reason: str = "write") -> int:
        """Invalidate active duplicate/coverage state for a single path without deleting error evidence."""
        norm = _normalize_rel_path(path)
        if not norm:
            return 0
        count = 0
        for rec in self._records:
            matches_file = rec._norm_path == norm
            matches_dir = rec._tool == "project.list" and (not rec._norm_path or norm.startswith(rec._norm_path + "/"))
            matches_search = rec._tool == "project.search" and (
                (rec._scope_key, norm) in self._active_search_paths or not rec._norm_path or norm.startswith(rec._norm_path + "/")
            )
            matches_multi = rec._tool == "project.read_many" and norm in rec.scopeLabel
            if not (matches_file or matches_dir or matches_search or matches_multi):
                continue
            self._active_fingerprints.discard(rec._fingerprint)
            if rec.resultState in ("error", "denied"):
                # Failure records stay active until a matching verified success resolves them.
                count += 1
                continue
            if rec._active:
                rec._active = False
                count += 1
            if rec.changedSince is None:
                rec.changedSince = sanitize_obs_text(reason, max_len=24) or "write"
        before_slices = len(self._active_slices)
        self._active_slices = [(sk, sp) for sk, sp in self._active_slices if sp.get("path") != norm]
        count += before_slices - len(self._active_slices)
        for key in [k for k in self._active_search_paths if k[1] == norm]:
            self._active_search_paths.pop(key, None)
        for key in [k for k in self._known_path_versions if k[1] == norm]:
            self._known_path_versions.pop(key, None)
        return count

    def update_known_path(self, path: str, version: str, *, scope_key: str = "") -> None:
        """Record a host-verified path version (e.g. after a verified write) without altering read metrics."""
        np = _normalize_rel_path(path)
        short_ver = _short_version(version)
        if np and short_ver:
            self._known_path_versions[(str(scope_key or "").strip(), np)] = short_ver

    def invalidate_paths(self, paths: Iterable[str], *, reason: str = "write") -> int:
        return sum(self.invalidate_path(p, reason=reason) for p in paths)

    def invalidate_volatile(
        self,
        *,
        tools: Iterable[str] | None = None,
        reason: str = "state_changed",
    ) -> int:
        """Invalidate active duplicate/coverage records for volatile tools."""
        target_tools = frozenset(tools) if tools is not None else _VOLATILE_TOOL_SET
        reason_clean = sanitize_obs_text(reason, max_len=24) or "state_changed"
        count = 0
        for rec in self._records:
            if rec._tool in target_tools and rec._active:
                rec._active = False
                self._active_fingerprints.discard(rec._fingerprint)
                if rec.changedSince is None:
                    rec.changedSince = reason_clean
                count += 1
        return count

    def invalidate_on_user_steer(self, *, reason: str = "user_steer") -> int:
        """Mark prior non-failure observations as potentially stale after a mid-turn user correction."""
        reason_clean = sanitize_obs_text(reason, max_len=24) or "user_steer"
        count = len(self._active_fingerprints) + len(self._active_slices)
        self._active_fingerprints.clear()
        self._active_slices.clear()
        self._active_search_paths.clear()
        self._known_path_versions.clear()
        for rec in self._records:
            if rec.resultState in ("error", "denied"):
                continue
            if rec._active:
                rec._active = False
            if rec.changedSince is None:
                rec.changedSince = reason_clean
        self.consecutive_no_new_info_batches = 0
        return count

    def invalidate_on_target_switch(self, *, new_target: str | None = None, reason: str = "target_switch") -> int:
        """Invalidate non-matching active observations when the active target changes."""
        reason_clean = sanitize_obs_text(reason, max_len=24) or "target_switch"
        new_norm = normalize_target(new_target or "") if new_target is not None else ""
        self._active_target = new_norm
        count = 0
        for rec in self._records:
            if new_norm and rec._target_key == new_norm:
                continue
            self._active_fingerprints.discard(rec._fingerprint)
            if rec.resultState in ("error", "denied"):
                count += 1
                continue
            if rec._active:
                rec._active = False
                count += 1
            if rec.changedSince is None:
                rec.changedSince = reason_clean
        if new_norm:
            self._active_slices = [(sk, sp) for sk, sp in self._active_slices if normalize_target(sp.get("path", "")) == new_norm]
            self._known_path_versions = {k: v for k, v in self._known_path_versions.items() if normalize_target(k[1]) == new_norm}
        else:
            self._active_slices.clear()
            self._known_path_versions.clear()
        self.consecutive_no_new_info_batches = 0
        return count

    def invalidate_all(self, *, reason: str = "external_change") -> int:
        """Reset all active duplicate/coverage state while keeping bounded history marked changedSince."""
        reason_clean = sanitize_obs_text(reason, max_len=24) or "external_change"
        count = len(self._active_fingerprints) + len(self._active_slices)
        self._active_fingerprints.clear()
        self._active_slices.clear()
        self._active_search_paths.clear()
        self._known_path_versions.clear()
        for rec in self._records:
            if rec.resultState in ("error", "denied"):
                continue
            if rec._active:
                rec._active = False
            if rec.changedSince is None:
                rec.changedSince = reason_clean
        self.consecutive_no_new_info_batches = 0
        return count

    def revalidate_against_root(self, root: Path | str | None) -> int:
        """Check live disk versions for recorded file-backed observations and invalidate stale ones."""
        if not root:
            return 0
        try:
            root_path = Path(root)
        except TypeError:
            return 0
        checked: dict[str, str | None] = {}
        stale_paths: set[str] = set()
        for _, sp in self._active_slices:
            p = str(sp.get("path") or "")
            ver = str(sp.get("version") or "")
            if not p:
                continue
            if p not in checked:
                checked[p] = read_freshness.file_dependency_version(root_path, p)
            if checked[p] != ver:
                stale_paths.add(p)
        for (_, p), ver in list(self._active_search_paths.items()):
            if p not in checked:
                checked[p] = read_freshness.file_dependency_version(root_path, p)
            if checked[p] != ver:
                stale_paths.add(p)
        for p in stale_paths:
            self.invalidate_path(p, reason="external_edit")
        return len(stale_paths)

    def metrics(self) -> dict[str, Any]:
        distinct_scopes = len({rec.scopeLabel for rec in self._records if rec.scopeLabel})
        return {
            "duplicateCalls": self.duplicate_calls,
            "coveredCalls": self.covered_calls,
            "totalObservations": self.total_observations,
            "newInfoCalls": self.new_info_calls,
            "batchHasNewInfo": self.last_batch_has_new_info,
            "lastBatchDuplicateCount": self.last_batch_duplicate_count,
            "lastBatchCoveredCount": self.last_batch_covered_count,
            "lastBatchNewInfoCount": self.last_batch_new_info_count,
            "consecutiveNoNewInfoBatches": self.consecutive_no_new_info_batches,
            "maxConsecutiveNoNewInfoBatches": self.max_consecutive_no_new_info_batches,
            "distinctScopes": distinct_scopes,
        }

    def build_model_view(
        self,
        *,
        max_steps: int | None = None,
        max_entries: int | None = None,
        max_chars: int | None = None,
    ) -> dict[str, Any] | None:
        """Build a bounded, sanitized view for the model prompt (or None when disabled)."""
        if not self._enabled:
            return None

        step_limit = self.max_steps if max_steps is None else max(1, int(max_steps))
        entry_limit = self.max_entries if max_entries is None else max(1, int(max_entries))
        char_limit = self.max_chars if max_chars is None else max(200, int(max_chars))

        min_step = max(0, self._last_step - step_limit + 1)
        in_window = [rec for rec in self._records if rec.observedAtStep >= min_step]
        # Always preserve recent active errors/denied if within window or fallback
        active_failures = [
            rec for rec in self._records if rec._active and rec.resultState in ("error", "denied") and rec not in in_window
        ]
        selected = active_failures[-2:] + in_window
        omitted = max(0, len(self._records) - len(selected))

        if len(selected) > entry_limit:
            overflow = len(selected) - entry_limit
            trimmed: list[ObservationRecord] = []
            # Drop oldest non-failure entries first
            for rec in selected:
                if overflow > 0 and rec.resultState not in ("error", "denied"):
                    overflow -= 1
                    omitted += 1
                    continue
                trimmed.append(rec)
            if overflow > 0:
                omitted += overflow
                trimmed = trimmed[overflow:]
            selected = trimmed

        entries = [rec.to_model_dict() for rec in selected]
        stagnation_hint: str | None = None
        if self.consecutive_no_new_info_batches >= 2:
            stagnation_hint = (
                f"最近 {self.consecutive_no_new_info_batches} 次观察未产生新信息"
                f"（累计重复 {self.duplicate_calls} 次、已覆盖 {self.covered_calls} 次）；"
                "请基于已有范围与状态自主决定继续补读、澄清或结束。"
            )

        known_paths_map: dict[str, str] = {}
        for (_, np_key), short_ver in list(self._known_path_versions.items())[-12:]:
            clean_p = sanitize_obs_text(np_key, foreign_ids=self._foreign_ids, max_len=48)
            if clean_p and short_ver:
                known_paths_map[clean_p] = short_ver

        empty_scopes: list[dict[str, Any]] = []
        seen_empty: set[tuple[str, str]] = set()
        for rec in reversed(self._records):
            if not rec._active or rec.resultState not in ("empty_authorized_scope", "empty_page"):
                continue
            key = (rec.scopeLabel, rec.resultState)
            if key in seen_empty:
                continue
            seen_empty.add(key)
            item: dict[str, Any] = {"scope": rec.scopeLabel, "state": rec.resultState}
            if rec.availableNextPage:
                item["next"] = rec.availableNextPage
            empty_scopes.append(item)
            if len(empty_scopes) >= 6:
                break
        empty_scopes.reverse()

        missing_facts: list[dict[str, Any]] = []
        seen_missing: set[tuple[str, str]] = set()
        for rec in reversed(self._records):
            if not rec._active:
                continue
            if rec._is_stale_batch_query:
                continue
            if rec.resultState in ("error", "denied") or (rec.resultState == "partial" and rec.availableNextPage):
                key = (rec.scopeLabel, rec.resultState)
                if key in seen_missing:
                    continue
                seen_missing.add(key)
                m_item: dict[str, Any] = {"scope": rec.scopeLabel, "state": rec.resultState}
                if rec.availableNextPage:
                    m_item["next"] = rec.availableNextPage
                missing_facts.append(m_item)
                if len(missing_facts) >= 6:
                    break
        missing_facts.reverse()

        stale_warnings = [dict(w) for w in self._stale_batch_warnings[-6:]]

        def _render(
            cur_entries: list[dict[str, Any]],
            cur_omitted: int,
            cur_hint: str | None,
            cur_known: dict[str, str],
            cur_empty: list[dict[str, Any]],
            cur_missing: list[dict[str, Any]],
            cur_stale: list[dict[str, Any]],
        ) -> dict[str, Any]:
            out: dict[str, Any] = {
                "metrics": self.metrics(),
                "window": {
                    "maxSteps": step_limit,
                    "maxEntries": entry_limit,
                    "maxChars": char_limit,
                    "totalRecordedEntries": len(self._records),
                    "omittedEntries": cur_omitted,
                    "truncated": cur_omitted > 0,
                },
                "entries": cur_entries,
                "stagnationHint": cur_hint,
            }
            if cur_known:
                out["knownPathsAndVersions"] = cur_known
            if cur_empty:
                out["emptyScopes"] = cur_empty
            if cur_missing:
                out["missingFacts"] = cur_missing
            if cur_stale:
                out["staleBatchWarnings"] = cur_stale
            return out

        def _size(obj: dict[str, Any]) -> int:
            return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))

        view = _render(entries, omitted, stagnation_hint, known_paths_map, empty_scopes, missing_facts, stale_warnings)
        if _size(view) <= char_limit:
            return view

        # Phase 1: trim optional verbose suffixes without losing state/scope/version.
        slim_entries = [dict(e) for e in entries]
        for e in slim_entries:
            if len(str(e.get("coverage") or "")) > 24:
                e["coverage"] = str(e["coverage"])[:23] + "…"
            if len(str(e.get("scopeLabel") or "")) > 28:
                e["scopeLabel"] = str(e["scopeLabel"])[:27] + "…"
            if e.get("availableNextPage") and len(str(e["availableNextPage"])) > 18:
                e["availableNextPage"] = str(e["availableNextPage"])[:17] + "…"
        cur_hint = stagnation_hint
        cur_known = dict(list(known_paths_map.items())[-6:])
        cur_empty = list(empty_scopes[-4:])
        cur_missing = list(missing_facts[-4:])
        cur_stale = list(stale_warnings[-4:])
        view = _render(slim_entries, omitted, cur_hint, cur_known, cur_empty, cur_missing, cur_stale)
        if _size(view) <= char_limit:
            return view

        # Phase 2: drop oldest non-failure entries first so compact summaries stay visible.
        while slim_entries and _size(view) > char_limit:
            drop_idx = next(
                (i for i, e in enumerate(slim_entries) if e.get("resultState") not in ("error", "denied")),
                0,
            )
            slim_entries.pop(drop_idx)
            omitted += 1
            view = _render(slim_entries, omitted, cur_hint, cur_known, cur_empty, cur_missing, cur_stale)

        # Phase 3: shed optional summary sections only if still over budget.
        if _size(view) > char_limit and cur_empty:
            cur_empty = []
            view = _render(slim_entries, omitted, cur_hint, cur_known, cur_empty, cur_missing, cur_stale)
        if _size(view) > char_limit and cur_hint is not None:
            cur_hint = None
            view = _render(slim_entries, omitted, cur_hint, cur_known, cur_empty, cur_missing, cur_stale)
        while cur_known and _size(view) > char_limit:
            first_k = next(iter(cur_known))
            cur_known.pop(first_k, None)
            view = _render(slim_entries, omitted, cur_hint, cur_known, cur_empty, cur_missing, cur_stale)
        if _size(view) > char_limit and cur_missing:
            cur_missing = []
            view = _render(slim_entries, omitted, cur_hint, cur_known, cur_empty, cur_missing, cur_stale)
        if _size(view) > char_limit and cur_stale:
            cur_stale = []
            view = _render(slim_entries, omitted, cur_hint, cur_known, cur_empty, cur_missing, cur_stale)

        # Phase 4: extreme tiny budget fallback guarantees <= char_limit.
        if _size(view) > char_limit:
            view = {
                "metrics": {
                    "duplicateCalls": self.duplicate_calls,
                    "coveredCalls": self.covered_calls,
                    "batchHasNewInfo": self.last_batch_has_new_info,
                },
                "window": {
                    "maxChars": char_limit,
                    "omittedEntries": len(self._records),
                    "truncated": True,
                },
                "entries": [],
            }
        return view
