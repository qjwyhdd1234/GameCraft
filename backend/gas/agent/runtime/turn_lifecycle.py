"""Steering, cancellation, failure recovery and final delivery decisions."""

import asyncio
import hashlib
from pathlib import Path
from . import delivery, editors as editors_mod, read_freshness
from .contracts import digest, normalize_target, uid
from .telemetry import TurnTelemetry
from .provider_contracts import classify_runtime_error
from .providers import PlanningFailure
from . import provider_events as pe_mod


def _merge_goals(existing, incoming):
    if not incoming:
        return list(existing)
    merged = list(existing)
    seen_ids = {str(g.get("id")) for g in merged if isinstance(g, dict) and g.get("id")}
    seen_keys = {
        (normalize_target(g.get("target", "")), str(g.get("effect") or "").strip().lower())
        for g in merged
        if isinstance(g, dict)
    }
    for item in incoming:
        if not isinstance(item, dict):
            continue
        gid = str(item.get("id") or "")
        key = (
            normalize_target(item.get("target", "")),
            str(item.get("effect") or "").strip().lower(),
        )
        if (gid and gid in seen_ids) or (key[0] and key in seen_keys):
            continue
        merged.append(dict(item))
        if gid:
            seen_ids.add(gid)
        if key[0]:
            seen_keys.add(key)
    return merged


def _is_explicit_cancel(notes):
    return any(
        isinstance(n, dict)
        and (
            n.get("kind") == "cancel"
            or n.get("type") == "cancel"
            or n.get("control") == "cancel"
            or n.get("isCancel") is True
        )
        for n in (notes or ())
    )


_REQUIRED_VERIFICATION_READ_TOOLS = frozenset({"playtest.output", "script.check"})
_NON_CACHEABLE_READ_TOOLS = read_freshness.NON_CACHEABLE_READ_TOOLS
_EXPLORATORY_READ_TOOLS = frozenset(
    {"scene.inspect", "scene.resolve", "scene.overview", "project.read", "project.read_range", "project.read_many", "project.list", "project.search", "script.inspect"}
)


def _clear_resolved_read_failures(
    unresolved_failures: list[dict],
    tool_name: str,
    op_target: str,
    *,
    query_key: str = "",
    matched_paths: set[str] | None = None,
    query_text: str = "",
) -> list[dict]:
    """Clear prior read failures only when the same read query identity, target, or search purpose succeeds."""
    tgt_key = normalize_target(op_target)
    q_key = str(query_key or "").strip()
    m_paths = {normalize_target(p) for p in (matched_paths or ()) if p}
    q_txt = str(query_text or "").strip()
    kept: list[dict] = []
    for f in unresolved_failures:
        if f.get("effect") != "read":
            kept.append(f)
            continue
        f_qkey = str(f.get("queryKey") or "").strip()
        if q_key and f_qkey and f_qkey == q_key:
            continue
        f_tgt = normalize_target(f.get("target", ""))
        f_tool = str(f.get("tool") or "")
        if f_tool == tool_name and tgt_key and f_tgt and f_tgt == tgt_key:
            # For project.search, require same query when both specify one.
            f_q = str(f.get("queryText") or "").strip()
            if tool_name != "project.search" or not (f_q and q_txt) or f_q == q_txt:
                continue
        # Evidence-backed association: a failed project.search on a file path is resolved
        # when a subsequent project.search matches that exact path or searches its parent with the same query.
        if f_tool == "project.search" and tool_name == "project.search" and f_tgt:
            f_q = str(f.get("queryText") or "").strip()
            same_q = (not f_q) or (not q_txt) or (f_q == q_txt)
            parent_dir = f_tgt.rsplit("/", 1)[0] if "/" in f_tgt else "."
            if same_q and (f_tgt in m_paths or (tgt_key in (".", parent_dir) and f_tgt in m_paths)):
                continue
        kept.append(f)
    return kept


def _mark_superseded_read_failures(
    unresolved_failures: list[dict],
    *,
    tool_name: str,
    op_target: str = "",
    verified_targets: set[str] | None = None,
    is_write: bool = False,
    matched_paths: set[str] | None = None,
    query_text: str = "",
    call_id: str = "",
) -> None:
    """Tag exploratory read failures as superseded ONLY when newer verified evidence replaces the same target/purpose. Never tag required verification tools."""
    targets = {normalize_target(t) for t in (verified_targets or ()) if t}
    if op_target:
        nt = normalize_target(op_target)
        if nt:
            targets.add(nt)
    for mp in (matched_paths or ()):
        nmp = normalize_target(mp)
        if nmp:
            targets.add(nmp)
    q_txt = str(query_text or "").strip()
    for f in unresolved_failures:
        if f.get("effect") != "read":
            continue
        f_tool = str(f.get("tool") or "")
        if f_tool in _REQUIRED_VERIFICATION_READ_TOOLS:
            continue
        f_code = str(f.get("errorCode") or "").strip()
        if f_tool == "scene.capture" and f_code in ("NO_LIVE_FRAME", "STALE_FRAME"):
            if is_write or tool_name in ("scene.capture", "scene.inspect", "scene.overview"):
                f["superseded"] = True
                f["exploratory"] = True
                if call_id:
                    f["supersededByCallId"] = call_id
                continue
        f_tgt = normalize_target(f.get("target", ""))
        if is_write:
            if f_tgt and f_tgt in targets and f_tool in _EXPLORATORY_READ_TOOLS:
                f["superseded"] = True
                f["exploratory"] = True
                if call_id:
                    f["supersededByCallId"] = call_id
        else:
            if f_tool not in _EXPLORATORY_READ_TOOLS:
                continue
            # Never blindly supersede unrelated targets just because the tool name matches.
            if f_tool == "project.search":
                f_q = str(f.get("queryText") or "").strip()
                same_q = (not f_q) or (not q_txt) or (f_q == q_txt)
                same_target = bool(f_tgt) and (f_tgt in targets)
                if same_target and (
                    tool_name in ("project.read", "project.read_range", "project.read_many")
                    or (tool_name == "project.search" and same_q)
                ):
                    f["superseded"] = True
                    f["exploratory"] = True
                    if call_id:
                        f["supersededByCallId"] = call_id
                continue
            same_or_unscoped = (not f_tgt) or (f_tgt in targets)
            if same_or_unscoped and (
                tool_name == f_tool
                or (f_tool == "scene.resolve" and tool_name == "scene.inspect")
                or (f_tool in ("project.read", "project.read_range") and tool_name in ("project.read", "project.read_range", "project.read_many"))
            ):
                f["superseded"] = True
                f["exploratory"] = True
                if call_id:
                    f["supersededByCallId"] = call_id


# Per-stream inactivity, not a lifetime for a task. Tool execution is outside this timer.
_MODEL_IDLE_SEC = 360
_NO_PROGRESS = "多次重复操作未得到新信息，已暂停以避免继续消耗额度。可补充要求或切换模型后继续。"

def _stage_evidence(tool: str, result: dict) -> dict:
    """Carry host-confirmed child operations through the loop, ledger and durable task.
    Never forward the staged contents, before images or private undo handle.
    """
    if tool != "project.commit_stage" or not (
        result.get("ok") and result.get("verified") and result.get("mutated")
    ):
        return {}
    paths, effects = delivery._extract_commit_stage_paths(result)
    return {
        "changes": [{"path": path, "op": effects.get(path, result.get("effect"))} for path in sorted(paths)],
        "committedPaths": sorted(paths),
        "status": result.get("status"),
        "mutated": True,
        "verified": True,
    }


def _verified_write_targets(op_target: str, data: dict | None) -> set[str]:
    out: set[str] = set()
    t0 = normalize_target(op_target)
    if t0:
        out.add(t0)
    if isinstance(data, dict):
        is_model_transform = bool(data.get("modelTransformed")) or data.get("action") in (
            "model_transform",
            "model_transform_restore",
        )
        scalar_keys = [
            "modelId",
            "targetId",
            "targetRef",
            "studioPath",
            "path",
            "vfxId",
            "assetId",
            "draftId",
            "exportDir",
            "outputDir",
            "previewPath",
            "atlasPath",
            "animationJson",
            "specPath",
            "featureId",
        ]
        if is_model_transform:
            scalar_keys.extend(["modelRootId", "modelRootPath"])
        for key in scalar_keys:
            val = data.get(key)
            if isinstance(val, str) and val.strip():
                out.add(normalize_target(val))
        for list_key in (
            "changedPaths",
            "changedIds",
            "pngPaths",
            "wavPaths",
            "deletedFiles",
            "undoneAssetIds",
            "undoneExportDirs",
        ):
            vals = data.get(list_key)
            if isinstance(vals, list):
                for item in vals:
                    if isinstance(item, str) and item.strip():
                        out.add(normalize_target(item))
        restored_vals = data.get("restoredFiles")
        if isinstance(restored_vals, list):
            for item in restored_vals:
                if isinstance(item, str) and item.strip():
                    out.add(normalize_target(item))
                elif isinstance(item, dict):
                    p_val = item.get("path")
                    if isinstance(p_val, str) and p_val.strip():
                        out.add(normalize_target(p_val))
        for map_key in ("outputPaths", "metadataPaths"):
            map_val = data.get(map_key)
            if isinstance(map_val, dict):
                for mv in map_val.values():
                    if isinstance(mv, str) and mv.strip():
                        out.add(normalize_target(mv))
                    elif isinstance(mv, list):
                        for sub in mv:
                            if isinstance(sub, str) and sub.strip():
                                out.add(normalize_target(sub))
        changed_ids = set(data.get("changedIds") or []) if isinstance(data.get("changedIds"), list) else set()
        parts = data.get("parts")
        if isinstance(parts, list):
            for p in parts:
                if not isinstance(p, dict):
                    continue
                pid = str(p.get("id") or "").strip()
                if changed_ids and pid and pid not in changed_ids:
                    continue
                if pid:
                    out.add(normalize_target(pid))
                ppath = p.get("path")
                if isinstance(ppath, str) and ppath.strip():
                    out.add(normalize_target(ppath))
    return out


def _failure_progress_signature(
    tool_name: str,
    args: dict | None,
    result: dict | None,
    summary: str = "",
) -> tuple[str, str, str, str, str, str]:
    """Non-sensitive failure signature used for bounded retry/oscillation convergence."""
    res = result if isinstance(result, dict) else {}
    data = res.get("data") if isinstance(res.get("data"), dict) else {}
    a = args if isinstance(args, dict) else {}
    tool = str(tool_name or "").strip()
    err_code = str(res.get("errorCode") or res.get("code") or "").strip().upper()
    stage = str(data.get("stage") or res.get("stage") or "").strip()
    args_dig = digest(a)
    cand_id = str(
        data.get("candidateId")
        or res.get("candidateId")
        or data.get("recoveredFromCandidateId")
        or a.get("candidateId")
        or ""
    ).strip()
    issues_raw = (
        (data.get("validation") or {}).get("issues")
        if isinstance(data.get("validation"), dict)
        else None
    )
    if not isinstance(issues_raw, list):
        qa_obj = data.get("qa") if isinstance(data.get("qa"), dict) else (res.get("qa") if isinstance(res.get("qa"), dict) else {})
        issues_raw = qa_obj.get("errors") if isinstance(qa_obj, dict) else None
    if isinstance(issues_raw, list) and issues_raw:
        parts: list[str] = []
        for it in issues_raw[:12]:
            if isinstance(it, dict):
                parts.append(
                    "|".join(
                        str(it.get(k) or "")
                        for k in ("code", "category", "field", "partIndex", "partName")
                    )
                )
            else:
                parts.append(str(it)[:80])
        issue_sig = digest(sorted(parts))
    else:
        issue_sig = digest(str(summary or "")[:200])
    return (tool, err_code, stage, args_dig, cand_id, issue_sig)


_FATAL_CONVERGENCE_CODES: frozenset[str] = frozenset(
    {
        "EXECUTION_UNKNOWN",
        "ENGINE_MISMATCH",
        "SCOPE_CHANGED",
        "CONTEXT_CHANGED",
        "WRONG_PROJECT",
        "CAPABILITY_DENIED",
        "PERMISSION_DENIED",
        "READ_ONLY",
        "WORKER_FORBIDDEN",
        "FORBIDDEN",
        "UNAUTHORIZED",
    }
)


def _cas_retry_digest(tool, args):
    """Evidence identity only. Authorization and write dedup still include the exact version."""
    if tool == "project.patch" and all(args.get(k) for k in ("path", "baseVersion", "oldText", "newText")):
        return digest([tool, {k: v for k, v in args.items() if k != "oldText"}])
    if tool == "godot.patch_scene" and args.get("expectedVersion") and args.get("ops"):
        return digest([tool, args.get("path"), args["ops"]])
    return ""


def _reconcile_recovered_write_failures(
    unresolved_failures: list[dict],
    *,
    tool_name: str,
    op_target: str,
    data: dict | None,
    write_intent_digest: str,
    project_id: str,
    studio_id: str,
    call_id: str,
    write_ok: bool,
    write_mutated: bool,
    write_verified: bool,
    require_non_empty_studio_id: bool = False,
    session_id: str = "",
    run_id: str = "",
    args: dict | None = None,
    observations=(),
    base_version=None,
) -> tuple[list[dict], list[dict]]:
    """Move a prior write failure to recovered_failures when strict retry or candidate-chain conditions hold."""
    if not (write_ok and write_mutated and write_verified):
        return list(unresolved_failures), []
    verified_targets = _verified_write_targets(op_target, data)
    intent = str(write_intent_digest or "").strip()
    pid = str(project_id or "").strip()
    sid = str(studio_id or "").strip()
    sess = str(session_id or "").strip()
    cur_rid = str(run_id or "").strip()
    d_obj = data if isinstance(data, dict) else {}
    a_obj = args if isinstance(args, dict) else {}
    recovered_cand_ids: set[str] = set()
    _local_asset_tools = frozenset(
        {"sprite.render_spec", "sprite.process_sheet", "sprite.build_map_assets", "sfx.generate"}
    )
    if tool_name in ("mesh.generate", "sprite.render_spec") and d_obj.get("localSaved") is True:
        for raw_cid in (a_obj.get("candidateId"), d_obj.get("candidateId"), d_obj.get("recoveredFromCandidateId")):
            if isinstance(raw_cid, str) and raw_cid.strip():
                recovered_cand_ids.add(raw_cid.strip())
    v_title = str(d_obj.get("title") or a_obj.get("title") or a_obj.get("name") or "").strip().lower()
    kept: list[dict] = []
    recovered: list[dict] = []
    for f in unresolved_failures:
        if f.get("effect") == "read":
            kept.append(f)
            continue
        f_tgt = normalize_target(f.get("target", ""))
        f_intent = str(f.get("writeIntentDigest") or "").strip()
        f_pid = str(f.get("projectId") or "").strip()
        f_sid = str(f.get("studioId") or "").strip()
        f_sess = str(f.get("sessionId") or "").strip()
        f_rid = str(f.get("runId") or "").strip()
        f_cand = str(f.get("candidateId") or "").strip()
        f_title = str(f.get("assetTitle") or "").strip().lower()
        f_code = str(f.get("errorCode") or "").strip().upper()
        provably_unmutated = (f.get("mutated") is False) and (f.get("status") in ("rejected", "conflict", "stale_target"))
        # Candidate-chain recovery strictly limited to mesh.generate / sprite.render_spec within exact same (projectId, sessionId, candidateId)
        candidate_chain_match = (
            tool_name in ("mesh.generate", "sprite.render_spec")
            and f.get("tool") == tool_name
            and bool(recovered_cand_ids)
            and bool(f_pid and pid and f_pid == pid)
            and bool(f_sess and sess and f_sess == sess)
            and bool(f_cand and f_cand in recovered_cand_ids)
            and f_code not in _FATAL_CONVERGENCE_CODES
            and provably_unmutated
        )
        # Same-turn local asset creation/iteration schema or QA retry recovery: strictly scoped to the same turn,
        # project, session, tool, localSaved=True, unmutated rejection, and matching target/title identity.
        same_turn_local_asset_retry = (
            not require_non_empty_studio_id
            and tool_name in _local_asset_tools
            and f.get("tool") == tool_name
            and d_obj.get("localSaved") is True
            and bool(cur_rid and f_rid == cur_rid)
            and bool(f_pid and pid and f_pid == pid)
            and bool(f_sess and sess and f_sess == sess)
            and f_sid == sid
            and f_code not in _FATAL_CONVERGENCE_CODES
            and provably_unmutated
            and (
                (bool(f_tgt) and f_tgt in verified_targets)
                or ((not f_tgt or f_tgt.lower() == f_title) and bool(f_title) and bool(v_title) and f_title == v_title)
                or (f_code in ("INVALID_ARGUMENT", "FORBIDDEN_ARGUMENT") and not f_tgt and not f_title)
            )
        )
        # A later undo of a different operation cannot prove the missing one was restored.
        restored_ids = d_obj.get("undoneOperationIds")
        same_turn_undo_receipt_match = (
            not require_non_empty_studio_id
            and tool_name == "operation.undo"
            and f.get("tool") == "operation.undo"
            and f_code == "OPERATION_NOT_FOUND"
            and f.get("mutated") is False
            and f.get("status") == "rejected"
            and bool(f_pid and pid and f_pid == pid)
            and bool(f_sess and sess and f_sess == sess)
            and bool(cur_rid and f_rid == cur_rid)
            and f_sid == sid
            and isinstance(restored_ids, list)
            and bool(f.get("target") and f["target"] in restored_ids)
        )
        same_project = (f_pid == pid) if (f_pid or pid) else (not require_non_empty_studio_id)
        if require_non_empty_studio_id:
            same_studio = bool(f_sid and sid and f_sid == sid)
        else:
            same_studio = (f_sid == sid) if (f_sid or sid) else True
        same_target = bool(f_tgt) and (f_tgt in verified_targets)
        same_tool_and_intent = (f.get("tool") == tool_name) and bool(intent) and (f_intent == intent)
        exact_retry = same_project and same_studio and same_target and same_tool_and_intent and provably_unmutated
        if tool_name == "operation.undo" and (
            f_code == "OPERATION_NOT_FOUND" or (f_code == "UNDO_CONFLICT" and a_obj.get("operationId"))
        ):
            # Identical arguments and target cannot substitute for an undo receipt.
            exact_retry = False
        same_run_rejection = (
            not require_non_empty_studio_id and same_project and same_studio
            and pid and sess and sess == f_sess and cur_rid and cur_rid == f_rid
            and f.get("tool") == tool_name and f.get("status") == "rejected"
            and f.get("mutated") is False
        )
        # A refreshed CAS version changes the exact request digest. Require the
        # same path and patch plus the version actually used by the engine.
        cas_retry = (
            same_run_rejection and tool_name == "godot.patch_scene"
            and f_code in ("VERSION_CONFLICT", "TOOL_VERSION_CONFLICT") and same_target
            and f.get("casRetryDigest") and f["casRetryDigest"] == _cas_retry_digest(tool_name, a_obj)
            and d_obj.get("previousVersion") == a_obj.get("expectedVersion")
            and d_obj.get("version") and d_obj["version"] != d_obj["previousVersion"]
        )
        # Only forgive a bad anchor after a fresh exact read on this run.
        anchor_retry = (
            tool_name == "project.patch" and f.get("tool") == tool_name
            and same_project and same_studio and same_target and pid
            and sess and sess == f_sess and cur_rid and cur_rid == f_rid
            and f_code == "PATCH_MISMATCH" and provably_unmutated
            and f.get("mutated") is False and f.get("casRetryDigest")
            and f["casRetryDigest"] == _cas_retry_digest(tool_name, a_obj)
            and base_version and base_version == a_obj.get("baseVersion")
            and any(row.get("tool") == "project.read" and row.get("ok") is True and row.get("verified") is True
                    and row.get("path") == a_obj.get("path") and row.get("version") == base_version
                    and not row.get("modifiedExternally")
                    for row in observations[f.get("observationOffset", len(observations)):])
        )
        undo_retry = (
            same_run_rejection and tool_name == "operation.undo" and f_code == "UNDO_CONFLICT"
            and same_tool_and_intent and isinstance(restored_ids, list)
            and a_obj.get("operationId") and a_obj["operationId"] in restored_ids
        )
        compensation_match = (
            tool_name == "operation.recover" and f.get("tool") == "operation.undo"
            and f_code == "UNDO_CONFLICT" and provably_unmutated
            and bool(pid and pid == f_pid and sess and sess == f_sess)
            and bool(f.get("conflictOperationId"))
            and f["conflictOperationId"] == d_obj.get("compensatesOperationId")
        )
        if (
            compensation_match
            or undo_retry
            or anchor_retry
            or cas_retry
            or candidate_chain_match
            or same_turn_local_asset_retry
            or same_turn_undo_receipt_match
            or exact_retry
        ):
            recovered.append({**f, "recoveredByCallId": call_id, "recoveredTarget": op_target})
        else:
            kept.append(f)
    return kept, recovered


def _timeout_delivery_state(*, timed_out: bool, verified_write_count: int) -> tuple[str, str, bool]:
    """Return exit kind, host state and whether the timeout is recoverable."""
    partial = bool(timed_out and verified_write_count > 0)
    if partial:
        return "partial", "partial", True
    if timed_out:
        return "timeout", "blocked", False
    return "error", "blocked", False


def _export_stamp(raw_path: str) -> str:
    try:
        path = Path(raw_path)
        if not raw_path or path.is_symlink() or not path.is_file():
            return ""
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError:
        return ""


def _export_stat_sig(raw_path: str) -> tuple[int, int] | None:
    try:
        path = Path(raw_path)
        if not raw_path or path.is_symlink() or not path.is_file():
            return None
        st = path.stat()
        return (int(st.st_size), int(st.st_mtime_ns))
    except OSError:
        return None


def _record_user_preview(
    tel: TurnTelemetry, frame: dict, verification: dict | None,
) -> None:
    """Consume a live user frame, never an isolated browser result or a cached observation."""
    if (frame.get("ok") is not True or frame.get("instanceKind") != "user_preview"
            or frame.get("projectId") != tel.project_id or not tel.project_id
            or frame.get("pageConnected") is not True or frame.get("frameVisible") is not True
            or not frame.get("frameId") or not frame.get("previewGeneration")
            or not frame.get("artifactDigest") or frame.get("showingStalePreview")
            or frame.get("stale") or frame.get("reusedObservation")):
        return
    tel.mark_milestone("render")
    tel.mark_first_user_visible("preview")
    # A visible frame alone says nothing about gameplay. Require a successful
    # interaction check of these same bytes, scoped to the current turn.
    if (verification and verification.get("ok") is True and not verification.get("stale")
            and verification.get("verifiedLevel") == "interaction_verified"
            and verification.get("artifactDigest") == frame["artifactDigest"]):
        tel.mark_milestone("playable")


def _check_web_delivery(
    ctx,
    evidence,
    ledger,
    disk_issues_by_key: dict[tuple[str, str, str, str], dict] | None = None,
    *,
    full_zip_verify: bool = False,
) -> list[dict]:
    """Compare current disk source revision and exported ZIP archives against this turn's Web observations."""
    from ...engines.web.builder import _compute_source_revision, verify_export_zip_integrity

    items: list[dict] = []
    observations = [
        e
        for e in evidence
        if e.get("tool") in ("web.build", "web.verify", "web.export") and not e.get("stale")
    ]
    if not observations:
        return items
    pid = str(ctx.get("projectId") or "")
    project_root = ctx.get("projectRoot") or ctx.get("root")
    try:
        current = _compute_source_revision(Path(project_root)) if project_root else ""
    except (OSError, ValueError, TypeError):
        current = ""
    slot_map = {
        "web.verify": "latestVerify",
        "web.export": "latestExport",
        "web.build": "latestBuild",
    }
    for ev in observations:
        name = ev["tool"]
        aid = str(ev.get("artifactId") or "")
        zpath_raw = str(ev.get("exportZipPath") or "")
        issue_key = (pid, name, aid, zpath_raw)
        historical = name == "web.export" and bool(ev.get("explicitArtifactRequested"))
        if not historical and (not current or current != ev.get("sourceRevision")):
            ev["stale"] = True
            slot = ledger.get(slot_map[name])
            if isinstance(slot, dict) and slot.get("artifactId") == aid:
                slot["stale"] = True
            if name == "web.build" and isinstance(slot, dict) and slot.get("artifactId") == aid:
                b_issue = {
                    "projectId": pid,
                    "tool": name,
                    "artifactId": aid,
                    "sourceRevision": str(ev.get("sourceRevision") or ""),
                    "target": "web",
                    "errorCode": "STALE_BUILD",
                    "reason": "构建后工程内容已变更，不能确认当前源码构建成功。",
                }
                items.append(b_issue)
                if isinstance(slot, dict) and slot.get("stale"):
                    slot["diskIssue"] = dict(b_issue)
                if disk_issues_by_key is not None:
                    disk_issues_by_key[issue_key] = dict(b_issue)
        if name == "web.export":
            stamp = str(ev.get("exportStamp") or "")
            stat_sig = ev.get("exportStatSig")
            cur_sig = _export_stat_sig(zpath_raw)
            # Avoid full ZIP re-hashing on intermediate read-only steps when file stat is unchanged.
            if not full_zip_verify and stamp and stat_sig is not None and cur_sig == stat_sig:
                zip_ok, zip_err = True, ""
            else:
                zip_ok, _sha, zip_err = verify_export_zip_integrity(
                    Path(zpath_raw) if zpath_raw else Path(""),
                    expected_sha256=stamp,
                )
            if not stamp or not zip_ok:
                ev["stale"] = True
                slot = ledger.get("latestExport")
                if isinstance(slot, dict) and slot.get("artifactId") == aid:
                    slot["stale"] = True
                e_issue = {
                    "projectId": pid,
                    "tool": name,
                    "artifactId": aid,
                    "exportZipPath": zpath_raw,
                    "explicitArtifactRequested": historical,
                    "target": "web.zip",
                    "errorCode": "EXPORT_CHANGED",
                    "reason": (
                        f"导出文件在交付前缺失、损坏或内容变化，需重新核对（{zip_err}）。"
                        if zip_err
                        else "导出文件在交付前缺失或内容变化，需重新核对。"
                    ),
                }
                items.append(e_issue)
                if isinstance(slot, dict) and slot.get("stale"):
                    slot["diskIssue"] = dict(e_issue)
                if disk_issues_by_key is not None:
                    disk_issues_by_key[issue_key] = dict(e_issue)
    return items


def steering_handlers(agent, ctx, req, ledger, edits, emit):
    sid, rid = ledger.sid, ctx["runId"]
    obs_ledger = ledger.obs_ledger
    pending_steer_notes = []
    applied_steer_note_ids = set()

    def _steer_note_id(note: dict) -> str:
        return str(note.get("noteId") or note.get("id") or "").strip()

    async def _drain_and_consume_steers(*, reset_frame: bool = False, new_call_id: str | None = None) -> list[dict]:
        notes = agent.steer_broker.drain(sid)
        if reset_frame:
            editors_mod.reset_frame_state_for_new_call(ctx, new_call_id=new_call_id or uid("call"))
        if not notes:
            return []
        if _is_explicit_cancel(notes):
            ctx["cancelRequested"] = True
            raise asyncio.CancelledError
        normalized_notes: list[dict] = []
        for n in notes:
            if not isinstance(n, dict):
                continue
            txt = str(n.get("text") or "").strip()
            if not txt:
                continue
            nid = _steer_note_id(n) or f"st_{uid('note')[-8:]}"
            normalized_notes.append({**n, "id": nid, "noteId": nid, "text": txt})
        if not normalized_notes:
            return []
        # The WebSocket broker is transient. Persist consumed user corrections
        # once, separately from tool receipts and model-authored summaries.
        for note in normalized_notes:
            agent.db.add_message(sid, "user", note["text"],
                                 meta={"runId":rid, "origin":"steer", "noteId":note["id"]})
        edits.extend(n["text"] for n in normalized_notes)
        ctx["steeringSeq"] = int(ctx.get("steeringSeq") or 0) + len(normalized_notes)
        ctx["instruction"] = "\n".join([req["user_text"], *edits])
        pending_steer_notes.extend(normalized_notes)
        ctx["pendingSteerNoteIds"] = [_steer_note_id(n) for n in pending_steer_notes]
        ledger.ledger_seen_obs_sigs.clear()
        ledger.ledger_search_hits.clear()
        ledger.ledger_seen_meta.clear()
        ledger.ledger_read_slice_sigs.clear()
        obs_ledger.invalidate_on_user_steer(reason="user_steer")
        ledger.no_new_info_streak = 0
        note_ids = [_steer_note_id(n) for n in normalized_notes]
        agent.journal.event(rid, "steer", {"count": len(edits), "noteIds": note_ids, "state": "consumed"})
        # Only emit `steer_consumed` here; `steer_applied` requires post-steer verified write/render evidence.
        await emit({
            "type": "steer_consumed",
            "notes": normalized_notes,
            "noteIds": note_ids,
            "steeringSeq": ctx["steeringSeq"],
        })
        return normalized_notes

    async def _maybe_emit_steer_applied(tool_name: str, res: dict) -> None:
        if not pending_steer_notes or agent.steer_broker.has_pending(sid):
            return
        if not (res.get("ok") is True and res.get("verified") is True and res.get("mutated") is True):
            return
        r_data = res.get("data") if isinstance(res.get("data"), dict) else {}
        if tool_name in ("model.create", "model.patch", "mesh.generate") and editors_mod.resolve_model_frames_enabled(ctx):
            if not (ctx.get("canvasVisible") is True or res.get("previewBound") is True or r_data.get("canvasVisible") is True):
                return
        to_apply = [n for n in pending_steer_notes if _steer_note_id(n) and _steer_note_id(n) not in applied_steer_note_ids]
        if not to_apply:
            return
        applied_ids = [_steer_note_id(n) for n in to_apply]
        applied_steer_note_ids.update(applied_ids)
        pending_steer_notes.clear()
        ctx["pendingSteerNoteIds"] = []
        evidence = {
            "tool": tool_name,
            "callId": ctx.get("callId"),
            "draftId": res.get("draftId") or r_data.get("draftId"),
            "version": res.get("version") or res.get("versionId") or r_data.get("versionId") or r_data.get("version"),
            "canvasVisible": ctx.get("canvasVisible"),
            "mutated": True,
            "verified": True,
        }
        agent.journal.event(rid, "steer.applied", {"noteIds": applied_ids, "evidence": evidence})
        await emit({
            "type": "steer_applied",
            "notes": to_apply,
            "noteIds": applied_ids,
            "appliedNoteIds": applied_ids,
            "steeringSeq": int(ctx.get("steeringSeq") or 0),
            "evidence": evidence,
        })

    # Seed pending_steer_notes when launched as a structured followup turn (no premature steer_applied).
    initial_steer_notes = req.get("steeringNotes") or req.get("steering_notes")
    if isinstance(initial_steer_notes, list) and initial_steer_notes:
        for sn in initial_steer_notes:
            if not isinstance(sn, dict):
                continue
            s_txt = str(sn.get("text") or "").strip()
            if not s_txt:
                continue
            s_nid = _steer_note_id(sn) or f"st_{uid('note')[-8:]}"
            norm_sn = {**sn, "id": s_nid, "noteId": s_nid, "text": s_txt}
            edits.append(s_txt)
            pending_steer_notes.append(norm_sn)
        if pending_steer_notes:
            ctx["steeringSeq"] = max(int(ctx.get("steeringSeq") or 0), len(pending_steer_notes))
            ctx["instruction"] = "\n".join([req["user_text"], *edits])
            ctx["pendingSteerNoteIds"] = [_steer_note_id(n) for n in pending_steer_notes]
    return _drain_and_consume_steers, _maybe_emit_steer_applied


async def finish_turn(agent, ctx, ledger, *, task_id, active_task, outcome, exit_kind, recovered_failures,
                      state, reply, events, metrics, user_msg, error_reason, pending_approval, budget_report):
    effective_unresolved_failures = list(ledger.unresolved_failures)
    if (
        task_id
        and isinstance(active_task, dict)
        and (ledger.verified_writes or outcome == "completed" or exit_kind == "final")
    ):
        recovered_call_keys = {
            (str(f.get("runId") or ""), str(f.get("callId") or ""))
            for f in recovered_failures
            if isinstance(f, dict) and f.get("callId")
        }
        seen_fail_calls = {
            str(f.get("callId") or "")
            for f in effective_unresolved_failures
            if isinstance(f, dict) and f.get("callId")
        }
        for pf in active_task.get("failedOps") or []:
            if not isinstance(pf, dict) or pf.get("effect") == "read":
                continue
            pf_cid = str(pf.get("callId") or "")
            pf_rid = str(pf.get("runId") or "")
            if pf_cid and (pf_cid in seen_fail_calls or (pf_rid, pf_cid) in recovered_call_keys):
                continue
            if pf_cid:
                seen_fail_calls.add(pf_cid)
            effective_unresolved_failures.append(pf)
    disk_issues: list[dict] = []
    if ledger.ledger_web:
        disk_issues = await asyncio.to_thread(
            _check_web_delivery,
            ctx,
            ledger.goal_evidence,
            ledger.ledger_web,
            ledger.disk_issues_by_key,
            full_zip_verify=True,
        )
    stale_web_evidence = ledger._collect_stale_web_evidence()
    for issue in disk_issues:
        if issue not in stale_web_evidence:
            stale_web_evidence.append(issue)
    resolved_conflicts = {entry.get("compensatesOperationId") for entry in ledger.confirmed_recovery_facts}
    conflict_diags = [
        item.get("conflictDiagnostics")
        for item in ledger.blocked_actions
        if isinstance(item.get("conflictDiagnostics"), dict)
        and item["conflictDiagnostics"].get("operationId") not in resolved_conflicts
    ]
    if conflict_diags:
        ctx["conflictDiagnostics"] = conflict_diags[-1]
    return delivery.finish(
        agent,
        ctx,
        state,
        reply,
        events,
        metrics,
        user_msg,
        exit_kind=exit_kind,
        outcome=outcome,
        goals=ledger.turn_goals,
        verified_writes=ledger.verified_writes,
        prior_verified_writes=ledger.prior_verified,
        goal_evidence=ledger.goal_evidence,
        stale_evidence_items=stale_web_evidence,
        unresolved_failures=effective_unresolved_failures,
        recovered_failures=recovered_failures,
        error_reason=error_reason,
        pending_approval=pending_approval,
        model_authored=(exit_kind in ("finish", "clarify", "propose", "final")),
        budget_report=budget_report,
    )


async def handle_interruption(exc, ledger, emit, status):
    """Preserve verified work and the original provider interruption category."""
    ctx, turn_tel = ledger.ctx, ledger.turn_tel
    rid, sid, pid = ctx["runId"], ledger.sid, ledger.pid
    if isinstance(exc, asyncio.CancelledError):
        turn_tel.record_error_category("CANCELLED")
        await emit(pe_mod.make_cancelled(turn_id=rid, session_id=sid).to_dict())
        return "cancelled", "cancelled", "已停止后续操作。", ""

    provider_failure = isinstance(exc, (TimeoutError, PlanningFailure))
    timed_out = isinstance(exc, TimeoutError) or (
        isinstance(exc, PlanningFailure) and exc.diagnostic.get("kind") == "timeout"
    )
    err_cat = "PROVIDER_TIMEOUT" if timed_out else (getattr(exc, "error_category", None) or classify_runtime_error(exc))
    turn_tel.record_error_category(err_cat)
    ms_mgr = ctx.get("_modelSessionManager")
    if ms_mgr is not None:
        if err_cat == "PROVIDER_AUTH":
            ms_mgr.handle_auth_failure(sid, str(exc)[:200], project_id=pid)
        elif err_cat in ("SESSION_INVALID", "CONTEXT_EXPIRED"):
            ms_mgr.invalidate(sid, str(exc)[:200], project_id=pid)
    if provider_failure:
        # An interrupted provider cannot undo verified progress. Keep the
        # reason in telemetry and receipts without also emitting a fatal error.
        exit_kind, state, recoverable = _timeout_delivery_state(
            timed_out=timed_out,
            verified_write_count=len(ledger.verified_writes),
        )
        if ledger.verified_writes and err_cat in ("PROVIDER_QUOTA", "PROVIDER_RATE_LIMIT"):
            exit_kind, state, recoverable = "partial", "partial", True
        if timed_out:
            wait_note = "本轮等待超时，已停止后续操作。"
            attempt = getattr(exc, "attempt", None)
            if isinstance(attempt, dict) and attempt.get("timed_out"):
                if attempt.get("timeout_phase") == "cli_exit":
                    wait_note = "模型已发出结束事件，但 CLI 长时间未正常退出。为避免执行未核实的操作，本次回复已丢弃。"
                elif attempt.get("first_transport_sec") is None:
                    wait_note = "CLI 未传回响应事件，等待超时。"
                elif attempt.get("ttft_sec") is None:
                    wait_note = "CLI 已连接，但超时前未收到模型正文。"
                else:
                    wait_note = "已收到模型文本，但未能在时限内确认完整回复，本次指令未执行。"
            reply = wait_note
            if not ledger.verified_writes:
                reply += "尚无已核验写入，请先检查当前工程和操作记录。"
        else:
            reply = str(exc)[:490] or type(exc).__name__
        if recoverable:
            reply += f"已核验 {len(ledger.verified_writes)} 项写入，请先查看回执再继续。"
            await status(reply)
            turn_tel.mark_first_user_visible("partial")
            return exit_kind, state, reply, reply
    else:
        exit_kind, state = "error", "blocked"
        reply = str(exc)[:490] or type(exc).__name__
    await emit(pe_mod.make_error(turn_id=rid, session_id=sid, message=reply, code=err_cat).to_dict())
    turn_tel.mark_first_user_visible("error")
    return exit_kind, state, reply, reply
