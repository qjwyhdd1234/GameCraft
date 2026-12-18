"""MyCraft Phase 1 — Immutable Safety Watchdog, Snapshot Time-Machine & Evolution Log."""
from __future__ import annotations

import json, os, shutil, subprocess, time, uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

IMMUTABLE_PROTECTED_PATHS: tuple[str, ...] = (
    "backend/gas/engines/evolution_watchdog.py",
    "backend/gas/engines/local_fleet.py",
    "backend/gas/engines/control_plane.py",
    "backend/gas/engines/evolution_runner.py",
    "backend/gas/engines/overlay_loader.py",
    "backend/gas/engines/base_upgrader.py",
)
LIGHT_PATH_PREFIXES: tuple[str, ...] = ("evolution/", "frontend/src/styles.css", "knowledge/")

def _norm_rel(path: str) -> str:
    return path.replace("\\", "/").lstrip("./").strip()

def is_immutable_path(rel_path: str) -> bool:
    norm = _norm_rel(rel_path).lower()
    return any(norm == p.lower() for p in IMMUTABLE_PROTECTED_PATHS)

def classify_change_risk(touched_files: list[str] | None = None, description: str = "") -> dict[str, Any]:
    files = [_norm_rel(f) for f in (touched_files or []) if str(f).strip()]
    blocked = [f for f in files if is_immutable_path(f)]
    if blocked:
        return {"tier": "blocked", "requiresConfirmation": True, "blockedFiles": blocked,
                "reason": f"触及不可变安全底座文件，禁止自进化修改: {', '.join(blocked)}"}
    desc_l = (description or "").lower()
    major_kw = ("依赖", "install", "pip ", "npm ", "package.json", "pyproject.toml",
                "权限", "auth", "token", "密钥", "删除", "delete", "重构", "架构",
                "路由", "api", "后端", "数据库", "sqlite", "voice_realtime", "orchestrator")
    if any(k in desc_l for k in major_kw):
        return {"tier": "major", "requiresConfirmation": True, "blockedFiles": [],
                "reason": "涉及核心逻辑、依赖或权限变更，需用户确认后执行"}
    if not files or (len(files) <= 2 and all(
        any(f.startswith(p) for p in LIGHT_PATH_PREFIXES) or f.endswith((".css", ".json", ".md"))
        for f in files
    )):
        return {"tier": "light", "requiresConfirmation": False, "blockedFiles": [],
                "reason": "轻量样式/配置或独立扩展层修改，可自动快照后直接生效并支持一键撤回"}
    return {"tier": "major", "requiresConfirmation": True, "blockedFiles": [],
            "reason": f"涉及 {len(files)} 个源码文件修改，需先展示计划并经用户确认"}

@dataclass
class IntentSpec:
    goal: str
    user_request: str = ""
    acceptance_criteria: list[str] = field(default_factory=list)
    layer: str = "overlay"
    notes: str = ""

@dataclass
class EvolutionRecord:
    snapshot_id: str
    created_at: float
    title: str
    tier: str
    status: str
    base_version: str
    git_head: str = ""
    touched_files: list[str] = field(default_factory=list)
    intent: dict[str, Any] = field(default_factory=dict)
    executor: str = ""
    error: str = ""
    rolled_back_at: float | None = None

class EvolutionWatchdog:
    def __init__(self, project_root: Path, data_dir: Path, base_version: str = "0.10") -> None:
        self.project_root = Path(project_root).resolve()
        self.data_dir = Path(data_dir).resolve()
        self.base_version = base_version
        self.evo_dir = self.data_dir / "evolution"
        self.snapshots_dir = self.evo_dir / "snapshots"
        self.overlays_dir = self.evo_dir / "overlays"
        self.log_path = self.evo_dir / "logs.jsonl"
        self.state_path = self.evo_dir / "watchdog_state.json"
        for d in (self.evo_dir, self.snapshots_dir, self.overlays_dir):
            d.mkdir(parents=True, exist_ok=True)
        self._state: dict[str, Any] = self._load_state()
        self._startup_checked = False
        self._boot_recovery_triggered = False
        self.check_and_recover_on_startup()

    def _load_state(self) -> dict[str, Any]:
        if self.state_path.is_file():
            try:
                return json.loads(self.state_path.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {
            "baseVersion": self.base_version, "activeSnapshotId": None,
            "pendingVerifySnapshotId": None, "lastHealthyAt": None,
            "lastRecoveryReport": None, "bootCount": 0,
        }

    def _save_state(self) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.state_path)

    def check_and_recover_on_startup(self) -> dict[str, Any] | None:
        if self._startup_checked:
            return self._state.get("lastRecoveryReport") if self._boot_recovery_triggered else None
        self._startup_checked = True
        self._state["bootCount"] = int(self._state.get("bootCount") or 0) + 1
        self._state["baseVersion"] = self.base_version
        pending_id = self._state.get("pendingVerifySnapshotId")
        if pending_id:
            self._boot_recovery_triggered = True
            return self.rollback(pending_id, reason="上次自进化改动后未收到健康心跳（疑似启动卡死或崩溃），看门狗已自动回滚到上一健康快照。", auto=True).get("report")
        self._save_state()
        return None

    def _startup_check_pending_verify(self) -> None:
        self.check_and_recover_on_startup()

    def _git_head(self) -> str:
        if not (self.project_root / ".git").exists():
            return ""
        try:
            r = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.project_root, capture_output=True, text=True, timeout=5)
            return r.stdout.strip() if r.returncode == 0 else ""
        except Exception:
            return ""

    def _append_log(self, record: EvolutionRecord) -> None:
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(asdict(record), ensure_ascii=False) + "\n")

    def _rewrite_log_status(self, snapshot_id: str, status: str, error: str = "", rolled_back_at: float | None = None) -> None:
        records = self.list_logs(limit=500)
        updated = False
        for rec in records:
            if rec.get("snapshot_id") == snapshot_id:
                rec["status"] = status
                if error:
                    rec["error"] = error
                if rolled_back_at is not None:
                    rec["rolled_back_at"] = rolled_back_at
                updated = True
        if updated:
            tmp = self.log_path.with_suffix(".tmp")
            with tmp.open("w", encoding="utf-8") as fh:
                for rec in reversed(records):
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            os.replace(tmp, self.log_path)

    def list_logs(self, limit: int = 50) -> list[dict[str, Any]]:
        if not self.log_path.is_file():
            return []
        rows: list[dict[str, Any]] = []
        for line in self.log_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except Exception:
                continue
        rows.reverse()
        return rows[: max(1, min(limit, 500))]

    def create_snapshot(
        self, title: str, touched_files: list[str],
        intent: IntentSpec | dict[str, Any] | None = None,
        tier: str | None = None, executor: str = "voice-control-plane",
    ) -> dict[str, Any]:
        norm_files = [_norm_rel(f) for f in touched_files if str(f).strip()]
        blocked = [f for f in norm_files if is_immutable_path(f)]
        if blocked:
            raise PermissionError(f"Blocked immutable safety files: {', '.join(blocked)}")
        risk = classify_change_risk(norm_files, title)
        resolved_tier = tier or risk["tier"]
        snap_id = f"evo_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        snap_dir = self.snapshots_dir / snap_id
        files_dir = snap_dir / "files"
        files_dir.mkdir(parents=True, exist_ok=True)
        manifest_files: list[dict[str, Any]] = []
        for rel in norm_files:
            src = (self.project_root / rel).resolve()
            if not str(src).startswith(str(self.project_root)):
                raise PermissionError(f"Path escapes project root: {rel}")
            existed = src.is_file()
            if existed:
                dst = files_dir / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
            manifest_files.append({"path": rel, "existed": existed})
        intent_dict = asdict(intent) if isinstance(intent, IntentSpec) else (intent or {"goal": title})
        meta = {
            "snapshot_id": snap_id, "created_at": time.time(), "title": title,
            "tier": resolved_tier, "base_version": self.base_version,
            "git_head": self._git_head(), "files": manifest_files,
            "intent": intent_dict, "executor": executor,
        }
        (snap_dir / "manifest.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        rec = EvolutionRecord(
            snapshot_id=snap_id, created_at=meta["created_at"], title=title,
            tier=resolved_tier, status="pending_verify", base_version=self.base_version,
            git_head=meta["git_head"], touched_files=norm_files, intent=intent_dict, executor=executor,
        )
        self._append_log(rec)
        self._state["pendingVerifySnapshotId"] = snap_id
        self._save_state()
        return asdict(rec)

    def mark_healthy(self, snapshot_id: str | None = None, client_info: dict[str, Any] | None = None) -> dict[str, Any]:
        now = time.time()
        target_id = snapshot_id or self._state.get("pendingVerifySnapshotId")
        if target_id:
            self._rewrite_log_status(target_id, status="applied")
            self._state["activeSnapshotId"] = target_id
            if self._state.get("pendingVerifySnapshotId") == target_id:
                self._state["pendingVerifySnapshotId"] = None
        self._state["lastHealthyAt"] = now
        if client_info:
            self._state["lastClientInfo"] = client_info
        self._save_state()
        return self.get_status()

    def report_fatal_error(self, error: str, stack: str = "") -> dict[str, Any]:
        pending_id = self._state.get("pendingVerifySnapshotId") or self._state.get("activeSnapshotId")
        full_err = f"{error}\n{stack}".strip() if stack else str(error)
        if pending_id:
            return self.rollback(pending_id, reason=full_err, auto=True)
        self._state["lastRecoveryReport"] = {
            "at": time.time(), "auto": True, "snapshotId": None, "rolledBack": False, "reason": full_err,
        }
        self._save_state()
        return {"ok": True, "rolledBack": False, "report": self._state["lastRecoveryReport"]}

    def rollback(self, snapshot_id: str, reason: str = "用户手动撤回", auto: bool = False) -> dict[str, Any]:
        snap_dir = self.snapshots_dir / snapshot_id
        manifest_file = snap_dir / "manifest.json"
        if not manifest_file.is_file():
            raise FileNotFoundError(f"Snapshot not found: {snapshot_id}")
        meta = json.loads(manifest_file.read_text(encoding="utf-8"))
        restored: list[str] = []
        removed: list[str] = []
        for entry in meta.get("files", []):
            rel = _norm_rel(entry["path"])
            if is_immutable_path(rel):
                continue
            target = (self.project_root / rel).resolve()
            if not str(target).startswith(str(self.project_root)):
                continue
            if entry.get("existed"):
                backup = snap_dir / "files" / rel
                if backup.is_file():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(backup, target)
                    restored.append(rel)
            elif target.is_file():
                target.unlink()
                removed.append(rel)
        now = time.time()
        self._rewrite_log_status(snapshot_id, status="rolled_back", error=reason if auto else "", rolled_back_at=now)
        if self._state.get("pendingVerifySnapshotId") == snapshot_id:
            self._state["pendingVerifySnapshotId"] = None
        if self._state.get("activeSnapshotId") == snapshot_id:
            self._state["activeSnapshotId"] = None
        report = {
            "at": now, "auto": auto, "snapshotId": snapshot_id, "title": meta.get("title", ""),
            "rolledBack": True, "restoredFiles": restored, "removedFiles": removed, "reason": reason,
        }
        self._state["lastRecoveryReport"] = report
        self._save_state()
        return {"ok": True, "rolledBack": True, "report": report}

    def clear_recovery_report(self) -> None:
        self._state["lastRecoveryReport"] = None
        self._save_state()

    def get_status(self) -> dict[str, Any]:
        logs = self.list_logs(limit=20)
        return {
            "baseVersion": self.base_version,
            "bootCount": self._state.get("bootCount", 0),
            "bootRecoveryTriggered": self._boot_recovery_triggered,
            "sourceRoot": str(self.project_root),
            "sourceRepoReady": (self.project_root / "frontend" / "src").is_dir() and (self.project_root / "backend" / "gas").is_dir(),
            "gitEnabled": (self.project_root / ".git").exists(),
            "gitHead": self._git_head(),
            "activeSnapshotId": self._state.get("activeSnapshotId"),
            "pendingVerifySnapshotId": self._state.get("pendingVerifySnapshotId"),
            "lastHealthyAt": self._state.get("lastHealthyAt"),
            "lastRecoveryReport": self._state.get("lastRecoveryReport"),
            "protectedPaths": list(IMMUTABLE_PROTECTED_PATHS),
            "snapshotCount": len(logs),
            "recentLogs": logs[:10],
        }


def resolve_evolution_source_root(fallback_root: Path, data_dir: Path, configured_root: str = "") -> Path:
    marker = Path(data_dir) / "evolution" / "source_root.txt"
    cands: list[Path] = []
    for k in ("MYCRAFT_SOURCE_ROOT", "GAMECRAFT_SOURCE_ROOT"):
        v = os.environ.get(k, "").strip()
        if v:
            cands.append(Path(v))
    if configured_root:
        cands.append(Path(configured_root))
    cands.append(Path(fallback_root))
    if marker.is_file():
        try:
            saved = marker.read_text(encoding="utf-8").strip()
            if saved:
                cands.append(Path(saved))
        except Exception:
            pass
    cands.extend([Path(r"E:\wb\game-agent-studio"), Path.home() / "game-agent-studio"])
    for cand in cands:
        try:
            rc = cand.resolve()
            if (rc / "frontend" / "src").is_dir() and (rc / "backend" / "gas").is_dir():
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text(str(rc), encoding="utf-8")
                return rc
        except Exception:
            continue
    return Path(fallback_root).resolve()
