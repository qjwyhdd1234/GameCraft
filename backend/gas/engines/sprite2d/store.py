"""Project-scoped, cross-instance-locked asset store & optimistic-CAS versioning for 2D sprite assets."""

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
                        raise TimeoutError(f"sprite2d_lock_timeout:{path.name}")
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


class Sprite2DAssetStore:
    """Persistent, project-isolated 2D sprite asset ledger with CAS version history."""

    def __init__(self, data_dir: Path | str) -> None:
        self.data_dir = Path(data_dir)
        self.path = self.data_dir / "sprite2d_assets.json"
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
            return None, {"code": "ASSET_NOT_FOUND", "message": f"未找到 2D 资产：{aid}"}
        owner = str(item.get("projectId") or "").strip()
        if not owner:
            return None, {"code": "UNOWNED_ASSET", "message": f"资产 {aid} 缺少工程归属。"}
        if owner != pid:
            return None, {
                "code": "WRONG_PROJECT",
                "message": f"2D 资产 {aid} 属于工程 {owner}，当前工程为 {pid}，已拒绝跨工程访问。",
            }
        return item, None

    def create_asset(
        self,
        *,
        project_id: str,
        kind: str,
        title: str,
        spec: dict[str, Any],
        export_dir: str,
        output_paths: dict[str, Any],
        preview_path: str,
        generated_artifacts: list[dict[str, Any]],
        snapshot_dir: str,
        qa_summary: dict[str, Any],
        asset_id: str | None = None,
        version_id: str | None = None,
    ) -> dict[str, Any]:
        with _file_lock(self.path):
            self.reload_state()
            aid = str(asset_id or "").strip() or f"sp2d_{uuid.uuid4().hex[:10]}"
            vid = str(version_id or "").strip() or f"spv_1_{uuid.uuid4().hex[:6]}"
            now = _now_iso()
            state_snap = {
                "title": title,
                "kind": kind,
                "spec": copy.deepcopy(spec),
                "exportDir": export_dir,
                "outputPaths": copy.deepcopy(output_paths),
                "previewPath": preview_path,
                "generatedArtifacts": copy.deepcopy(generated_artifacts),
                "snapshotDir": snapshot_dir,
                "qa": copy.deepcopy(qa_summary),
            }
            record = {
                "assetId": aid,
                "projectId": project_id,
                "versionId": vid,
                "previousVersionId": "",
                "revision": 1,
                "createdAt": now,
                "updatedAt": now,
                **copy.deepcopy(state_snap),
                "versions": [
                    {
                        "versionId": vid,
                        "revision": 1,
                        "label": "initial",
                        "savedAt": now,
                        "state": state_snap,
                    }
                ],
            }
            self._state.setdefault("assets", {})[aid] = record
            self._save()
            return copy.deepcopy(record)

    def update_asset_version(
        self,
        asset_id: str,
        *,
        expected_version_id: str,
        project_id: str,
        title: str,
        spec: dict[str, Any],
        export_dir: str,
        output_paths: dict[str, Any],
        preview_path: str,
        generated_artifacts: list[dict[str, Any]],
        snapshot_dir: str,
        qa_summary: dict[str, Any],
        version_id: str | None = None,
    ) -> dict[str, Any]:
        with _file_lock(self.path):
            self.reload_state()
            rec = self._state.get("assets", {}).get(asset_id)
            if not isinstance(rec, dict):
                return {"ok": False, "code": "ASSET_NOT_FOUND", "message": f"未找到 2D 资产：{asset_id}"}
            if str(rec.get("projectId") or "") != project_id:
                return {"ok": False, "code": "WRONG_PROJECT", "message": f"资产 {asset_id} 不属于当前工程。"}
            cur_vid = str(rec.get("versionId") or "").strip()
            exp_vid = str(expected_version_id or "").strip()
            if not exp_vid or exp_vid != cur_vid:
                return {
                    "ok": False,
                    "code": "VERSION_CONFLICT",
                    "message": f"资产版本已变化（传入 baseVersion={exp_vid}，当前 versionId={cur_vid}），请重新读取后再迭代。",
                    "assetId": asset_id,
                    "expectedVersionId": exp_vid,
                    "currentVersionId": cur_vid,
                }
            next_rev = max(1, int(rec.get("revision") or 1)) + 1
            new_vid = str(version_id or "").strip() or f"spv_{next_rev}_{uuid.uuid4().hex[:6]}"
            now = _now_iso()
            state_snap = {
                "title": title,
                "kind": rec.get("kind"),
                "spec": copy.deepcopy(spec),
                "exportDir": export_dir,
                "outputPaths": copy.deepcopy(output_paths),
                "previewPath": preview_path,
                "generatedArtifacts": copy.deepcopy(generated_artifacts),
                "snapshotDir": snapshot_dir,
                "qa": copy.deepcopy(qa_summary),
            }
            rec.update(copy.deepcopy(state_snap))
            rec["previousVersionId"] = cur_vid
            rec["versionId"] = new_vid
            rec["revision"] = next_rev
            rec["updatedAt"] = now
            rec.setdefault("versions", []).append(
                {
                    "versionId": new_vid,
                    "revision": next_rev,
                    "label": f"v{next_rev}",
                    "savedAt": now,
                    "state": state_snap,
                }
            )
            self._save()
            return {
                "ok": True,
                "assetId": asset_id,
                "versionId": new_vid,
                "previousVersionId": cur_vid,
                "revision": next_rev,
                "asset": copy.deepcopy(rec),
            }

    def rollback_asset_version(
        self,
        asset_id: str,
        *,
        target_version_id: str,
        expected_current_version_id: str,
        project_id: str,
    ) -> dict[str, Any]:
        with _file_lock(self.path):
            self.reload_state()
            rec = self._state.get("assets", {}).get(asset_id)
            if not isinstance(rec, dict):
                return {"ok": False, "code": "ASSET_NOT_FOUND", "message": f"未找到 2D 资产：{asset_id}"}
            if str(rec.get("projectId") or "") != project_id:
                return {"ok": False, "code": "WRONG_PROJECT", "message": f"资产 {asset_id} 不属于当前工程。"}
            cur_vid = str(rec.get("versionId") or "").strip()
            if cur_vid != str(expected_current_version_id or "").strip():
                return {
                    "ok": False,
                    "code": "VERSION_CONFLICT",
                    "message": f"资产 {asset_id} 已被后续修改（当前 {cur_vid}，期望 {expected_current_version_id}）。",
                    "currentVersionId": cur_vid,
                }
            target = next((v for v in (rec.get("versions") or []) if v.get("versionId") == target_version_id), None)
            if target is None:
                return {"ok": False, "code": "VERSION_NOT_FOUND", "message": f"未找到历史版本：{target_version_id}"}
            st = copy.deepcopy(target.get("state") or {})
            next_rev = max(1, int(rec.get("revision") or 1)) + 1
            new_vid = f"sprb_{next_rev}_{uuid.uuid4().hex[:6]}"
            now = _now_iso()
            for k in ("title", "kind", "spec", "exportDir", "outputPaths", "previewPath", "generatedArtifacts", "snapshotDir", "qa"):
                if k in st:
                    rec[k] = copy.deepcopy(st[k])
            rec["previousVersionId"] = cur_vid
            rec["restoredFromVersionId"] = target_version_id
            rec["versionId"] = new_vid
            rec["revision"] = next_rev
            rec["updatedAt"] = now
            rec.setdefault("versions", []).append(
                {
                    "versionId": new_vid,
                    "revision": next_rev,
                    "label": f"undo_to_{target_version_id}",
                    "savedAt": now,
                    "state": copy.deepcopy(st),
                }
            )
            self._save()
            return {
                "ok": True,
                "assetId": asset_id,
                "versionId": new_vid,
                "previousVersionId": cur_vid,
                "restoredFromVersionId": target_version_id,
                "restoredState": copy.deepcopy(st),
                "asset": copy.deepcopy(rec),
            }

    def archive_asset(
        self,
        asset_id: str,
        *,
        expected_version_id: str,
        project_id: str,
    ) -> dict[str, Any]:
        with _file_lock(self.path):
            self.reload_state()
            rec = self._state.get("assets", {}).get(asset_id)
            if not isinstance(rec, dict):
                return {"ok": False, "code": "ASSET_NOT_FOUND", "message": f"未找到 2D 资产：{asset_id}"}
            if str(rec.get("projectId") or "") != project_id:
                return {"ok": False, "code": "WRONG_PROJECT", "message": f"资产 {asset_id} 不属于当前工程。"}
            cur_vid = str(rec.get("versionId") or "").strip()
            if cur_vid != str(expected_version_id or "").strip():
                return {
                    "ok": False,
                    "code": "VERSION_CONFLICT",
                    "message": f"资产 {asset_id} 已被后续修改（当前 {cur_vid}，期望 {expected_version_id}）。",
                    "currentVersionId": cur_vid,
                }
            removed = self._state["assets"].pop(asset_id)
            removed["archivedAt"] = _now_iso()
            self._state.setdefault("archivedAssets", {})[asset_id] = removed
            self._save()
            return {"ok": True, "assetId": asset_id, "archivedVersionId": cur_vid}
