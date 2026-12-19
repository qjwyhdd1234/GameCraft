"""Pure-stdlib pre-import bootstrap recovery for GameCraft (P0-03 & P0-04)."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any

BOOT_LOOP_THRESHOLD = 2


def _default_app_data_dir() -> Path:
    env = os.environ.get("DREAMCRAFT_DATA_DIR") or os.environ.get("GAMECRAFT_DATA_DIR") or os.environ.get("GAME_AGENT_STUDIO_DATA_DIR")
    if env:
        return Path(env).expanduser()
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(local) / "GameAgentStudio"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "GameAgentStudio"
    return Path.home() / ".local" / "share" / "GameAgentStudio"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def flip_frontend_slot_back(slots_dir: Path, target_slot: str | None = None, *, has_target: bool = False) -> bool:
    active_file = slots_dir / "active.json"
    if not active_file.is_file():
        return False
    try:
        data = json.loads(active_file.read_text(encoding="utf-8"))
        cur = str(data.get("active") or "")
        prev = target_slot if has_target else (target_slot if target_slot else data.get("previous"))
        if not prev:
            if not cur:
                return False
            data["active"] = None
            data["rolledBackAt"] = time.time()
            _atomic_write_json(active_file, data)
            return True
        if not (slots_dir / str(prev) / "index.html").is_file():
            return False
        data["active"] = str(prev)
        data["rolledBackAt"] = time.time()
        _atomic_write_json(active_file, data)
        return True
    except Exception:
        return False


def run_bootstrap_recovery(app_data_dir: Path | None = None, project_root: Path | None = None) -> dict[str, Any]:
    """Pure-stdlib startup recovery before business imports; never raises."""
    try:
        evo = (Path(app_data_dir) if app_data_dir else _default_app_data_dir()) / "evolution"
        sp = evo / "watchdog_state.json"
        if not sp.is_file():
            return {"ok": True, "action": "noop"}
        st = json.loads(sp.read_text(encoding="utf-8"))
        st["bootCount"] = int(st.get("bootCount") or 0) + 1
        st["consecutiveFailedBoots"] = int(st.get("consecutiveFailedBoots") or 0) + 1
        st["lastBootAt"] = time.time()
        _atomic_write_json(sp, st)
        tid = st.get("pendingVerifySnapshotId") or (st.get("activeSnapshotId") if int(st.get("consecutiveFailedBoots") or 0) >= BOOT_LOOP_THRESHOLD else None)
        if not tid:
            return {"ok": True, "action": "noop", "consecutiveFailedBoots": st["consecutiveFailedBoots"]}
        sdir = evo / "snapshots" / str(tid)
        mf = sdir / "manifest.json"
        if not mf.is_file():
            st["lastRecoveryReport"] = {"at": time.time(), "auto": True, "snapshotId": tid, "status": "recovery_failed", "rolledBack": False, "reason": f"Missing manifest.json for {tid}"}
            _atomic_write_json(sp, st)
            return {"ok": False, "action": "recovery_failed", "error": "missing manifest.json"}
        meta = json.loads(mf.read_text(encoding="utf-8"))
        root = Path(project_root or meta.get("source_root") or st.get("sourceRoot") or ".").resolve()
        missing = [str(e["path"]).replace("\\", "/").lstrip("/") for e in meta.get("files", []) if e.get("existed") and not (sdir / "files" / str(e["path"]).replace("\\", "/").lstrip("/")).is_file()]
        if missing:
            st["lastRecoveryReport"] = {"at": time.time(), "auto": True, "snapshotId": tid, "status": "recovery_failed", "rolledBack": False, "missingBackups": missing, "reason": f"Missing backups: {missing}"}
            _atomic_write_json(sp, st)
            return {"ok": False, "action": "recovery_failed", "missingBackups": missing}
        restored, removed = [], []
        for e in meta.get("files", []):
            rel = str(e["path"]).replace("\\", "/").lstrip("/")
            t = (root / rel).resolve()
            if not str(t).startswith(str(root)):
                continue
            if e.get("existed"):
                t.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(sdir / "files" / rel, t)
                restored.append(rel)
            elif t.is_file():
                t.unlink()
                removed.append(rel)
        flipped = flip_frontend_slot_back(evo / "dist_slots", meta.get("frontend_slot_before"), has_target=("frontend_slot_before" in meta))
        st["pendingVerifySnapshotId"] = None
        if st.get("activeSnapshotId") == tid:
            st["activeSnapshotId"] = None
        st["consecutiveFailedBoots"] = 0
        st["lastRecoveryReport"] = {"at": time.time(), "auto": True, "bootstrap": True, "snapshotId": tid, "status": "rolled_back", "rolledBack": True, "restoredFiles": restored, "removedFiles": removed, "frontendSlotRolledBack": flipped, "reason": "Bootstrap recovery restored snapshot before app import."}
        _atomic_write_json(sp, st)
        return {"ok": True, "action": "rolled_back", "snapshotId": tid, "frontendSlotRolledBack": flipped}
    except Exception as exc:
        return {"ok": False, "action": "recovery_error", "error": str(exc)}
