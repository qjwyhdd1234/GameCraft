"""Mutable evidence ledger for one model turn."""

import sqlite3
import time
from pathlib import Path
from . import delivery, intake, read_freshness
from .contracts import normalize_target
from .result_projector import (
    _canonical_obs_fingerprint,
    _compact_result_entry,
    _slice_coverage_sig,
    _strip_internal_fields,
)
from .turn_lifecycle import _record_user_preview


def recent_turn_references(journal, ctx, binding):
    """Historical CAS references, never evidence of current state or permission.

    Operation history omits versionId and completed turns have no resumeContext.
    Select only public scalar handles from recent settled turns in this binding.
    """
    if ctx.get("worker") or intake.read_only(ctx) or ctx.get("readOnly") or not hasattr(journal, "connect"):
        return [], []
    try:
        with journal.connect() as db:
            rows = db.execute("""
                WITH prior AS (
                    SELECT run, state, scope, updated, rowid AS ordinal FROM agent_runs
                    WHERE session=? AND project=? AND state!='running'
                    ORDER BY updated DESC, rowid DESC LIMIT 10
                )
                SELECT o.tool, json_extract(o.result, '$.assetId') AS asset,
                       json_extract(o.result, '$.versionId') AS version,
                       json_extract(o.result, '$.exportDir') AS folder,
                       json_extract(o.result, '$.canIterateInPlace') AS iterable,
                       json_extract(o.result, '$.target') AS target
                FROM agent_operations o JOIN prior p ON o.run=p.run
                WHERE p.state IN ('completed','partial','cancelled') AND json_extract(p.scope, '$.projectBinding')=?
                  AND json_extract(p.scope, '$.worker')=0 AND o.state='verified'
                  AND json_extract(o.result, '$.mutated')=1
                ORDER BY p.updated DESC, p.ordinal DESC, o.sequence DESC, o.rowid DESC LIMIT 32
            """, (ctx["sessionId"], ctx["projectId"], binding)).fetchall()
    except sqlite3.Error:
        return [], []
    handles = {}
    writes = []
    for tool, asset, version, folder, iterable, target in rows:
        if len(writes) < 6 and isinstance(tool, str):
            writes.append(dict(tool=tool, target=target[:160] if isinstance(target, str) else ""))
        if not iterable or len(handles) >= 4:
            continue
        if not all(isinstance(x, str) and 0 < len(x) <= 128 for x in (tool, asset, version)):
            continue
        ref = dict(tool=tool, assetId=asset, versionId=version)
        if isinstance(folder, str) and len(folder) <= 200:
            ref["exportDir"] = folder
        handles.setdefault(asset, ref)
    return list(handles.values()), writes


class TurnLedger:
    """One turn's evidence, read coverage, freshness and convergence state."""

    def __init__(self, ctx, pid, sid, start, results, obs_ledger, turn_tel, prior_verified, turn_goals):
        self.ctx = ctx
        self.pid = pid
        self.sid = sid
        self.start = start
        self.results = results
        self.obs_ledger = obs_ledger
        self.turn_tel = turn_tel
        self.policy = None
        self.prior_verified = prior_verified
        self.turn_goals = turn_goals
        self.verified_writes = []
        self.unresolved_failures = []
        self.ledger_files_read: dict[str, dict] = {}
        self.ledger_read_slice_sigs: set[tuple] = set()
        self.ledger_web: dict = {}
        self.disk_issues_by_key: dict[tuple[str, str, str, str], dict] = {}
        self.ledger_search_hits: dict[str, dict] = {}
        self.ledger_seen_meta: set[tuple[str, str]] = set()
        self.ledger_seen_obs_sigs: set[tuple] = set()
        self.blocked_actions: list[dict] = []
        self.confirmed_recovery_facts: list[dict] = []
        self.goal_validation_issues: list[dict] = []
        self.goal_evidence: list[dict] = []
        self.no_new_info_streak = 0
        self.post_verify_observe_streak = 0
        self.max_no_new_info_streak = 0
        self.reused_observations_count = 0
        self.repeated_tool_calls = 0
        self.first_reject_at: float | None = None
        self.first_reject_step: int | None = None
        self.first_write_sec: float | None = None
        self.first_build_sec: float | None = None
        self.first_interaction_verified_sec: float | None = None
        self.last_verify_ok_sec: float | None = None
        self.last_export_ok_sec: float | None = None

    def _mark_first_reject(self, cur_step: int) -> None:
        if self.first_reject_at is None:
            self.first_reject_at = time.monotonic()
            self.first_reject_step = cur_step

    def _record_blocked_action(self, tname: str, target_val: str, res: dict, summary_text: str) -> None:
        err_code = str(res.get("errorCode") or res.get("code") or "").strip()
        diag = res.get("conflictDiagnostics")
        if not isinstance(diag, dict) and isinstance(res.get("data"), dict):
            diag = res["data"].get("conflictDiagnostics")
        item: dict = {
            "tool": str(tname or ""),
            "target": str(target_val or "")[:200],
            "errorCode": err_code,
            "reason": str(summary_text or "")[:240],
        }
        if isinstance(diag, dict):
            safe_diag: dict = {}
            for dk in (
                "operationId",
                "target",
                "directUndoAvailable",
                "hasHistoricalUndoRecord",
                "partialRecoveryEligible",
                "overlapDetected",
                "trustedDiffAvailable",
                "cannotRecoverReason",
                "needsReread",
                "requiresUserConfirmation",
                "versionMatches",
                "expectedAfterVersion",
                "currentVersion",
                "subsequentWriteConflict",
                "suggestedNextAction",
                "reason",
            ):
                if dk in diag and diag[dk] is not None:
                    safe_diag[dk] = _strip_internal_fields(diag[dk])
            if safe_diag:
                item["conflictDiagnostics"] = safe_diag
        # Deduplicate exact same (tool, target, errorCode, reason) while keeping the newest diagnostics.
        key = (item["tool"], item["target"], item["errorCode"], item["reason"])
        for idx, existing in enumerate(self.blocked_actions):
            if (existing.get("tool"), existing.get("target"), existing.get("errorCode"), existing.get("reason")) == key:
                self.blocked_actions[idx] = item
                return
        self.blocked_actions.append(item)
        if len(self.blocked_actions) > 8:
            self.blocked_actions.pop(0)

    def _verify_expect_key(self, args: dict | None) -> str:
        if not isinstance(args, dict):
            return ""
        raw_key = str(args.get("inputKey") or "ArrowRight").strip()
        norm_key = "Space" if raw_key in (" ", "Space", "Spacebar") else raw_key
        exp = args.get("expect")
        if isinstance(exp, dict):
            t = str(exp.get("selector") or exp.get("path") or "").strip()
            attr = str(exp.get("attr") or "").strip()
            op = str(exp.get("op") or "").strip()
            return f"{norm_key}|{t}|{attr}|{op}"
        obs = str(args.get("observeSelector") or "").strip()
        return f"{norm_key}|{obs}"

    def _collect_stale_web_evidence(self) -> list[dict]:
        items: list[dict] = []
        seen_sigs: set[tuple[str, str, str, str]] = set()

        def _append(entry: dict) -> None:
            sig = (
                str(entry.get("tool") or ""),
                str(entry.get("errorCode") or ""),
                str(entry.get("target") or ""),
                str(entry.get("artifactId") or ""),
            )
            if sig not in seen_sigs:
                seen_sigs.add(sig)
                items.append(dict(entry))

        for issue in self.disk_issues_by_key.values():
            _append(issue)
        lb = self.ledger_web.get("latestBuild")
        if isinstance(lb, dict) and lb.get("stale") and isinstance(lb.get("diskIssue"), dict):
            _append(lb["diskIssue"])
        lv = self.ledger_web.get("latestVerify")
        if isinstance(lv, dict) and lv.get("ok") is True and lv.get("stale") is True:
            _append(
                {
                    "tool": "web.verify",
                    "target": "web.browser",
                    "errorCode": "STALE_VERIFICATION",
                    "reason": "最近一次浏览器交互验证后源码已改动，当前版本尚未重新验证。",
                }
            )
        le = self.ledger_web.get("latestExport")
        if isinstance(le, dict) and le.get("stale") and isinstance(le.get("diskIssue"), dict):
            _append(le["diskIssue"])
        elif (
            isinstance(le, dict)
            and le.get("stale") is True
            and not le.get("explicitArtifactRequested")
        ):
            _append(
                {
                    "tool": "web.export",
                    "target": "web.zip",
                    "errorCode": "STALE_EXPORT",
                    "reason": "最近一次导出离线包后源码已改动，当前导出包未包含最新修改。",
                }
            )
        return items

    def _has_fresh_verified_web_delivery(self) -> bool:
        lv = self.ledger_web.get("latestVerify")
        open_f = [f for f in self.unresolved_failures if not f.get("superseded")]
        return bool(self.verified_writes and isinstance(lv, dict) and lv.get("ok") is True and not lv.get("stale") and not open_f)

    def _record_read_ledger(self,
        tname: str,
        targs: dict,
        res: dict,
        reused: bool,
        *,
        step_num: int = 0,
        record_obs: bool = True,
        target_override: str = "",
    ) -> bool:
        """Record read into turn ledger and return True if genuinely new information was gained."""

        if record_obs:
            self.obs_ledger.record(
                tname,
                targs,
                res,
                step=step_num,
                scope_key=f"{self.pid}:{self.sid}",
                reused=reused,
                target=target_override,
            )
        if reused:
            self.reused_observations_count += 1
            self.repeated_tool_calls += 1
            return False
        if not res.get("ok"):
            # Repeated identical rejections on the same (scope, tool, target, args, errorCode) provide no new info.
            err_fp = _canonical_obs_fingerprint(tname, targs, res, scope_key=f"{self.pid}:{self.sid}")
            if err_fp in self.ledger_seen_obs_sigs:
                self.repeated_tool_calls += 1
                return False
            self.ledger_seen_obs_sigs.add(err_fp)
            return True
        if tname in ("web.status", "web.observe_frame"):
            _record_user_preview(self.turn_tel, res, self.ledger_web.get("latestVerify"))
        if tname in ("project.read", "project.read_range"):
            p = normalize_target(res.get("path") or targs.get("path") or "")
            ver = str(res.get("version") or "")
            s_line = res.get("startLine")
            e_line = res.get("endLine")
            c_off = res.get("charOffset")
            content_val = res.get("content")
            eof = bool(res.get("eof", not res.get("truncated", False)))
            nc = res.get("nextCursor")
            slice_sig = _slice_coverage_sig(
                p,
                ver,
                s_line,
                e_line,
                c_off,
                content_val,
                eof=eof,
                next_cursor=nc,
                returned_lines=res.get("returnedLines"),
                returned_chars=res.get("returnedChars"),
                max_chars=targs.get("maxChars") if isinstance(targs, dict) else None,
            )
            rng = f"{s_line}-{e_line}" if s_line is not None and e_line is not None else "full"
            if c_off:
                rng = f"{rng}@{c_off}"
            if isinstance(content_val, str) and (targs.get("maxChars") is not None or c_off):
                rng = f"{rng}[{len(content_val)}]"
            prev = self.ledger_files_read.get(p)
            is_new = slice_sig not in self.ledger_read_slice_sigs
            if not is_new:
                self.repeated_tool_calls += 1
            else:
                self.ledger_read_slice_sigs.add(slice_sig)
            entry = prev if (prev and prev.get("version") == ver) else {"version": ver, "ranges": [], "eof": False}
            if rng not in entry["ranges"]:
                entry["ranges"] = (entry["ranges"] + [rng])[-6:]
            entry["eof"] = bool(entry["eof"] or eof)
            if nc and not entry["eof"]:
                entry["nextCursor"] = str(nc)
            else:
                entry.pop("nextCursor", None)
            if p:
                self.ledger_files_read[p] = entry
            return is_new
        if tname == "project.read_many":
            any_new = False
            items = res.get("items") or (res.get("data") or {}).get("items") or []
            for it in items:
                if isinstance(it, dict) and it.get("ok"):
                    sub = {
                        "ok": True,
                        "path": it.get("path"),
                        "version": it.get("revision") or it.get("version"),
                        "startLine": it.get("startLine"),
                        "endLine": it.get("endLine"),
                        "charOffset": it.get("charOffset"),
                        "content": it.get("content"),
                        "returnedLines": it.get("returnedLines"),
                        "returnedChars": it.get("returnedChars"),
                        "eof": it.get("eof"),
                        "truncated": it.get("truncated"),
                        "nextCursor": it.get("nextCursor"),
                    }
                    if self._record_read_ledger("project.read_range", {"path": it.get("path")}, sub, False):
                        any_new = True
            if not items:
                fp = _canonical_obs_fingerprint(tname, targs, res, scope_key=f"{self.pid}:{self.sid}")
                if fp in self.ledger_seen_obs_sigs:
                    self.repeated_tool_calls += 1
                    return False
                self.ledger_seen_obs_sigs.add(fp)
                return True
            return any_new
        if tname == "web.inspect":
            rev = str(res.get("sourceRevision") or "")
            if self.ledger_web.get("inspectedRevision") == rev and rev:
                self.repeated_tool_calls += 1
                return False
            self.ledger_web["inspectedRevision"] = rev
            return True
        # All other read/observe tools (including task.inspect, operation.history, evidence.read,
        # project.list, project.search, web.status, web.logs, tools.*, etc.) use canonical content
        # fingerprinting so unchanged repeats never silently reset no_new_info_streak.
        fp = _canonical_obs_fingerprint(tname, targs, res, scope_key=f"{self.pid}:{self.sid}")
        if tname == "project.search":
            # One compact excerpt per path per search. Repeated broad results
            # must not evict all earlier, more targeted observations.
            versions = res.get("fileVersions") or {}
            recorded = set()
            for m in res.get("matches") or []:
                path = m.get("path") if isinstance(m, dict) else None
                if not isinstance(path, str) or path in recorded or not versions.get(path):
                    continue
                recorded.add(path)
                prior = self.ledger_search_hits.pop(path, {})
                snippets = dict(prior.get("lines", {})) if prior.get("version") == versions[path] else {}
                snippets[m["line"]] = str(m["preview"])[:160]
                self.ledger_search_hits[path] = {"version": versions[path], "lines": dict(list(snippets.items())[-4:])}
                if len(self.ledger_search_hits) > 4:
                    self.ledger_search_hits.pop(next(iter(self.ledger_search_hits)))
        if fp in self.ledger_seen_obs_sigs:
            self.repeated_tool_calls += 1
            return False
        self.ledger_seen_obs_sigs.add(fp)
        return True

    def _invalidate_ledger_on_write(self, tname: str, target_path: str, res: dict, targs: dict | None = None) -> None:

        now_rel = round(time.monotonic() - self.start, 3)
        self.post_verify_observe_streak = 0
        if tname in (
            "project.create",
            "project.patch",
            "project.replace_file",
            "project.commit_stage",
            "web.initialize",
            "operation.undo",
            "operation.recover",
            "sprite.render_spec",
            "sprite.process_sheet",
            "sprite.build_map_assets",
            "sfx.generate",
        ):
            if tname == "project.commit_stage":
                # Invalidate read/web ledgers on committed, partial, unknown, and rolled_back stage commits.
                if res.get("ok") is True and res.get("mutated"):
                    if self.first_write_sec is None:
                        self.first_write_sec = now_rel
                elif res.get("status") not in ("partial", "unknown", "rolled_back"):
                    return
                if res.get("ok") is True and res.get("mutated"):
                    r_data_cs = res.get("data") if isinstance(res.get("data"), dict) else {}
                    cs_changes = res.get("changes") or r_data_cs.get("changes") or []
                    if isinstance(cs_changes, list):
                        for ch in cs_changes:
                            if not isinstance(ch, dict):
                                continue
                            ch_path = normalize_target(ch.get("path") or "")
                            ch_ver = str(ch.get("afterVersion") or ch.get("version") or "").strip()
                            if ch_path and ch_ver and ch.get("ok") is not False and ch.get("committed") is not False:
                                self.obs_ledger.update_known_path(ch_path, ch_ver, scope_key=f"{self.pid}:{self.sid}")
                self.ledger_files_read.clear()
                self.ledger_read_slice_sigs.clear()
                self.ledger_search_hits.clear()
                self.ledger_seen_meta.clear()
                self.ledger_seen_obs_sigs.clear()
                self.obs_ledger.invalidate_all(reason="stage_commit")
                for bk in ("latestBuild", "latestVerify", "latestExport"):
                    if isinstance(self.ledger_web.get(bk), dict):
                        if bk == "latestExport" and self.ledger_web[bk].get("explicitArtifactRequested"):
                            continue
                        self.ledger_web[bk]["stale"] = True
                self.ledger_web.pop("inspectedRevision", None)
                return
            if res.get("ok") is not True or not res.get("mutated"):
                return
            if self.first_write_sec is None:
                self.first_write_sec = now_rel
            nt = normalize_target(target_path)
            if nt:
                self.ledger_files_read.pop(nt, None)
                self.ledger_read_slice_sigs.difference_update({s for s in self.ledger_read_slice_sigs if s[0] == nt})
                self.obs_ledger.invalidate_path(nt, reason=tname)
                r_data_w = res.get("data") if isinstance(res.get("data"), dict) else {}
                new_ver_w = str(
                    res.get("version")
                    or r_data_w.get("version")
                    or res.get("versionId")
                    or r_data_w.get("versionId")
                    or ""
                ).strip()
                if new_ver_w:
                    self.obs_ledger.update_known_path(nt, new_ver_w, scope_key=f"{self.pid}:{self.sid}")
            if tname in ("web.initialize", "operation.undo"):
                self.ledger_files_read.clear()
                self.ledger_read_slice_sigs.clear()
                self.obs_ledger.invalidate_all(reason=tname)
            else:
                self.obs_ledger.invalidate_volatile(reason=tname)
            self.ledger_search_hits.clear()
            self.ledger_seen_meta.clear()
            self.ledger_seen_obs_sigs.clear()
            for bk in ("latestBuild", "latestVerify", "latestExport"):
                if isinstance(self.ledger_web.get(bk), dict):
                    if bk == "latestExport" and self.ledger_web[bk].get("explicitArtifactRequested"):
                        continue
                    self.ledger_web[bk]["stale"] = True
            self.ledger_web.pop("inspectedRevision", None)
            for ge in self.goal_evidence:
                if ge.get("tool") in ("web.build", "web.verify", "web.export", "mini.export"):
                    if ge.get("tool") == "web.export" and ge.get("explicitArtifactRequested"):
                        continue
                    ge["stale"] = True
        elif tname in ("effect.patch_layer", "effect.timeline") and res.get("ok") is True and res.get("mutated"):
            if self.first_write_sec is None:
                self.first_write_sec = now_rel
            self.obs_ledger.invalidate_volatile(reason=tname)
            nt = normalize_target(target_path)
            r_data = res.get("data") if isinstance(res.get("data"), dict) else {}
            r_vid = normalize_target(r_data.get("vfxId") or "")
            new_ver = str(r_data.get("versionId") or r_data.get("version") or res.get("versionId") or res.get("version") or "").strip()
            affected = {x for x in (nt, r_vid) if x}
            if affected:
                for ge in self.goal_evidence:
                    if str(ge.get("projectId") or "").strip() != self.pid:
                        continue
                    if str(ge.get("tool") or "") in ("effect.preview", "effect.inspect"):
                        ge_targets = {normalize_target(ge.get("target") or "")} | {
                            normalize_target(a) for a in (ge.get("targetAliases") or ()) if a
                        }
                        if affected & ge_targets:
                            ge_ver = str(ge.get("versionId") or "").strip()
                            if not new_ver or not ge_ver or ge_ver != new_ver:
                                ge["stale"] = True
        elif tname == "web.build" and res.get("ok"):
            self.obs_ledger.invalidate_volatile(reason="web.build")
            self.turn_tel.mark_milestone("build")
            if self.first_build_sec is None:
                self.first_build_sec = now_rel
            new_digest = str(res.get("artifactDigest") or "")
            for dk in [k for k in self.disk_issues_by_key if k[0] == self.pid and k[1] == "web.build"]:
                self.disk_issues_by_key.pop(dk, None)
            self.ledger_web["latestBuild"] = {
                "artifactId": res.get("artifactId"),
                "artifactDigest": new_digest,
                "sourceRevision": res.get("sourceRevision"),
                "stale": False,
            }
            if isinstance(self.ledger_web.get("latestVerify"), dict):
                if self.ledger_web["latestVerify"].get("artifactDigest") != new_digest:
                    self.ledger_web["latestVerify"]["stale"] = True
            if isinstance(self.ledger_web.get("latestExport"), dict) and not self.ledger_web["latestExport"].get("explicitArtifactRequested"):
                if self.ledger_web["latestExport"].get("artifactDigest") and self.ledger_web["latestExport"].get("artifactDigest") != new_digest:
                    self.ledger_web["latestExport"]["stale"] = True
            for ge in self.goal_evidence:
                if ge.get("tool") == "web.verify" and ge.get("artifactDigest") != new_digest:
                    ge["stale"] = True
                elif (
                    ge.get("tool") == "web.export"
                    and not ge.get("explicitArtifactRequested")
                    and ge.get("artifactDigest")
                    and ge.get("artifactDigest") != new_digest
                ):
                    ge["stale"] = True
        elif tname == "web.preview" and res.get("ok"):
            action = str((targs or {}).get("action") or "start").strip().lower()
            if action != "stop":
                if not (targs or {}).get("artifactId") and self.first_build_sec is None:
                    self.first_build_sec = now_rel
                    self.turn_tel.mark_milestone("build")
                self.turn_tel.mark_event("previewServerReady")
        elif tname == "web.input":
            _record_user_preview(self.turn_tel, res, self.ledger_web.get("latestVerify"))
        elif tname == "web.verify":
            self.turn_tel.record_web_verification(
                verification_id=str(res.get("verificationId") or "") or None,
                result=str(res.get("verifiedLevel") or ("interaction_verified" if res.get("ok") else "none")),
                error_code=str(res.get("errorCode") or res.get("code") or "") or None,
                browser_exit_code=res.get("browserExitCode") if isinstance(res.get("browserExitCode"), int) else None,
                cleanup_status=str(res.get("cleanupStatus") or "") or None,
                browser_spawn_sec=res.get("browserSpawnSec") if isinstance(res.get("browserSpawnSec"), (int, float)) else None,
                cdp_discover_sec=res.get("cdpDiscoverSec") if isinstance(res.get("cdpDiscoverSec"), (int, float)) else None,
                ok=bool(res.get("ok")),
            )
            if res.get("artifactId") and not (targs or {}).get("artifactId") and self.first_build_sec is None:
                self.first_build_sec = now_rel
                self.turn_tel.mark_milestone("build")
            if res.get("instanceKind") == "isolated_verify" and res.get("verifiedLevel") in ("render_verified", "interaction_verified"):
                self.turn_tel.mark_event("isolatedRenderVerified")
            if res.get("ok"):
                self.last_verify_ok_sec = now_rel
                if res.get("verifiedLevel") == "interaction_verified":
                    self.turn_tel.mark_milestone("interaction_verified")
                    self.turn_tel.mark_event("goalVerified")
                    if self.first_interaction_verified_sec is None:
                        self.first_interaction_verified_sec = now_rel
            obs_t = res.get("observedTarget") if isinstance(res.get("observedTarget"), dict) else None
            self.ledger_web["latestVerify"] = {
                "ok": bool(res.get("ok")),
                "verifiedLevel": res.get("verifiedLevel"),
                "artifactId": res.get("artifactId"),
                "artifactDigest": res.get("artifactDigest"),
                "sourceRevision": res.get("sourceRevision"),
                "evidenceSource": res.get("evidenceSource"),
                "evidenceId": res.get("evidenceId"),
                "observedTarget": (
                    {k: obs_t[k] for k in ("target", "op", "before", "during", "after", "matched") if k in obs_t}
                    if obs_t
                    else None
                ),
                "stale": False,
            }
            if res.get("ok") and res.get("artifactId"):
                for dk in [k for k in self.disk_issues_by_key if k[0] == self.pid and k[1] in ("web.build", "web.verify")]:
                    self.disk_issues_by_key.pop(dk, None)
                self.ledger_web["latestBuild"] = {
                    "artifactId": res.get("artifactId"),
                    "artifactDigest": res.get("artifactDigest"),
                    "sourceRevision": res.get("sourceRevision"),
                    "stale": False,
                }
        elif tname == "web.export" and res.get("ok"):
            self.last_export_ok_sec = now_rel
            explicit_art = bool(isinstance(targs, dict) and str(targs.get("artifactId") or "").strip())
            new_aid = str(res.get("artifactId") or "")
            new_zpath = str(res.get("exportZipPath") or "")
            for ge in self.goal_evidence:
                if (
                    ge.get("tool") == "web.export"
                    and ge.get("projectId") == self.pid
                    and not ge.get("stale")
                    and (
                        ge.get("artifactId") == new_aid
                        or (not explicit_art and not ge.get("explicitArtifactRequested"))
                    )
                ):
                    ge["stale"] = True
            for dk in [
                k
                for k, v in self.disk_issues_by_key.items()
                if k[0] == self.pid
                and k[1] == "web.export"
                and (
                    k[2] == new_aid
                    or (new_zpath and k[3] == new_zpath)
                    or (not explicit_art and not v.get("explicitArtifactRequested"))
                )
            ]:
                self.disk_issues_by_key.pop(dk, None)
            self.ledger_web["latestExport"] = {
                "artifactId": res.get("artifactId"),
                "artifactDigest": res.get("artifactDigest"),
                "exportZipPath": res.get("exportZipPath"),
                "sourceRevision": res.get("sourceRevision"),
                "explicitArtifactRequested": explicit_art,
                "stale": False,
            }

    def _build_turn_ledger(self, cur_step: int) -> dict | None:
        out: dict = {}
        if self.verified_writes:
            out["verifiedWrites"] = [
                {k: w[k] for k in ("tool", "target", "version", "changes") if w.get(k)}
                for w in self.verified_writes[-8:]
            ]
        if self.ledger_web:
            web_view = {k: v for k, v in self.ledger_web.items() if k in ("latestBuild", "latestVerify", "latestExport") and v}
            if web_view:
                out["webEvidence"] = web_view
        if self.ledger_search_hits:
            root = self.ctx.get("root")
            for path, hit in list(self.ledger_search_hits.items()):
                if not root or read_freshness.file_dependency_version(Path(root), path) != hit["version"]:
                    self.ledger_search_hits.pop(path)
                    # Fold the recent raw payload too, even if still in the full-result window.
                    for idx, entry in enumerate(self.results):
                        if entry.get("tool") == "project.search" and path in (entry.get("fileVersions") or {}):
                            self.results[idx] = {**_compact_result_entry(entry), "supersededByMutation": True}
            if self.ledger_search_hits:
                out["searchHits"] = dict(self.ledger_search_hits)
                if cur_step >= 4 and not self.verified_writes:
                    out["searchNotice"] = (
                        "核对用户目标和已有命中。若证据足够，请直接采取相应行动或回答；"
                        "继续观察时只补齐明确缺失的信息，保留核验和答复所需步数。"
                    )
        if self.ledger_files_read:
            out["filesRead"] = {k: self.ledger_files_read[k] for k in list(self.ledger_files_read.keys())[-8:]}
        open_fails = [
            {k: f[k] for k in ("tool", "target", "errorCode") if f.get(k)}
            for f in self.unresolved_failures
            if not f.get("superseded")
        ]
        if open_fails:
            out["openFailures"] = open_fails[-6:]
        gaps: list[dict] = []
        for st_item in self._collect_stale_web_evidence():
            gaps.append(
                {
                    "code": st_item.get("errorCode"),
                    "target": st_item.get("target"),
                    "reason": st_item.get("reason"),
                }
            )
        if self.turn_goals:
            failed_wt = {
                normalize_target(f.get("target", ""))
                for f in self.unresolved_failures
                if f.get("effect", "modify") != "read" and f.get("target")
            }
            _cov, unsat = delivery.evaluate_goals(
                self.turn_goals,
                goal_evidence=self.goal_evidence,
                all_verified_writes=list(self.prior_verified) + list(self.verified_writes),
                failed_write_targets=failed_wt,
                project_id=self.pid,
            )
            for ug in unsat:
                gap_item = {
                    "code": ug.get("errorCode"),
                    "goalId": ug.get("goalId"),
                    "target": ug.get("target"),
                    "effect": ug.get("effect"),
                }
                for extra_k in (
                    "requiredEffect",
                    "observedEffect",
                    "observedTool",
                    "previewFidelity",
                    "engineTriggered",
                    "canReviseGoal",
                    "reason",
                ):
                    if extra_k in ug:
                        gap_item[extra_k] = ug[extra_k]
                gaps.append(gap_item)
        if gaps:
            out["evidenceGaps"] = gaps[:6]
        if self._has_fresh_verified_web_delivery() and not gaps:
            out["verifiedReady"] = True
            le = self.ledger_web.get("latestExport")
            if isinstance(le, dict) and not le.get("stale") and le.get("exportZipPath"):
                out["deliveryReady"] = True
            if self.post_verify_observe_streak >= 1:
                out["postVerifyObserveStreak"] = self.post_verify_observe_streak
                out["stagnationNotice"] = (
                    f"最新修改已构建并通过浏览器验证且无未解决失败，验证后已额外观察 {self.post_verify_observe_streak} 步；"
                    "若已满足用户要求请直接 finish 交付，仅在确有未验证要求时继续操作。"
                )
        if self.no_new_info_streak >= 2 and "stagnationNotice" not in out:
            out["noNewInfoStreak"] = self.no_new_info_streak
            out["stagnationNotice"] = (
                f"连续 {self.no_new_info_streak} 步观察未获得新变化或新证据；请核对 ledger 中已确认的写入、验证与未完成项，"
                "自主决定立即 finish 交付、补充特定缺失证据、更换策略或 clarify 询问用户。"
            )
        return out if out else None

    def _build_unresolved_summary(self, cur_step: int, elapsed_sec: float, acc_snap: dict) -> dict | None:
        confirmed_facts: list[dict] = []
        if intake.read_only(self.ctx):
            confirmed_facts.append({"kind": "read_only_mode", "readOnly": True})
        for w in self.verified_writes[-4:]:
            if isinstance(w, dict):
                fact = {"kind": "verified_write", "tool": w.get("tool"), "target": w.get("target")}
                if w.get("version"):
                    fact["version"] = w["version"]
                confirmed_facts.append(fact)
        for rf in self.confirmed_recovery_facts[-2:]:
            confirmed_facts.append(dict(rf))
        for p, meta in list(self.ledger_files_read.items())[-2:]:
            if isinstance(meta, dict) and meta.get("version"):
                confirmed_facts.append({"kind": "file_version", "path": p, "version": meta["version"]})
        confirmed_facts = confirmed_facts[:8]

        blocked_out = [dict(x) for x in self.blocked_actions[-6:]]
        stale_items = self._collect_stale_web_evidence()
        unsat_goals: list[dict] = []
        if self.turn_goals:
            failed_wt = {
                normalize_target(f.get("target", ""))
                for f in self.unresolved_failures
                if f.get("effect", "modify") != "read" and f.get("target")
            }
            _cov, unsat_goals = delivery.evaluate_goals(
                self.turn_goals,
                goal_evidence=self.goal_evidence,
                all_verified_writes=list(self.prior_verified) + list(self.verified_writes),
                failed_write_targets=failed_wt,
                unresolved_failures=[f for f in self.unresolved_failures if not f.get("superseded")],
                project_id=self.pid,
            )
        missing_ev: list[dict] = []
        if unsat_goals or stale_items or self.unresolved_failures:
            raw_missing = delivery.build_missing_evidence_details(
                unsat_goals,
                stale_evidence_items=stale_items,
                blocking_failures=[f for f in self.unresolved_failures if not f.get("superseded") and f.get("effect", "modify") != "read"],
            )
            missing_ev = raw_missing[:6]

        preconditions: list[str] = []
        for ba in blocked_out:
            diag = ba.get("conflictDiagnostics") if isinstance(ba.get("conflictDiagnostics"), dict) else {}
            code = str(ba.get("errorCode") or "").lower()
            if diag.get("partialRecoveryEligible"):
                preconditions.append("preview_and_confirm_partial_recovery")
            if diag.get("needsReread"):
                preconditions.append("file_revision_updated_or_reread")
            if code == "operation_not_found":
                preconditions.append("switch_to_owning_session_or_verify_operation_id")
            if code in ("recovery_plan_expired", "recovery_plan_conflict", "base_version_mismatch"):
                preconditions.append("regenerate_recovery_preview_from_latest_revision")
        if self.goal_validation_issues:
            preconditions.append("revise_invalid_goal_bindings")
        if stale_items:
            preconditions.append("rerun_verification_after_write")
        # Deduplicate while preserving order
        seen_pc: set[str] = set()
        dedup_pc = []
        for pc in preconditions:
            if pc not in seen_pc:
                seen_pc.add(pc)
                dedup_pc.append(pc)
        dedup_pc = dedup_pc[:6]

        if not (confirmed_facts or blocked_out or missing_ev or dedup_pc or self.no_new_info_streak > 0 or cur_step > 1):
            return None
        usage_status = "unknown"
        if acc_snap.get("usageReports", 0) > 0:
            usage_status = "known" if acc_snap.get("usageReports") == acc_snap.get("modelRequests") else "partial"
        return {
            "confirmedFacts": confirmed_facts,
            "blockedOrUnavailableActions": blocked_out,
            "missingEvidence": missing_ev,
            "retryPreconditions": dedup_pc,
            "budgetSnapshot": {
                "stepsUsed": max(0, cur_step - 1),
                **({"maxSteps":self.policy.max_steps_per_turn} if getattr(self.policy,"max_steps_per_turn",0) else {}),
                "elapsedSec": round(elapsed_sec, 1),
                "knownTokensUsed": acc_snap.get("totalTokens") if usage_status != "unknown" else None,
                "usageStatus": usage_status,
                "cacheReadStatus": acc_snap.get("cacheReadStatus") or "unknown",
                "noNewInfoStreak": self.no_new_info_streak,
                "maxNoNewInfoStreak": self.max_no_new_info_streak,
            },
        }
