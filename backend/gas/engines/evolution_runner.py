"""MyCraft Phase 2 — L3 Self-Evolution Execution Loop.

Coordinates: authorization check -> risk tiering (light auto-run vs major confirm)
-> watchdog pre-change snapshot -> local CLI / model execution -> syntax/build verification
-> auto-rollback on failure or hot-reload + health-check confirmation on success.
"""
from __future__ import annotations

import asyncio, json, os, py_compile, shutil, subprocess, sys, time, uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from gas.engines.evolution_watchdog import (
    EvolutionWatchdog,
    IMMUTABLE_PROTECTED_PATHS,
    IntentSpec,
    audit_actual_changes,
    classify_change_risk,
    is_immutable_path,
    is_path_escaping,
    is_sensitive_path,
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
    stage: str = "queued"
    diff_summary: str = ""
    attempted_executors: list[str] = field(default_factory=list)
    actual_changed_files: list[str] = field(default_factory=list)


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
        self._tx_lock = asyncio.Lock()
        self._active_snapshot_id: str | None = None
        self._last_merge_outcome: tuple[str, list[str]] = ("none", [])
        self.proposals_path = self.watchdog.evo_dir / "proposals.json"
        self._load_proposals()

    def _load_proposals(self) -> None:
        if not self.proposals_path.is_file():
            return
        try:
            raw = json.loads(self.proposals_path.read_text(encoding="utf-8"))
            items = raw.get("proposals") if isinstance(raw, dict) else raw
            if not isinstance(items, list):
                return
            dirty = False
            valid = set(EvolutionProposal.__dataclass_fields__.keys())
            for item in items[-200:]:
                if not isinstance(item, dict) or not item.get("proposal_id"):
                    continue
                prop = EvolutionProposal(**{k: v for k, v in item.items() if k in valid})
                if prop.status == "running":
                    prop.status = "failed"
                    prop.stage = "failed"
                    prop.error = prop.error or "上次自进化执行因进程重启中断"
                    prop.finished_at = prop.finished_at or time.time()
                    dirty = True
                self._proposals[prop.proposal_id] = prop
                self._order.append(prop.proposal_id)
            if dirty:
                self._save_proposals()
        except Exception:
            pass

    def _save_proposals(self) -> None:
        try:
            self.proposals_path.parent.mkdir(parents=True, exist_ok=True)
            rows = [asdict(self._proposals[pid]) for pid in self._order[-200:] if pid in self._proposals]
            tmp = self.proposals_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"proposals": rows}, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.proposals_path)
        except Exception:
            pass

    def list_proposals(self, limit: int = 20) -> list[dict[str, Any]]:
        ids = list(reversed(self._order[-limit:]))
        return [asdict(self._proposals[pid]) for pid in ids if pid in self._proposals]

    def get_proposal(self, proposal_id: str) -> dict[str, Any] | None:
        p = self._proposals.get(proposal_id)
        return asdict(p) if p else None

    def pick_executor_chain(self, preferred: str = "", cli_only: bool = False) -> list[str]:
        fleet = self.fleet.discover(force=False)
        avail = set(fleet.get("availableIds") or [])
        auth = fleet.get("authorization") or {}
        allowed = set(auth.get("allowedExecutors") or [])
        pool = (avail & allowed) if allowed else avail
        chain: list[str] = []
        if preferred and preferred in pool and (not cli_only or preferred.startswith("cli:")):
            chain.append(preferred)
        for cid in EXECUTOR_PRIORITY:
            if cid in pool and cid not in chain and (not cli_only or cid.startswith("cli:")):
                chain.append(cid)
        return chain

    def pick_executor(self, preferred: str = "", require_edit: bool = True) -> str:
        chain = self.pick_executor_chain(preferred=preferred, cli_only=require_edit)
        return chain[0] if chain else ""

    async def _set_stage(self, prop: EvolutionProposal, stage: str, detail: str = "") -> None:
        prop.stage = stage
        self._save_proposals()
        if self._notify_ui:
            try:
                await self._notify_ui("ui.evolution_progress", {
                    "proposalId": prop.proposal_id, "title": prop.title,
                    "stage": stage, "status": prop.status,
                    "executorId": prop.executor_id, "detail": detail,
                })
            except Exception:
                pass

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
        risk = classify_change_risk(files, f"{title} {req}", project_root=self.project_root)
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
        self._save_proposals()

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
        prop.stage = "cancelled"
        prop.finished_at = time.time()
        self._save_proposals()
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
            wt_dir: Path | None = None
            run_cwd = self.project_root
            if (self.project_root / ".git").exists():
                cand = Path(tempfile.mkdtemp(prefix="gas_evo_wt_"))
                wt = subprocess.run(["git", "worktree", "add", "--detach", str(cand), "HEAD"], cwd=self.project_root, capture_output=True, text=True, timeout=20)
                if wt.returncode != 0:
                    shutil.rmtree(cand, ignore_errors=True)
                    return 1, f"Isolated git worktree creation failed (refusing main-tree fallback): {(wt.stderr or wt.stdout or '').strip()[:300]}"
                wt_dir = cand
                run_cwd = wt_dir
            try:
                r = subprocess.run(cmd, cwd=run_cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240)
                out = (r.stdout or r.stderr or "").strip()
                if r.returncode == 0 and wt_dir is not None:
                    m_ok, m_err = self._merge_worktree_changes(wt_dir)
                    if not m_ok:
                        return 1, m_err
                return r.returncode, out[-2000:]
            except subprocess.TimeoutExpired:
                return 124, f"Executor timed out after 240s: {eid}"
            except Exception as exc:
                return 1, f"Executor launch error ({eid}): {exc}"
            finally:
                if wt_dir is not None:
                    subprocess.run(["git", "worktree", "remove", "--force", str(wt_dir)], cwd=self.project_root, capture_output=True, timeout=15)
                    shutil.rmtree(wt_dir, ignore_errors=True)
        return 1, f"Executor not yet supported for autonomous file editing: {eid}"

    def _merge_worktree_changes(self, wt_dir: Path) -> tuple[bool, str]:
        """Parse porcelain -z changes in wt_dir, check protected paths & main-workspace conflicts, then merge."""
        st = subprocess.run(["git", "status", "--porcelain", "-uall", "-z"], cwd=wt_dir, capture_output=True, timeout=10)
        tokens = [t for t in (st.stdout or b"").split(bytes([0])) if t]
        entries: list[tuple[str, str]] = []
        idx = 0
        while idx < len(tokens):
            raw = tokens[idx].decode("utf-8", errors="replace")
            code, rel = raw[:2], raw[3:]
            if "R" in code or "C" in code:
                idx += 2
                if "R" in code and idx - 1 < len(tokens):
                    entries.append(("D ", tokens[idx - 1].decode("utf-8", errors="replace")))
                entries.append(("M ", rel))
            else:
                idx += 1
                entries.append((code, rel))
        for _code, rel in entries:
            if is_path_escaping(rel, self.project_root) or is_immutable_path(rel) or is_sensitive_path(rel):
                self._last_merge_outcome = ("conflict", [])
                return False, f"Blocked worktree change to protected path: {rel}"
        for _code, rel in entries:
            df = self.project_root / rel
            head_r = subprocess.run(["git", "show", f"HEAD:{rel}"], cwd=self.project_root, capture_output=True, timeout=8)
            if head_r.returncode == 0:
                if not df.is_file() or df.read_bytes() != head_r.stdout:
                    self._last_merge_outcome = ("conflict", [])
                    return False, f"Merge conflict in main workspace (file modified concurrently): {rel}"
            else:
                sf = wt_dir / rel
                if df.is_file() and (not sf.is_file() or df.read_bytes() != sf.read_bytes()):
                    self._last_merge_outcome = ("conflict", [])
                    return False, f"Merge conflict in main workspace (untracked file exists): {rel}"
        merged_rels = [rel for _code, rel in entries]
        if self._active_snapshot_id and merged_rels:
            self.watchdog.ensure_files_snapshotted(self._active_snapshot_id, merged_rels)
        for code, rel in entries:
            sf, df = wt_dir / rel, self.project_root / rel
            if "D" in code and not sf.exists():
                if df.is_file():
                    df.unlink()
            elif sf.is_file():
                df.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(sf, df)
        self._last_merge_outcome = ("merged", merged_rels)
        return True, ""

    def _collect_diff_stat(self, files: list[str]) -> str:
        if not files or not (self.project_root / ".git").exists():
            return ""
        try:
            r = subprocess.run(
                ["git", "diff", "--stat", "--", *files[:40]],
                cwd=self.project_root, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=8,
            )
            return (r.stdout or "").strip()[-1000:] if r.returncode == 0 else ""
        except Exception:
            return ""

    def _revert_extra_files(self, extra_files: list[str]) -> None:
        """P0-01: Never delete or git-checkout unrelated files in the user's main workspace."""
        return None

    def _resolve_python_executable(self) -> str | None:
        """P1-02: Never invoke frozen GameCraft.exe as a Python interpreter."""
        if not getattr(sys, "frozen", False):
            return sys.executable
        env_py = os.environ.get("GAMECRAFT_PYTHON_EXE", "").strip()
        if env_py and Path(env_py).is_file():
            return env_py
        candidates = [
            self.project_root / ".venv" / "Scripts" / "python.exe",
            self.project_root / "venv" / "Scripts" / "python.exe",
            self.project_root / ".venv" / "bin" / "python",
            Path(os.environ.get("LOCALAPPDATA", "")) / "GameAgentStudio" / "venv" / "Scripts" / "python.exe",
        ]
        for c in candidates:
            if c.is_file():
                return str(c)
        return shutil.which("python") or shutil.which("python3")

    def _verify_changes(self, touched_files: list[str]) -> tuple[bool, str]:
        py_files = [f for f in touched_files if f.endswith(".py") and (self.project_root / f).is_file()]
        for rel in py_files:
            try:
                py_compile.compile(str(self.project_root / rel), doraise=True)
            except Exception as exc:
                return False, f"Python syntax check failed in {rel}: {str(exc)[:400]}"
        backend_py = [f for f in py_files if f.startswith("backend/")]
        if backend_py and (self.project_root / "backend" / "gas" / "app.py").is_file():
            py_exe = self._resolve_python_executable()
            if not py_exe:
                return False, "Frozen mode: no external Python interpreter found for backend verification"
            env = {
                **os.environ,
                "PYTHONPATH": f"{self.project_root}{os.pathsep}{self.project_root / 'backend'}",
                "GAMECRAFT_SKIP_NESTED_UNITTEST": "1",
            }
            ri = subprocess.run(
                [py_exe, "-c", "import gas.app; print('APP_IMPORT_OK')"],
                cwd=self.project_root, env=env, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=25,
            )
            if ri.returncode != 0 or "APP_IMPORT_OK" not in (ri.stdout or ""):
                return False, f"Backend app.py import check failed: {(ri.stderr or ri.stdout)[:500]}"
            if os.environ.get("GAMECRAFT_SKIP_NESTED_UNITTEST") != "1":
                mods = [
                    m for m, rel in (
                        ("backend.tests.test_evolution", "backend/tests/test_evolution.py"),
                        ("backend.tests.test_macos_packaging", "backend/tests/test_macos_packaging.py"),
                        ("backend.tests.test_wave1_recovery", "backend/tests/test_wave1_recovery.py"),
                        ("backend.tests.test_wave2_runtime", "backend/tests/test_wave2_runtime.py"),
                        ("backend.tests.test_wave3_hardening", "backend/tests/test_wave3_hardening.py"),
                        ("backend.tests.test_runtime_policy", "backend/tests/test_runtime_policy.py"),
                        ("backend.tests.test_engine_adapters", "backend/tests/test_engine_adapters.py"),
                        ("backend.tests.test_modeling_open_cloud", "backend/tests/test_modeling_open_cloud.py"),
                        ("backend.tests.test_voice_realtime", "backend/tests/test_voice_realtime.py"),
                        ("backend.tests.test_updater", "backend/tests/test_updater.py"),
                    ) if (self.project_root / rel).is_file()
                ]
                if mods:
                    rt = subprocess.run(
                        [py_exe, "-m", "unittest", *mods],
                        cwd=self.project_root, env=env, capture_output=True, text=True,
                        encoding="utf-8", errors="replace", timeout=90,
                    )
                    if rt.returncode != 0:
                        return False, f"Backend regression tests failed: {(rt.stderr or rt.stdout)[-600:]}"
        fe_touched = any(f.startswith("frontend/") for f in touched_files)
        api_contract_touched = any(
            f in ("backend/gas/app.py", "backend/gas/engines/control_plane.py", "backend/gas/engines/voice_adapter.py")
            for f in touched_files
        )
        if fe_touched or api_contract_touched:
            fe_dir = self.project_root / "frontend"
            if (fe_dir / "node_modules").is_dir():
                r = subprocess.run(
                    ["npx", "tsc", "--noEmit"], cwd=fe_dir, shell=(os.name == "nt"),
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
                )
                if r.returncode != 0:
                    return False, f"TypeScript check failed: {(r.stdout or r.stderr)[:500]}"
                if not fe_touched:
                    return True, "ok"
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
                if not self._sync_frontend_dist():
                    return False, "Frontend dist A/B publish or runtime sync failed"
            elif fe_touched:
                return False, "Frontend node_modules missing; cannot verify or build frontend"
        return True, "ok"

    def _sync_frontend_dist(self) -> bool:
        src_dist = (self.project_root / "frontend" / "dist").resolve()
        if not (src_dist / "index.html").is_file():
            return False
        pub = self.watchdog.publish_frontend_dist(src_dist)
        if not pub.get("ok"):
            return False
        if self.runtime_dist_dir:
            dst_dist = self.runtime_dist_dir.resolve()
            if src_dist != dst_dist:
                try:
                    shutil.copytree(src_dist, dst_dist, dirs_exist_ok=True)
                except Exception:
                    return False
        return True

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

    async def _run_with_fallback(
        self, prop: EvolutionProposal, prompt: str, files_to_snap: list[str], pre_dirty: set[str],
    ) -> tuple[int, str]:
        candidates = self.pick_executor_chain(preferred=prop.executor_id, cli_only=True)
        if not candidates and prop.executor_id:
            candidates = [prop.executor_id]
        candidates = candidates[:3]
        rc, output = 1, "No available executor"
        prop.attempted_executors = []
        for idx, cid in enumerate(candidates):
            prop.executor_id = cid
            self._active_snapshot_id = prop.snapshot_id
            self._last_merge_outcome = ("none", [])
            prop.attempted_executors.append(cid)
            tag = f"（第 {idx + 1} 顺位容灾切换）" if idx > 0 else ""
            await self._set_stage(prop, "executing", f"调用执行器 {cid}{tag}")
            rc, output = await asyncio.to_thread(self._invoke_executor, prop, prompt)
            prop.output_summary = output[-800:]
            if rc == 0:
                break
            if idx + 1 < len(candidates):
                if self._last_merge_outcome[0] == "conflict":
                    self.watchdog.discard_unapplied_snapshot(prop.snapshot_id, reason=f"执行器 {cid} 合并冲突({rc})，切换备用执行器")
                else:
                    self.watchdog.rollback(prop.snapshot_id, reason=f"执行器 {cid} 失败({rc})，切换备用执行器", auto=True)
                snap = self.watchdog.create_snapshot(
                    title=prop.title, touched_files=files_to_snap,
                    intent=IntentSpec(goal=prop.title, user_request=prop.request, layer="source" if prop.tier == "major" else "overlay"),
                    tier=prop.tier, executor=candidates[idx + 1],
                )
                prop.snapshot_id = snap["snapshot_id"]
        return rc, output

    async def _abort_proposal(self, prop: EvolutionProposal, reason: str, toast: str, extra: list[str] | None = None) -> None:
        rb: dict[str, Any] | None = None
        if prop.snapshot_id:
            rb = self.watchdog.rollback(prop.snapshot_id, reason=reason, auto=True)
        final_status = "rolled_back" if (not rb or rb.get("ok")) else str(rb.get("status") or "recovery_failed")
        prop.status = final_status
        prop.error = reason
        await self._set_stage(prop, final_status, reason)
        if self._notify_ui:
            await self._notify_ui("ui.toast", {"message": toast})

    async def _execute_proposal(self, prop: EvolutionProposal) -> None:
        async with self._tx_lock:
            await self._execute_proposal_locked(prop)

    async def _execute_proposal_locked(self, prop: EvolutionProposal) -> None:
        files_to_snap = list(prop.touched_files)
        for f in files_to_snap:
            if is_path_escaping(f, self.project_root) or is_immutable_path(f) or is_sensitive_path(f):
                prop.status = prop.stage = "failed"
                prop.error = f"拒绝修改受保护/敏感/越界文件: {f}"
                prop.finished_at = time.time()
                self._save_proposals()
                return
        await self._set_stage(prop, "snapshot", "创建安全快照")
        pre_dirty = set(await asyncio.to_thread(self._detect_git_dirty))
        snap = await asyncio.to_thread(
            self.watchdog.create_snapshot,
            title=prop.title, touched_files=files_to_snap,
            intent=IntentSpec(goal=prop.title, user_request=prop.request, layer="source" if prop.tier == "major" else "overlay"),
            tier=prop.tier, executor=prop.executor_id,
        )
        prop.snapshot_id = snap["snapshot_id"]
        prompt = self._build_executor_prompt(prop)
        try:
            self._active_snapshot_id = prop.snapshot_id
            self._last_merge_outcome = ("none", [])
            rc, _ = await self._run_with_fallback(prop, prompt, files_to_snap, pre_dirty)
            merge_state, merged_files = self._last_merge_outcome
            if merge_state == "conflict":
                prop.actual_changed_files = []
                if prop.snapshot_id:
                    self.watchdog.discard_unapplied_snapshot(prop.snapshot_id, reason=prop.output_summary or "merge conflict")
                prop.status = prop.stage = "failed"
                prop.error = prop.output_summary or "合并冲突，已保留主工作区用户修改"
                await self._set_stage(prop, "failed", prop.error[:120])
                if self._notify_ui:
                    await self._notify_ui("ui.toast", {"message": f"⚠️ 合并冲突已中止（用户文件已保留）：{prop.title}"})
                return
            if merge_state == "merged":
                changed = list(dict.fromkeys(merged_files))
                extra = []
            else:
                new_dirty = sorted(set(await asyncio.to_thread(self._detect_git_dirty)) - pre_dirty)
                changed = list(dict.fromkeys(files_to_snap + new_dirty))
                extra = [f for f in new_dirty if f not in files_to_snap]
            prop.actual_changed_files = changed
            if rc != 0:
                msg = f"执行失败已回滚(码 {rc}, 已试 {','.join(prop.attempted_executors)})"
                await self._abort_proposal(prop, msg, f"⚠️ 自进化失败已回滚：{prop.title}", None)
                return
            if prop.snapshot_id and extra:
                self.watchdog.record_post_change_files(prop.snapshot_id, extra)
            await self._set_stage(prop, "auditing", f"复查改动边界({len(changed)}文件)")
            audit_ok, audit_msg, _ = audit_actual_changes(changed, prop.tier, project_root=self.project_root)
            if not audit_ok:
                await self._abort_proposal(prop, audit_msg, f"🛡️ 越界拦截已回滚：{audit_msg[:80]}", extra)
                return
            prop.diff_summary = await asyncio.to_thread(self._collect_diff_stat, changed)
            await self._set_stage(prop, "verifying", "运行后端回归与前端类型验收")
            ok, msg = await asyncio.to_thread(self._verify_changes, changed)
            if not ok:
                await self._abort_proposal(prop, msg, f"🛡️ 自检未通过已回滚：{msg[:80]}", extra)
                return
            prop.status = "applied"
            await self._set_stage(prop, "applied", "验收通过")
            if self._notify_ui:
                if any(f.startswith("frontend/") for f in changed):
                    await self._notify_ui("ui.toast", {"message": f"✅ 自进化完成：{prop.title}（正在刷新）"})
                    await self._notify_ui("ui.reload", {})
                else:
                    self.watchdog.mark_healthy(prop.snapshot_id)
                    await self._notify_ui("ui.toast", {"message": f"✅ 自进化完成：{prop.title}（可一键撤回）"})
            else:
                self.watchdog.mark_healthy(prop.snapshot_id)
        except Exception as exc:
            if prop.snapshot_id:
                self.watchdog.rollback(prop.snapshot_id, reason=str(exc), auto=True)
                prop.status = prop.stage = "rolled_back"
            else:
                prop.status = prop.stage = "failed"
            prop.error = str(exc)
        finally:
            prop.finished_at = time.time()
            self._save_proposals()
