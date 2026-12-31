"""Only confirmed host operations establish a mutation, never model or CLI text."""

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import zipfile
from ..diagnostics import record_turn_diagnostic
from .contracts import INACTIVE_GOAL_STATUSES, effect_matches, normalize_target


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
_READ_OR_STAGE_ONLY_TOOLS = frozenset(
    {
        "project.read",
        "project.read_range",
        "project.read_many",
        "project.list",
        "project.search",
        "project.stage",
        "project.stage_info",
        "project.stage_read",
        "project.stage_inspect",
        "project.stage_status",
        "project.stage_diff",
        "project.discard_stage",
        "project.stage_abort",
        "project.stage_discard",
        "project.stage_rollback",
    }
)
_PLAYTEST_RUNTIME_TOOLS = frozenset({"web.verify", "playtest.control", "playtest.output"})
_NON_PLAYTEST_LEVELS = frozenset({"none", "static", "static_export", "render_verified"})
_WRITE_GOAL_EFFECTS = frozenset(
    {"create", "modify", "patch", "edit", "update", "write", "delete", "remove", "undo"}
)
_PLAYTEST_GOAL_EFFECTS = frozenset({"verify", "check", "play", "run", "trigger"})


def _is_stage_or_read_only_evidence(ev: dict) -> bool:
    ev_tool = str(ev.get("tool") or "").strip().lower()
    if ev_tool in _READ_OR_STAGE_ONLY_TOOLS:
        return True
    if str(ev.get("effect") or "").strip().lower() == "read" and ev_tool not in _PLAYTEST_RUNTIME_TOOLS:
        return True
    if ev.get("staged") is True and str(ev.get("status") or "").strip().lower() != "committed":
        return True
    return False


def _stage_op_to_effect(raw_op: str) -> str:
    op = str(raw_op or "").strip().lower()
    if op == "create":
        return "create"
    if op in ("delete", "remove"):
        return "delete"
    if op in ("replace", "patch", "modify", "edit", "update"):
        return "modify"
    return "modify"


def _extract_commit_stage_paths(ev: dict) -> tuple[set[str], dict[str, str]]:
    """Return strictly committed file paths (and optional per-path effect) for project.commit_stage."""
    ev_status = str(ev.get("status") or "").strip().lower()
    if ev_status and ev_status not in ("committed", "verified"):
        return set(), {}
    if ev.get("verified") is False or ev.get("mutated") is not True:
        return set(), {}

    path_effects: dict[str, str] = {}
    raw_changes = ev.get("changes")
    if isinstance(raw_changes, list):
        for ch in raw_changes:
            if not isinstance(ch, dict):
                continue
            ch_status = str(ch.get("status") or "").strip().lower()
            if (ch.get("committed") is False or ch.get("verified") is False or ch.get("ok") is False
                    or ch_status and ch_status not in ("committed", "verified", "completed")):
                continue
            np = normalize_target(ch.get("path") or "")
            if np:
                path_effects[np] = _stage_op_to_effect(ch.get("op") or "")

    # A declared target or an alias alone does not prove a committed child.
    # If several evidence lists exist, a rejected/absent file cannot be
    # reintroduced by a broader list (e.g. changedPaths during rollback).
    sets = [set(path_effects)] if isinstance(raw_changes, list) else []
    for key in ("committedPaths", "changedPaths"):
        vals = ev.get(key)
        if isinstance(vals, list):
            sets.append({normalize_target(p) for p in vals if isinstance(p, str) and normalize_target(p)})
    paths = set.intersection(*sets) if sets else set()
    return paths, {p: eff for p, eff in path_effects.items() if p in paths}


def _ev_target_set(ev: dict) -> set[str]:
    if str(ev.get("tool") or "").strip().lower() == "project.commit_stage":
        paths, _ = _extract_commit_stage_paths(ev)
        return paths
    ts: set[str] = set()
    t0 = normalize_target(ev.get("target", ""))
    if t0:
        ts.add(t0)
    for alias in (ev.get("targetAliases") or []):
        na = normalize_target(alias)
        if na:
            ts.add(na)
    return ts


def _is_code_write_verified_record(ev: dict) -> bool:
    if not isinstance(ev, dict):
        return False
    if ev.get("verified") is False or ev.get("ok") is False or ev.get("stale") is True:
        return False
    if str(ev.get("errorCode") or "").strip().upper() == "PROBE_FAILED":
        return False
    if _is_stage_or_read_only_evidence(ev):
        return False
    ev_tool = str(ev.get("tool") or "").strip().lower()
    if ev_tool in _PLAYTEST_RUNTIME_TOOLS or ev_tool in ("web.build", "web.export", "mini.export", "effect.preview"):
        return False
    if ev_tool == "project.commit_stage":
        paths, _ = _extract_commit_stage_paths(ev)
        return bool(paths)
    return bool(ev.get("mutated", True))


def _is_playtest_verified_record(ev: dict) -> bool:
    if not isinstance(ev, dict):
        return False
    if ev.get("verified") is not True or ev.get("ok") is False or ev.get("stale") is True:
        return False
    if str(ev.get("errorCode") or "").strip().upper() == "PROBE_FAILED":
        return False
    ev_tool = str(ev.get("tool") or "").strip().lower()
    if ev_tool not in _PLAYTEST_RUNTIME_TOOLS:
        return False
    if str(ev.get("previewFidelity") or "").strip().lower() == "approximate_preview":
        return False
    if ev.get("engineTriggered") is False:
        return False
    v_level = str(ev.get("verifiedLevel") or "").strip().lower()
    if ev_tool == "web.verify":
        return v_level == "interaction_verified"
    if v_level in _NON_PLAYTEST_LEVELS:
        return False
    return True


def _infer_missing_kinds(error_code: str, effect: str) -> list[str]:
    code = str(error_code or "").strip().upper()
    eff = str(effect or "").strip().lower()
    if code == "PROBE_FAILED":
        return ["playtest"]
    if code in ("STALE_EVIDENCE", "STALE_VERIFICATION"):
        return ["playtest", "reverify"] if eff in _PLAYTEST_GOAL_EFFECTS else ["reverify"]
    if code == "READ_OR_STAGE_ONLY":
        return ["write", "readback"]
    if code == "UNVERIFIED_EVIDENCE":
        return ["readback"]
    if code == "GOAL_FAILED":
        return ["write", "readback"]
    if eff in _PLAYTEST_GOAL_EFFECTS:
        return ["playtest"]
    if eff == "build":
        return ["build_artifact"]
    if eff == "export":
        return ["export_artifact"]
    if eff in _WRITE_GOAL_EFFECTS:
        return ["write", "readback"]
    return ["readback"]


def build_missing_evidence_details(
    unsatisfied_goals: list[dict] | None = None,
    *,
    stale_evidence_items: list[dict] | None = None,
    blocking_failures: list[dict] | None = None,
) -> list[dict]:
    """Build structured, model-injectable missingEvidenceDetails from host goal/failure evidence."""
    details: list[dict] = []
    seen_keys: set[tuple[str, str, str]] = set()

    for ug in (unsatisfied_goals or ()):
        if not isinstance(ug, dict):
            continue
        gid = str(ug.get("goalId") or "").strip()
        target = normalize_target(ug.get("target") or "")
        effect = str(ug.get("effect") or "").strip().lower()
        code = str(ug.get("errorCode") or "GOAL_UNSATISFIED").strip()
        missing_kinds = list(ug.get("missingKinds") or _infer_missing_kinds(code, effect))
        obs_tool = str(ug.get("observedTool") or "").strip()
        obs_eff = str(ug.get("observedEffect") or "").strip()
        obs_level = str(ug.get("observedVerifiedLevel") or "").strip()
        observed_parts = []
        if obs_tool:
            observed_parts.append(obs_tool)
        if obs_level:
            observed_parts.append(obs_level)
        elif obs_eff:
            observed_parts.append(obs_eff)
        if code == "READ_OR_STAGE_ONLY":
            observed_str = f"{obs_tool or 'read/stage'} (未落盘提交)"
        elif code == "PROBE_FAILED":
            observed_str = f"{obs_tool or 'verify'} (PROBE_FAILED)"
        else:
            observed_str = " / ".join(observed_parts) if observed_parts else "none"
        key = (code, gid, target)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        details.append(
            {
                "goalId": gid,
                "target": target,
                "effect": effect,
                "errorCode": code,
                "missingKinds": missing_kinds,
                "required": f"{target or '(unbound)'} ({effect or 'unknown'})",
                "observed": observed_str,
                "canReviseGoal": bool(ug.get("canReviseGoal", False)),
                "reason": str(ug.get("reason") or "")[:220],
            }
        )

    for fail in (blocking_failures or ()):
        if not isinstance(fail, dict):
            continue
        code = str(fail.get("errorCode") or "").strip().upper()
        if code not in ("PROBE_FAILED", "EVIDENCE_MISMATCH"):
            continue
        gid = str(fail.get("goalId") or "").strip()
        target = normalize_target(fail.get("target") or "")
        effect = str(fail.get("effect") or "").strip().lower()
        key = (code, gid, target)
        if key in seen_keys or any(d["errorCode"] == code and d["target"] == target for d in details):
            continue
        seen_keys.add(key)
        details.append(
            {
                "goalId": gid,
                "target": target,
                "effect": effect,
                "errorCode": code,
                "missingKinds": _infer_missing_kinds(code, effect),
                "required": f"{target or fail.get('tool') or '(runtime)'} ({effect or 'verify'})",
                "observed": f"{fail.get('tool') or 'verify'} ({code})",
                "canReviseGoal": code == "EVIDENCE_MISMATCH",
                "reason": str(fail.get("summary") or fail.get("reason") or "")[:220],
            }
        )

    for st in (stale_evidence_items or ()):
        if not isinstance(st, dict):
            continue
        code = str(st.get("errorCode") or "STALE_EVIDENCE").strip()
        target = normalize_target(st.get("target") or "")
        effect = str(st.get("effect") or "").strip().lower()
        key = (code, "", target)
        if key in seen_keys or any(
            d["errorCode"] in ("STALE_EVIDENCE", "STALE_VERIFICATION") and (not target or d["target"] == target)
            for d in details
        ):
            continue
        seen_keys.add(key)
        details.append(
            {
                "goalId": "",
                "target": target,
                "effect": effect,
                "errorCode": code,
                "missingKinds": _infer_missing_kinds(code, effect),
                "required": f"{target or '(artifact)'} (fresh verification)",
                "observed": "stale",
                "canReviseGoal": False,
                "reason": str(st.get("reason") or "")[:220],
            }
        )

    return details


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


def confirmed_effect(tool, effect, data):
    """A creation-capable tool may have updated a specific existing asset."""
    if (tool in ("sprite.render_spec", "sprite.process_sheet", "sprite.build_map_assets", "sfx.generate")
            and effect == "create" and isinstance(data, dict)
            and data.get("iteratedInPlace") is True and data.get("assetId")
            and data.get("previousVersionId") and data.get("versionId")
            and data["previousVersionId"] != data["versionId"]):
        return "modify"
    return effect


def evaluate_goals(
    goals: list[dict] | None,
    *,
    goal_evidence: list[dict] | None = None,
    all_verified_writes: list[dict] | None = None,
    failed_write_targets: set[str] | None = None,
    unresolved_failures: list[dict] | None = None,
    project_id: str = "",
) -> tuple[str, list[dict]]:
    """Evaluate declared active goals strictly against host-verified, non-stale, scoped evidence.

    Goals explicitly marked status in ("superseded", "cancelled") are excluded from blocking
    while remaining preserved in the task history. Never auto-clears active goals.
    """
    raw_goals_list = list(goals or [])
    if not raw_goals_list:
        return "unlisted", []
    goals_list = [
        g
        for g in raw_goals_list
        if isinstance(g, dict)
        and str(g.get("status") or "pending").strip().lower() not in INACTIVE_GOAL_STATUSES
    ]
    if not goals_list:
        return "unlisted", []
    failed_targets = set(failed_write_targets or ())
    probe_failed_targets: set[str] = set()
    probe_failed_goal_ids: set[str] = set()
    for fail in (unresolved_failures or ()):
        if not isinstance(fail, dict):
            continue
        if str(fail.get("errorCode") or "").strip().upper() == "PROBE_FAILED":
            ft = normalize_target(fail.get("target") or "")
            fg = str(fail.get("goalId") or "").strip()
            if ft:
                probe_failed_targets.add(ft)
            if fg:
                probe_failed_goal_ids.add(fg)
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
        rec = {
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
        for extra_k in ("verifiedAt", "status", "staged", "committedPaths", "changedPaths", "changes", "errorCode", "ok"):
            if extra_k in w:
                rec[extra_k] = w[extra_k]
        records.append(rec)

    claimed_deferred_call_ids: set[str] = set()

    def _substantively_proves(g_id: str, g_target: str, g_effect: str, ev: dict, goal_meta: dict | None = None) -> tuple[bool, str]:
        g_meta = goal_meta if isinstance(goal_meta, dict) else {}
        if str(ev.get("errorCode") or "").strip().upper() == "PROBE_FAILED":
            return False, "probe_failed"
        if ev.get("ok") is False:
            return False, "unverified"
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
        )
        if requires_engine and (
            ev_tool == "effect.preview"
            or str(ev.get("previewFidelity") or "").strip().lower() == "approximate_preview"
            or ev.get("engineTriggered") is False
        ):
            return False, "offline_preview_only"

        ev_gid = str(ev.get("goalId") or "").strip()
        if g_meta.get("replaces"):
            # A replacement on the same file cannot reuse the preceding operation.
            if ev_gid and ev_gid == g_meta["replaces"]:
                return False, "goal_id_mismatch"
            if g_meta.get("revisedAt") and ev.get("verifiedAt"):
                try:
                    if datetime.fromisoformat(ev["verifiedAt"]) < datetime.fromisoformat(g_meta["revisedAt"]):
                        return False, "stale"
                except (TypeError, ValueError):
                    return False, "unverified"
        ev_targets = _ev_target_set(ev)
        ev_eff = str(ev.get("effect") or "")
        if g_effect in _WRITE_GOAL_EFFECTS and _is_stage_or_read_only_evidence(ev):
            return False, "read_or_stage_only"
        if ev_tool == "project.commit_stage":
            committed_paths, path_eff_map = _extract_commit_stage_paths(ev)
            ev_targets = committed_paths
            if g_target in path_eff_map:
                ev_eff = path_eff_map[g_target]
        if not effect_matches(g_effect, ev_eff):
            return False, "effect_mismatch"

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
            allowed_check_tools = (
                ("web.verify", "playtest.control", "playtest.output", "script.check", "sprite.qa", "sfx.qa")
                if g_effect == "check"
                else ("web.verify", "playtest.control", "playtest.output", "script.check")
            )
            if ev_tool and ev_tool not in allowed_check_tools:
                return False, "wrong_tool"
            if ev_tool in ("sprite.qa", "sfx.qa"):
                if g_target not in ev_targets:
                    return False, "target_mismatch"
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
        elif g_effect in _WRITE_GOAL_EFFECTS:
            if ev.get("mutated") is not True:
                return False, "not_mutated"
            if ev_tool.startswith("project.") and g_target not in ev_targets:
                return False, "target_mismatch"
            if _is_abstract_target(g_target):
                if not ((g_id and ev_gid == g_id) or g_target in ev_targets):
                    return False, "target_mismatch"
            elif g_target not in ev_targets:
                # Deferred binding ONLY for server-minted create assets explicitly linked by goalId.
                ev_cid = str(ev.get("callId") or ev.get("id") or "").strip()
                can_defer_bind = (
                    g_effect == "create"
                    and str(ev.get("effect") or "").strip().lower() == "create"
                    and ev_tool in (
                        "mesh.generate",
                        "model.create",
                        "effect.create",
                        "sprite.render_spec",
                        "sprite.process_sheet",
                        "sprite.build_map_assets",
                        "sfx.generate",
                    )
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
        g_id = str(g.get("goalId") or g.get("id") or "").strip()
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
                    "missingKinds": _infer_missing_kinds("GOAL_UNSATISFIED", g_effect),
                    "reason": f"目标 {g_id or '(未命名)'} 缺少有效目标对象。",
                }
            )
            continue
        if (g_target in probe_failed_targets) or (g_id and g_id in probe_failed_goal_ids):
            unsatisfied.append(
                {
                    "goalId": g_id,
                    "tool": "",
                    "target": g_target,
                    "effect": g_effect,
                    "errorCode": "PROBE_FAILED",
                    "missingKinds": ["playtest"],
                    "reason": f"目标 {g_target}（{g_effect}）运行时试玩探测失败（PROBE_FAILED）。",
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
                    "missingKinds": _infer_missing_kinds("GOAL_FAILED", g_effect),
                    "reason": f"目标 {g_target}（{g_effect}）存在未解决写入失败。",
                }
            )
            continue
        matched_fresh = False
        saw_stale = False
        saw_probe_failed = False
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
            elif reason in (
                "probe_failed",
                "read_or_stage_only",
                "not_interaction_verified",
                "offline_preview_only",
                "effect_mismatch",
                "unverified",
            ):
                ev_targets = _ev_target_set(ev)
                if str(ev.get("tool") or "").strip().lower() in _READ_OR_STAGE_ONLY_TOOLS and not ev_targets:
                    raw_t = normalize_target(ev.get("target") or "")
                    if raw_t:
                        ev_targets = {raw_t}
                ev_pid = str(ev.get("projectId") or "").strip()
                same_scope = not exp_pid or not ev_pid or ev_pid == exp_pid
                if same_scope and (g_target in ev_targets or (g_id and ev_gid == g_id)):
                    obs_eff = str(ev.get("effect") or "")
                    obs_tool = str(ev.get("tool") or "")
                    obs_level = str(ev.get("verifiedLevel") or "")
                    if reason == "probe_failed":
                        saw_probe_failed = True
                        mismatch_info = {
                            "goalId": g_id,
                            "tool": "",
                            "target": g_target,
                            "effect": g_effect,
                            "errorCode": "PROBE_FAILED",
                            "observedEffect": obs_eff,
                            "observedTool": obs_tool,
                            "missingKinds": ["playtest"],
                            "reason": f"目标 {g_target}（{g_effect}）运行时试玩探测失败（PROBE_FAILED）。",
                        }
                    elif reason == "read_or_stage_only" and not saw_probe_failed:
                        mismatch_info = {
                            "goalId": g_id,
                            "tool": "",
                            "target": g_target,
                            "effect": g_effect,
                            "errorCode": "READ_OR_STAGE_ONLY",
                            "requiredEffect": g_effect,
                            "observedEffect": obs_eff,
                            "observedTool": obs_tool,
                            "missingKinds": ["write", "readback"],
                            "canReviseGoal": False,
                            "reason": (
                                f"目标 {g_target} 要求真实落盘 {g_effect}，但仅有 {obs_tool or 'read/stage'} "
                                f"（只读或未提交暂存），不可视为已写入。"
                            ),
                        }
                    elif reason == "not_interaction_verified" and not saw_probe_failed:
                        mismatch_info = {
                            "goalId": g_id,
                            "tool": "",
                            "target": g_target,
                            "effect": g_effect,
                            "errorCode": "EVIDENCE_MISMATCH",
                            "requiredEffect": g_effect,
                            "observedEffect": obs_eff,
                            "observedTool": obs_tool,
                            "observedVerifiedLevel": obs_level,
                            "missingKinds": ["playtest"],
                            "canReviseGoal": False,
                            "reason": (
                                f"目标 {g_target} 要求交互试玩核验（interaction_verified），"
                                f"但 {obs_tool or 'web.verify'} 仅达到 {obs_level or 'none'}。"
                            ),
                        }
                    elif reason == "unverified" and not saw_probe_failed and mismatch_info is None:
                        mismatch_info = {
                            "goalId": g_id,
                            "tool": "",
                            "target": g_target,
                            "effect": g_effect,
                            "errorCode": "UNVERIFIED_EVIDENCE",
                            "requiredEffect": g_effect,
                            "observedEffect": obs_eff,
                            "observedTool": obs_tool,
                            "missingKinds": ["readback"],
                            "canReviseGoal": False,
                            "reason": f"目标 {g_target}（{g_effect}）存在未核验操作（缺少回读确认）。",
                        }
                    elif reason in ("offline_preview_only", "effect_mismatch") and not saw_probe_failed:
                        if mismatch_info is None or reason == "offline_preview_only":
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
                                "missingKinds": _infer_missing_kinds("EVIDENCE_MISMATCH", g_effect),
                                "canReviseGoal": True,
                                "reason": (
                                    f"目标 {g_target} 要求 {g_effect}，但仅有 {obs_tool or 'unknown'} "
                                    f"的 {obs_eff or 'unknown'} 证据{detail}；请补充真实运行/核验或修订目标。"
                                ),
                            }
        if not matched_fresh:
            if saw_probe_failed and mismatch_info is not None:
                unsatisfied.append(mismatch_info)
            elif saw_stale:
                unsatisfied.append(
                    {
                        "goalId": g_id,
                        "tool": "",
                        "target": g_target,
                        "effect": g_effect,
                        "errorCode": "STALE_EVIDENCE",
                        "missingKinds": _infer_missing_kinds("STALE_EVIDENCE", g_effect),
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
                        "missingKinds": _infer_missing_kinds("GOAL_UNSATISFIED", g_effect),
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


def _extract_verified_write_versions(w: dict, target: str) -> list[tuple[str, str]]:
    """Return `(base_version, after_version)` pairs for a verified mutated write on `target`."""
    if not _is_code_write_verified_record(w):
        return []
    if w.get("verified") is False:
        return []
    norm_t = normalize_target(target)
    if not norm_t:
        return []
    w_tool = str(w.get("tool") or "").strip().lower()
    if w_tool == "project.commit_stage":
        committed_paths, _ = _extract_commit_stage_paths(w)
        if norm_t not in committed_paths:
            return []
        out: list[tuple[str, str]] = []
        raw_changes = w.get("changes")
        if isinstance(raw_changes, list):
            for ch in raw_changes:
                if not isinstance(ch, dict):
                    continue
                if normalize_target(ch.get("path") or "") != norm_t:
                    continue
                ch_after = str(ch.get("version") or ch.get("afterVersion") or "").strip()
                ch_base = str(ch.get("beforeVersion") or ch.get("baseVersion") or "").strip()
                if ch_after:
                    out.append((ch_base, ch_after))
        return out
    if norm_t not in _ev_target_set(w):
        return []
    w_after = str(w.get("version") or w.get("versionId") or w.get("afterVersion") or "").strip()
    w_base = str(w.get("baseVersion") or w.get("beforeVersion") or "").strip()
    return [(w_base, w_after)] if w_after else []


def _is_stale_batch_query_after_verified_write(f: dict, writes: list[dict]) -> bool:
    """Return True strictly when a read-only historical batch diff query was superseded by a verified write in this turn.

    Never relaxes real write failures, conflicts, permission denials, missing evidence,
    PROBE_FAILED, EVIDENCE_MISMATCH, external version mismatches, or unverified writes.
    """
    if not isinstance(f, dict):
        return False
    if f.get("effect") != "read":
        return False
    code = str(f.get("errorCode") or "").strip().upper()
    if code != "STALE_BATCH_AFTER_LOCAL_WRITE":
        return False
    if f.get("staleBatchQuery") is False or f.get("needsReverify") is True:
        return False
    target = normalize_target(f.get("target") or "")
    if not target:
        return False
    f_expected = str(f.get("expectedBatchAfterVersion") or "").strip()
    f_current = str(f.get("currentVersion") or "").strip()
    for w in writes:
        for _w_base, w_after in _extract_verified_write_versions(w, target):
            if not w_after:
                continue
            if f_expected and w_after == f_expected:
                continue
            if f_current and w_after != f_current:
                continue
            return True
    return False


_CREATION_RECEIPT_LABELS = {
    "model.create": "创建本地草稿",
    "model.patch": "修改本地草稿",
    "scene.place_model": "将草稿放入 Studio",
    "scene.create": "在 Studio 创建物件",
    "scene.patch": "修改 Studio 物件",
}


def _build_host_summary(writes, failures, host_receipts, recovered_failures=None, warnings=None, stale_query_warnings=None):
    parts = []
    if writes:
        target_labels = []
        for w in writes:
            tgt = str(w.get("target") or "").strip()
            eff = str(w.get("effect") or "").strip()
            label = _CREATION_RECEIPT_LABELS.get(w.get("tool"))
            if label and (not tgt or tgt.startswith(("scene_", "draft_"))):
                target_labels.append(label)
            elif tgt and eff:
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
    if stale_query_warnings:
        stale_labels = []
        for sw in stale_query_warnings:
            tgt = str(sw.get("target") or sw.get("tool") or "").strip()
            if tgt:
                stale_labels.append(tgt)
        if stale_labels:
            parts.append(f"历史批次过期查询提醒 {len(stale_query_warnings)} 项：{'、'.join(stale_labels)}。")
    if recovered_failures:
        parts.append(f"已自动恢复 {len(recovered_failures)} 次失败尝试。")
    return " ".join(p for p in parts if p).strip()


def _unaccounted_file_references(text, writes, observations):
    """Postflight evidence check only. References never grant authority or create goals."""
    import re
    created = {w.get("target") for w in writes if w.get("tool") == "project.create"}
    if not created:
        return False
    # Only literal file identifiers. Do not infer whether a reference was input or output.
    refs = set(re.findall(r"(?<![A-Za-z0-9_./:-])[A-Za-z0-9_-][A-Za-z0-9_./-]{0,255}\.[A-Za-z][A-Za-z0-9]{0,11}(?![A-Za-z0-9_/])", text))
    if len(refs) < 2 or not refs.intersection(created):
        return False
    accounted = {w.get("target") for w in writes}
    for row in observations:
        if row.get("ok") and not row.get("stale"):
            accounted.add(row.get("path"))
            accounted.update((row.get("fileVersions") or {}).keys())
            accounted.update(i.get("path") for i in row.get("items") or () if isinstance(i, dict) and i.get("ok"))
    return bool(refs - accounted)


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
    reference_gap: bool = False,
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
        unresolved_failures=failures,
        project_id=project_id,
    )
    historical_goal_ids = [
        str(g.get("goalId") or g.get("id") or "").strip()
        for g in goals_list
        if isinstance(g, dict)
        and str(g.get("status") or "pending").strip().lower() in INACTIVE_GOAL_STATUSES
        and str(g.get("goalId") or g.get("id") or "").strip()
    ]

    ek = str(exit_kind or "").strip()

    def _is_optional_exploratory_read(f: dict) -> bool:
        if str(f.get("errorCode") or "").strip().upper() in ("PROBE_FAILED", "EVIDENCE_MISMATCH"):
            return False
        return (
            f.get("effect") == "read"
            and (
                f.get("optional") is True
                or f.get("exploratory") is True
                or f.get("superseded") is True
            )
        )

    global_clean_for_warnings = (
        changed
        and not unknown
        and not has_partial_op
        and not has_failed_write
        and goal_coverage in ("satisfied", "unlisted")
        and not stale_items
    )
    exploratory_read_failures = (
        [f for f in failures if _is_optional_exploratory_read(f)]
        if global_clean_for_warnings
        else []
    )
    can_downgrade_stale_batch = global_clean_for_warnings and all(
        _is_optional_exploratory_read(f) or _is_stale_batch_query_after_verified_write(f, writes)
        for f in failures
    )
    stale_query_warnings = (
        [
            f
            for f in failures
            if not _is_optional_exploratory_read(f) and _is_stale_batch_query_after_verified_write(f, writes)
        ]
        if can_downgrade_stale_batch
        else []
    )
    downgraded_ids = {id(f) for f in exploratory_read_failures} | {id(f) for f in stale_query_warnings}
    blocking_failures = (
        [f for f in failures if id(f) not in downgraded_ids]
        if downgraded_ids
        else list(failures)
    )
    unresolved_failure_labels = [f.get("target") or f.get("tool") for f in blocking_failures]
    blocking_failures_count = len(blocking_failures)
    has_blocking_failure = blocking_failures_count > 0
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

    if reference_gap and status == "completed" and goal_coverage == "unlisted":
        status = "partial"
        error_reason = "多文件请求缺少完整的目标清单，仅确认有回执的操作。"

    verified_targets: list[str] = []
    for w in writes:
        w_tool = str(w.get("tool") or "").strip().lower()
        if w_tool == "project.commit_stage":
            c_paths, _ = _extract_commit_stage_paths(w)
            verified_targets.extend(sorted(c_paths))
            continue
        vt = str(w.get("target") or w.get("tool") or "").strip()
        if vt:
            verified_targets.append(vt)
    verified_count = len(writes)
    operation_verified = bool(changed and not unknown and not has_partial_op)
    all_goals_verified = goal_coverage == "satisfied"
    code_write_verified = bool(
        not unknown
        and (
            any(_is_code_write_verified_record(w) for w in writes)
            or any(_is_code_write_verified_record(ev) for ev in (goal_evidence or ()))
        )
    )
    playtest_verified = bool(
        not unknown
        and not any(str(f.get("errorCode") or "").strip().upper() == "PROBE_FAILED" for f in blocking_failures)
        and (
            any(_is_playtest_verified_record(ev) for ev in (goal_evidence or ()))
            or any(_is_playtest_verified_record(w) for w in writes)
        )
    )
    missing_evidence_details = build_missing_evidence_details(
        unsatisfied_goals,
        stale_evidence_items=stale_items,
        blocking_failures=blocking_failures,
    )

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
        stale_query_warnings=stale_query_warnings,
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

    summary_gate = {
        "passed": gate_passed,
        "required": gate_required,
        "unresolvedFailures": list(unresolved_failure_labels),
        "blockingFailuresCount": blocking_failures_count,
        "warnings": [w.get("target") or w.get("tool") for w in exploratory_read_failures],
        "staleQueryWarnings": [sw.get("target") or sw.get("tool") for sw in stale_query_warnings],
        "staleQueryWarningsCount": len(stale_query_warnings),
        "goalCoverage": goal_coverage,
        "operationVerified": operation_verified,
        "allGoalsVerified": all_goals_verified,
        "codeWriteVerified": code_write_verified,
        "playtestVerified": playtest_verified,
    }
    summary_host_verification = {
        "status": status,
        "ok": ok,
        "verifiedWritesCount": verified_count,
        "blockingFailuresCount": blocking_failures_count,
        "unresolvedFailures": list(unresolved_failure_labels),
        "staleQueryWarningsCount": len(stale_query_warnings),
        "unsatisfiedGoalsCount": len(unsatisfied_goals),
        "staleEvidenceCount": len(stale_items),
        "codeWriteVerified": code_write_verified,
        "playtestVerified": playtest_verified,
        "undoable": undoable,
    }

    return dict(
        status=status,
        conversationStatus=status,
        mutationStatus=mutation_status,
        goalCoverage=goal_coverage,
        operationVerified=operation_verified,
        allGoalsVerified=all_goals_verified,
        codeWriteVerified=code_write_verified,
        playtestVerified=playtest_verified,
        verificationSummary={
            "codeWriteVerified": code_write_verified,
            "playtestVerified": playtest_verified,
        },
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
        unresolvedFailures=unresolved_failure_labels,
        blockingFailuresCount=blocking_failures_count,
        warnings=exploratory_read_failures,
        staleQueryWarnings=stale_query_warnings,
        staleQueryWarningsCount=len(stale_query_warnings),
        gate=summary_gate,
        hostVerification=summary_host_verification,
        unsatisfiedGoals=unsatisfied_goals,
        staleEvidenceItems=stale_items,
        missingEvidenceDetails=missing_evidence_details,
        historicalGoalIds=historical_goal_ids,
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
                vw = dict(
                    id=op["id"],
                    tool=op["tool"],
                    target=str(item.get("target") or item.get("path") or ""),
                    effect=str(item.get("effect") or ""),
                    undoToken=item.get("undoToken"),
                )
                for extra_k in (
                    "verifiedAt",
                    "status",
                    "staged",
                    "committedPaths",
                    "changedPaths",
                    "changes",
                    "version",
                    "baseVersion",
                    "versionId",
                    "ok",
                    "verified",
                ):
                    if extra_k in item:
                        vw[extra_k] = item[extra_k]
                verified_writes.append(vw)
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
        reference_gap=not goals and _unaccounted_file_references(
            str(user_msg.get("content") or ""), verified_writes, ctx.get("_observedProjectRows", ())),
    )
    status = summary["status"]
    changed = summary["changed"]
    undoable = summary["undoable"]
    ok = summary["ok"]
    host_summary = summary["hostSummary"]
    failures_list = list(summary.get("blockingFailures") or [])
    unresolved_failure_labels = list(summary.get("unresolvedFailures") or [])
    blocking_failures_count = int(summary.get("blockingFailuresCount", len(failures_list)))
    warnings_list = list(summary.get("warnings") or [])
    stale_query_warnings_list = list(summary.get("staleQueryWarnings") or [])
    stale_query_warning_labels = [sw.get("target") or sw.get("tool") for sw in stale_query_warnings_list]
    unsatisfied_goals_list = list(summary.get("unsatisfiedGoals") or [])
    stale_items_list = list(summary.get("staleEvidenceItems") or [])
    missing_evidence_details_list = list(summary.get("missingEvidenceDetails") or [])
    historical_goal_ids_list = list(summary.get("historicalGoalIds") or [])
    verification_summary = dict(summary.get("verificationSummary") or {})
    code_write_verified = bool(summary.get("codeWriteVerified", False))
    playtest_verified = bool(summary.get("playtestVerified", False))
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

    # Keep unresolved task failures blocking until reconciled. Distinguish
    # earlier attempts from this turn's readback without interpreting prose.
    prior_failure_count = sum(
        1 for f in failures_list if f.get("runId") and f["runId"] != rid
    )
    only_prior_blockers = (
        status == "partial" and changed and summary["operationVerified"]
        and not error_reason and not unsatisfied_goals_list and not stale_items_list
        and outcome not in ("cannot_complete", "declined")
        and prior_failure_count > 0 and prior_failure_count == blocking_failures_count
    )
    if only_prior_blockers:
        system_error_text = (
            f"本轮已回读核验 {len(writes)} 项修改。此前还有 {prior_failure_count} 项操作未解决，"
            "整项任务仍为部分完成。"
        )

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
            "priorTurn": bool(f.get("runId") and f["runId"] != rid),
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
            "observedVerifiedLevel",
            "previewFidelity",
            "engineTriggered",
            "missingKinds",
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
        "blockingFailuresCount": blocking_failures_count,
        "unresolvedFailures": list(unresolved_failure_labels),
        "staleQueryWarningsCount": len(stale_query_warnings_list),
        "unsatisfiedGoalsCount": len(unsatisfied_goals_list),
        "staleEvidenceCount": len(stale_items_list),
        "unfinishedItems": unfinished_items,
        "missingEvidenceDetails": missing_evidence_details_list,
        "codeWriteVerified": code_write_verified,
        "playtestVerified": playtest_verified,
        "verificationSummary": verification_summary,
        "historicalGoalIds": historical_goal_ids_list,
        "priorTurnFailureCount": prior_failure_count,
        "conflictWithModelReply": reply_conflicts_host,
        "undoable": undoable,
        "initialUndoable": undoable,
        "currentUndoable": undoable,
        "undone": False,
    }
    if only_prior_blockers:
        host_summary = system_error_text
    elif reply_conflicts_host:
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
        codeWriteVerified=code_write_verified,
        playtestVerified=playtest_verified,
        verificationSummary=verification_summary,
        missingEvidenceDetails=missing_evidence_details_list,
        historicalGoalIds=historical_goal_ids_list,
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
        reason=system_error_text if only_prior_blockers else summary["reason"],
        createdAt=datetime.now(timezone.utc).isoformat(),
    )
    if changed and isinstance(ctx.get("recoverySource"), dict):
        receipt["recoverySource"] = {k: ctx["recoverySource"][k] for k in ("operationId", "turnId", "target")}
    conflict_diagnostics = ctx.get("conflictDiagnostics")
    if isinstance(conflict_diagnostics, dict):
        receipt["conflictDiagnostics"] = dict(conflict_diagnostics)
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
    if stale_query_warnings_list:
        receipt["staleQueryWarnings"] = stale_query_warnings_list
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
        unresolvedFailures=list(unresolved_failure_labels),
        blockingFailuresCount=blocking_failures_count,
        warnings=[w.get("target") or w.get("tool") for w in warnings_list],
        staleQueryWarnings=stale_query_warning_labels,
        staleQueryWarningsCount=len(stale_query_warnings_list),
        recoveredFailureCount=len(recovered_list),
        recoveredFailures=recovered_list,
        goalCoverage=summary["goalCoverage"],
        operationVerified=summary["operationVerified"],
        allGoalsVerified=summary["allGoalsVerified"],
        codeWriteVerified=code_write_verified,
        playtestVerified=playtest_verified,
        verificationSummary=verification_summary,
        missingEvidenceDetails=missing_evidence_details_list,
    )
    data = dict(
        memoryCompacted=bool((metrics.get("compaction") or {}).get("installed")),
        runId=rid,
        status=status,
        conversationStatus=summary["conversationStatus"],
        mutationStatus=summary["mutationStatus"],
        goalCoverage=summary["goalCoverage"],
        operationVerified=summary["operationVerified"],
        allGoalsVerified=summary["allGoalsVerified"],
        codeWriteVerified=code_write_verified,
        playtestVerified=playtest_verified,
        verificationSummary=verification_summary,
        missingEvidenceDetails=missing_evidence_details_list,
        historicalGoalIds=historical_goal_ids_list,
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
        **({"conflictDiagnostics": dict(conflict_diagnostics)} if isinstance(conflict_diagnostics, dict) else {}),
        **({"providerReceivedImages": provider_images} if provider_images else {}),
        **({"visualInputUnsupported": True} if ctx.get("visualInputUnsupported") else {}),
        **({"visualStatus": ctx["visualUnsupportedCode"]} if ctx.get("visualUnsupportedCode") else {}),
        **({"suggestedEngine": ctx["suggestedEngine"]} if ctx.get("suggestedEngine") and not changed else {}),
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
    qcard = (
        ctx.get("questionCard")
        if (
            is_model_authored
            and ok
            and status == "waiting_user"
            and isinstance(ctx.get("questionCard"), dict)
        )
        else None
    )
    msg_meta = {
        **({"modelCommentary": list(ctx["_modelCommentary"])} if ctx.get("_modelCommentary") else {}),
        "metrics": metrics,
        "workflow": data,
        "operationReceipt": receipt,
        "runId": rid,
        "runtimeRefs": ctx.get("refs", {}),
        **({"pendingApproval": approval_payload} if approval_payload else {}),
        **({"questionCard": qcard} if qcard is not None else {}),
        **({"systemError": system_error_text} if (not is_model_authored and not ok and system_error_text) else {}),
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
        codeWriteVerified=code_write_verified,
        playtestVerified=playtest_verified,
        verificationSummary=verification_summary,
        missingEvidenceDetails=missing_evidence_details_list,
        historicalGoalIds=historical_goal_ids_list,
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
        **({"questionCard": qcard} if qcard is not None else {}),
        **artifact,
    )
    if not ok:
        result["error"] = system_error_text
    agent.journal.finish(rid, status, result)
    try:
        turn_tel_meta = metrics.get("turnTelemetry") if isinstance(metrics.get("turnTelemetry"), dict) else {}
        usage_kwargs = {
            "session_id": sid,
            "project_id": pid,
            "run_id": rid,
            "status": "ok" if ok else status,
            "protocol": str(turn_tel_meta.get("protocol") or ""),
            "tool_mode": str(turn_tel_meta.get("toolMode") or ""),
            "tool_calls": len(events),
            "retries": max(0, int(metrics.get("modelRequests") or 0) - int(metrics.get("modelResponses") or 0)),
            "error_code": str(turn_tel_meta.get("errorCategory") or ("" if ok else status)),
            "policy_version": int(getattr(getattr(agent, "policy_store", None), "version", 1) or 1),
        }
        try:
            import inspect

            sig = inspect.signature(agent.usage_ledger.record_turn)
            if not any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
                usage_kwargs = {k: v for k, v in usage_kwargs.items() if k in sig.parameters}
        except (TypeError, ValueError):
            usage_kwargs = {"session_id": sid, "tool_calls": len(events)}
        agent.usage_ledger.record_turn(metrics, **usage_kwargs)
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
