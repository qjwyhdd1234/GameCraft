"""L3 Self-Evolution Watchdog: immutable boundaries, boot-loop recovery & audit."""
from __future__ import annotations
import hashlib
import json, os, posixpath, shutil, subprocess, time, uuid
from dataclasses import asdict, dataclass, field, is_dataclass
from pathlib import Path
from typing import Any
from ..bootstrap_recovery import BOOT_LOOP_THRESHOLD, _atomic_write_json, consume_bootstrap, file_version, restore_snapshot, start_boot

IMMUTABLE_PROTECTED_PATHS: tuple[str, ...] = (
    "gamecraft_entry.py",
    "backend/gas/__init__.py",
    "backend/gas/bootstrap_recovery.py",
    "backend/gas/data_paths.py",
    "backend/gas/engines/__init__.py",
    "backend/gas/engines/evolution_watchdog.py",
    "backend/gas/engines/local_fleet.py",
    "backend/gas/engines/control_plane.py",
    "backend/gas/engines/evolution_runner.py",
    "backend/gas/engines/overlay_loader.py",
    "backend/gas/engines/base_upgrader.py",
    "backend/gas/desktop.py",
    "backend/gas/config.py",
    "backend/gas/engines/updater.py",
    "GameCraft.spec",
)
LIGHT_PATH_PREFIXES: tuple[str, ...] = ("evolution/", "frontend/src/styles.css", "knowledge/")
DEPENDENCY_MANIFEST_PATHS: tuple[str, ...] = (
    "requirements.txt", "pyproject.toml", "setup.py",
    "package.json", "package-lock.json", "frontend/package.json", "frontend/package-lock.json",
)
SENSITIVE_FILENAME_TOKENS: tuple[str, ...] = (".env", "secrets", "credentials", "id_rsa", "id_ed25519")
SENSITIVE_EXTENSIONS: tuple[str, ...] = (".pem", ".key", ".pfx", ".p12")
SENSITIVE_EXACT_NAMES: tuple[str, ...] = ("config.json", "secrets.json")
LIGHT_MAX_ACTUAL_FILES: int = 3

def _norm_rel(path: str) -> str:
    raw = str(path or "").strip().replace("\\", "/")
    while raw.startswith("./"):
        raw = raw[2:]
    if not raw:
        return ""
    norm = posixpath.normpath(raw)
    return "" if norm == "." else norm

def is_path_escaping(path: str, project_root: Path | None = None) -> bool:
    raw = str(path or "").strip()
    if not raw:
        return False
    slashed = raw.replace("\\", "/")
    if slashed.startswith("/") or (len(slashed) >= 2 and slashed[1] == ":"):
        return True
    norm = _norm_rel(slashed)
    if norm == ".." or norm.startswith("../") or "/../" in f"/{norm}/":
        return True
    if project_root is not None:
        try:
            root_res = Path(project_root).resolve()
            (root_res / norm).resolve().relative_to(root_res)
        except Exception:
            return True
    return False

def is_sensitive_path(path: str) -> bool:
    norm = _norm_rel(path).lower()
    if not norm:
        return False
    base = posixpath.basename(norm)
    if base in SENSITIVE_EXACT_NAMES or base.startswith(".env"):
        return True
    return any(t in base for t in SENSITIVE_FILENAME_TOKENS) or any(base.endswith(e) for e in SENSITIVE_EXTENSIONS)

def is_dependency_manifest(path: str) -> bool:
    return _norm_rel(path).lower() in {p.lower() for p in DEPENDENCY_MANIFEST_PATHS}

def is_immutable_path(path: str) -> bool:
    norm = _norm_rel(path).lower()
    return bool(norm) and norm in {p.lower() for p in IMMUTABLE_PROTECTED_PATHS}

def is_light_allowed_file(path: str) -> bool:
    norm = _norm_rel(path)
    if not norm or is_immutable_path(norm) or is_sensitive_path(norm) or is_dependency_manifest(norm):
        return False
    if norm.lower() in ("tsconfig.json", "frontend/tsconfig.json", "vite.config.ts", "frontend/vite.config.ts"):
        return False
    return any(norm.startswith(p) for p in LIGHT_PATH_PREFIXES) or norm.lower().endswith((".css", ".md"))

def classify_change_risk(
    touched_files: list[str] | None,
    description: str = "",
    project_root: Path | None = None,
) -> dict[str, Any]:
    raw_files = [str(f).strip() for f in (touched_files or []) if str(f).strip()]
    escaping = [f for f in raw_files if is_path_escaping(f, project_root)]
    if escaping:
        return {"tier": "blocked", "requiresConfirmation": True, "blockedFiles": escaping,
                "reason": f"检测到越界路径，禁止自进化访问仓库外文件: {', '.join(escaping)}"}
    files = [_norm_rel(f) for f in raw_files]
    blocked = [f for f in files if is_immutable_path(f)]
    if blocked:
        return {"tier": "blocked", "requiresConfirmation": True, "blockedFiles": blocked,
                "reason": f"触及不可变安全底座文件，禁止自进化修改: {', '.join(blocked)}"}
    sensitive = [f for f in files if is_sensitive_path(f)]
    if sensitive:
        return {"tier": "blocked", "requiresConfirmation": True, "blockedFiles": sensitive,
                "reason": f"触及敏感配置或密钥文件，禁止自进化修改: {', '.join(sensitive)}"}
    dep_files = [f for f in files if is_dependency_manifest(f)]
    if dep_files:
        return {"tier": "major", "requiresConfirmation": True, "blockedFiles": [],
                "reason": f"涉及依赖清单变更（{', '.join(dep_files)}），需用户确认后执行"}
    desc_l = (description or "").lower()
    major_kw = (
        "依赖", "install", "pip ", "npm ", "package.json", "pyproject.toml", "requirements.txt",
        "权限", "auth", "token", "密钥", "删除", "delete", "重构", "架构",
        "路由", "api", "后端", "数据库", "sqlite", "voice_realtime", "orchestrator",
    )
    if any(k in desc_l for k in major_kw):
        return {"tier": "major", "requiresConfirmation": True, "blockedFiles": [],
                "reason": "涉及核心逻辑、依赖或权限变更，需用户确认后执行"}
    if not files:
        return {"tier": "major", "requiresConfirmation": True, "blockedFiles": [],
                "reason": "未指定具体目标文件（如语音指令），默认按重大修改需用户确认后执行"}
    if len(files) <= 2 and all(is_light_allowed_file(f) for f in files):
        return {"tier": "light", "requiresConfirmation": False, "blockedFiles": [],
                "reason": "轻量样式/文档或扩展层修改，可自动快照后生效并支持一键撤回"}
    return {"tier": "major", "requiresConfirmation": True, "blockedFiles": [],
            "reason": f"涉及 {len(files)} 个源码文件修改，需先展示计划并经用户确认"}


def audit_actual_changes(
    actual_files: list[str],
    planned_tier: str,
    project_root: Path | None = None,
) -> tuple[bool, str, list[str]]:
    raw = [str(f).strip() for f in (actual_files or []) if str(f).strip()]
    escaping = [f for f in raw if is_path_escaping(f, project_root)]
    if escaping:
        return False, f"执行后复查发现越界路径修改: {', '.join(escaping)}", escaping
    norm = [_norm_rel(f) for f in raw]
    immutable = [f for f in norm if is_immutable_path(f)]
    if immutable:
        return False, f"执行后复查发现越界修改不可变安全底座文件: {', '.join(immutable)}", immutable
    sensitive = [f for f in norm if is_sensitive_path(f)]
    if sensitive:
        return False, f"执行后复查发现越界修改敏感/密钥文件: {', '.join(sensitive)}", sensitive
    if planned_tier == "light":
        if len(norm) > LIGHT_MAX_ACTUAL_FILES:
            return False, f"轻量修改实际改动 {len(norm)} 个文件（上限 {LIGHT_MAX_ACTUAL_FILES} 个），已拦截回滚", norm
        non_light = [f for f in norm if not is_light_allowed_file(f)]
        if non_light:
            return False, f"轻量修改越界改动核心源码或依赖文件: {', '.join(non_light)}", non_light
    return True, "ok", []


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
        self.dist_slots_dir = self.evo_dir / "dist_slots"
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
            "lastHealthySnapshotId": None, "consecutiveFailedBoots": 0,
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
        if not consume_bootstrap(self.state_path, self._state):
            start_boot(self._state, self.state_path, self.project_root)
        self._state["baseVersion"] = self.base_version
        report = self._state.get("lastRecoveryReport") or {}
        if report.get("bootId") == self._state["bootId"]:
            self._boot_recovery_triggered = True
            self._rewrite_log_status(report["snapshotId"], report["status"], error=report["reason"],
                                     rolled_back_at=report["at"] if report["rolledBack"] else None)
            return report
        return None

    def mark_boot_healthy(self) -> dict[str, Any]:
        self._state["bootInProgress"] = False
        self._state["consecutiveFailedBoots"] = 0
        self._state["lastHealthyAt"] = time.time()
        self._save_state()
        return {"ok": True, "consecutiveFailedBoots": 0, "lastHealthyAt": self._state["lastHealthyAt"]}

    def _startup_check_pending_verify(self) -> None:
        self.check_and_recover_on_startup()

    def _git_head(self) -> str:
        git_entry = self.project_root / ".git"
        try:
            if git_entry.is_file():
                raw = git_entry.read_text(encoding="utf-8", errors="ignore").strip()
                if raw.startswith("gitdir:"):
                    git_dir = Path(raw.split(":", 1)[1].strip())
                    if not git_dir.is_absolute():
                        git_dir = (self.project_root / git_dir).resolve()
                else:
                    return ""
            elif git_entry.is_dir():
                git_dir = git_entry
            else:
                return ""
            head_file = git_dir / "HEAD"
            if not head_file.is_file():
                return ""
            head = head_file.read_text(encoding="utf-8", errors="ignore").strip()
            if not head:
                return ""
            if not head.startswith("ref:"):
                return head
            ref = head.split(":", 1)[1].strip()
            if not ref:
                return ""
            ref_file = git_dir / ref
            if ref_file.is_file():
                return ref_file.read_text(encoding="utf-8", errors="ignore").strip()
            packed = git_dir / "packed-refs"
            if packed.is_file():
                for line in packed.read_text(encoding="utf-8", errors="ignore").splitlines():
                    line = line.strip()
                    if not line or line.startswith("#") or line.startswith("^"):
                        continue
                    parts = line.split(" ", 1)
                    if len(parts) == 2 and parts[1].strip() == ref:
                        return parts[0].strip()
            return ""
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

    @staticmethod
    def _file_sha256(path: Path) -> str:
        h = hashlib.sha256()
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()

    def get_active_frontend_slot(self) -> str | None:
        af = self.dist_slots_dir / "active.json"
        if not af.is_file():
            return None
        try:
            return str(json.loads(af.read_text(encoding="utf-8")).get("active") or "") or None
        except Exception:
            return None

    def get_active_frontend_dist(self) -> Path | None:
        slot = self.get_active_frontend_slot()
        return (self.dist_slots_dir / slot) if (slot and (self.dist_slots_dir / slot / "index.html").is_file()) else None

    def publish_frontend_dist(self, src_dist: Path) -> dict[str, Any]:
        s = Path(src_dist).resolve()
        if not (s / "index.html").is_file():
            return {"ok": False, "error": f"Missing index.html in {s}"}
        self.dist_slots_dir.mkdir(parents=True, exist_ok=True)
        cur = self.get_active_frontend_slot()
        snapshot_id = self._state.get("pendingVerifySnapshotId")
        nxt = "slot_" + (snapshot_id or uuid.uuid4().hex)
        dst = self.dist_slots_dir / nxt
        if dst.exists():
            return {"ok": False, "error": "已发布的版本不能覆盖"}
        shutil.copytree(s, dst)
        if not (dst / "index.html").is_file():
            return {"ok": False, "error": "index.html missing after slot copy"}
        af = self.dist_slots_dir / "active.json"
        if snapshot_id:
            manifest = self.snapshots_dir / snapshot_id / "manifest.json"
            meta = json.loads(manifest.read_text(encoding="utf-8"))
            meta["frontend_slot_after"] = nxt
            _atomic_write_json(manifest, meta)
            index = dst / "index.html"
            html = index.read_text(encoding="utf-8")
            marker = f'<meta name="gamecraft-snapshot" content="{snapshot_id}">'
            index.write_text(html.replace("</head>", marker + "</head>", 1), encoding="utf-8")
        _atomic_write_json(af, {"active": nxt, "previous": cur, "snapshotId": snapshot_id, "updatedAt": time.time()})
        return {"ok": True, "slot": nxt, "previous": cur, "path": str(dst)}

    def rollback_frontend_slot(self, target_slot: str | None = None, *, has_target: bool = False) -> bool:
        from ..bootstrap_recovery import flip_frontend_slot_back
        return flip_frontend_slot_back(self.dist_slots_dir, target_slot, has_target=has_target)

    def ensure_files_snapshotted(self, snapshot_id: str, files: list[str]) -> list[str]:
        """Capture true pre-merge state of extra files in project_root BEFORE merge writes."""
        snap_dir = self.snapshots_dir / snapshot_id
        mf = snap_dir / "manifest.json"
        if not mf.is_file():
            return []
        meta = json.loads(mf.read_text(encoding="utf-8"))
        seen = {_norm_rel(e["path"]) for e in meta.get("files", [])}
        files_dir = snap_dir / "files"
        files_dir.mkdir(parents=True, exist_ok=True)
        added: list[str] = []
        for f in files:
            rel = _norm_rel(f)
            if not rel or rel in seen:
                continue
            src_f = (self.project_root / rel).resolve()
            if not src_f.is_relative_to(self.project_root):
                continue
            existed = src_f.is_file()
            sha = ""
            if existed:
                dst = files_dir / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_f, dst)
                sha = self._file_sha256(dst)
            meta.setdefault("files", []).append({"path": rel, "existed": existed, "sha256": sha})
            seen.add(rel)
            added.append(rel)
        if added:
            tmp = mf.with_suffix(".tmp")
            tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, mf)
        return added

    def discard_unapplied_snapshot(self, snapshot_id: str, reason: str = "") -> None:
        """Discard a snapshot whose merge was rejected before writing to project_root."""
        if not snapshot_id:
            return
        self._rewrite_log_status(snapshot_id, status="failed", error=reason)
        if self._state.get("pendingVerifySnapshotId") == snapshot_id:
            self._state["pendingVerifySnapshotId"] = None
        self._save_state()

    def record_post_change_files(self, snapshot_id: str, actual_files: list[str]) -> None:
        manifest = self.snapshots_dir / snapshot_id / "manifest.json"
        meta = json.loads(manifest.read_text(encoding="utf-8"))
        seen = {entry["path"] for entry in meta["files"]}
        for name in actual_files:
            rel = _norm_rel(name)
            if not rel or is_path_escaping(rel, self.project_root) or is_sensitive_path(rel) or is_immutable_path(rel):
                raise ValueError(f"Invalid change: {rel}")
            if rel not in seen:
                meta["files"].append({"path": rel, "existed": False, "sha256": ""})
                seen.add(rel)
        for rel in seen:
            if rel not in meta["writes"]:
                meta["writes"][rel] = file_version(self.project_root / rel)
        _atomic_write_json(manifest, meta)

    def prepare_merge(self, snapshot_id: str, expected: dict[str, str | None]) -> None:
        self.ensure_files_snapshotted(snapshot_id, list(expected))
        manifest = self.snapshots_dir / snapshot_id / "manifest.json"
        meta = json.loads(manifest.read_text(encoding="utf-8"))
        originals = {entry["path"]: entry["sha256"] if entry["existed"] else None for entry in meta["files"]}
        for rel, version in expected.items():
            if version != originals[rel] or file_version(self.project_root / rel) != version:
                raise FileExistsError(rel)

    def begin_write(self, snapshot_id: str, rel: str) -> None:
        """Identify a possible interrupted write without claiming ownership of it."""
        manifest = self.snapshots_dir / snapshot_id / "manifest.json"
        meta = json.loads(manifest.read_text(encoding="utf-8"))
        meta["writing"] = rel
        _atomic_write_json(manifest, meta)

    def record_write(self, snapshot_id: str, rel: str, version: str | None) -> None:
        manifest = self.snapshots_dir / snapshot_id / "manifest.json"
        meta = json.loads(manifest.read_text(encoding="utf-8"))
        meta.pop("writing", None)
        meta["writes"][rel] = version
        _atomic_write_json(manifest, meta)

    def verify_written_files(self, snapshot_id: str) -> list[str]:
        manifest = self.snapshots_dir / snapshot_id / "manifest.json"
        writes = json.loads(manifest.read_text(encoding="utf-8"))["writes"]
        return [rel for rel, expected in writes.items() if file_version(self.project_root / rel) != expected]

    def confirm_frontend(self, snapshot_id: str, info: dict[str, Any]) -> dict[str, Any]:
        if not snapshot_id or snapshot_id != self._state.get("pendingVerifySnapshotId"):
            return {"ok": False, "error": "页面与待验收快照不匹配"}
        active = self.dist_slots_dir / "active.json"
        if not active.is_file() or json.loads(active.read_text(encoding="utf-8")).get("snapshotId") != snapshot_id:
            return {"ok": False, "error": "当前页面不是候选版本"}
        if self.verify_written_files(snapshot_id):
            return {"ok": False, "error": "验收期间文件已变化"}
        return self.mark_healthy(snapshot_id, info)

    def create_snapshot(
        self, title: str, touched_files: list[str],
        intent: IntentSpec | dict[str, Any] | None = None,
        tier: str | None = None, executor: str = "voice-control-plane",
        *, managed: bool = False,
    ) -> dict[str, Any]:
        raw_files = [str(f).strip() for f in touched_files if str(f).strip()]
        escaping = [f for f in raw_files if is_path_escaping(f, self.project_root)]
        if escaping:
            raise PermissionError(f"Blocked escaping paths: {', '.join(escaping)}")
        norm_files = [_norm_rel(f) for f in raw_files]
        blocked = [f for f in norm_files if is_immutable_path(f) or is_sensitive_path(f)]
        if blocked:
            raise PermissionError(f"Blocked protected/sensitive files: {', '.join(blocked)}")
        risk = classify_change_risk(norm_files, title)
        resolved_tier = tier or risk["tier"]
        snap_id = f"evo_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        snap_dir = self.snapshots_dir / snap_id
        files_dir = snap_dir / "files"
        files_dir.mkdir(parents=True, exist_ok=True)
        manifest_files: list[dict[str, Any]] = []
        for rel in norm_files:
            src = (self.project_root / rel).resolve()
            if not src.is_relative_to(self.project_root):
                raise PermissionError(f"Path escapes project root: {rel}")
            existed = src.is_file()
            sha = ""
            if existed:
                dst = files_dir / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                sha = self._file_sha256(dst)
            manifest_files.append({"path": rel, "existed": existed, "sha256": sha})
        intent_dict = asdict(intent) if (is_dataclass(intent) and not isinstance(intent, type)) else (intent or {"goal": title})
        meta = {
            "snapshot_id": snap_id, "created_at": time.time(), "title": title,
            "tier": resolved_tier, "base_version": self.base_version,
            "git_head": self._git_head(), "source_root": str(self.project_root), "frontend_slot_before": self.get_active_frontend_slot(), "files": manifest_files,
            "intent": intent_dict, "executor": executor,
            "managed": managed, "writes": {},
            "previous_snapshot_id": self._state.get("activeSnapshotId"),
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
        target_id = snapshot_id
        if target_id:
            if self._state.get("pendingVerifySnapshotId") != target_id:
                return {"ok": False, "error": "快照不是当前待验收版本"}
            manifest = self.snapshots_dir / target_id / "manifest.json"
            meta = json.loads(manifest.read_text(encoding="utf-8"))
            if not meta.get("managed") and not meta.get("writes"):
                self.record_post_change_files(target_id, [])
            self._rewrite_log_status(target_id, status="applied")
            self._state["activeSnapshotId"] = target_id
            self._state["lastHealthySnapshotId"] = target_id
            if self._state.get("pendingVerifySnapshotId") == target_id:
                self._state["pendingVerifySnapshotId"] = None
        self._state["bootInProgress"] = False
        self._state["consecutiveFailedBoots"] = 0
        self._state["lastHealthyAt"] = now
        if client_info:
            self._state["lastClientInfo"] = client_info
        self._save_state()
        return self.get_status()

    def report_fatal_error(self, error: str, stack: str = "", snapshot_id: str = "") -> dict[str, Any]:
        if not snapshot_id or snapshot_id != self._state.get("pendingVerifySnapshotId"):
            return {"ok": False, "rolledBack": False, "error": "错误报告与待验收版本不匹配，未撤回修改"}
        full_err = f"{error}\n{stack}".strip() if stack else str(error)
        return self.rollback(snapshot_id, reason=full_err, auto=True)

    def rollback(self, snapshot_id: str, reason: str = "用户手动撤回", auto: bool = False) -> dict[str, Any]:
        now = time.time()
        snap_dir = self.snapshots_dir / snapshot_id
        manifest_file = snap_dir / "manifest.json"
        try:
            if not manifest_file.is_file():
                raise FileNotFoundError(f"Snapshot manifest missing: {snapshot_id}")
            meta = json.loads(manifest_file.read_text(encoding="utf-8"))
        except Exception as exc:
            rep = {"at": now, "auto": auto, "snapshotId": snapshot_id, "title": "", "status": "recovery_failed", "rolledBack": False, "restoredFiles": [], "removedFiles": [], "missingBackups": [], "verifyFailed": [], "reason": f"{reason} ({exc})"}
            self._state["lastRecoveryReport"] = rep
            self._save_state()
            return {"ok": False, "rolledBack": False, "status": "recovery_failed", "error": str(exc), "report": rep}

        try:
            outcome = restore_snapshot(snap_dir, self.project_root, meta, self.dist_slots_dir)
        except Exception as exc:
            outcome = {"status": "recovery_failed", "rolledBack": False, "error": str(exc)}
        complete = outcome["rolledBack"]
        status = outcome["status"]
        if outcome.get("conflicts"):
            reason = f"保留后续编辑，请手动确认：{', '.join(outcome['conflicts'])}"
        elif not complete:
            reason = f"恢复未完成，请检查备份与文件：{reason}"
        self._rewrite_log_status(snapshot_id, status=status, error=reason if (auto or not complete) else "",
                                 rolled_back_at=now if complete else None)
        if complete:
            if self._state.get("pendingVerifySnapshotId") == snapshot_id:
                self._state["pendingVerifySnapshotId"] = None
            if self._state.get("activeSnapshotId") == snapshot_id:
                self._state["activeSnapshotId"] = meta.get("previous_snapshot_id")
        rep = {"at": now, "auto": auto, "snapshotId": snapshot_id, "title": meta.get("title", ""), "reason": reason, **outcome}
        self._state["lastRecoveryReport"] = rep
        self._save_state()
        return {"ok": complete, "rolledBack": complete, "status": status, "report": rep,
                **({} if complete else {"error": reason})}

    def clear_recovery_report(self) -> None:
        self._state["lastRecoveryReport"] = None
        self._save_state()

    def get_status(self) -> dict[str, Any]:
        logs = self.list_logs(limit=20)
        return {
            "baseVersion": self.base_version,
            "bootCount": self._state.get("bootCount", 0),
            "consecutiveFailedBoots": self._state.get("consecutiveFailedBoots", 0),
            "lastHealthySnapshotId": self._state.get("lastHealthySnapshotId"),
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
    for k in ("GAMECRAFT_SOURCE_ROOT", "MYCRAFT_SOURCE_ROOT"):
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
    cands.extend((Path.home() / "GameCraft", Path.home() / "game-agent-studio"))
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
