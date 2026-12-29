"""Bound and redact model-visible tool results, preserving evidence and continuation keys."""

import hashlib
import difflib
from . import context_budget
from .contracts import digest, encode, normalize_target
from .turn_context import SYSTEM


def extract_diff_stats(tool, args=None, result=None):
    """Return exact line stats only when both sides are available as data."""
    args = args if isinstance(args, dict) else {}
    result = result if isinstance(result, dict) else {}
    for source in (result, result.get("data") if isinstance(result.get("data"), dict) else {}):
        if isinstance(source.get("linesAdded"), int) and isinstance(source.get("linesRemoved"), int):
            return {"linesAdded": source["linesAdded"], "linesRemoved": source["linesRemoved"]}
    if tool not in ("project.patch", "project.create", "project.replace_file"):
        return {}
    old = args.get("oldText") if tool == "project.patch" else args.get("before")
    new = args.get("newText") if tool == "project.patch" else args.get("content")
    if tool == "project.create":
        old = ""
    if not isinstance(old, str) or not isinstance(new, str):
        return {}
    added = removed = 0
    old_lines, new_lines = old.splitlines(), new.splitlines()
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False).get_opcodes():
        if tag in ("replace", "delete"):
            removed += i2 - i1
        if tag in ("replace", "insert"):
            added += j2 - j1
    return {"linesAdded": added, "linesRemoved": removed}


_PRESERVED_SUMMARY_KEYS = (
    "reconciliation",
    "query",
    "fileVersions",
    "totalMatches",
    "filesScanned",
    "nextStartLine",
    "stageId",
    "manifestDigest",
    "totalBytes",
    "totalFiles",
    "state",
    "discarded",
    "staged",
    "nextCursor",
    "eof",
    "truncated",
    "charOffset",
    "version",
    "path",
    "section",
    "sections",
    "cursor",
    "errorCode",
    "startLine",
    "endLine",
    "totalLines",
    "returnedLines",
    "totalChars",
    "lineLength",
    "skillId",
    "evidenceId",
    "comparable",
    "comparabilityReason",
    "visualStatus",
    "visualAttachedForNextTurn",
    "visualChannelLimitation",
    "base64OmittedFromText",
    "failedItems",
    "failedSections",
    "items",
    "status",
    "targetRef",
    "scopeVersion",
    "hasMore",
    "returned",
    "total",
    "totalParts",
    "returnedParts",
    "materials",
    "materialRefs",
    "rig",
    "rigRef",
    "parts",
    "draftId",
    "versionId",
    "view",
    "studioId",
    "studioPath",
    "instanceHandle",
    "instanceId",
    "className",
    "sourceHash",
    "sourceVersion",
    "lineCount",
    "byteCount",
    "isEditMode",
    "isScript",
    "runBoundaryConfirmed",
    "markerConfirmed",
    "editBound",
    "targetAcquisition",
    "baseVersion",
    "writtenBytes",
    "changedLines",
    "changeSummary",
    # Group B: evidence receipt summary & pagination
    "receiptSummary",
    "receiptState",
    "lastRun",
    "currentRunId",
    "targetKind",
    "hasOperationReceipt",
    "hasWorkflow",
    "totalEvents",
    "returnedCount",
    "pageStartSeq",
    "pageEndSeq",
    "hasOlder",
    "hasNewer",
    "prevCursor",
    "direction",
    "operationsCount",
    "writesCount",
    "verifiedWritesCount",
    "undoRequestedCount",
    "undoableCount",
    "currentlyUndoableCount",
    # Group C: conflict diagnostics & controlled partial recovery
    "conflictDiagnostics",
    "recoveryPlanId",
    "diffPreview",
    "preservedManualEdits",
    "revertedLineRange",
    "candidateDigest",
    "expiresAt",
    "requiresUserConfirmation",
    "compensatesOperationId",
    "directUndoAvailable",
    "partialRecoveryEligible",
    "overlapDetected",
    "cannotRecoverReason",
    "proposedDiffPreview",
    "suggestedNextAction",
    "subsequentWriteConflict",
    "needsReread",
    "hasHistoricalUndoRecord",
    "trustedDiffAvailable",
    "versionMatches",
    "expectedAfterVersion",
    "currentVersion",
)


_INTERNAL_RESULT_FIELDS = frozenset({
    "undoToken",
    "_internalUndoToken",
    "candidateContent",
    "sourceUndoToken",
    "before",
    "after",
    "_visualAttachment",
})


_OBS_VOLATILE_KEYS = frozenset({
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
    "compacted",
})


def _strip_obs_noise(obj):
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k in _OBS_VOLATILE_KEYS or k in _INTERNAL_RESULT_FIELDS:
                continue
            out[k] = _strip_obs_noise(v)
        return out
    if isinstance(obj, list):
        return [_strip_obs_noise(item) for item in obj]
    return obj


def _slice_coverage_sig(
    path: str,
    version: str,
    start_line,
    end_line,
    char_offset,
    content,
    *,
    eof: bool = False,
    next_cursor=None,
    returned_lines=None,
    returned_chars=None,
    max_chars=None,
) -> tuple:
    has_content = isinstance(content, str)
    c_len = len(content) if has_content else None
    c_hash = hashlib.sha256(content.encode("utf-8", errors="replace")).hexdigest()[:16] if has_content else ""
    return (
        path,
        version,
        start_line,
        end_line,
        char_offset or 0,
        c_len,
        c_hash,
        bool(eof),
        str(next_cursor or ""),
        returned_lines,
        returned_chars,
        max_chars,
    )


def _canonical_obs_fingerprint(tname: str, targs: dict | None, res: dict | None, *, scope_key: str = "") -> tuple:
    """Stable content fingerprint across all read/observe tools (strips volatile noise)."""
    args = targs if isinstance(targs, dict) else {}
    r = res if isinstance(res, dict) else {}
    data_obj = r.get("data") if isinstance(r.get("data"), dict) else {}
    scope = str(args.get("scope") or scope_key or "").strip()
    target = normalize_target(
        r.get("target")
        or r.get("path")
        or args.get("path")
        or data_obj.get("target")
        or args.get("taskId")
        or args.get("operationId")
        or args.get("runId")
        or args.get("evidenceId")
        or ""
    )
    ok_flag = bool(r.get("ok"))
    err_code = str(r.get("errorCode") or r.get("code") or "").strip()
    rev = str(
        r.get("version")
        or r.get("sourceRevision")
        or r.get("versionId")
        or data_obj.get("version")
        or data_obj.get("sourceRevision")
        or ""
    ).strip()
    args_dig = digest(_strip_obs_noise(args))
    payload_for_hash: dict = {
        "ok": ok_flag,
        "status": r.get("status"),
        "errorCode": err_code,
        "rev": rev,
    }
    if not ok_flag:
        payload_for_hash["summary"] = str(r.get("summary") or r.get("error") or "")[:240]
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
        ):
            if k in r and r[k] is not None:
                payload_for_hash[k] = _strip_obs_noise(r[k])
        if data_obj:
            payload_for_hash["data"] = _strip_obs_noise(data_obj)
    return (scope, str(tname or ""), target, args_dig, ok_flag, err_code, rev, digest(payload_for_hash))


def _strip_internal_fields(obj):
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k in _INTERNAL_RESULT_FIELDS:
                continue
            out[k] = _strip_internal_fields(v)
        if "undoToken" in obj and "undoable" not in out:
            out["undoable"] = bool(obj.get("undoToken"))
        return out
    if isinstance(obj, list):
        return [_strip_internal_fields(item) for item in obj]
    return obj


def summarize(r):
    result = _strip_internal_fields(r) if isinstance(r, dict) else r
    if isinstance(result, dict) and isinstance(result.get("data"), dict) and "base64" in result["data"]:
        data_copy = dict(result["data"])
        data_copy.pop("base64", None)
        data_copy["base64OmittedFromText"] = True
        result["data"] = data_copy
    encoded_result = encode(result)
    if len(encoded_result) > 12000:
        original_chars = len(encoded_result)
        excerpt = encoded_result[:6000]
        omitted_chars = max(0, original_chars - len(excerpt))
        preserved: dict = {}
        for k in _PRESERVED_SUMMARY_KEYS:
            if k in result and result[k] is not None:
                preserved[k] = result[k]
        # Stage metadata is separate from file contents. Keep the whole bounded
        # manifest when possible, without projecting arbitrary large lists.
        if result.get("stageId"):
            manifest = {k: result[k] for k in ("changes", "conflicts", "changedPaths")
                        if isinstance(result.get(k), list)}
            if len(encode(manifest)) <= 6000:
                preserved.update(manifest)
        data_obj = result.get("data")
        if isinstance(data_obj, dict):
            preserved_data = {k: data_obj[k] for k in _PRESERVED_SUMMARY_KEYS if k in data_obj and data_obj[k] is not None}
            if preserved_data:
                preserved["data"] = preserved_data
        out = {
            "ok": r.get("ok"),
            "summary": r.get("summary"),
            **preserved,
            "truncated": True,
            "originalChars": original_chars,
            "omittedChars": omitted_chars,
            "truncationHint": "结果已截断，请使用 startLine/endLine 或 cursor/nextCursor 分页续读以获取完整细节。",
            "excerpt": excerpt,
        }
        return out
    return result


def _compact_result_entry(entry):
    if not isinstance(entry, dict):
        return entry
    out = {}
    for k in ("tool", "ok", "status", "target", "summary", "errorCode", "hint", "evidenceId",
              "path", "version", "baseVersion", "writtenBytes", "changedLines", "changeSummary",
              "startLine", "endLine", "totalLines", "lineCount", "charOffset",
              "nextStartLine", "eof", "artifactId", "sourceRevision", "artifactDigest",
              "verifiedLevel", "changedKeys", "nextCursor", "prevCursor", "hasMore", "hasOlder", "hasNewer",
              "truncated", "reusedObservation", "mutated", "verified", "undoable", "reconciliation",
              "receiptSummary", "receiptState", "lastRun", "currentRunId", "targetKind",
              "totalEvents", "returnedCount", "pageStartSeq", "pageEndSeq", "direction",
              "conflictDiagnostics", "recoveryPlanId", "diffPreview", "preservedManualEdits",
              "revertedLineRange", "candidateDigest", "expiresAt", "requiresUserConfirmation",
              "compensatesOperationId"):
        if k in entry and entry[k] is not None:
            out[k] = _strip_internal_fields(entry[k])
    if entry.get("tool") == "project.search":
        out["query"] = str(entry.get("query") or "")[:100]
        if "totalMatches" in entry:
            out["totalMatches"] = entry["totalMatches"]
    if (
        entry.get("tool") in ("project.read", "project.read_range")
        and "lineCount" not in out
        and "totalLines" not in out
        and isinstance(entry.get("content"), str)
    ):
        raw_content = entry["content"]
        out["lineCount"] = raw_content.count("\n") + (1 if raw_content else 0) if raw_content else 0
    if entry.get("tool") == "web.verify":
        # Keep input identity, source, and bounded targeted observation receipt.
        # This is a receipt, not an independent pass or visual review.
        key = entry.get("inputKey")
        if isinstance(key, str) and 0 < len(key) <= 64:
            out["inputKey"] = key
        req_key = entry.get("requestedInputKey")
        if isinstance(req_key, str) and 0 < len(req_key) <= 64 and req_key != key:
            out["requestedInputKey"] = req_key
        hold = entry.get("holdMs")
        if type(hold) is int and 50 <= hold <= 1500:
            out["holdMs"] = hold
        ev_src = entry.get("evidenceSource")
        if isinstance(ev_src, str) and ev_src:
            out["evidenceSource"] = ev_src[:32]
        dom_keys = entry.get("domChangedKeys")
        if isinstance(dom_keys, list):
            out["domChangedKeys"] = [str(x)[:80] for x in dom_keys[:12]]
        expected = entry.get("expect")
        if isinstance(expected, dict):
            op = expected.get("op")
            if op in ("increase", "decrease", "change"):
                path = expected.get("path")
                sel = expected.get("selector")
                if isinstance(path, str) and 0 < len(path) <= 128:
                    from ...engines.web.preview import _flatten_state
                    out["expect"] = {"path": path, "op": op}
                    for phase in ("beforeState", "heldState", "afterState"):
                        # Keep a single, path-keyed scalar from the same comparison used by the probe.
                        value = _flatten_state(entry.get(phase)).get(path)
                        if type(value) in (int, float, bool):
                            out[phase] = {path: value}
                elif isinstance(sel, str) and 0 < len(sel) <= 160:
                    exp_out = {"selector": sel, "op": op}
                    if isinstance(expected.get("attr"), str) and expected["attr"]:
                        exp_out["attr"] = expected["attr"][:64]
                    out["expect"] = exp_out
        obs_t = entry.get("observedTarget")
        if isinstance(obs_t, dict):
            slim_obs: dict = {}
            for ok_k in ("kind", "target", "op", "attr", "error"):
                if obs_t.get(ok_k) is not None:
                    slim_obs[ok_k] = str(obs_t[ok_k])[:160]
            if "matched" in obs_t:
                slim_obs["matched"] = bool(obs_t["matched"])
            for val_k in ("before", "during", "after"):
                v = obs_t.get(val_k)
                if type(v) in (int, float, bool) or v is None:
                    slim_obs[val_k] = v
                elif isinstance(v, str):
                    slim_obs[val_k] = v[:120]
            if slim_obs:
                out["observedTarget"] = slim_obs
        va = entry.get("verificationAccounting")
        if isinstance(va, dict):
            out["verificationAccounting"] = {
                k: va[k]
                for k in ("inputDispatched", "observedChange", "observedTargetMatched", "causalControlRan", "causalConfirmed")
                if k in va
            }
    data_obj = entry.get("data")
    # Successful project.read_many returns items at the top level. Failure
    # envelopes and some earlier callers put them under data.
    if entry.get("tool") == "project.read_many" and isinstance(entry.get("items"), list):
        data_obj = {"items": entry["items"]}
    if isinstance(data_obj, dict):
        slim_data = {
            k: _strip_internal_fields(data_obj[k])
            for k in (
                "targetRef", "evidenceId", "nextCursor", "prevCursor", "hasMore", "hasOlder", "hasNewer",
                "errorCode", "modelId", "draftId", "versionId", "targetAcquisition", "totalParts", "returnedParts",
                "receiptSummary", "receiptState", "lastRun", "currentRunId", "targetKind",
                "hasOperationReceipt", "hasWorkflow", "totalEvents", "returnedCount",
                "pageStartSeq", "pageEndSeq", "direction", "truncated",
                "conflictDiagnostics", "recoveryPlanId", "diffPreview", "preservedManualEdits",
                "revertedLineRange", "baseVersion", "candidateDigest", "expiresAt",
                "requiresUserConfirmation", "compensatesOperationId",
            )
            if k in data_obj and data_obj[k] is not None
        }
        raw_items = data_obj.get("items")
        if isinstance(raw_items, list):
            slim_items = []
            for it in raw_items[:4]:
                if not isinstance(it, dict):
                    continue
                slim_it = {
                    k: it[k]
                    for k in ("path", "ok", "revision", "version", "startLine", "endLine", "totalLines", "lineCount", "eof", "truncated", "nextCursor", "errorCode")
                    if k in it and it[k] is not None
                }
                if "lineCount" not in slim_it and "totalLines" not in slim_it and isinstance(it.get("content"), str):
                    rc = it["content"]
                    slim_it["lineCount"] = rc.count("\n") + (1 if rc else 0)
                slim_items.append(slim_it)
            if slim_items:
                slim_data["itemsSummary"] = slim_items
        if entry.get("tool") == "operation.history":
            raw_ops = data_obj.get("operations")
            if isinstance(raw_ops, list):
                slim_ops = [
                    {
                        k: op[k]
                        for k in ("operationId", "turnId", "tool", "target", "state", "undoable", "turnOperationCount", "changedLines", "turnSummary", "committedPaths", "undoScope")
                        if k in op and op[k] is not None
                    }
                    for op in raw_ops[:10]
                    if isinstance(op, dict)
                ]
                slim_ops = [op for op in slim_ops if op]
                if slim_ops:
                    slim_data["operations"] = slim_ops
        if slim_data:
            out["data"] = slim_data
    out["compacted"] = True
    return out


def _fold_read_many_item(it: dict, *, superseded_by_mutation: bool = False) -> dict:
    slim_it = {
        k: it[k]
        for k in ("path", "ok", "revision", "version", "startLine", "endLine", "charOffset", "totalLines", "lineCount", "eof", "truncated", "nextCursor", "errorCode")
        if k in it and it[k] is not None
    }
    if "lineCount" not in slim_it and "totalLines" not in slim_it and isinstance(it.get("content"), str):
        rc = it["content"]
        slim_it["lineCount"] = rc.count("\n") + (1 if rc else 0)
    slim_it["compacted"] = True
    if superseded_by_mutation:
        slim_it["supersededByMutation"] = True
    return slim_it


def _compact_results_list(results: list, *, latest_batch_size: int = 0) -> list:
    """Compact older results and immediately fold stale/duplicate file reads.

    Preserves the latest unmodified reads and the newest batch intact (never mutating `results` in place),
    while immediately folding any `project.read` / `project.read_range` / `project.read_many` content that
    has been superseded by a subsequent mutation on that path (or global undo/init/unscoped commit_stage)
    or by a later identical read of the same path and range.
    """
    n = len(results)
    keep = max(3, min(latest_batch_size, 5))
    keep_full_from = max(0, n - keep)
    # Reuse a bounded amount of verified source across adjacent batches.
    extra_source_chars = 12000
    all_paths_mutated = False
    mutated_paths: set[str] = set()
    seen_read_keys: set[tuple] = set()
    out_rev: list = []

    def repeated_slice(item: dict) -> bool:
        # read_many uses revision while read_range uses version. Compare the
        # actual bytes and pagination too: long lines can share line numbers.
        path = normalize_target(item.get("path") or item.get("target") or "")
        version = item.get("version") or item.get("revision")
        content = item.get("content")
        if not (item.get("ok") is True and path and version and isinstance(content, str)):
            return False
        key = (path, version, item.get("startLine"), item.get("endLine"),
               item.get("charOffset") or 0, item.get("nextCursor"), item.get("eof"),
               item.get("truncated"), content)
        if key in seen_read_keys:
            return True
        seen_read_keys.add(key)
        return False

    for idx in range(n - 1, -1, -1):
        entry = results[idx]
        if not isinstance(entry, dict):
            out_rev.append(entry)
            continue
        tool_name = str(entry.get("tool") or "")
        in_window = idx >= keep_full_from
        if not in_window and tool_name in ("project.read", "project.read_range", "project.read_many"):
            cost = len(encode(entry))
            if cost <= extra_source_chars:
                extra_source_chars -= cost
                in_window = True

        if tool_name == "project.search":
            paths = set(entry.get("fileVersions") or {})
            paths.update(m.get("path") for m in entry.get("matches") or [] if isinstance(m, dict))
            if all_paths_mutated or any(normalize_target(p) in mutated_paths for p in paths if p):
                out_rev.append({**_compact_result_entry(entry), "supersededByMutation": True})
            else:
                out_rev.append(entry if in_window else _compact_result_entry(entry))
        elif tool_name in ("project.read", "project.read_range"):
            norm_p = normalize_target(entry.get("path") or entry.get("target") or "")
            if all_paths_mutated or (norm_p and norm_p in mutated_paths):
                folded = _compact_result_entry(entry)
                folded["supersededByMutation"] = True
                out_rev.append(folded)
            elif repeated_slice(entry):
                folded = _compact_result_entry(entry)
                folded["supersededByNewerRead"] = True
                out_rev.append(folded)
            elif not in_window:
                out_rev.append(_compact_result_entry(entry))
            else:
                out_rev.append(entry)
        elif tool_name == "project.read_many":
            if all_paths_mutated:
                folded = _compact_result_entry(entry)
                folded["supersededByMutation"] = True
                out_rev.append(folded)
            elif not in_window:
                out_rev.append(_compact_result_entry(entry))
            else:
                items_key = "items" if isinstance(entry.get("items"), list) else None
                data_obj = entry.get("data") if isinstance(entry.get("data"), dict) else None
                raw_items = entry.get("items") if items_key else (data_obj.get("items") if data_obj and isinstance(data_obj.get("items"), list) else None)
                if isinstance(raw_items, list) and raw_items:
                    mut_flags = [
                        isinstance(it, dict) and bool(normalize_target(it.get("path") or "")) and normalize_target(it.get("path") or "") in mutated_paths
                        for it in raw_items
                    ]
                    if all(mut_flags):
                        folded = _compact_result_entry(entry)
                        folded["supersededByMutation"] = True
                        out_rev.append(folded)
                    else:
                        new_items = []
                        for it, is_m in zip(raw_items, mut_flags):
                            if is_m:
                                it = _fold_read_many_item(it, superseded_by_mutation=True)
                            elif isinstance(it, dict) and repeated_slice(it):
                                it = {**_fold_read_many_item(it), "supersededByNewerRead": True}
                            new_items.append(it)
                        cloned = dict(entry)
                        if items_key:
                            cloned["items"] = new_items
                        elif data_obj is not None:
                            cloned["data"] = {**data_obj, "items": new_items}
                        out_rev.append(cloned)
                else:
                    out_rev.append(entry)
        else:
            out_rev.append(entry if in_window else _compact_result_entry(entry))

        # Record mutations after evaluating this entry so a write never supersedes itself.
        ok = entry.get("ok") is True
        mut_flag = entry.get("mutated")
        is_mut_ok = ok and (
            mut_flag is True
            or (
                mut_flag is None
                and tool_name in ("project.patch", "project.replace_file", "project.create", "operation.undo", "operation.recover", "web.initialize")
            )
        )
        if tool_name in ("project.patch", "project.replace_file", "project.create", "operation.recover") and is_mut_ok:
            nt = normalize_target(entry.get("path") or entry.get("target") or "")
            if nt:
                mutated_paths.add(nt)
        elif tool_name == "project.commit_stage" and (is_mut_ok or entry.get("status") in ("partial", "unknown", "rolled_back")):
            data_obj = entry.get("data") if isinstance(entry.get("data"), dict) else {}
            affected: list[str] = []
            for k_list in ("changedPaths", "affectedFiles"):
                for src in (entry, data_obj):
                    vals = src.get(k_list)
                    if isinstance(vals, list):
                        affected.extend(str(p) for p in vals if isinstance(p, str) and p.strip())
            if affected:
                for p in affected:
                    np = normalize_target(p)
                    if np:
                        mutated_paths.add(np)
            else:
                all_paths_mutated = True
        elif tool_name in ("operation.undo", "web.initialize") and (is_mut_ok or entry.get("status") in ("partial", "unknown")):
            all_paths_mutated = True

    out_rev.reverse()
    return out_rev


def _compact_prompt_payload(base: dict, *, latest_batch_size: int = 0) -> tuple[dict, dict]:
    """Drop empty default keys and trim older history to reduce prompt bloat without losing state or handles."""
    compact: dict = {}
    for k, v in base.items():
        if k in ("focused", "files", "selections", "steering", "userCorrections") and not v:
            continue
        if k in ("role", "feature") and not v:
            continue
        if k in ("localHighlight", "pendingUserCorrection") and v is None:
            continue
        if k in ("previewOnly",) and not v:
            continue
        if k == "editor" and not v:
            continue
        if k == "selectionCount" and not v:
            continue
        if k == "highlightVersion" and not v:
            continue
        if k == "history" and isinstance(v, list):
            recent = v[-6:]
            trimmed = []
            for idx, m in enumerate(recent):
                if not isinstance(m, dict):
                    continue
                limit = 1600 if idx >= len(recent) - 2 else 800
                msg_id = m.get("id")
                raw_text = str(m.get("text") or "")
                bounded_text = context_budget.preserve_history_turn_bounds(
                    raw_text,
                    limit,
                    ref=(f"message:{msg_id}" if msg_id is not None else None),
                )
                item = {"id": msg_id, "role": m.get("role"), "text": bounded_text}
                refs = m.get("references")
                if isinstance(refs, dict) and refs:
                    item["references"] = refs
                trimmed.append(item)
            if trimmed:
                compact["history"] = trimmed
            continue
        if k == "results" and isinstance(v, list):
            # Do not discard the first result of a parallel observe batch before the model sees it.
            # Keep the newest group intact on first delivery, even above 24k.
            # One failed JSON decision can append a diagnostic without a new observation.
            # Fold stale file reads superseded by later mutations or identical newer reads immediately.
            compact["results"] = _compact_results_list(v, latest_batch_size=latest_batch_size)
            continue
        compact[k] = v
    system_chars = len(SYSTEM)
    tools_chars = len(encode(compact.get("tools") or {}))
    history_chars = len(encode(compact.get("history") or []))
    results_chars = len(encode(compact.get("results") or []))
    memory_chars = len(encode(compact.get("memory") or ""))
    prefs_chars = len(encode(compact.get("preferences") or ""))
    scene_bucket = {
        k: compact[k]
        for k in ("studio", "studioMode", "selections", "editor", "preview", "localHighlight")
        if k in compact
    }
    scene_chars = len(encode(scene_bucket)) if scene_bucket else 0
    payload_chars = len(encode(compact))
    breakdown = {
        "system": system_chars,
        "tools": tools_chars,
        "history": history_chars,
        "results": results_chars,
        "memory": memory_chars,
        "preferences": prefs_chars,
        "scene": scene_chars,
        "payloadChars": payload_chars,
        "totalChars": system_chars + payload_chars,
    }
    return compact, breakdown
