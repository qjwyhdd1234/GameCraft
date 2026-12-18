"""MyCraft Phase 2 — L3 Self-Evolution Execution Loop.

Coordinates: authorization check -> risk tiering (light auto-run vs major confirm)
-> watchdog pre-change snapshot -> local CLI / model execution -> syntax/build verification
-> auto-rollback on failure or hot-reload + health-check confirmation on success.
"""
from __future__ import annotations

import asyncio, os, py_compile, shutil, subprocess, sys, time, uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from gas.engines.evolution_watchdog import (
    EvolutionWatchdog,
    IMMUTABLE_PROTECTED_PATHS,
    IntentSpec,
    classify_change_risk,
    is_immutable_path,
)
from gas.engines.local_fleet import LocalFleetManager

EXECUTOR_PRIORITY: tuple[str, ...] = (
    "cli:claude",
    "cli:codex",
    "cli:opencode",
    "cli:gemini",
    "cli:aider",
    "local:ollama",
    "local:lmstudio",
    "api:gemini",
    "api:openai",
    "api:anthropic",
)


@dataclass
class EvolutionProposal:
    proposal_id: str
    created_at: float
    request: str
    title: str
    tier: str  # "light" | "major"
    status: str  # "pending_confirm" | "running" | "applied" | "rolled_back" | "failed" | "cancelled"
    requires_confirmation: bool
    reason: str
    spoken_summary: str
    touched_files: list[str] = field(default_factory=list)
    executor_id: str = ""
    snapshot_id: str = ""
    source: str = "voice"
    output_summary: str = ""
    error: str = ""
    finished_at: float | None = None


class EvolutionRunner:
    """Runs authorized L3 self-evolution proposals safely under Watchdog protection."""

    def __init__(
        self,
        project_root: Path,
        watchdog: EvolutionWatchdog,
        fleet: LocalFleetManager,
        notify_ui: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]] | None = None,
        runtime_dist_dir: Path | None = None,
    ) -> None:
        self.project_root = Path(project_root).resolve()
        self.runtime_dist_dir = Path(runtime_dist_dir).resolve() if runtime_dist_dir else None
        self.watchdog = watchdog
        self.fleet = fleet
        self._notify_ui = notify_ui
        self._proposals: dict[str, EvolutionProposal] = {}
        self._order: list[str] = []
        self._tasks: dict[str, asyncio.Task] = {}

    def list_proposals(self, limit: int = 20) -> list[dict[str, Any]]:
        ids = list(reversed(self._order[-limit:]))
        return [asdict(self._proposals[pid]) for pid in ids if pid in self._proposals]

    def get_proposal(self, proposal_id: str) -> dict[str, Any] | None:
        p = self._proposals.get(proposal_id)
        return asdict(p) if p else None

    def pick_executor(self, preferred: str = "") -> str:
        fleet = self.fleet.discover(force=False)
        avail = set(fleet.get("availableIds") or [])
        auth = fleet.get("authorization") or {}
        allowed = set(auth.get("allowedExecutors") or [])
        pool = (avail & allowed) if allowed else avail
        if preferred and preferred in pool:
            return preferred
        for cid in EXECUTOR_PRIORITY:
            if cid in pool:
                return cid
        return ""

    def _build_executor_prompt(self, prop: EvolutionProposal) -> str:
        protected = ", ".join(IMMUTABLE_PROTECTED_PATHS)
        hint_files = ", ".join(prop.touched_files) if prop.touched_files else "按需自行定位最小改动文件"
        return (
            f"你是 MyCraft（原 GameCraft）L3 自进化执行引擎。请直接在当前仓库完成用户需求，遵循最小改动原则。\n"
            f"用户需求: {prop.request}\n"
            f"参考目标文件: {hint_files}\n"
            f"硬性禁止修改以下不可变安全底座文件: {protected}\n"
            f"完成后只用 1-3 句中文总结修改了哪些文件与效果。"
        )

    async def propose(
        self,
        request: str,
        touched_files: list[str] | None = None,
        title: str = "",
        executor_id: str = "",
        source: str = "voice",
        auto_execute_if_allowed: bool = True,
    ) -> dict[str, Any]:
        req = (request or "").strip()
        if not req:
            return {"ok": False, "status": "invalid", "error": "缺少修改需求描述"}

        auth = self.fleet.get_authorization()
        if not auth.get("authorized"):
            fleet = self.fleet.discover(force=False)
            return {
                "ok": False,
                "status": "needs_authorization",
                "reason": "尚未获得用户授权使用本机模型执行自进化",
                "availableIds": fleet.get("availableIds", []),
            }

        files = [str(f).strip() for f in (touched_files or []) if str(f).strip()]
        risk = classify_change_risk(files, f"{title} {req}")
        if risk["tier"] == "blocked":
            return {"ok": False, "status": "blocked", "reason": risk["reason"], "blockedFiles": risk["blockedFiles"]}

        chosen = self.pick_executor(executor_id)
        if not chosen:
            return {"ok": False, "status": "no_executor", "reason": "当前没有可用且已授权的本机模型或 CLI 执行器"}

        policy = auth.get("policy") or "tiered"
        if policy == "autonomous":
            needs_confirm = False
        elif policy == "confirm_all":
            needs_confirm = True
        else:
            needs_confirm = bool(risk["requiresConfirmation"])

        pid = f"prop_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        clean_title = (title or req[:42]).strip()
        spoken = (
            f"准备执行{('重大' if risk['tier'] == 'major' else '轻量')}修改：{clean_title}，"
            f"使用 {chosen}。{'请确认后开始。' if needs_confirm else '已自动备份快照并开始执行。'}"
        )
        prop = EvolutionProposal(
            proposal_id=pid, created_at=time.time(), request=req, title=clean_title,
            tier=risk["tier"], status="pending_confirm", requires_confirmation=needs_confirm,
            reason=risk["reason"], spoken_summary=spoken, touched_files=files,
            executor_id=chosen, source=source,
        )
        self._proposals[pid] = prop
        self._order.append(pid)

        if not needs_confirm and auto_execute_if_allowed:
            return await self.confirm(pid, executor_id=chosen, wait=False)

        if self._notify_ui:
            await self._notify_ui("ui.evolution_proposal", {"proposal": asdict(prop)})
        return {"ok": True, "status": "pending_confirm", "proposal": asdict(prop)}

    def cancel(self, proposal_id: str) -> dict[str, Any]:
        prop = self._proposals.get(proposal_id)
        if not prop:
            return {"ok": False, "error": f"Proposal not found: {proposal_id}"}
        if prop.status != "pending_confirm":
            return {"ok": False, "error": f"Cannot cancel proposal in status: {prop.status}"}
        prop.status = "cancelled"
        prop.finished_at = time.time()
        return {"ok": True, "proposal": asdict(prop)}

    async def confirm(
        self, proposal_id: str, executor_id: str = "", wait: bool = False
    ) -> dict[str, Any]:
        prop = self._proposals.get(proposal_id)
        if not prop:
            return {"ok": False, "error": f"Proposal not found: {proposal_id}"}
        if prop.status not in ("pending_confirm",):
            return {"ok": False, "error": f"Proposal already in status: {prop.status}"}
        if executor_id:
            prop.executor_id = executor_id
        prop.status = "running"

        task = asyncio.create_task(self._execute_proposal(prop))
        self._tasks[proposal_id] = task
        if wait:
            await task
            return {"ok": prop.status == "applied", "status": prop.status, "proposal": asdict(prop)}
        return {"ok": True, "status": "running", "proposal": asdict(prop)}

    async def undo_last(self, reason: str = "用户一键撤回") -> dict[str, Any]:
        logs = self.watchdog.list_logs(limit=20)
        target = next((r for r in logs if r.get("status") in ("applied", "pending_verify")), None)
        if not target:
            return {"ok": False, "error": "没有可撤回的自进化快照"}
        res = self.watchdog.rollback(target["snapshot_id"], reason=reason, auto=False)
        rep = res.get("report") or {}
        touched = list(rep.get("restoredFiles") or []) + list(rep.get("removedFiles") or [])
        if any(f.startswith("frontend/") for f in touched):
            await asyncio.to_thread(self._rebuild_and_sync_frontend)
            if self._notify_ui:
                await self._notify_ui("ui.toast", {"message": f"↩️ 已撤回自进化：{target.get('title', '')}（正在刷新界面）"})
                await self._notify_ui("ui.reload", {})
        elif self._notify_ui:
            await self._notify_ui("ui.toast", {"message": f"↩️ 已撤回自进化：{target.get('title', '')}"})
        return res

    def _invoke_executor(self, prop: EvolutionProposal, prompt: str) -> tuple[int, str]:
        eid = prop.executor_id
        if eid.startswith("cli:"):
            bin_name = eid.split(":", 1)[1]
            exe = shutil.which(bin_name)
            if not exe:
                return 127, f"CLI not found: {bin_name}"
            cmd_map = {
                "claude": [exe, "-p", prompt],
                "codex": [exe, "exec", "-s", "workspace-write", "--skip-git-repo-check", prompt],
                "gemini": [exe, "-p", prompt],
                "opencode": [exe, "run", prompt],
                "aider": [exe, "--yes", "--message", prompt],
            }
            cmd = cmd_map.get(bin_name, [exe, prompt])
            r = subprocess.run(
                cmd, cwd=self.project_root, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=240,
            )
            out = (r.stdout or r.stderr or "").strip()
            return r.returncode, out[-2000:]
        return 1, f"Executor not yet supported for autonomous file editing: {eid}"

    def _verify_changes(self, touched_files: list[str]) -> tuple[bool, str]:
        py_files = [f for f in touched_files if f.endswith(".py") and (self.project_root / f).is_file()]
        for rel in py_files:
            try:
                py_compile.compile(str(self.project_root / rel), doraise=True)
            except Exception as exc:
                return False, f"Python syntax check failed in {rel}: {str(exc)[:400]}"
        if any(f.startswith("frontend/") for f in touched_files):
            fe_dir = self.project_root / "frontend"
            if (fe_dir / "node_modules").is_dir():
                r = subprocess.run(
                    ["npx", "tsc", "--noEmit"], cwd=fe_dir, shell=(os.name == "nt"),
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
                )
                if r.returncode != 0:
                    return False, f"TypeScript check failed: {(r.stdout or r.stderr)[:500]}"
                tmp_dir = fe_dir / ".esbuild-tmp"
                tmp_dir.mkdir(exist_ok=True)
                env = {**os.environ, "TEMP": str(tmp_dir), "TMP": str(tmp_dir)}
                try:
                    rb = subprocess.run(
                        ["npx", "vite", "build"], cwd=fe_dir, shell=(os.name == "nt"), env=env,
                        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
                    )
                finally:
                    shutil.rmtree(tmp_dir, ignore_errors=True)
                if rb.returncode != 0:
                    return False, f"Vite build failed: {(rb.stdout or rb.stderr)[:500]}"
                self._sync_frontend_dist()
        return True, "ok"

    def _sync_frontend_dist(self) -> bool:
        if not self.runtime_dist_dir:
            return False
        src_dist = (self.project_root / "frontend" / "dist").resolve()
        dst_dist = self.runtime_dist_dir.resolve()
        if not src_dist.is_dir() or src_dist == dst_dist:
            return False
        try:
            shutil.copytree(src_dist, dst_dist, dirs_exist_ok=True)
            return True
        except Exception:
            return False

    def _rebuild_and_sync_frontend(self) -> bool:
        ok, _ = self._verify_changes(["frontend/src/App.tsx"])
        return ok

    def _detect_git_dirty(self) -> list[str]:
        if not (self.project_root / ".git").exists():
            return []
        try:
            r = subprocess.run(
                ["git", "status", "--porcelain"], cwd=self.project_root,
                capture_output=True, text=True, timeout=5,
            )
            if r.returncode != 0:
                return []
            return [line[3:].strip() for line in r.stdout.splitlines() if len(line) > 3]
        except Exception:
            return []

    async def _execute_proposal(self, prop: EvolutionProposal) -> None:
        files_to_snap = list(prop.touched_files)
        for f in files_to_snap:
            if is_immutable_path(f):
                prop.status = "failed"
                prop.error = f"拒绝修改不可变安全文件: {f}"
                prop.finished_at = time.time()
                return

        snap = self.watchdog.create_snapshot(
            title=prop.title,
            touched_files=files_to_snap,
            intent=IntentSpec(goal=prop.title, user_request=prop.request, layer="source" if prop.tier == "major" else "overlay"),
            tier=prop.tier,
            executor=prop.executor_id,
        )
        prop.snapshot_id = snap["snapshot_id"]
        prompt = self._build_executor_prompt(prop)

        try:
            rc, output = await asyncio.to_thread(self._invoke_executor, prop, prompt)
            prop.output_summary = output[-800:]
            if rc != 0:
                self.watchdog.rollback(prop.snapshot_id, reason=f"执行器返回错误码 {rc}: {output[:300]}", auto=True)
                prop.status = "rolled_back"
                prop.error = f"执行失败并已自动回滚（退出码 {rc}）"
                if self._notify_ui:
                    await self._notify_ui("ui.toast", {"message": f"⚠️ 自进化失败已自动回滚：{prop.title}"})
                return

            changed = list(dict.fromkeys(files_to_snap + self._detect_git_dirty()))
            ok, msg = await asyncio.to_thread(self._verify_changes, changed)
            if not ok:
                self.watchdog.rollback(prop.snapshot_id, reason=msg, auto=True)
                prop.status = "rolled_back"
                prop.error = msg
                if self._notify_ui:
                    await self._notify_ui("ui.toast", {"message": f"🛡️ 自检未通过，已自动回滚：{msg[:80]}"})
                return

            prop.status = "applied"
            if self._notify_ui:
                if any(f.startswith("frontend/") for f in changed):
                    await self._notify_ui("ui.toast", {"message": f"✅ 自进化完成：{prop.title}（正在刷新界面）"})
                    await self._notify_ui("ui.reload", {})
                else:
                    self.watchdog.mark_healthy(prop.snapshot_id)
                    await self._notify_ui("ui.toast", {"message": f"✅ 自进化完成：{prop.title}（不满意可一键撤回）"})
            else:
                self.watchdog.mark_healthy(prop.snapshot_id)
        except Exception as exc:
            if prop.snapshot_id:
                self.watchdog.rollback(prop.snapshot_id, reason=str(exc), auto=True)
                prop.status = "rolled_back"
            else:
                prop.status = "failed"
            prop.error = str(exc)
        finally:
            prop.finished_at = time.time()
