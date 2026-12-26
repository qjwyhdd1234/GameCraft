"""Only confirmed host operations establish a mutation, never model or CLI text."""

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import zipfile
from ..diagnostics import record_turn_diagnostic
from .contracts import effect_matches, normalize_target


_ABSTRACT_CONTAINER_TARGETS = frozenset(
    {
        "web",
        "web.project",
        "web.snapshot",
        "web.game",
        "web.browser",
        "web.zip",
        "web.build",
        "web.export",
        "web.verify",
        "project",
        "game",
        "game_files",
        "browser",
        "zip",
        "export",
        "build",
        "verify",
    }
)


def _ev_target_set(ev: dict) -> set[str]:
    ts: set[str] = set()
    t0 = normalize_target(ev.get("target", ""))
    if t0:
        ts.add(t0)
    for alias in (ev.get("targetAliases") or []):
        na = normalize_target(alias)
        if na:
            ts.add(na)
    return ts


def _is_abstract_target(target: str) -> bool:
    nt = normalize_target(target).lower()
    if not nt:
        return False
    return nt in _ABSTRACT_CONTAINER_TARGETS


def _looks_like_concrete_selector_or_path(target: str) -> bool:
    raw = str(target or "").strip()
    if not raw:
        return False
    if raw.startswith(("#", ".", "[")):
        return True
    if "/" in raw or "\\" in raw:
        return True
    # Dotted state path or filename with extension (e.g. player.x, src/game.js, index.html)
    if "." in raw and not _is_abstract_target(raw):
        return True
    return False


def _zip_file_valid(zip_path: str, expected_stamp: str = "") -> bool:
    try:
        p = Path(zip_path)
        if not zip_path or p.is_symlink() or not p.is_file():
            return False
        if expected_stamp:
            with p.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != expected_stamp:
                    return False
        if not zipfile.is_zipfile(p):
            return False
        with zipfile.ZipFile(p, "r") as zf:
            if zf.testzip() is not None:
                return False
            return True
    except (OSError, zipfile.BadZipFile, RuntimeError):
        return False


def evaluate_goals(
    goals: list[dict] | None,
    *,
    goal_evidence: list[dict] | None = None,
    all_verified_writes: list[dict] | None = None,
    failed_write_targets: set[str] | None = None,
    project_id: str = "",
) -> tuple[str, list[dict]]:
    """Evaluate declared goals strictly against host-verified, non-stale, scoped evidence."""
    goals_list = list(goals or [])
    if not goals_list:
        return "unlisted", []
    failed_targets = set(failed_write_targets or ())
    exp_pid = str(project_id or "").strip()

    # Build unified evidence pool: explicit goal_evidence first, then fallback to verified_writes for direct unit callers.
    records: list[dict] = []
    seen_call_ids: set[str] = set()
    for ev in (goal_evidence or ()):
        if not isinstance(ev, dict):
            continue
        cid = str(ev.get("callId") or ev.get("id") or "").strip()
        if cid:
            seen_call_ids.add(cid)
        records.append(ev)
    for w in (all_verified_writes or ()):
        if not isinstance(w, dict):
            continue
        cid = str(w.get("callId") or w.get("id") or "").strip()
        if cid and cid in seen_call_ids:
            continue
        records.append(
            {
                "callId": cid,
                "goalId": str(w.get("goalId") or "").strip(),
                "projectId": str(w.get("projectId") or exp_pid),
                "tool": str(w.get("tool") or ""),
                "effect": str(w.get("effect") or "modify"),
                "target": str(w.get("target") or ""),
                "targetAliases": list(w.get("targetAliases") or ()),
                "mutated": bool(w.get("mutated", True)),
                "verified": bool(w.get("verified", True)),
                "sourceRevision": str(w.get("sourceRevision") or ""),
                "versionId": str(w.get("versionId") or w.get("version") or ""),
                "artifactId": str(w.get("artifactId") or ""),
                "artifactDigest": str(w.get("artifactDigest") or ""),
                "exportZipPath": str(w.get("exportZipPath") or ""),
                "verifiedLevel": str(w.get("verifiedLevel") or ""),
                "previewFidelity": str(w.get("previewFidelity") or ""),
                "engineTriggered": w.get("engineTriggered"),
                "serverMintedCreate": bool(w.get("serverMintedCreate", False)),
                "serverMintedId": str(w.get("serverMintedId") or ""),
                "stale": bool(w.get("stale", False)),
            }
        )

    claimed_deferred_call_ids: set[str] = set()

    def _substantively_proves(g_id: str, g_target: str, g_effect: str, ev: dict, goal_meta: dict | None = None) -> tuple[bool, str]:
        g_meta = goal_meta if isinstance(goal_meta, dict) else {}
        if ev.get("verified") is not True:
            return False, "unverified"
        ev_tool = str(ev.get("tool") or "").strip().lower()
        ev_pid = str(ev.get("projectId") or "").strip()
        if exp_pid and ((ev_pid and ev_pid != exp_pid) or (ev_tool.startswith("effect.") and not ev_pid)):
            return False, "wrong_project"
        exp_ver = str(g_meta.get("versionId") or g_meta.get("expectedVersion") or "").strip()
        if exp_ver:
            ev_ver = str(ev.get("versionId") or "").strip()
            if not ev_ver or ev_ver != exp_ver:
                return False, "version_mismatch"
        requires_engine = bool(
            g_meta.get("requiresEngine")
            or g_meta.get("requiresEnginePlayback")
            or g_meta.get("enginePlayback")
            or str(g_meta.get("mode") or "").strip().lower() in ("engine", "live", "studio")
            or g_effect in ("play", "trigger", "run")
            or g_target.lower().startswith("engine:")
            or "playtest" in g_target.lower()
        )
        if requires_engine and (
            ev_tool == "effect.preview"
            or str(ev.get("previewFidelity") or "").strip().lower() == "approximate_preview"
            or ev.get("engineTriggered") is False
        ):
            return False, "offline_preview_only"
        if not effect_matches(g_effect, ev.get("effect", "")):
            return False, "effect_mismatch"

        ev_gid = str(ev.get("goalId") or "").strip()
        ev_targets = _ev_target_set(ev)

        if g_effect == "export":
            if ev_tool and ev_tool not in ("web.export", "mini.export"):
                return False, "wrong_tool"
            zip_path = str(ev.get("exportZipPath") or "").strip()
            if not zip_path:
                return False, "missing_export_artifact"
            if not _zip_file_valid(zip_path, str(ev.get("exportStamp") or "")):
                return False, "invalid_export_file"
            if ev_gid and g_id and ev_gid != g_id and g_target not in ev_targets:
                return False, "goal_id_mismatch"
        elif g_effect == "build":
            if ev_tool and ev_tool != "web.build":
                return False, "wrong_tool"
            if not str(ev.get("artifactId") or "").strip():
                return False, "missing_build_artifact"
            if ev_gid and g_id and ev_gid != g_id and g_target not in ev_targets:
                return False, "goal_id_mismatch"
        elif g_effect in ("verify", "check"):
            if ev_tool and ev_tool not in ("web.verify", "playtest.control", "playtest.output", "script.check"):
                return False, "wrong_tool"
            if ev_tool == "web.verify" and str(ev.get("verifiedLevel") or "") != "interaction_verified":
                return False, "not_interaction_verified"
            if ev_gid and g_id and ev_gid != g_id and g_target not in ev_targets:
                return False, "goal_id_mismatch"
            if ev_tool == "web.verify":
                observed = normalize_target(ev.get("observedTarget") or "")
                concrete_target = _looks_like_concrete_selector_or_path(g_target)
                explicitly_bound = bool(g_id and ev_gid == g_id)
                if concrete_target:
                    if g_target not in ev_targets and g_target != observed:
                        return False, "target_mismatch"
                elif not _is_abstract_target(g_target):
                    # Descriptive goal label (e.g. "player_movement"): require explicit goalId or exact target match.
                    if not (explicitly_bound or g_target in ev_targets or (observed and g_target == observed)):
                        return False, "target_mismatch"
        elif g_effect in ("create", "modify", "patch", "edit", "update", "write", "delete", "remove", "undo"):
            if ev.get("mutated") is not True:
                return False, "not_mutated"
            if _is_abstract_target(g_target):
                if not ((g_id and ev_gid == g_id) or g_target in ev_targets):
                    return False, "target_mismatch"
            elif g_target not in ev_targets:
                # Deferred binding ONLY for server-minted create assets explicitly linked by goalId.
                ev_cid = str(ev.get("callId") or ev.get("id") or "").strip()
                can_defer_bind = (
                    g_effect == "create"
                    and str(ev.get("effect") or "").strip().lower() == "create"
                    and ev_tool in ("mesh.generate", "model.create", "effect.create")
                    and bool(g_id and ev_gid == g_id)
                    and ev.get("serverMintedCreate") is True
                    and bool(str(ev.get("serverMintedId") or "").strip())
                    and (not exp_pid or (bool(ev_pid) and ev_pid == exp_pid))
                    and not _looks_like_concrete_selector_or_path(g_target)
                    and (not ev_cid or ev_cid not in claimed_deferred_call_ids)
                )
                if not can_defer_bind:
                    return False, "target_mismatch"
        else:
            # Other effects (e.g. run, read): require matching target or matching goalId with compatible effect.
            if not (g_target in ev_targets or (g_id and ev_gid == g_id and _is_abstract_target(g_target))):
                return False, "target_mismatch"

        if ev.get("stale") is True:
            return False, "stale"
        return True, "ok"

    unsatisfied: list[dict] = []
    claimed_unbound_verify_indices: set[int] = set()
    for g in goals_list:
        g_id = str(g.get("id") or "").strip()
        g_target = normalize_target(g.get("target", ""))
        g_effect = str(g.get("effect") or "").strip().lower()
        if not g_target:
            unsatisfied.append(
                {
                    "goalId": g_id,
                    "tool": "",
                    "target": g_target,
                    "effect": g_effect,
                    "errorCode": "GOAL_UNSATISFIED",
                    "reason": f"目标 {g_id or '(未命名)'} 缺少有效目标对象。",
                }
            )
            continue
        if g_target in failed_targets:
            unsatisfied.append(
                {
                    "goalId": g_id,
                    "tool": "",
                    "target": g_target,
                    "effect": g_effect,
                    "errorCode": "GOAL_FAILED",
                    "reason": f"目标 {g_target}（{g_effect}）存在未解决写入失败。",
                }
            )
            continue
        matched_fresh = False
        saw_stale = False
        mismatch_info: dict | None = None
        for idx, ev in enumerate(records):
            ev_gid = str(ev.get("goalId") or "").strip()
            if (
                g_effect in ("verify", "check")
                and str(ev.get("tool") or "").strip().lower() == "web.verify"
                and not ev_gid
                and idx in claimed_unbound_verify_indices
            ):
                continue
            ok_ev, reason = _substantively_proves(g_id, g_target, g_effect, ev, g)
            if ok_ev:
                matched_fresh = True
                if (
                    g_effect == "create"
                    and ev.get("serverMintedCreate") is True
                    and g_target not in _ev_target_set(ev)
                ):
                    ev_cid = str(ev.get("callId") or ev.get("id") or "").strip()
                    if ev_cid:
                        claimed_deferred_call_ids.add(ev_cid)
                if (
                    g_effect in ("verify", "check")
                    and str(ev.get("tool") or "").strip().lower() == "web.verify"
                    and not ev_gid
                ):
                    claimed_unbound_verify_indices.add(idx)
                break
            if reason == "stale":
                saw_stale = True
            elif reason in ("offline_preview_only", "effect_mismatch"):
                ev_targets = _ev_target_set(ev)
                ev_pid = str(ev.get("projectId") or "").strip()
                same_scope = not exp_pid or not ev_pid or ev_pid == exp_pid
                if same_scope and (g_target in ev_targets or (g_id and ev_gid == g_id)):
                    if mismatch_info is None or reason == "offline_preview_only":
                        obs_eff = str(ev.get("effect") or "")
                        obs_tool = str(ev.get("tool") or "")
                        pf = str(ev.get("previewFidelity") or "")
                        et = ev.get("engineTriggered")
                        detail = ""
                        if pf or et is False:
                            detail = f"（previewFidelity={pf or 'unknown'}，engineTriggered={et}）"
                        mismatch_info = {
                            "goalId": g_id,
                            "tool": "",
                            "target": g_target,
                            "effect": g_effect,
                            "errorCode": "EVIDENCE_MISMATCH",
                            "requiredEffect": g_effect,
                            "observedEffect": obs_eff,
                            "observedTool": obs_tool,
                            "previewFidelity": pf,
                            "engineTriggered": et,
                            "canReviseGoal": True,
                            "reason": (
                                f"目标 {g_target} 要求 {g_effect}，但仅有 {obs_tool or 'unknown'} "
                                f"的 {obs_eff or 'unknown'} 证据{detail}；请补充真实运行/核验或修订目标。"
                            ),
                        }
        if not matched_fresh:
            if saw_stale:
                unsatisfied.append(
                    {
                        "goalId": g_id,
                        "tool": "",
                        "target": g_target,
                        "effect": g_effect,
                        "errorCode": "STALE_EVIDENCE",
                        "reason": f"目标 {g_target}（{g_effect}）对应证据已因后续源码改动而过期，尚未重新核验。",
                    }
                )
            elif mismatch_info is not None:
                unsatisfied.append(mismatch_info)
            else:
                unsatisfied.append(
                    {
                        "goalId": g_id,
                        "tool": "",
                        "target": g_target,
                        "effect": g_effect,
                        "errorCode": "GOAL_UNSATISFIED",
                        "reason": f"目标 {g_target}（{g_effect}）缺少已核验的宿主证据。",
                    }
                )

    return ("satisfied" if not unsatisfied else "incomplete"), unsatisfied


def brief(journal, rid):
    operations = journal.writes(rid)
    writes = [op for op in operations if op["state"] in ("verified", "partial")]
    unknown = any(op["state"] in ("sent", "unknown", "undoing") for op in operations)
    partial = any(op["state"] == "partial" for op in operations)
    return writes, unknown, partial


def confirmed(name, summary, data, args):
    if name == "stage.edit" and data.get("editor") == "map":
        return f"{summary}共 {data.get('placementCount', 0)} 个落点。"
    if name == "stage.edit" and isinstance(args.get("patch"), dict):
        values = data.get("values", {})
        details = "、".join(f"{key} = {values[key]}" for key in args["patch"] if key in values)
        return summary + details[:240]
    if name.startswith("project."):
        return f"已回读核对项目文件 {args.get('path', '')}。"
    return summary


def _build_host_summary(writes, failures, host_receipts, recovered_failures=None, warnings=None):
    parts = []
    if writes:
        target_labels = []
        for w in writes:
            tgt = str(w.get("target") or "").strip()
            eff = str(w.get("effect") or "").strip()
            if tgt and eff:
                target_labels.append(f"{tgt}（{eff}）")
            elif tgt:
                target_labels.append(tgt)
            elif w.get("tool"):
                target_labels.append(str(w["tool"]))
        if target_labels:
            parts.append(f"已核验 {len(writes)} 项修改：{'、'.join(target_labels)}。")
        elif host_receipts:
            parts.append(
                " ".join(
                    str(item.get("summary") if isinstance(item, dict) else item).strip()
                    for item in host_receipts
                    if str(item.get("summary") if isinstance(item, dict) else item).strip()
                )
            )
    if failures:
        fail_labels = []
        for f in failures:
            tgt = str(f.get("target") or f.get("tool") or "").strip()
            if tgt:
                fail_labels.append(tgt)
        if fail_labels:
            parts.append(f"未解决失败 {len(failures)} 项：{'、'.join(fail_labels)}。")
    if warnings:
        warn_labels = []
        for w in warnings:
            tgt = str(w.get("target") or w.get("tool") or "").strip()
            if tgt:
                warn_labels.append(tgt)
        if warn_labels:
            parts.append(f"探索性只读提醒 {len(warnings)} 项：{'、'.join(warn_labels)}。")
    if recovered_failures:
        parts.append(f"已自动恢复 {len(recovered_failures)} 次失败尝试。")
    return " ".join(p for p in parts if p).strip()


def summarize_turn(
    *,
    exit_kind: str,
    reply: str,
    outcome: str = "",
    verified_writes: list[dict] | None = None,
    prior_verified_writes: list[dict] | None = None,
    verified_goal_ids: set[str] | None = None,
    goal_evidence: list[dict] | None = None,
    stale_evidence_items: list[dict] | None = None,
    project_id: str = "",
    unresolved_failures: list[dict] | None = None,
    recovered_failures: list[dict] | None = None,
    goals: list[dict] | None = None,
    unknown: bool = False,
    has_partial_op: bool = False,
    worker: bool = False,
    error_reason: str = "",
    prior_state: str = "",
    host_receipts: list | None = None,
    has_verified_reads: bool = False,
) -> dict:
    """Single pure, side-effect-free turn summary shared by all exit paths."""
    writes = list(verified_writes or [])
    all_verified = list(prior_verified_writes or []) + writes
    failures = list(unresolved_failures or [])
    goals_list = list(goals or [])
    stale_items = [dict(x) for x in (stale_evidence_items or ()) if isinstance(x, dict)]
    changed = len(writes) > 0
    failed_write_targets = {
        normalize_target(f.get("target", ""))
        for f in failures
        if f.get("effect", "modify") != "read" and f.get("target")
    }
    has_failure = len(failures) > 0
    has_failed_write = any(f.get("effect", "modify") != "read" for f in failures)

    goal_coverage, unsatisfied_goals = evaluate_goals(
        goals_list,
        goal_evidence=goal_evidence,
        all_verified_writes=all_verified,
        failed_write_targets=failed_write_targets,
        project_id=project_id,
    )

    ek = str(exit_kind or "").strip()

    def _is_optional_exploratory_read(f: dict) -> bool:
        return (
            f.get("effect") == "read"
            and (
                f.get("optional") is True
                or f.get("exploratory") is True
                or f.get("superseded") is True
            )
        )

    exploratory_read_failures = (
        [f for f in failures if _is_optional_exploratory_read(f)]
        if (
            changed
            and not unknown
            and not has_partial_op
            and not has_failed_write
            and goal_coverage in ("satisfied", "unlisted")
            and not stale_items
        )
        else []
    )
    blocking_failures = (
        [f for f in failures if not _is_optional_exploratory_read(f)]
        if exploratory_read_failures
        else list(failures)
    )
    has_blocking_failure = len(blocking_failures) > 0
    has_stale_evidence = len(stale_items) > 0

    if unknown:
        mutation_status = "unknown"
    elif has_partial_op or (
        changed
        and (
            has_failed_write
            or goal_coverage == "incomplete"
            or has_stale_evidence
            or outcome in ("cannot_complete", "declined")
        )
    ):
        mutation_status = "partial"
    elif changed:
        mutation_status = "verified"
    else:
        mutation_status = "none"

    if unknown:
        status = "unknown"
    elif ek == "cancelled":
        status = "cancelled"
    elif ek == "awaiting_approval":
        status = "awaiting_approval"
    elif ek in ("clarify", "propose"):
        status = "waiting_user"
    elif ek == "partial":
        status = "partial"
    elif ek in ("final", "finish"):
        if outcome in ("cannot_complete", "declined"):
            status = "partial" if (changed or has_partial_op) else "blocked"
        elif has_partial_op:
            status = "partial"
        elif changed:
            status = (
                "partial"
                if (has_blocking_failure or goal_coverage == "incomplete" or has_stale_evidence)
                else "completed"
            )
        else:
            if has_blocking_failure or goal_coverage == "incomplete" or has_stale_evidence:
                status = "blocked"
            elif outcome == "completed":
                status = "blocked"
            else:
                status = "answered"
    elif ek in ("timeout", "budget", "error") or prior_state in ("blocked", "failed"):
        status = "partial" if (changed or has_partial_op) else "blocked"
    else:
        # Backward compatibility when legacy callers pass prior_state directly.
        if prior_state in ("completed", "answered", "waiting_user", "awaiting_approval", "partial", "blocked", "cancelled", "unknown"):
            status = prior_state
            if status in ("completed", "answered") and not changed and (has_failure or goal_coverage == "incomplete" or has_stale_evidence):
                status = "blocked"
            elif status == "completed" and changed and (has_blocking_failure or goal_coverage == "incomplete" or has_stale_evidence):
                status = "partial"
            elif status == "completed" and not changed and outcome == "completed":
                status = "blocked"
        else:
            status = "partial" if changed else "blocked"

    verified_targets = [
        str(w.get("target") or w.get("tool") or "").strip()
        for w in writes
        if str(w.get("target") or w.get("tool") or "").strip()
    ]
    verified_count = len(writes)
    operation_verified = bool(changed and not unknown and not has_partial_op)
    all_goals_verified = goal_coverage == "satisfied"

    undoable = bool(changed and not unknown and not worker and any(w.get("undoToken") for w in writes))
    ok = status in ("completed", "answered", "waiting_user", "awaiting_approval")
    if status == "waiting_user":
        receipt_status = "awaiting_confirmation"
        gate_passed = False
        gate_required = "user_confirmation"
    elif status == "awaiting_approval":
        receipt_status = "awaiting_approval"
        gate_passed = False
        gate_required = "approval"
    elif status == "completed":
        receipt_status = "committed"
        gate_passed = True
        gate_required = "readback"
    elif status == "answered":
        receipt_status = "answered"
        gate_passed = True
        gate_required = "none"
    else:
        receipt_status = status
        gate_passed = False
        gate_required = "readback" if changed else "execution"

    # Never fabricate assistant prose or keep a conditional final message when verification failed.
    clean_reply = str(reply or "").strip()
    if ek == "final" and status != "completed":
        final_reply = ""
    elif unknown and ek not in ("finish", "clarify", "propose"):
        prefix = "已停止。存在未确认的写入，请先核对现场，勿重复提交。"
        final_reply = prefix + clean_reply if clean_reply and not clean_reply.startswith(prefix) else (clean_reply or prefix)
    else:
        final_reply = clean_reply

    host_summary = _build_host_summary(
        writes,
        blocking_failures,
        host_receipts or [],
        recovered_failures=recovered_failures,
        warnings=exploratory_read_failures,
    )
    if ok:
        reason = ""
    elif error_reason:
        reason = str(error_reason)[:220]
    elif blocking_failures:
        reason = str(blocking_failures[-1].get("summary") or blocking_failures[-1].get("target") or "操作未通过。")[:220]
    elif outcome == "completed" and not changed:
        reason = "没有已验证的写入回执，无法确认修改。"
    elif has_stale_evidence:
        reason = str(stale_items[-1].get("reason") or "部分验证或导出证据已因后续改动过期。")[:220]
    elif goal_coverage == "incomplete":
        reason = str(unsatisfied_goals[0].get("reason") if unsatisfied_goals else "部分已登记目标尚未完成。")[:220]
    else:
        reason = final_reply[:220]

    return dict(
        status=status,
        conversationStatus=status,
        mutationStatus=mutation_status,
        goalCoverage=goal_coverage,
        operationVerified=operation_verified,
        allGoalsVerified=all_goals_verified,
        verifiedCount=verified_count,
        verifiedTargets=verified_targets,
        undoable=undoable,
        ok=ok,
        reply=final_reply,
        receiptStatus=receipt_status,
        gatePassed=gate_passed,
        gateRequired=gate_required,
        reason=reason,
        hostSummary=host_summary,
        changed=changed,
        blockingFailures=blocking_failures,
        warnings=exploratory_read_failures,
        unsatisfiedGoals=unsatisfied_goals,
        staleEvidenceItems=stale_items,
    )


def finish(
    agent,
    ctx,
    state,
    reply,
    events,
    metrics,
    user_msg,
    *,
    exit_kind="",
    outcome="",
    goals=None,
    verified_writes=None,
    prior_verified_writes=None,
    verified_goal_ids=None,
    goal_evidence=None,
    stale_evidence_items=None,
    unresolved_failures=None,
    recovered_failures=None,
    error_reason="",
    pending_approval=None,
    model_authored=None,
    budget_report=None,
):
    rid, sid, pid = ctx["runId"], ctx["sessionId"], ctx["projectId"]
    writes, unknown, partial = brief(agent.journal, rid)
    if verified_writes is None:
        verified_writes = []
        for op in writes:
            item = json.loads(op.get("result") or "{}")
            if item.get("mutated"):
                verified_writes.append(
                    dict(
                        id=op["id"],
                        tool=op["tool"],
                        target=str(item.get("target") or item.get("path") or ""),
                        effect=str(item.get("effect") or ""),
                        undoToken=item.get("undoToken"),
                    )
                )
    host_receipts = list(ctx.get("hostReceipts") or [])
    effective_ek = exit_kind or ctx.get("exitKind", "")
    recovered_list = list(recovered_failures or [])
    has_verified_reads = any(
        isinstance(ev, dict) and ev.get("ok") is True and ev.get("verified") is True and ev.get("effect") == "read"
        for ev in (events or [])
    )
    summary = summarize_turn(
        exit_kind=effective_ek,
        reply=reply,
        outcome=outcome,
        verified_writes=verified_writes,
        prior_verified_writes=prior_verified_writes,
        verified_goal_ids=verified_goal_ids,
        goal_evidence=goal_evidence,
        stale_evidence_items=stale_evidence_items,
        project_id=pid,
        unresolved_failures=unresolved_failures,
        recovered_failures=recovered_list,
        goals=goals,
        unknown=unknown,
        has_partial_op=partial,
        worker=bool(ctx.get("worker")),
        error_reason=error_reason,
        prior_state=state,
        host_receipts=host_receipts,
        has_verified_reads=has_verified_reads,
    )
    status = summary["status"]
    changed = summary["changed"]
    undoable = summary["undoable"]
    ok = summary["ok"]
    host_summary = summary["hostSummary"]
    failures_list = list(summary.get("blockingFailures") or [])
    warnings_list = list(summary.get("warnings") or [])
    unsatisfied_goals_list = list(summary.get("unsatisfiedGoals") or [])
    stale_items_list = list(summary.get("staleEvidenceItems") or [])
    approval_payload = pending_approval if isinstance(pending_approval, dict) else None

    if model_authored is None:
        if effective_ek in ("finish", "clarify", "propose", "final"):
            is_model_authored = True
        elif effective_ek in ("error", "timeout", "budget", "cancelled", "awaiting_approval", "partial"):
            is_model_authored = False
        else:
            is_model_authored = status in ("completed", "answered", "waiting_user")
    else:
        is_model_authored = bool(model_authored)

    system_error_text = ""
    if not ok:
        system_error_text = str(error_reason or summary["reason"] or summary["reply"] or "")
    elif not is_model_authored:
        system_error_text = str(error_reason or summary["reply"] or "")

    final_reply = summary["reply"] if is_model_authored else ""

    model_claims_done = bool(
        is_model_authored
        and effective_ek in ("finish", "final")
        and outcome not in ("cannot_complete", "declined")
    )
    reply_conflicts_host = bool(model_claims_done and status in ("partial", "blocked", "unknown"))
    unfinished_items = [
        {
            "tool": str(f.get("tool") or ""),
            "target": str(f.get("target") or ""),
            "errorCode": str(f.get("errorCode") or ""),
            "reason": str(f.get("summary") or f.get("reason") or "")[:180],
        }
        for f in failures_list
    ]
    seen_unfinished_keys = {
        (it["errorCode"], it["target"], it["tool"]) for it in unfinished_items
    }
    for ug in unsatisfied_goals_list:
        u_entry = {
            "goalId": str(ug.get("goalId") or ""),
            "tool": str(ug.get("tool") or ""),
            "target": str(ug.get("target") or ""),
            "effect": str(ug.get("effect") or ""),
            "errorCode": str(ug.get("errorCode") or "GOAL_UNSATISFIED"),
            "reason": str(ug.get("reason") or "")[:180],
        }
        for extra_k in (
            "requiredEffect",
            "observedEffect",
            "observedTool",
            "previewFidelity",
            "engineTriggered",
            "canReviseGoal",
        ):
            if extra_k in ug:
                u_entry[extra_k] = ug[extra_k]
        ukey = (u_entry["errorCode"], u_entry["target"], u_entry["tool"])
        if ukey not in seen_unfinished_keys:
            seen_unfinished_keys.add(ukey)
            unfinished_items.append(u_entry)
    for st in stale_items_list:
        s_entry = {
            "tool": str(st.get("tool") or ""),
            "target": str(st.get("target") or ""),
            "errorCode": str(st.get("errorCode") or "STALE_EVIDENCE"),
            "reason": str(st.get("reason") or "")[:180],
        }
        skey = (s_entry["errorCode"], s_entry["target"], s_entry["tool"])
        # Avoid duplicating when an unsatisfied goal already flagged STALE_EVIDENCE for the same target/tool
        if skey not in seen_unfinished_keys and not any(
            it.get("errorCode") == "STALE_EVIDENCE" and (not s_entry["target"] or it.get("target") == s_entry["target"])
            for it in unfinished_items
        ):
            seen_unfinished_keys.add(skey)
            unfinished_items.append(s_entry)
    host_verification = {
        "status": status,
        "initialStatus": status,
        "ok": ok,
        "verifiedWritesCount": len(writes),
        "blockingFailuresCount": len(failures_list),
        "unsatisfiedGoalsCount": len(unsatisfied_goals_list),
        "staleEvidenceCount": len(stale_items_list),
        "unfinishedItems": unfinished_items,
        "conflictWithModelReply": reply_conflicts_host,
        "undoable": undoable,
        "initialUndoable": undoable,
        "currentUndoable": undoable,
        "undone": False,
    }
    if reply_conflicts_host:
        conflict_note = "宿主核验发现未完成或失败项（与模型答复不一致），请以宿主核验状态为准并按需撤销。"
        host_summary = f"{conflict_note} {host_summary}".strip() if host_summary else conflict_note

    receipt = dict(
        operationId=ctx["operationId"],
        turnId=rid,
        projectId=pid,
        sessionId=sid,
        status=summary["receiptStatus"],
        mutated=changed,
        mutationStatus=summary["mutationStatus"],
        goalCoverage=summary["goalCoverage"],
        operationVerified=summary["operationVerified"],
        allGoalsVerified=summary["allGoalsVerified"],
        verifiedCount=summary["verifiedCount"],
        verifiedTargets=summary["verifiedTargets"],
        conversationStatus=summary["conversationStatus"],
        undoable=undoable,
        undoKind="runtime" if undoable else "none",
        undoToken=rid if undoable else None,
        checkpointId=None,
        pendingOperationId=approval_payload.get("id") if approval_payload else None,
        pendingApproval=approval_payload,
        hostSummary=host_summary,
        hostVerification=host_verification,
        recoveredFailureCount=len(recovered_list),
        recoveredFailures=recovered_list,
        reason=summary["reason"],
        createdAt=datetime.now(timezone.utc).isoformat(),
    )
    undoable_writes = [
        w
        for w in verified_writes
        if w.get("undoToken") and w.get("id") and not ctx.get("worker") and not unknown
    ]
    undo_recoveries = [
        {
            "kind": "undo",
            "operationId": str(w.get("id")),
            "tool": w.get("tool"),
            "target": w.get("target"),
            "effect": w.get("effect"),
            "undoToken": rid,
            "undoable": True,
            "undone": False,
        }
        for w in undoable_writes
    ]
    if undo_recoveries:
        receipt["recoveries"] = list(undo_recoveries)

    targets = sorted({op["tool"].split(".")[0] for op in writes})
    provider_images = list(ctx.get("providerReceivedImages") or ())
    raw_vs = ctx.get("visualState") if isinstance(ctx.get("visualState"), dict) else {}
    visual_state = {
        "imageCaptured": bool(raw_vs.get("imageCaptured", False)),
        "imagePrepared": bool(raw_vs.get("imagePrepared", False)),
        "imageSubmitted": bool(raw_vs.get("imageSubmitted", False)),
        "imageResponseReceived": bool(raw_vs.get("imageResponseReceived", False)),
        "visualReviewed": bool(raw_vs.get("visualReviewed", False)),
        "resultVisible": ctx.get("canvasVisible", raw_vs.get("resultVisible", None)),
    }
    if raw_vs.get("reviewStatus") is not None:
        visual_state["reviewStatus"] = raw_vs["reviewStatus"]
    if isinstance(raw_vs.get("visualAssessment"), dict):
        visual_state["visualAssessment"] = dict(raw_vs["visualAssessment"])
    if warnings_list:
        receipt["warnings"] = warnings_list
    if isinstance(budget_report, dict) and budget_report:
        receipt["budgetReport"] = dict(budget_report)
    vis_cmp_receipt = ctx.get("visualComparison") if isinstance(ctx.get("visualComparison"), dict) else None
    if vis_cmp_receipt is None and isinstance(ctx.get("lastVisualComparison"), dict):
        raw_cmp = ctx["lastVisualComparison"]
        try:
            from . import evidence as _ev

            if hasattr(_ev, "build_visual_comparison_receipt"):
                vis_cmp_receipt = _ev.build_visual_comparison_receipt(
                    ctx,
                    before_id=str(raw_cmp.get("beforeEvidenceId") or ""),
                    after_id=str(raw_cmp.get("afterEvidenceId") or ""),
                    operation_id=str(ctx["operationId"]),
                    compare_result=raw_cmp,
                    before_image_url=raw_cmp.get("beforeImageUrl"),
                    after_image_url=raw_cmp.get("afterImageUrl"),
                    diff_score=raw_cmp.get("diffScore"),
                )
        except Exception:
            vis_cmp_receipt = None
        if vis_cmp_receipt is None:
            before_id = str(raw_cmp.get("beforeEvidenceId") or "")
            after_id = str(raw_cmp.get("afterEvidenceId") or "")
            before_url = raw_cmp.get("beforeImageUrl") or None
            after_url = raw_cmp.get("afterImageUrl") or None
            vis_cmp_receipt = {
                "comparable": bool(raw_cmp.get("comparable") is True),
                "validAsVisualProof": bool(raw_cmp.get("validAsVisualProof") is True),
                "comparabilityReason": str(raw_cmp.get("comparabilityReason") or ""),
                "comparabilityReasons": list(raw_cmp.get("comparabilityReasons") or ()),
                "beforeEvidenceId": before_id,
                "afterEvidenceId": after_id,
                "beforeImageUrl": before_url,
                "afterImageUrl": after_url,
                "operationId": str(ctx["operationId"]),
                "diffScore": raw_cmp.get("diffScore"),
            }
    if isinstance(vis_cmp_receipt, dict):
        receipt["visualComparison"] = dict(vis_cmp_receipt)
        if vis_cmp_receipt.get("beforeImageUrl"):
            receipt["beforeImageUrl"] = vis_cmp_receipt["beforeImageUrl"]
        if vis_cmp_receipt.get("afterImageUrl"):
            receipt["afterImageUrl"] = vis_cmp_receipt["afterImageUrl"]
    gate = dict(
        passed=summary["gatePassed"],
        required=summary["gateRequired"],
        deliveryTargets=targets,
        visualReviewed=visual_state["visualReviewed"],
        visualState=visual_state,
        verifiedOperations=[op["id"] for op in writes if op["state"] == "verified"],
        unresolvedFailures=[f.get("target") or f.get("tool") for f in failures_list],
        warnings=[w.get("target") or w.get("tool") for w in warnings_list],
        recoveredFailureCount=len(recovered_list),
        recoveredFailures=recovered_list,
        goalCoverage=summary["goalCoverage"],
        operationVerified=summary["operationVerified"],
        allGoalsVerified=summary["allGoalsVerified"],
    )
    data = dict(
        runId=rid,
        status=status,
        conversationStatus=summary["conversationStatus"],
        mutationStatus=summary["mutationStatus"],
        goalCoverage=summary["goalCoverage"],
        operationVerified=summary["operationVerified"],
        allGoalsVerified=summary["allGoalsVerified"],
        verifiedCount=summary["verifiedCount"],
        verifiedTargets=summary["verifiedTargets"],
        undoable=undoable,
        gate=gate,
        visualState=visual_state,
        route={"lane": "agent_runtime", "domain": "agent_runtime"},
        changesRecorded=changed,
        mutated=changed,
        mutationConfirmed=changed,
        metrics=metrics,
        operationReceipt=receipt,
        hostVerification=host_verification,
        hostReceipt={"summary": host_summary, "items": host_receipts} if (host_receipts or host_summary) else None,
        pendingApproval=approval_payload,
        **({"providerReceivedImages": provider_images} if provider_images else {}),
        **({"visualInputUnsupported": True} if ctx.get("visualInputUnsupported") else {}),
        **({"visualStatus": ctx["visualUnsupportedCode"]} if ctx.get("visualUnsupportedCode") else {}),
        **({"budgetReport": dict(budget_report)} if isinstance(budget_report, dict) and budget_report else {}),
        **({"error": system_error_text} if (not ok and system_error_text) else {}),
    )
    artifact = {}
    saved = ctx.get("modelDraft")
    saved_link = ctx.get("savedDraft") or {}
    placed = ctx.get("placedModel")
    if saved:
        preview_bound = bool(ctx.get("previewBound", False))
        canvas_visible = ctx.get("canvasVisible", None)
        placed_in_studio = bool(ctx.get("placedInStudio", False) or placed)
        bind_error = ctx.get("bindError") or (
            None if (preview_bound or status == "completed") else (error_reason or summary["reason"] or None)
        )
        is_saved_unbound = (not preview_bound) and (status != "completed" or bool(bind_error))
        deliv_status = "saved_unbound" if is_saved_unbound else "ready"
        artifact["deliverable"] = dict(
            turnId=rid,
            sessionId=sid,
            type="model_3d",
            name=saved["name"],
            status=deliv_status,
            previewType="interactive_3d",
            targetPanel="modeling_editor",
            draftSaved=True,
            previewBound=preview_bound,
            canvasVisible=canvas_visible,
            placedInStudio=placed_in_studio,
            bindError=bind_error,
            recoveryAvailable=True,
            partCount=len(saved.get("parts") or []),
            draftId=saved["draftId"],
            draftVersionId=saved["versionId"],
            projectId=pid,
            taskId=ctx.get("taskId") or saved_link.get("taskId") or "",
            operationId=ctx["operationId"],
            autoOpen=(deliv_status == "ready"),
            **({"modelId": placed.get("modelId"), "placement": placed.get("placement")} if placed else {}),
        )
        receipt.update(
            draftSaved=True,
            draftId=saved["draftId"],
            draftVersionId=saved["versionId"],
            previewBound=preview_bound,
            canvasVisible=canvas_visible,
            placedInStudio=placed_in_studio,
            bindError=bind_error,
            recoveryAvailable=True,
            deliverable=artifact["deliverable"],
            **({"modelId": placed.get("modelId"), "placement": placed.get("placement")} if placed else {}),
        )
        if is_saved_unbound:
            recoveries = [
                {
                    "kind": "open_draft",
                    "target": saved["draftId"],
                    "draftId": saved["draftId"],
                    "draftVersionId": saved["versionId"],
                    "label": "重新打开已保存草稿",
                },
                *undo_recoveries,
            ]
            receipt["recoveries"] = recoveries
            if undoable_writes:
                receipt["undoable"] = True
                receipt["undoKind"] = "runtime"
                receipt["undoToken"] = rid
                receipt["mixedRecovery"] = True
                receipt["partialUndo"] = len(undoable_writes) < len(verified_writes)
                data["undoable"] = True
                undoable = True
            else:
                receipt["undoable"] = False
                receipt["undoKind"] = "none"
                receipt["undoToken"] = None
            unbound_note = "草稿已保存，画布连接失败"
            if bind_error and unbound_note not in str(bind_error):
                unbound_summary = f"{unbound_note}（{str(bind_error)[:140]}）"
            else:
                unbound_summary = unbound_note
            receipt["hostSummary"] = (
                f"{unbound_summary} {host_summary}".strip() if host_summary else unbound_summary
            )
            data["hostReceipt"] = {"summary": receipt["hostSummary"], "items": host_receipts}
    elif placed:
        artifact["deliverable"] = dict(
            turnId=rid,
            sessionId=sid,
            type="model_3d",
            name=placed["name"],
            status="ready",
            previewType="interactive_3d",
            targetPanel="modeling_editor",
            draftSaved=True,
            previewBound=bool(ctx.get("previewBound", False)),
            canvasVisible=ctx.get("canvasVisible", None),
            placedInStudio=True,
            bindError=None,
            recoveryAvailable=True,
            partCount=int(placed.get("partCount") or 0),
            draftId=placed["draftId"],
            draftVersionId=placed["draftVersionId"],
            modelId=placed.get("modelId"),
            placement=placed.get("placement"),
            projectId=pid,
            taskId=ctx.get("taskId") or "",
            operationId=ctx["operationId"],
            autoOpen=False,
        )
        receipt.update(
            draftSaved=True,
            draftId=placed["draftId"],
            draftVersionId=placed["draftVersionId"],
            placedInStudio=True,
            modelId=placed.get("modelId"),
            placement=placed.get("placement"),
            deliverable=artifact["deliverable"],
        )
    msg_meta = {
        "metrics": metrics,
        "workflow": data,
        "operationReceipt": receipt,
        "runId": rid,
        "runtimeRefs": ctx.get("refs", {}),
        **({"pendingApproval": approval_payload} if approval_payload else {}),
        **({"systemError": system_error_text} if (not is_model_authored and system_error_text) else {}),
        **artifact,
    }
    if is_model_authored:
        assistant_msg = agent.db.add_message(
            sid,
            "assistant",
            final_reply,
            tool_events=events,
            meta=msg_meta,
        )
        system_msg = None
    else:
        assistant_msg = None
        system_msg = agent.db.add_message(
            sid,
            "system",
            system_error_text,
            tool_events=events,
            meta=msg_meta,
        )
    result = dict(
        runId=rid,
        status=status,
        conversationStatus=summary["conversationStatus"],
        mutationStatus=summary["mutationStatus"],
        goalCoverage=summary["goalCoverage"],
        operationVerified=summary["operationVerified"],
        allGoalsVerified=summary["allGoalsVerified"],
        verifiedCount=summary["verifiedCount"],
        verifiedTargets=summary["verifiedTargets"],
        undoable=undoable,
        receipts=[receipt],
        ok=ok,
        reply=final_reply,
        userMessage=user_msg,
        assistantMessage=assistant_msg,
        systemMessage=system_msg,
        workflow=data,
        snapshot=None,
        operationReceipt=receipt,
        mutated=changed,
        pendingApproval=approval_payload,
        **artifact,
    )
    if not ok:
        result["error"] = system_error_text
    agent.journal.finish(rid, status, result)
    try:
        agent.usage_ledger.record_turn(metrics, session_id=sid, tool_calls=len(events))
        diag_msg = assistant_msg or system_msg or {}
        record_turn_diagnostic(
            session_id=sid,
            project_id=pid,
            message_id=str(diag_msg.get("id") or ""),
            user_text=str((user_msg or {}).get("content") or ""),
            provider=str(metrics.get("provider") or ctx.get("provider") or ""),
            model=str(metrics.get("model") or ctx.get("model") or ""),
            mode=str(ctx.get("mode") or ""),
            lane="agent_runtime",
            status="ok" if ok else status,
            metrics=metrics,
            tool_events=events,
            gate=gate,
            reply_text=final_reply,
            error=result.get("error", ""),
        )
    except Exception:
        import logging

        logging.getLogger(__name__).exception("Runtime diagnostics unavailable")
    return result
