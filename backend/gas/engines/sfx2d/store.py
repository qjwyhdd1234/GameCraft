"""Project-scoped, lock-protected, CAS-versioned asset store for procedural SFX assets."""

from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

try:
    import fcntl as _fcntl
except ImportError:
    _fcntl = None

try:
    import msvcrt as _msvcrt
except ImportError:
    _msvcrt = None

_LOCK_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.RLock] = {}
_THREAD_DEPTH = threading.local()


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _norm_key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _path_lock(path: Path) -> threading.RLock:
    key = _norm_key(path)
    with _LOCK_GUARD:
        lk = _PATH_LOCKS.get(key)
        if lk is None:
            lk = threading.RLock()
            _PATH_LOCKS[key] = lk
        return lk


@contextmanager
def _file_lock(path: Path, timeout_sec: float = 10.0) -> Iterator[None]:
    key = _norm_key(path)
    tlock = _path_lock(path)
    depths: dict[str, int] = getattr(_THREAD_DEPTH, "depths", None)
    if depths is None:
        depths = {}
        _THREAD_DEPTH.depths = depths
    with tlock:
        depth = depths.get(key, 0)
        if depth > 0:
            depths[key] = depth + 1
            try:
                yield
            finally:
                depths[key] = depth
            return
        lock_path = path.with_name(f"{path.name}.lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fh = None
        locked = False
        deadline = time.monotonic() + max(0.5, float(timeout_sec))
        try:
            fh = open(lock_path, "a+b")
            if fh.tell() == 0:
                fh.write(b"\0")
                fh.flush()
            while True:
                try:
                    if _msvcrt is not None:
                        fh.seek(0)
                        _msvcrt.locking(fh.fileno(), _msvcrt.LK_NBLCK, 1)
                        locked = True
                        break
                    if _fcntl is not None:
                        _fcntl.flock(fh.fileno(), _fcntl.LOCK_EX | _fcntl.LOCK_NB)
                        locked = True
                        break
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"sfx2d_lock_timeout:{path.name}")
                    time.sleep(0.01)
            depths[key] = 1
            yield
        finally:
            depths.pop(key, None)
            if fh is not None:
                if locked:
                    try:
                        if _msvcrt is not None:
                            fh.seek(0)
                            _msvcrt.locking(fh.fileno(), _msvcrt.LK_UNLCK, 1)
                        elif _fcntl is not None:
                            _fcntl.flock(fh.fileno(), _fcntl.LOCK_UN)
                    except OSError:
                        pass
                try:
                    fh.close()
                except OSError:
                    pass


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


class SfxAssetStore:
    """Persistent, project-isolated SFX asset ledger with CAS version history."""

    def __init__(self, data_dir: Path | str) -> None:
        self.data_dir = Path(data_dir)
        self.path = self.data_dir / "sfx2d_assets.json"
        self._state: dict[str, Any] = {"assets": {}, "archivedAssets": {}}
        self.reload_state()

    def reload_state(self) -> None:
        if not self.path.is_file():
            self._state = {"assets": {}, "archivedAssets": {}}
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                raw.setdefault("assets", {})
                raw.setdefault("archivedAssets", {})
                self._state = raw
                return
        except Exception:
            pass
        self._state = {"assets": {}, "archivedAssets": {}}

    def _save(self) -> None:
        _atomic_write_json(self.path, self._state)

    def get_asset(self, asset_id: str) -> dict[str, Any] | None:
        with _file_lock(self.path):
            self.reload_state()
            item = self._state.get("assets", {}).get(asset_id)
            return copy.deepcopy(item) if isinstance(item, dict) else None

    def list_assets(self, *, project_id: str) -> list[dict[str, Any]]:
        pid = str(project_id or "").strip()
        if not pid:
            return []
        with _file_lock(self.path):
            self.reload_state()
            return [
                copy.deepcopy(a)
                for a in (self._state.get("assets") or {}).values()
                if isinstance(a, dict) and str(a.get("projectId") or "") == pid
            ]

    def check_access(self, asset_id: str, project_id: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        aid = str(asset_id or "").strip()
        pid = str(project_id or "").strip()
        if not aid:
            return None, {"code": "INVALID_ARGUMENT", "message": "缺少 assetId。"}
        if not pid:
            return None, {"code": "SCOPE_CHANGED", "message": "缺少当前工程 projectId。"}
        item = self.get_asset(aid)
        if item is None:
            return None, {"code": "ASSET_NOT_FOUND", "message": f"未找到音效资产：{aid}"}
        owner = str(item.get("projectId") or "").strip()
        if owner != pid:
            return None, {"code": "WRONG_PROJECT", "message": f"音效资产 {aid} 属于工程 {owner}，已拒绝跨工程访问。"}
        return item, None

    def create_asset(
        self,
        *,
        project_id: str,
        title: str,
        spec: dict[str, Any],
        export_dir: str,
        wav_paths: list[str],
        generated_artifacts: list[dict[str, Any]],
        snapshot_dir: str,
        qa_summary: dict[str, Any],
        asset_id: str | None = None,
        version_id: str | None = None,
    ) -> dict[str, Any]:
        with _file_lock(self.path):
            self.reload_state()
            aid = str(asset_id or "").strip() or f"sfx_{uuid.uuid4().hex[:10]}"
            vid = str(version_id or "").strip() or f"sfxv_1_{uuid.uuid4().hex[:6]}"
            now = _now_iso()
            snap = {
                "title": title,
                "spec": copy.deepcopy(spec),
                "exportDir": export_dir,
                "wavPaths": list(wav_paths),
                "generatedArtifacts": copy.deepcopy(generated_artifacts),
                "snapshotDir": snapshot_dir,
                "qaSummary": copy.deepcopy(qa_summary),
            }
            rec = {
                "assetId": aid,
                "projectId": project_id,
                "versionId": vid,
                "previousVersionId": "",
                "revision": 1,
                "createdAt": now,
                "updatedAt": now,
                **copy.deepcopy(snap),
                "versions": [{"versionId": vid, "revision": 1, "createdAt": now, "state": snap}],
            }
            self._state["assets"][aid] = rec
            self._save()
            return copy.deepcopy(rec)

    def update_asset(
        self,
        asset_id: str,
        *,
        project_id: str,
        expected_version_id: str,
        title: str,
        spec: dict[str, Any],
        export_dir: str,
        wav_paths: list[str],
        generated_artifacts: list[dict[str, Any]],
        snapshot_dir: str,
        qa_summary: dict[str, Any],
        version_id: str | None = None,
    ) -> dict[str, Any]:
        with _file_lock(self.path):
            self.reload_state()
            cur = self._state.get("assets", {}).get(asset_id)
            if not isinstance(cur, dict):
                return {"ok": False, "code": "ASSET_NOT_FOUND", "message": f"未找到音效资产：{asset_id}"}
            if str(cur.get("projectId") or "") != project_id:
                return {"ok": False, "code": "WRONG_PROJECT", "message": "音效资产不属于当前工程。"}
            cur_vid = str(cur.get("versionId") or "")
            if cur_vid != str(expected_version_id or "").strip():
                return {"ok": False, "code": "VERSION_CONFLICT", "message": f"音效资产版本已变化（当前 {cur_vid}）。", "currentVersionId": cur_vid}

            new_rev = int(cur.get("revision") or 1) + 1
            new_vid = str(version_id or "").strip() or f"sfxv_{new_rev}_{uuid.uuid4().hex[:6]}"
            now = _now_iso()
            snap = {
                "title": title,
                "spec": copy.deepcopy(spec),
                "exportDir": export_dir,
                "wavPaths": list(wav_paths),
                "generatedArtifacts": copy.deepcopy(generated_artifacts),
                "snapshotDir": snapshot_dir,
                "qaSummary": copy.deepcopy(qa_summary),
            }
            cur["previousVersionId"] = cur_vid
            cur["versionId"] = new_vid
            cur["revision"] = new_rev
            cur["updatedAt"] = now
            cur.update(copy.deepcopy(snap))
            cur.setdefault("versions", []).append({"versionId": new_vid, "revision": new_rev, "createdAt": now, "state": snap})
            self._save()
            return {"ok": True, "asset": copy.deepcopy(cur), "versionId": new_vid, "previousVersionId": cur_vid}

    def archive_asset(self, asset_id: str, *, project_id: str, expected_version_id: str) -> dict[str, Any]:
        with _file_lock(self.path):
            self.reload_state()
            cur = self._state.get("assets", {}).get(asset_id)
            if not isinstance(cur, dict):
                return {"ok": False, "code": "ASSET_NOT_FOUND", "message": f"未找到音效资产：{asset_id}"}
            if str(cur.get("projectId") or "") != project_id:
                return {"ok": False, "code": "WRONG_PROJECT", "message": "音效资产不属于当前工程。"}
            if str(cur.get("versionId") or "") != str(expected_version_id or "").strip():
                return {"ok": False, "code": "VERSION_CONFLICT", "message": "音效资产已有后续修改，已保留现场。"}
            removed = self._state["assets"].pop(asset_id)
            removed["archivedAt"] = _now_iso()
            self._state.setdefault("archivedAssets", {})[asset_id] = removed
            self._save()
            return {"ok": True, "archivedAsset": copy.deepcopy(removed)}

    def rollback_to_version(self, asset_id: str, *, project_id: str, expected_current_version_id: str, target_version_id: str) -> dict[str, Any]:
        with _file_lock(self.path):
            self.reload_state()
            cur = self._state.get("assets", {}).get(asset_id)
            if not isinstance(cur, dict):
                return {"ok": False, "code": "ASSET_NOT_FOUND", "message": f"未找到音效资产：{asset_id}"}
            if str(cur.get("projectId") or "") != project_id:
                return {"ok": False, "code": "WRONG_PROJECT", "message": "音效资产不属于当前工程。"}
            if str(cur.get("versionId") or "") != str(expected_current_version_id or "").strip():
                return {"ok": False, "code": "VERSION_CONFLICT", "message": "音效资产已有后续修改，已保留现场。"}
            target_entry = next((v for v in (cur.get("versions") or []) if v.get("versionId") == target_version_id), None)
            if target_entry is None or not isinstance(target_entry.get("state"), dict):
                return {"ok": False, "code": "VERSION_NOT_FOUND", "message": f"未找到历史版本 {target_version_id}。"}
            tstate = copy.deepcopy(target_entry["state"])
            new_rev = int(cur.get("revision") or 1) + 1
            rb_vid = f"sfxrb_{new_rev}_{uuid.uuid4().hex[:6]}"
            now = _now_iso()
            cur["previousVersionId"] = expected_current_version_id
            cur["restoredFromVersionId"] = target_version_id
            cur["versionId"] = rb_vid
            cur["revision"] = new_rev
            cur["updatedAt"] = now
            cur.update(copy.deepcopy(tstate))
            cur.setdefault("versions", []).append(
                {"versionId": rb_vid, "revision": new_rev, "createdAt": now, "restoredFromVersionId": target_version_id, "state": tstate}
            )
            self._save()
            return {"ok": True, "asset": copy.deepcopy(cur), "versionId": rb_vid, "restoredState": tstate}
