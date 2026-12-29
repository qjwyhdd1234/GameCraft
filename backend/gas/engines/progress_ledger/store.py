"""Project-scoped, lock-protected, CAS-versioned feature progress ledger (Long-Running Agent Harness).

Persists structured feature checklists and verification evidence to
`<projectRoot>/.gamecraft/progress_ledger.json` and projects a human-readable
`<projectRoot>/.gamecraft/PROGRESS.md` summary so multi-day game development
survives session resets, compactions, and model switches without state drift.
"""

from __future__ import annotations

import copy
import json
import os
import re
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

try:
    import fcntl as _fcntl
except ImportError:
    _fcntl = None

try:
    import msvcrt as _msvcrt
except ImportError:
    _msvcrt = None

SCHEMA_VERSION = "gamecraft.progress_ledger.v1"
MAX_FEATURES = 200
VALID_STATUSES: frozenset[str] = frozenset({"pending", "in_progress", "verified", "blocked", "dropped"})
VALID_PRIORITIES: frozenset[str] = frozenset({"P0", "P1", "P2"})
_FEATURE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,47}$")
_CONCRETE_EVIDENCE_KEYS: frozenset[str] = frozenset({"evidenceId", "testCommand", "artifactPath", "verifiedLevel", "operationId"})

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
                        raise TimeoutError(f"progress_ledger_lock_timeout:{path.name}")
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


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _has_concrete_evidence(evidence: Any) -> bool:
    if not isinstance(evidence, dict):
        return False
    for key in _CONCRETE_EVIDENCE_KEYS:
        val = evidence.get(key)
        if isinstance(val, str) and val.strip():
            return True
    return False


def render_progress_markdown(state: dict[str, Any]) -> str:
    """Render a clean human-readable PROGRESS.md projection from canonical ledger JSON."""
    features = state.get("features") if isinstance(state.get("features"), list) else []
    counts = {s: 0 for s in ("verified", "in_progress", "pending", "blocked", "dropped")}
    for f in features:
        st = str(f.get("status") or "pending")
        if st in counts:
            counts[st] += 1
    icon = {"verified": "[x]", "in_progress": "[-]", "pending": "[ ]", "blocked": "[!]", "dropped": "[~]"}
    lines = [
        f"# Project Progress Ledger — {state.get('goal') or state.get('projectId') or 'GameCraft'}",
        "",
        f"- **Version**: `{state.get('versionId', '')}` | **Updated**: `{state.get('updatedAt', '')}`",
        f"- **Summary**: verified `{counts['verified']}` / in_progress `{counts['in_progress']}` / pending `{counts['pending']}` / blocked `{counts['blocked']}` (total `{len(features)}`)",
        "",
        "## Features",
    ]
    if not features:
        lines.append("_No features planned yet._")
    else:
        for f in features:
            st = str(f.get("status") or "pending")
            mark = icon.get(st, "[ ]")
            prio = f.get("priority") or "P1"
            cat = f.get("category") or "general"
            deps = f.get("dependsOn") or []
            dep_txt = f" (depends: {', '.join(deps)})" if deps else ""
            ev = f.get("evidence") if isinstance(f.get("evidence"), dict) else {}
            ev_bits = [f"{k}={ev[k]}" for k in sorted(_CONCRETE_EVIDENCE_KEYS) if isinstance(ev.get(k), str) and ev[k].strip()]
            ev_txt = f" — evidence: `{', '.join(ev_bits)}`" if ev_bits else ""
            lines.append(f"- {mark} **{f.get('id')}** [{prio}/{cat}] {f.get('title')}{dep_txt}{ev_txt}")
    return "\n".join(lines) + "\n"


def _empty_state(project_id: str) -> dict[str, Any]:
    return {
        "schemaVersion": SCHEMA_VERSION,
        "projectId": project_id,
        "goal": "",
        "versionId": "plv_0",
        "revision": 0,
        "updatedAt": _now_iso(),
        "features": [],
    }


def _summarize_counts(features: list[dict[str, Any]]) -> dict[str, int]:
    out = {"total": len(features), "verified": 0, "in_progress": 0, "pending": 0, "blocked": 0, "dropped": 0}
    for f in features:
        st = str(f.get("status") or "pending")
        if st in out:
            out[st] += 1
    return out


class ProgressLedgerStore:
    """Lock-protected, CAS-versioned cross-session feature ledger stored in `<projectRoot>/.gamecraft/`."""

    def __init__(self, project_root: Path | str, project_id: str) -> None:
        self.project_root = Path(project_root).resolve()
        self.project_id = str(project_id or "").strip()
        self.ledger_path = self.project_root / ".gamecraft" / "progress_ledger.json"
        self.markdown_path = self.project_root / ".gamecraft" / "PROGRESS.md"

    def _load_unlocked(self) -> dict[str, Any]:
        if not self.ledger_path.is_file():
            return _empty_state(self.project_id)
        try:
            raw = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise ValueError(f"进度账本文件已损坏，无法读取：{exc}") from exc
        if not isinstance(raw, dict):
            raise ValueError("进度账本格式无效。")
        owner = str(raw.get("projectId") or "").strip()
        if owner and self.project_id and owner != self.project_id:
            raise PermissionError(f"WRONG_PROJECT: 进度账本属于工程 '{owner}'，当前工程为 '{self.project_id}'。")
        raw.setdefault("schemaVersion", SCHEMA_VERSION)
        raw["projectId"] = owner or self.project_id
        raw.setdefault("features", [])
        raw.setdefault("versionId", "plv_0")
        raw.setdefault("revision", 0)
        return raw

    def _save_unlocked(self, state: dict[str, Any]) -> None:
        _atomic_write_text(self.ledger_path, json.dumps(state, ensure_ascii=False, indent=2) + "\n")
        _atomic_write_text(self.markdown_path, render_progress_markdown(state))

    def read(self, *, status_filter: str = "") -> dict[str, Any]:
        st_f = str(status_filter or "").strip().lower()
        if st_f and st_f not in VALID_STATUSES:
            return {"ok": False, "code": "INVALID_ARGUMENT", "message": f"不支持的状态筛选：{st_f!r}"}
        if not self.ledger_path.is_file():
            state = _empty_state(self.project_id)
            return {
                "ok": True,
                "projectId": state["projectId"],
                "goal": "",
                "versionId": state["versionId"],
                "revision": 0,
                "updatedAt": state["updatedAt"],
                "counts": _summarize_counts([]),
                "nextReadyFeatureIds": [],
                "features": [],
                "ledgerPath": ".gamecraft/progress_ledger.json",
                "markdownPath": ".gamecraft/PROGRESS.md",
            }
        with _file_lock(self.ledger_path):
            state = self._load_unlocked()
            feats = list(state.get("features") or [])
            counts = _summarize_counts(feats)
            if st_f:
                filtered = [f for f in feats if f.get("status") == st_f]
            else:
                filtered = feats
            verified_ids = {f["id"] for f in feats if f.get("status") == "verified"}
            next_ready = [
                f["id"]
                for f in feats
                if f.get("status") in ("pending", "in_progress")
                and all(d in verified_ids for d in (f.get("dependsOn") or []))
            ][:5]
            return {
                "ok": True,
                "projectId": state["projectId"],
                "goal": state.get("goal") or "",
                "versionId": state["versionId"],
                "revision": int(state.get("revision") or 0),
                "updatedAt": state.get("updatedAt") or "",
                "counts": counts,
                "nextReadyFeatureIds": next_ready,
                "features": copy.deepcopy(filtered),
                "ledgerPath": ".gamecraft/progress_ledger.json",
                "markdownPath": ".gamecraft/PROGRESS.md",
            }

    def plan_features(
        self,
        *,
        goal: str | None = None,
        features: list[dict[str, Any]],
        base_version: str | None = None,
        replace: bool = False,
        commit_boundary: Callable[[], dict[str, Any] | None] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(features, list) or not features:
            return {"ok": False, "code": "INVALID_ARGUMENT", "message": "features 必须为非空数组。"}
        if len(features) > MAX_FEATURES:
            return {"ok": False, "code": "INVALID_ARGUMENT", "message": f"单次规划条目超过上限 {MAX_FEATURES}。"}

        with _file_lock(self.ledger_path):
            cur = self._load_unlocked()
            existed = self.ledger_path.is_file()
            cur_vid = str(cur["versionId"])
            if base_version is not None and str(base_version).strip() != cur_vid:
                return {
                    "ok": False,
                    "code": "VERSION_CONFLICT",
                    "message": f"进度账本版本已变化（当前 {cur_vid}，传入 {base_version}），请先 progress.read。",
                    "currentVersionId": cur_vid,
                }
            if existed and replace and not base_version:
                return {
                    "ok": False,
                    "code": "INVALID_ARGUMENT",
                    "message": "replace=true 覆盖已有进度账本必须提供当前 baseVersion。",
                }

            prev_snapshot = copy.deepcopy(cur)
            base_list = [] if replace else copy.deepcopy(cur.get("features") or [])
            by_id: dict[str, dict[str, Any]] = {str(f["id"]): f for f in base_list}
            order: list[str] = [str(f["id"]) for f in base_list]
            now = _now_iso()

            for idx, item in enumerate(features):
                if not isinstance(item, dict):
                    return {"ok": False, "code": "INVALID_ARGUMENT", "message": f"features[{idx}] 必须为对象。"}
                fid = str(item.get("id") or "").strip()
                if not _FEATURE_ID_RE.match(fid):
                    return {"ok": False, "code": "INVALID_ARGUMENT", "message": f"features[{idx}].id 格式无效：{fid!r}"}
                title = str(item.get("title") or "").strip()
                if not title:
                    return {"ok": False, "code": "INVALID_ARGUMENT", "message": f"features[{idx}] 缺少 title。"}
                prio = str(item.get("priority") or "P1").strip().upper()
                if prio not in VALID_PRIORITIES:
                    return {"ok": False, "code": "INVALID_ARGUMENT", "message": f"features[{idx}].priority 无效：{prio!r}"}
                cat = str(item.get("category") or "general").strip()[:48] or "general"
                raw_deps = item.get("dependsOn") or []
                if not isinstance(raw_deps, list) or any(not isinstance(d, str) or not d.strip() for d in raw_deps):
                    return {"ok": False, "code": "INVALID_ARGUMENT", "message": f"features[{idx}].dependsOn 必须为字符串数组。"}
                deps = [d.strip() for d in raw_deps if d.strip() != fid]
                raw_acc = item.get("acceptanceCriteria") or []
                if isinstance(raw_acc, str):
                    raw_acc = [raw_acc]
                if not isinstance(raw_acc, list) or any(not isinstance(a, str) for a in raw_acc):
                    return {"ok": False, "code": "INVALID_ARGUMENT", "message": f"features[{idx}].acceptanceCriteria 必须为字符串数组。"}
                acc = [a.strip()[:240] for a in raw_acc if a.strip()][:12]

                existing = by_id.get(fid)
                if existing is not None:
                    # Never silently downgrade an already-verified item during plan upsert!
                    existing["title"] = title[:160]
                    existing["priority"] = prio
                    existing["category"] = cat
                    existing["dependsOn"] = deps
                    if acc:
                        existing["acceptanceCriteria"] = acc
                    existing["updatedAt"] = now
                else:
                    by_id[fid] = {
                        "id": fid,
                        "title": title[:160],
                        "category": cat,
                        "priority": prio,
                        "status": "pending",
                        "dependsOn": deps,
                        "acceptanceCriteria": acc,
                        "evidence": None,
                        "note": "",
                        "createdAt": now,
                        "updatedAt": now,
                    }
                    order.append(fid)

            if len(order) > MAX_FEATURES:
                return {"ok": False, "code": "INVALID_ARGUMENT", "message": f"进度账本总条目超过上限 {MAX_FEATURES}。"}

            # Validate every dependsOn references a known feature ID in the resulting plan
            known_ids = set(order)
            for fid in order:
                missing_deps = [d for d in by_id[fid].get("dependsOn") or [] if d not in known_ids]
                if missing_deps:
                    return {
                        "ok": False,
                        "code": "INVALID_ARGUMENT",
                        "message": f"条目 '{fid}' 引用了未知依赖：{', '.join(missing_deps)}",
                    }

            if callable(commit_boundary):
                verdict = commit_boundary()
                if isinstance(verdict, dict) and verdict.get("ok") is False:
                    return verdict

            new_rev = int(cur.get("revision") or 0) + 1
            new_vid = f"plv_{new_rev}_{uuid.uuid4().hex[:6]}"
            next_state = {
                "schemaVersion": SCHEMA_VERSION,
                "projectId": cur["projectId"],
                "goal": str(goal).strip()[:240] if goal is not None and str(goal).strip() else str(cur.get("goal") or ""),
                "versionId": new_vid,
                "revision": new_rev,
                "updatedAt": now,
                "features": [by_id[fid] for fid in order],
            }
            self._save_unlocked(next_state)
            return {
                "ok": True,
                "versionId": new_vid,
                "previousVersionId": cur_vid,
                "existedBefore": existed,
                "previousSnapshot": prev_snapshot,
                "counts": _summarize_counts(next_state["features"]),
                "state": copy.deepcopy(next_state),
            }

    def update_feature(
        self,
        *,
        feature_id: str,
        status: str,
        base_version: str | None = None,
        evidence: dict[str, Any] | None = None,
        note: str = "",
        allow_unmet_dependencies: bool = False,
        commit_boundary: Callable[[], dict[str, Any] | None] | None = None,
    ) -> dict[str, Any]:
        fid = str(feature_id or "").strip()
        st = str(status or "").strip().lower()
        if not fid:
            return {"ok": False, "code": "INVALID_ARGUMENT", "message": "缺少 featureId。"}
        if st not in VALID_STATUSES:
            return {"ok": False, "code": "INVALID_ARGUMENT", "message": f"不支持的状态 '{st}'（允许：{sorted(VALID_STATUSES)}）。"}

        # Strict anti-fake-success gate: verified REQUIRES concrete proof
        if st == "verified" and not _has_concrete_evidence(evidence):
            return {
                "ok": False,
                "code": "VERIFICATION_EVIDENCE_REQUIRED",
                "message": (
                    "禁止在无实证情况下将条目置为 verified；"
                    f"必须提供包含至少一项实证键的 evidence 对象（{', '.join(sorted(_CONCRETE_EVIDENCE_KEYS))}）。"
                ),
            }

        with _file_lock(self.ledger_path):
            if not self.ledger_path.is_file():
                return {"ok": False, "code": "NOT_FOUND", "message": "当前工程尚未建立进度账本，请先调用 progress.plan。"}
            cur = self._load_unlocked()
            cur_vid = str(cur["versionId"])
            if base_version is not None and str(base_version).strip() != cur_vid:
                return {
                    "ok": False,
                    "code": "VERSION_CONFLICT",
                    "message": f"进度账本版本已变化（当前 {cur_vid}，传入 {base_version}），请重新 progress.read。",
                    "currentVersionId": cur_vid,
                }
            prev_snapshot = copy.deepcopy(cur)
            feats = copy.deepcopy(cur.get("features") or [])
            by_id = {str(f["id"]): f for f in feats}
            target = by_id.get(fid)
            if target is None:
                return {"ok": False, "code": "NOT_FOUND", "message": f"进度账本中未找到条目 '{fid}'。"}

            if st == "verified" and not allow_unmet_dependencies:
                unmet = [d for d in (target.get("dependsOn") or []) if (by_id.get(d) or {}).get("status") != "verified"]
                if unmet:
                    return {
                        "ok": False,
                        "code": "DEPENDENCY_NOT_VERIFIED",
                        "message": f"条目 '{fid}' 的前置依赖尚未 verified：{', '.join(unmet)}。",
                        "unmetDependencies": unmet,
                    }

            if callable(commit_boundary):
                verdict = commit_boundary()
                if isinstance(verdict, dict) and verdict.get("ok") is False:
                    return verdict

            now = _now_iso()
            target["status"] = st
            target["updatedAt"] = now
            if isinstance(evidence, dict) and evidence:
                target["evidence"] = copy.deepcopy(evidence)
            if note:
                target["note"] = str(note).strip()[:400]

            new_rev = int(cur.get("revision") or 0) + 1
            new_vid = f"plv_{new_rev}_{uuid.uuid4().hex[:6]}"
            next_state = {
                **cur,
                "versionId": new_vid,
                "revision": new_rev,
                "updatedAt": now,
                "features": feats,
            }
            self._save_unlocked(next_state)
            return {
                "ok": True,
                "versionId": new_vid,
                "previousVersionId": cur_vid,
                "existedBefore": True,
                "previousSnapshot": prev_snapshot,
                "feature": copy.deepcopy(target),
                "counts": _summarize_counts(feats),
            }

    def restore_snapshot(
        self,
        *,
        expected_current_version_id: str,
        existed_before: bool,
        previous_snapshot: dict[str, Any] | None,
        commit_boundary: Callable[[], dict[str, Any] | None] | None = None,
    ) -> dict[str, Any]:
        with _file_lock(self.ledger_path):
            if not self.ledger_path.is_file():
                return {"ok": False, "code": "NOT_FOUND", "message": "进度账本文件不存在，无法撤回。"}
            cur = self._load_unlocked()
            cur_vid = str(cur["versionId"])
            if cur_vid != str(expected_current_version_id or "").strip():
                return {
                    "ok": False,
                    "code": "VERSION_CONFLICT",
                    "message": f"进度账本已有后续修改（当前 {cur_vid}，期望 {expected_current_version_id}），已保留现场。",
                    "currentVersionId": cur_vid,
                }
            if callable(commit_boundary):
                verdict = commit_boundary()
                if isinstance(verdict, dict) and verdict.get("ok") is False:
                    return verdict

            if not existed_before:
                self.ledger_path.unlink(missing_ok=True)
                self.markdown_path.unlink(missing_ok=True)
                return {"ok": True, "deleted": True, "restoredVersionId": "plv_0"}

            if not isinstance(previous_snapshot, dict):
                return {"ok": False, "code": "INVALID_UNDO_TOKEN", "message": "撤销凭据缺少上一版快照。"}
            restored = copy.deepcopy(previous_snapshot)
            restored["projectId"] = self.project_id
            self._save_unlocked(restored)
            return {
                "ok": True,
                "deleted": False,
                "restoredVersionId": str(restored.get("versionId") or ""),
                "counts": _summarize_counts(restored.get("features") or []),
            }
