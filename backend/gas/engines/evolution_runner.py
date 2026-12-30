"""GameCraft Phase 2 — L3 Self-Evolution Execution Loop.

Coordinates: authorization check -> risk tiering (light auto-run vs major confirm)
-> watchdog pre-change snapshot -> local CLI / model execution -> syntax/build verification
-> auto-rollback on failure or hot-reload + health-check confirmation on success.
"""
from __future__ import annotations

import asyncio, json, os, py_compile, shutil, subprocess, sys, tempfile, time, uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from gas.bootstrap_recovery import file_version, replace_file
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

# Only these fixed command prefixes can edit an isolated worktree.
_CLI_COMMANDS: dict[str, tuple[str, ...]] = {
    "cli:claude": ("claude", "-p"),
    "cli:codex": ("codex", "exec", "-s", "workspace-write", "--skip-git-repo-check"),
    "cli:opencode": ("opencode", "run"),
    "cli:gemini": ("gemini", "-p"),
    "cli:aider": ("aider", "--yes", "--no-auto-commits", "--message"),
}
EXECUTOR_PRIORITY: tuple[str, ...] = (
    *_CLI_COMMANDS,
    "local:ollama",
    "local:lmstudio",
    "api:gemini",
    "api:openai",
    "api:anthropic",
)
_EXECUTOR_DENIED = "指定的 CLI 执行器不可用或未获授权"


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
        report = self.watchdog.get_status().get("lastRecoveryReport")
        if report and report.get("bootstrap"):
            self.sync_recovery(report)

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

    def _authorization(self) -> dict[str, Any]:
        auth = self.fleet.get_authorization()
        if not isinstance(auth, dict) or auth.get("authorized") is not True:
            return {}
        allowed = auth.get("allowedExecutors", [])
        if not isinstance(allowed, list) or not all(isinstance(e, str) and e.strip() for e in allowed):
            return {}
        return auth

    def _discovered_ids(self) -> list[str]:
        try:
            fleet = self.fleet.discover(force=False)
        except (OSError, ValueError, subprocess.SubprocessError):
            return []
        available = fleet.get("availableIds") if isinstance(fleet, dict) else None
        if not isinstance(available, list) or not all(isinstance(e, str) for e in available):
            return []
        return available

    def _available_executors(self) -> set[str]:
        if not self._authorization():
            return set()
        available = self._discovered_ids()
        # Discovery can take time. Re-read the live grant before using the result.
        auth = self._authorization()
        if not auth:
            return set()
        # An empty fleet preference allows all discovered, supported executors.
        allowed = auth.get("allowedExecutors", [])
        return set(available).intersection(allowed) if allowed else set(available)

    def pick_executor_chain(self, preferred: str = "", cli_only: bool = False) -> list[str]:
        pool = self._available_executors()
        priority = _CLI_COMMANDS if cli_only else EXECUTOR_PRIORITY
        chain = [cid for cid in priority if cid in pool]
        if preferred in chain:
            chain.remove(preferred)
            chain.insert(0, preferred)
        return chain

    def pick_executor(self, preferred: str = "", require_edit: bool = True) -> str:
        chain = self.pick_executor_chain(preferred=preferred, cli_only=require_edit)
        return chain[0] if chain else ""

    def _can_execute(self, eid: str) -> bool:
        # A preferred executor is a hint to the picker, but confirmation binds an exact ID.
        return isinstance(eid, str) and bool(eid) and self.pick_executor(eid) == eid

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
            f"你是 GameCraftL3 自进化执行引擎。请直接在当前仓库完成用户需求，遵循最小改动原则。\n"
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
        if not isinstance(executor_id, str):
            return {"ok": False, "status": "invalid", "error": "执行器 ID 必须为字符串"}

        auth = self._authorization()
        if not auth:
            return {
                "ok": False,
                "status": "needs_authorization",
                "reason": "尚未获得用户授权使用本机模型执行自进化",
                "availableIds": self._discovered_ids(),
            }

        files = [str(f).strip() for f in (touched_files or []) if str(f).strip()]
        risk = classify_change_risk(files, f"{title} {req}", project_root=self.project_root)
        if risk["tier"] == "blocked":
            return {"ok": False, "status": "blocked", "reason": risk["reason"], "blockedFiles": risk["blockedFiles"]}

        if not auto_execute_if_allowed and executor_id:
            # A draft can name a fleet CLI. Confirm must independently select a supported editor.
            chosen = executor_id if executor_id.startswith("cli:") and executor_id in self._available_executors() else ""
        else:
            chosen = self.pick_executor(executor_id)
        if not chosen or (executor_id and chosen != executor_id):
            return {"ok": False, "status": "no_executor", "reason": "当前没有可用且已授权的本机模型或 CLI 执行器"}

        policy = auth.get("policy") or "tiered"
        if not auto_execute_if_allowed:
            needs_confirm = True
        elif policy == "autonomous":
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

        if self._notify_ui and source != "console":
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
        if not self._authorization():
            return {"ok": False, "status": "needs_authorization", "error": "尚未获得用户授权使用本机模型执行自进化"}
        selected = prop.executor_id if executor_id == "" else executor_id
        if not self._can_execute(selected):
            return {"ok": False, "status": "no_executor", "error": _EXECUTOR_DENIED}
        prop.executor_id = selected
        prop.status = "running"

        task = asyncio.create_task(self._execute_proposal(prop))
        self._tasks[proposal_id] = task
        if wait:
            await task
            return {"ok": prop.status == "applied", "status": prop.status, "proposal": asdict(prop)}
        return {"ok": True, "status": "running", "proposal": asdict(prop)}

    async def undo_last(self, reason: str = "用户一键撤回", *, snapshot_id: str = "") -> dict[str, Any]:
        async with self._tx_lock:
            logs = await asyncio.to_thread(self.watchdog.list_logs, limit=500 if snapshot_id else 20)
            target = next((row for row in logs if (not snapshot_id or row["snapshot_id"] == snapshot_id)
                           and row["status"] in ("applied", "pending_verify", "recovery_failed", "partial_rollback")), None)
            if not target:
                return {"ok": False, "error": "没有可撤回的自进化快照"}
            result = await asyncio.to_thread(self.watchdog.rollback, target["snapshot_id"], reason=reason)
            self.sync_recovery(result["report"])
            if self._notify_ui:
                message = f"已撤回自进化：{target['title']}" if result["ok"] else result["report"]["reason"]
                await self._notify_ui("ui.toast", {"message": message})
                if result["report"].get("frontendSlotRolledBack"):
                    await self._notify_ui("ui.reload", {})
            return result

    async def report_fatal_error(self, error: str, stack: str, snapshot_id: str) -> dict[str, Any]:
        async with self._tx_lock:
            result = await asyncio.to_thread(self.watchdog.report_fatal_error, error, stack, snapshot_id)
            if report := result.get("report"):
                self.sync_recovery(report)
                if self._notify_ui and report.get("frontendSlotRolledBack"):
                    await self._notify_ui("ui.reload", {})
            return result

    def sync_recovery(self, report: dict[str, Any]) -> None:
        for prop in self._proposals.values():
            if prop.snapshot_id and prop.snapshot_id == report.get("snapshotId"):
                prop.status = prop.stage = report["status"]
                if not report["rolledBack"]:
                    prop.error = report["reason"]
                self._save_proposals()
                break

    def _invoke_executor(self, prop: EvolutionProposal, prompt: str) -> tuple[int, str]:
        eid = prop.executor_id
        command = _CLI_COMMANDS.get(eid) if isinstance(eid, str) else None
        if not command or eid not in self._available_executors():
            return 1, _EXECUTOR_DENIED
        if not (self.project_root / ".git").exists():
            return 1, "需要 Git 工作区才能隔离自进化修改，未写入任何文件"
        bin_name, *args = command
        exe = shutil.which(bin_name)
        if not exe:
            return 127, f"CLI not found: {bin_name}"
        wt_dir = Path(tempfile.mkdtemp(prefix="gas_evo_wt_"))
        try:
            wt = subprocess.run(["git", "worktree", "add", "--detach", str(wt_dir), "HEAD"], cwd=self.project_root, capture_output=True, text=True, timeout=20)
            if wt.returncode != 0:
                return 1, f"Isolated git worktree creation failed (refusing main-tree fallback): {(wt.stderr or wt.stdout or '').strip()[:300]}"
            if eid not in self._available_executors():
                return 1, _EXECUTOR_DENIED
            r = subprocess.run([exe, *args, prompt], cwd=wt_dir, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240)
            out = (r.stdout or r.stderr or "").strip()
            if r.returncode == 0:
                m_ok, m_err = self._merge_worktree_changes(wt_dir)
                if not m_ok:
                    return 1, m_err
            return r.returncode, out[-2000:]
        except subprocess.TimeoutExpired:
            return 124, f"Executor timed out after 240s: {eid}"
        except Exception as exc:
            return 1, f"Executor launch error ({eid}): {exc}"
        finally:
            if (wt_dir / ".git").exists():
                subprocess.run(["git", "worktree", "remove", "--force", str(wt_dir)], cwd=self.project_root, capture_output=True, timeout=15)
            shutil.rmtree(wt_dir, ignore_errors=True)

    def _merge_worktree_changes(self, wt_dir: Path) -> tuple[bool, str]:
        """Parse porcelain -z changes in wt_dir, check protected paths & main-workspace conflicts, then merge."""
        st = subprocess.run(["git", "status", "--porcelain", "-uall", "-z"], cwd=wt_dir, capture_output=True, timeout=10)
        if st.returncode:
            return False, "Cannot inspect isolated changes"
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
        originals = {rel: file_version(self.project_root / rel) for _, rel in entries}
        for _code, rel in entries:
            df = self.project_root / rel
            head_r = subprocess.run(["git", "show", f"HEAD:{rel}"], cwd=wt_dir, capture_output=True, timeout=8)
            if head_r.returncode == 0:
                if not df.is_file() or df.read_bytes() != head_r.stdout:
                    self._last_merge_outcome = ("conflict", [])
                    return False, f"Merge conflict in main workspace (file modified concurrently): {rel}"
            else:
                sf = wt_dir / rel
                if df.is_file() and (not sf.is_file() or df.read_bytes() != sf.read_bytes()):
                    self._last_merge_outcome = ("conflict", [])
                    return False, f"Merge conflict in main workspace (untracked file exists): {rel}"
        changes = {rel: file_version(wt_dir / rel) for _, rel in entries}
        if self._active_snapshot_id and changes:
            try:
                self.watchdog.prepare_merge(self._active_snapshot_id, originals)
            except FileExistsError as exc:
                self._last_merge_outcome = ("conflict", [])
                return False, f"Merge conflict before write: {exc}"
        merged: list[str] = []
        self._last_merge_outcome = ("merged", merged)
        for rel, version in changes.items():
            if originals[rel] == version:
                continue
            if self._active_snapshot_id:
                self.watchdog.begin_write(self._active_snapshot_id, rel)
            replace_file(wt_dir / rel if version is not None else None, self.project_root / rel, originals[rel])
            merged.append(rel)
            if self._active_snapshot_id:
                self.watchdog.record_write(self._active_snapshot_id, rel, version)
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

    def _resolve_python_executable(self) -> str | None:
        """P1-02: Never invoke frozen GameCraft.exe as a Python interpreter."""
        if not getattr(sys, "frozen", False):
            return sys.executable
        env_py = os.environ.get("GAMECRAFT_PYTHON_EXE", "").strip()
        if env_py and Path(env_py).is_file():
            return env_py
        candidates = [
            self.project_root / ".venv-mac" / "bin" / "python",
            self.project_root / ".venv" / "Scripts" / "python.exe",
            self.project_root / "venv" / "Scripts" / "python.exe",
            self.project_root / ".venv" / "bin" / "python",
            Path(os.environ.get("LOCALAPPDATA", "")) / "GameCraft" / "venv" / "Scripts" / "python.exe",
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
                        ("backend.tests.test_voice_navigation", "backend/tests/test_voice_navigation.py"),
                        ("backend.tests.test_entity_inspector", "backend/tests/test_entity_inspector.py"),
                        ("backend.tests.test_voice_session", "backend/tests/test_voice_session.py"),
                        ("backend.tests.test_updater", "backend/tests/test_updater.py"),
                    ) if (self.project_root / rel).is_file()
                ]
                mods.extend(
                    f"backend.tests.{path.stem}"
                    for path in sorted((self.project_root / "backend/tests").glob("test_batch*.py"))
                )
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
                with tempfile.TemporaryDirectory(prefix="gas-evo-build-") as temp:
                    output = Path(temp) / "dist"
                    rb = subprocess.run(
                        ["npx", "vite", "build", "--outDir", str(output)], cwd=fe_dir, shell=(os.name == "nt"),
                        env={**os.environ, "TEMP": temp, "TMP": temp},
                        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
                    )
                    if rb.returncode != 0:
                        return False, f"Vite build failed: {(rb.stdout or rb.stderr)[:500]}"
                    if not self._sync_frontend_dist(output):
                        return False, "Frontend dist A/B publish failed"
            elif fe_touched:
                return False, "Frontend node_modules missing; cannot verify or build frontend"
        return True, "ok"

    def _sync_frontend_dist(self, built: Path | None = None) -> bool:
        source = built or self.project_root / "frontend" / "dist"
        return bool(self.watchdog.publish_frontend_dist(source).get("ok"))

    async def _run_with_fallback(
        self, prop: EvolutionProposal, prompt: str, files_to_snap: list[str],
    ) -> tuple[int, str]:
        prop.attempted_executors = []
        for idx in range(3):
            cid = prop.executor_id
            self._active_snapshot_id = prop.snapshot_id
            self._last_merge_outcome = ("none", [])
            tag = f"（第 {idx + 1} 顺位容灾切换）" if idx > 0 else ""
            await self._set_stage(prop, "executing", f"调用执行器 {cid}{tag}")
            if not self._can_execute(cid):
                prop.output_summary = _EXECUTOR_DENIED
                return 1, prop.output_summary
            prop.attempted_executors.append(cid)
            rc, output = await asyncio.to_thread(self._invoke_executor, prop, prompt)
            prop.output_summary = output[-800:]
            if rc == 0 or self._last_merge_outcome[0] == "merged" or idx == 2:
                break
            candidates = self.pick_executor_chain(cli_only=True)
            if cid not in candidates:
                break
            fallback = next((eid for eid in candidates if eid not in prop.attempted_executors), None)
            if not fallback:
                break
            self.watchdog.discard_unapplied_snapshot(prop.snapshot_id, reason=f"执行器 {cid} 未合并，切换备用执行器")
            snap = await asyncio.to_thread(
                self.watchdog.create_snapshot, title=prop.title, touched_files=files_to_snap,
                intent=IntentSpec(goal=prop.title, user_request=prop.request, layer="source" if prop.tier == "major" else "overlay"),
                tier=prop.tier, executor=fallback, managed=True,
            )
            prop.snapshot_id = snap["snapshot_id"]
            prop.executor_id = fallback
        return rc, output

    async def _abort_proposal(self, prop: EvolutionProposal, reason: str) -> None:
        if self._last_merge_outcome[0] != "merged":
            self.watchdog.discard_unapplied_snapshot(prop.snapshot_id, reason=reason)
            prop.status = "failed"
            prop.error = f"未合并，主工作区已保留：{reason}"
        else:
            result = await asyncio.to_thread(self.watchdog.rollback, prop.snapshot_id, reason=reason, auto=True)
            prop.status = result["status"]
            prop.error = f"已回滚：{reason}" if result["ok"] else result["report"]["reason"]
        await self._set_stage(prop, prop.status, prop.error)
        if self._notify_ui:
            await self._notify_ui("ui.toast", {"message": prop.error})

    async def confirm_frontend(self, snapshot_id: str, info: dict[str, Any]) -> dict[str, Any]:
        async with self._tx_lock:
            result = await asyncio.to_thread(self.watchdog.confirm_frontend, snapshot_id, info)
        if result.get("activeSnapshotId") == snapshot_id:
            for prop in self._proposals.values():
                if prop.snapshot_id == snapshot_id and prop.status == "pending_verify":
                    prop.status = "applied"
                    await self._set_stage(prop, "applied", "页面已加载并验收")
                    break
        return result

    async def _execute_proposal(self, prop: EvolutionProposal) -> None:
        async with self._tx_lock:
            await self._execute_proposal_locked(prop)

    async def _execute_proposal_locked(self, prop: EvolutionProposal) -> None:
        if not self._can_execute(prop.executor_id):
            prop.status = prop.stage = "failed"
            prop.error = _EXECUTOR_DENIED
            prop.finished_at = time.time()
            self._save_proposals()
            return
        files_to_snap = list(prop.touched_files)
        for f in files_to_snap:
            if is_path_escaping(f, self.project_root) or is_immutable_path(f) or is_sensitive_path(f):
                prop.status = prop.stage = "failed"
                prop.error = f"拒绝修改受保护/敏感/越界文件: {f}"
                prop.finished_at = time.time()
                self._save_proposals()
                return
        await self._set_stage(prop, "snapshot", "创建安全快照")
        if (await asyncio.to_thread(self.watchdog.get_status)).get("pendingVerifySnapshotId"):
            prop.status = prop.stage = "failed"
            prop.error = "上次修改仍待验收或恢复，请先处理该快照"
            self._save_proposals()
            return
        snap = await asyncio.to_thread(
            self.watchdog.create_snapshot,
            title=prop.title, touched_files=files_to_snap,
            intent=IntentSpec(goal=prop.title, user_request=prop.request, layer="source" if prop.tier == "major" else "overlay"),
            tier=prop.tier, executor=prop.executor_id, managed=True,
        )
        prop.snapshot_id = snap["snapshot_id"]
        prompt = self._build_executor_prompt(prop)
        try:
            self._active_snapshot_id = prop.snapshot_id
            self._last_merge_outcome = ("none", [])
            rc, _ = await self._run_with_fallback(prop, prompt, files_to_snap)
            merge_state, merged_files = self._last_merge_outcome
            if rc:
                await self._abort_proposal(prop, prop.output_summary[:180] or f"执行失败（{rc}）")
                return
            if merge_state == "none" and not (self.project_root / ".git").exists():
                await asyncio.to_thread(self.watchdog.record_post_change_files, prop.snapshot_id, [])
                self._last_merge_outcome = ("merged", files_to_snap)
                merged_files = files_to_snap
            changed = list(dict.fromkeys(merged_files))
            prop.actual_changed_files = changed
            if not changed:
                await self._abort_proposal(prop, "执行器未产生可验收的修改")
                return
            await self._set_stage(prop, "auditing", f"复查改动边界({len(changed)}文件)")
            audit_ok, audit_msg, _ = audit_actual_changes(changed, prop.tier, project_root=self.project_root)
            if not audit_ok:
                await self._abort_proposal(prop, audit_msg)
                return
            prop.diff_summary = await asyncio.to_thread(self._collect_diff_stat, changed)
            await self._set_stage(prop, "verifying", "运行后端回归与前端类型验收")
            ok, msg = await asyncio.to_thread(self._verify_changes, changed)
            if not ok:
                await self._abort_proposal(prop, msg)
                return
            if await asyncio.to_thread(self.watchdog.verify_written_files, prop.snapshot_id):
                await self._abort_proposal(prop, "验收期间文件已变化")
                return
            if self._notify_ui and any(name.startswith("frontend/") for name in changed):
                prop.status = "pending_verify"
                await self._set_stage(prop, prop.status, "等待新页面加载确认")
                await self._notify_ui("ui.reload", {})
            else:
                confirmed = await asyncio.to_thread(self.watchdog.mark_healthy, prop.snapshot_id)
                if confirmed.get("activeSnapshotId") != prop.snapshot_id:
                    raise RuntimeError("快照验收未确认")
                prop.status = "applied"
                await self._set_stage(prop, "applied", "验收通过")
                if self._notify_ui:
                    await self._notify_ui("ui.toast", {"message": f"自进化完成：{prop.title}（可一键撤回）"})
        except Exception as exc:
            if prop.status == "running" or prop.status == "pending_verify":
                await self._abort_proposal(prop, str(exc))
        finally:
            self._active_snapshot_id = None
            prop.finished_at = time.time()
            self._save_proposals()
