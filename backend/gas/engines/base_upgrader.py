"""GameCraft Phase 3 — Three-Stage Lossless Base Upgrade Engine.

Upgrades the official base version while preserving heavy L3 user customizations:
  Stage 1: Auto-rebase user evolution commits onto the new official base ref.
  Stage 2: If conflicts occur, replay them with original IntentSpecs via local AI executor.
  Stage 3: If resolution fails, abort rebase & restore pre-upgrade HEAD with full conflict report.
"""
from __future__ import annotations

import os, shutil, subprocess, time
from pathlib import Path
from typing import Any, Callable

from gas.engines.evolution_watchdog import EvolutionWatchdog
from gas.engines.local_fleet import LocalFleetManager
from gas.engines.overlay_loader import OverlayManager


class BaseUpgrader:
    def __init__(
        self,
        project_root: Path,
        watchdog: EvolutionWatchdog,
        fleet: LocalFleetManager,
        overlays: OverlayManager,
        conflict_resolver: Callable[[list[str], list[dict[str, Any]], str], tuple[bool, str]] | None = None,
    ) -> None:
        self.project_root = Path(project_root).resolve()
        self.watchdog = watchdog
        self.fleet = fleet
        self.overlays = overlays
        self._custom_resolver = conflict_resolver

    def _git(self, *args: str, timeout: int = 30) -> tuple[int, str, str]:
        env = {**os.environ, "GIT_EDITOR": "true"}
        r = subprocess.run(
            ["git", *args], cwd=self.project_root, env=env,
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
        )
        return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()

    def _is_git_repo(self) -> bool:
        return (self.project_root / ".git").exists()

    def _unmerged_files(self) -> list[str]:
        rc, out, _ = self._git("diff", "--name-only", "--diff-filter=U")
        if rc != 0 or not out:
            return []
        return [line.strip() for line in out.splitlines() if line.strip()]

    def _has_conflict_markers(self, rel_path: str) -> bool:
        p = self.project_root / rel_path
        if not p.is_file():
            return False
        txt = p.read_text(encoding="utf-8", errors="ignore")
        return "<<<<<<<" in txt and ">>>>>>>" in txt

    def _intents_for_files(self, files: list[str]) -> list[dict[str, Any]]:
        norm = {f.replace("\\", "/").lstrip("./") for f in files}
        matched: list[dict[str, Any]] = []
        for rec in self.watchdog.list_logs(limit=200):
            if rec.get("status") == "rolled_back":
                continue
            touched = {str(x).replace("\\", "/").lstrip("./") for x in (rec.get("touched_files") or [])}
            if touched & norm:
                matched.append({
                    "snapshotId": rec.get("snapshot_id"),
                    "title": rec.get("title"),
                    "intent": rec.get("intent"),
                    "touchedFiles": list(touched & norm),
                })
        return matched

    def plan_upgrade(self, target_ref: str) -> dict[str, Any]:
        overlays = self.overlays.list_overlays()
        if not self._is_git_repo():
            return {
                "ok": True, "mode": "overlay_only", "targetRef": target_ref,
                "overlayCount": len(overlays), "overlappingFiles": [],
                "riskLevel": "low", "summary": "非 Git 源码模式：独立扩展层将零冲突自动保留。",
            }
        rc_ref, target_sha, err = self._git("rev-parse", "--verify", target_ref)
        if rc_ref != 0:
            return {"ok": False, "error": f"找不到目标地基引用 {target_ref}: {err}"}

        _, head_sha, _ = self._git("rev-parse", "HEAD")
        _, merge_base, _ = self._git("merge-base", "HEAD", target_ref)
        _, user_cnt, _ = self._git("rev-list", "--count", f"{merge_base}..HEAD")
        _, base_cnt, _ = self._git("rev-list", "--count", f"{merge_base}..{target_ref}")
        _, user_files_raw, _ = self._git("diff", "--name-only", f"{merge_base}..HEAD")
        _, base_files_raw, _ = self._git("diff", "--name-only", f"{merge_base}..{target_ref}")
        user_files = {x.strip() for x in user_files_raw.splitlines() if x.strip()}
        base_files = {x.strip() for x in base_files_raw.splitlines() if x.strip()}
        overlap = sorted(user_files & base_files)
        _, dirty_raw, _ = self._git("status", "--porcelain")
        return {
            "ok": True, "mode": "git_rebase", "targetRef": target_ref,
            "currentHead": head_sha[:10], "targetHead": target_sha[:10],
            "userCommits": int(user_cnt or 0), "baseCommits": int(base_cnt or 0),
            "overlayCount": len(overlays), "overlappingFiles": overlap,
            "workingTreeDirty": bool(dirty_raw.strip()),
            "riskLevel": "medium" if overlap else "low",
            "matchedIntents": self._intents_for_files(overlap) if overlap else [],
        }

    def _resolve_conflicts(
        self, conflict_files: list[str], intents: list[dict[str, Any]], target_ref: str
    ) -> tuple[bool, str]:
        if self._custom_resolver is not None:
            return self._custom_resolver(conflict_files, intents, target_ref)
        auth = self.fleet.get_authorization()
        if not auth.get("authorized"):
            return False, "未授权本机模型自动解冲突"
        fleet = self.fleet.discover(force=False)
        avail = set(fleet.get("availableIds") or [])
        allowed = set(auth.get("allowedExecutors") or [])
        pool = (avail & allowed) if allowed else avail
        chosen = next((c for c in ("cli:claude", "cli:codex", "cli:opencode", "cli:gemini") if c in pool), "")
        if not chosen:
            return False, "没有可用的本机编码 CLI 执行冲突融合"
        bin_name = chosen.split(":", 1)[1]
        exe = shutil.which(bin_name)
        if not exe:
            return False, f"找不到执行器 {bin_name}"
        intent_text = "\n".join(f"- {i.get('title')}: {i.get('intent')}" for i in intents) or "保留用户自定义功能并融合新地基改动"
        prompt = (
            f"GameCraft 地基升级到 {target_ref} 时发生合并冲突，请按以下原始改造意图解决冲突并移除所有 Git 冲突标记：\n"
            f"冲突文件: {', '.join(conflict_files)}\n原始改造意图:\n{intent_text}\n"
            f"不要回退新地基改动，同时保留用户定制效果。"
        )
        cmd = [exe, "-p", prompt] if bin_name in ("claude", "gemini") else ([exe, "exec", prompt] if bin_name == "codex" else [exe, "run", prompt])
        r = subprocess.run(cmd, cwd=self.project_root, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240)
        if r.returncode != 0:
            return False, f"{chosen} 解冲突失败 (exit={r.returncode}): {(r.stderr or r.stdout)[:300]}"
        still = [f for f in conflict_files if self._has_conflict_markers(f)]
        if still:
            return False, f"以下文件仍残留冲突标记: {', '.join(still)}"
        return True, f"已由 {chosen} 按意图自动融合 {len(conflict_files)} 个冲突文件"

    def upgrade_base(self, target_ref: str, auto_resolve_conflicts: bool = True) -> dict[str, Any]:
        started = time.time()
        plan = self.plan_upgrade(target_ref)
        if not plan.get("ok"):
            return plan
        if plan.get("mode") == "overlay_only":
            return {"ok": True, "stage": "overlay_preserved", "plan": plan, "resolvedConflicts": []}
        if plan.get("workingTreeDirty"):
            return {"ok": False, "stage": "precheck", "error": "工作区存在未提交改动，请先提交或暂存后再升级地基。"}

        _, pre_head, _ = self._git("rev-parse", "HEAD")
        rc, out, err = self._git("rebase", target_ref, timeout=60)
        if rc == 0:
            _, new_head, _ = self._git("rev-parse", "HEAD")
            return {
                "ok": True, "stage": "auto_rebase_clean", "targetRef": target_ref,
                "preHead": pre_head[:10], "newHead": new_head[:10],
                "overlayCount": plan["overlayCount"], "resolvedConflicts": [],
                "elapsedSec": round(time.time() - started, 2),
            }

        resolved_all: list[str] = []
        resolution_notes: list[str] = []
        for _step in range(12):
            conflicts = self._unmerged_files()
            if not conflicts:
                break
            intents = self._intents_for_files(conflicts)
            if not auto_resolve_conflicts:
                self._git("rebase", "--abort")
                self._git("reset", "--hard", pre_head)
                return {
                    "ok": False, "stage": "rolled_back", "rolledBack": True,
                    "preHead": pre_head[:10], "conflictFiles": conflicts, "matchedIntents": intents,
                    "reason": "检测到源码冲突且未开启自动融合，已安全回滚到升级前状态。",
                }
            ok, note = self._resolve_conflicts(conflicts, intents, target_ref)
            if not ok:
                self._git("rebase", "--abort")
                self._git("reset", "--hard", pre_head)
                return {
                    "ok": False, "stage": "rolled_back", "rolledBack": True,
                    "preHead": pre_head[:10], "conflictFiles": conflicts, "matchedIntents": intents,
                    "reason": note,
                }
            for cf in conflicts:
                self._git("add", cf)
                if cf not in resolved_all:
                    resolved_all.append(cf)
            resolution_notes.append(note)
            rc_cont, _, err_cont = self._git("rebase", "--continue", timeout=60)
            if rc_cont == 0:
                _, new_head, _ = self._git("rev-parse", "HEAD")
                return {
                    "ok": True, "stage": "intent_replay_merged", "targetRef": target_ref,
                    "preHead": pre_head[:10], "newHead": new_head[:10],
                    "overlayCount": plan["overlayCount"], "resolvedConflicts": resolved_all,
                    "notes": resolution_notes, "elapsedSec": round(time.time() - started, 2),
                }
            if not self._unmerged_files():
                self._git("rebase", "--abort")
                self._git("reset", "--hard", pre_head)
                return {"ok": False, "stage": "rolled_back", "rolledBack": True, "preHead": pre_head[:10], "reason": err_cont or "rebase continue failed"}

        self._git("rebase", "--abort")
        self._git("reset", "--hard", pre_head)
        return {"ok": False, "stage": "rolled_back", "rolledBack": True, "preHead": pre_head[:10], "reason": err or out or "rebase exceeded step limit"}
