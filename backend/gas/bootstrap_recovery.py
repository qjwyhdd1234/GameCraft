"""Pure-stdlib pre-import bootstrap recovery for GameCraft (P0-03 & P0-04)."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

BOOT_LOOP_THRESHOLD = 2
_boot_results: dict[Path, str] = {}


def consume_bootstrap(state_path: Path, state: dict[str, Any]) -> bool:
    boot_id = _boot_results.pop(state_path.resolve(), None)
    return bool(boot_id and boot_id == state.get("bootId"))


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
            data["snapshotId"] = None
            data["rolledBackAt"] = time.time()
            _atomic_write_json(active_file, data)
            return True
        if not (slots_dir / str(prev) / "index.html").is_file():
            return False
        data["active"] = str(prev)
        data["snapshotId"] = str(prev).removeprefix("slot_") if str(prev).startswith("slot_evo_") else None
        data["rolledBackAt"] = time.time()
        _atomic_write_json(active_file, data)
        return True
    except Exception:
        return False


def file_version(path: Path) -> str | None:
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError(f"Not a regular file: {path.name}")
    return _sha256_file(path) if path.is_file() else None


def replace_file(source: Path | None, target: Path, expected: str | None) -> None:
    if source is None:
        if file_version(target) != expected:
            raise FileExistsError(target)
        target.unlink(missing_ok=True)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as staged:
        temp = Path(staged.name)
    try:
        shutil.copy2(source, temp)
        if expected is None:
            os.link(temp, target)
        else:
            if file_version(target) != expected:
                raise FileExistsError(target)
            os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)


def restore_snapshot(snap_dir: Path, root: Path, meta: dict[str, Any], slots: Path) -> dict[str, Any]:
    restored, removed, missing, failed, conflicts = [], [], [], [], []
    writes = meta.get("writes", {})
    if meta.get("source_root") and root != Path(meta["source_root"]).resolve():
        raise ValueError("Snapshot source root does not match this workspace")
    for entry in meta["files"]:
        rel = entry["path"]
        if meta.get("managed") and rel not in writes and rel != meta.get("writing"):
            continue
        target = root / rel
        original = entry["sha256"] if entry["existed"] else None
        backup = snap_dir / "files" / rel if original is not None else None
        try:
            if not target.resolve().is_relative_to(root) or target.is_symlink():
                conflicts.append(rel)
                continue
            if backup is not None:
                if not backup.is_file():
                    missing.append(rel)
                    continue
                if file_version(backup) != original:
                    failed.append(rel)
                    continue
            current = file_version(target)
            if current == original:
                continue
            if rel not in writes or current != writes[rel]:
                conflicts.append(rel)
                continue
            replace_file(backup, target, current)
            if file_version(target) != original:
                failed.append(rel)
            else:
                (restored if backup else removed).append(rel)
        except (FileExistsError, ValueError):
            conflicts.append(rel)
        except OSError:
            failed.append(rel)

    flipped = False
    if "frontend_slot_after" in meta:
        try:
            active = json.loads((slots / "active.json").read_text(encoding="utf-8"))
            before = meta.get("frontend_slot_before")
            if active.get("active") != before:
                if active.get("snapshotId") != meta["snapshot_id"] or active.get("active") != meta["frontend_slot_after"]:
                    conflicts.append("frontend/dist")
                else:
                    flipped = flip_frontend_slot_back(slots, before, has_target=True)
                    if not flipped:
                        failed.append("frontend/dist")
        except (OSError, ValueError):
            failed.append("frontend/dist")
    complete = not (failed or missing or conflicts)
    status = "rolled_back" if complete else ("partial_rollback" if restored or removed or flipped else "recovery_failed")
    return {"status": status, "rolledBack": complete, "restoredFiles": restored, "removedFiles": removed,
            "missingBackups": missing, "verifyFailed": failed, "conflicts": conflicts, "frontendSlotRolledBack": flipped}


def start_boot(st: dict[str, Any], sp: Path, project_root: Path | None = None) -> dict[str, Any]:
    evo = sp.parent
    st["bootCount"] = int(st.get("bootCount") or 0) + 1
    failed = int(st.get("consecutiveFailedBoots") or 0) + int(bool(st.get("bootInProgress")))
    st.update(bootId=uuid.uuid4().hex, lastBootAt=time.time(), bootInProgress=True, consecutiveFailedBoots=failed)
    _atomic_write_json(sp, st)
    tid = st.get("pendingVerifySnapshotId") or (st.get("activeSnapshotId") if failed >= BOOT_LOOP_THRESHOLD else None)
    if not tid:
        return {"ok": True, "action": "noop", "consecutiveFailedBoots": failed}
    sdir = evo / "snapshots" / str(tid)
    mf = sdir / "manifest.json"
    try:
        meta = json.loads(mf.read_text(encoding="utf-8"))
        root = Path(project_root or meta.get("source_root") or st["sourceRoot"]).resolve()
        report = restore_snapshot(sdir, root, meta, evo / "dist_slots")
    except Exception as exc:
        report = {"status": "recovery_failed", "rolledBack": False, "error": str(exc)}
    if report["rolledBack"]:
        st["pendingVerifySnapshotId"] = None
        if st.get("activeSnapshotId") == tid:
            st["activeSnapshotId"] = meta.get("previous_snapshot_id")
        st["consecutiveFailedBoots"] = 0
    report.update(at=time.time(), auto=True, bootstrap=True, snapshotId=tid, bootId=st["bootId"],
                  reason="启动前已恢复快照" if report["rolledBack"] else "启动恢复未完成，请检查冲突文件与备份")
    st["lastRecoveryReport"] = report
    _atomic_write_json(sp, st)
    return {"ok": report["rolledBack"], "action": report["status"], **report}


def run_bootstrap_recovery(app_data_dir: Path | None = None, project_root: Path | None = None) -> dict[str, Any]:
    """Pure-stdlib startup recovery before business imports; never raises."""
    try:
        root = Path(app_data_dir) if app_data_dir else _default_app_data_dir()
        state_path = root / "evolution" / "watchdog_state.json"
        if not state_path.is_file():
            return {"ok": True, "action": "noop"}
        state = json.loads(state_path.read_text(encoding="utf-8"))
        result = start_boot(state, state_path, project_root)
        _boot_results[state_path.resolve()] = state["bootId"]
        return result
    except Exception as exc:
        return {"ok": False, "action": "recovery_error", "error": str(exc)}
