"""Orca-inspired Parallel Specialist Worker Fleet with sandbox isolation, merge/discard & Needs-You inbox."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import difflib
import hashlib
from pathlib import Path
import re
import shutil
from typing import Any
import uuid

from ..config import APP_DATA_DIR, resolve_role_model
from ..engines.platforms import get_platform_adapter
from .tools import _safe_project_path

SANDBOXES_DIR = APP_DATA_DIR / "worker_sandboxes"

_SANDBOX_SKIP_DIRS = frozenset(
    {
        ".git",
        ".genex",
        ".codex",
        ".claude",
        ".tmp",
        "node_modules",
        "dist",
        "dist_local",
        "build",
        "backups",
        "__pycache__",
        ".venv",
        "venv",
        "Packages",
        "DevPackages",
    }
)
_SANDBOX_SKIP_PREFIXES = (
    ("docs", "proof"),
    ("assets", "exported"),
    ("assets", "renders"),
    ("assets", "raw"),
    ("assets", "cache"),
)
_SANDBOX_SKIP_EXTS = frozenset({".rbxl", ".rbxlx", ".rbxl.lock", ".sqlite3", ".db", ".exe", ".dll", ".zip", ".7z"})
_SANDBOX_MAX_FILE_BYTES = 8 * 1024 * 1024
_SANDBOX_MAX_TOTAL_BYTES = 120 * 1024 * 1024
_READONLY_TASK_RE = re.compile(
    r"(仅只读|只读|不改文件|不要修改|未修改|核查|排查|检查清单|复用核查|只查|查看项目)",
    re.IGNORECASE,
)
_NO_STUDIO_HINT_RE = re.compile(
    r"(不连接\s*Studio|不调用\s*Studio|不要.*Studio|不操作\s*Studio|不碰\s*Studio|仅.*本地)",
    re.IGNORECASE,
)
_NEED_STUDIO_HINT_RE = re.compile(
    r"(Studio|实机|Playtest|场景|UI\s*体检|Remote|安全压测)",
    re.IGNORECASE,
)
_TEXT_DIFF_EXTS = frozenset(
    {
        ".luau",
        ".lua",
        ".json",
        ".md",
        ".txt",
        ".toml",
        ".py",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".css",
        ".html",
        ".yaml",
        ".yml",
    }
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fp:
        for chunk in iter(lambda: fp.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _create_sandbox_copy(src_root: Path, worker_id: str) -> tuple[Path, dict[str, tuple[int, str]]]:
    """Copy project workspace into an isolated per-worker sandbox and record baseline checksums."""
    SANDBOXES_DIR.mkdir(parents=True, exist_ok=True)
    sandbox_root = (SANDBOXES_DIR / worker_id).resolve()
    if sandbox_root.exists():
        shutil.rmtree(sandbox_root, ignore_errors=True)
    sandbox_root.mkdir(parents=True, exist_ok=True)

    baseline: dict[str, tuple[int, str]] = {}
    src_res = src_root.resolve()
    if not src_res.is_dir():
        return sandbox_root, baseline

    total_copied = 0
    for p in src_res.rglob("*"):
        rel = p.relative_to(src_res)
        if any(part in _SANDBOX_SKIP_DIRS for part in rel.parts):
            continue
        if any(len(rel.parts) >= len(pref) and rel.parts[: len(pref)] == pref for pref in _SANDBOX_SKIP_PREFIXES):
            continue
        if p.is_dir():
            continue
        if p.suffix.lower() in _SANDBOX_SKIP_EXTS or p.name.lower().endswith(".rbxl.lock"):
            continue
        try:
            st = p.stat()
            if st.st_size > _SANDBOX_MAX_FILE_BYTES:
                # Skip huge binary blobs (>8MB) when cloning sandbox to keep spawn instant
                continue
            if total_copied + st.st_size > _SANDBOX_MAX_TOTAL_BYTES:
                continue
            dst = sandbox_root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dst)
            total_copied += st.st_size
            baseline[rel.as_posix()] = (st.st_size, _file_sha256(dst))
        except OSError:
            continue
    return sandbox_root, baseline


def _compute_sandbox_diff(
    sandbox_root: Path,
    baseline: dict[str, tuple[int, str]],
    real_root: Path,
    *,
    include_text_diff: bool = False,
) -> dict[str, Any]:
    """Compare worker sandbox against its initial baseline snapshot."""
    added: list[dict[str, Any]] = []
    modified: list[dict[str, Any]] = []
    deleted: list[dict[str, Any]] = []
    seen_now: set[str] = set()

    if sandbox_root.is_dir():
        for p in sorted(sandbox_root.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(sandbox_root)
            if any(part in _SANDBOX_SKIP_DIRS for part in rel.parts):
                continue
            rel_posix = rel.as_posix()
            seen_now.add(rel_posix)
            try:
                sz = p.stat().st_size
                sha = _file_sha256(p)
            except OSError:
                continue

            prev = baseline.get(rel_posix)
            if prev is None:
                entry: dict[str, Any] = {"path": rel_posix, "status": "added", "bytes": sz}
                if include_text_diff and p.suffix.lower() in _TEXT_DIFF_EXTS and sz <= 200_000:
                    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
                    entry["diff"] = "\n".join(f"+ {ln}" for ln in lines[:120])
                added.append(entry)
            elif prev[0] != sz or prev[1] != sha:
                entry = {"path": rel_posix, "status": "modified", "bytes": sz, "deltaBytes": sz - prev[0]}
                if include_text_diff and p.suffix.lower() in _TEXT_DIFF_EXTS and sz <= 200_000:
                    orig_p = real_root / rel
                    old_lines = orig_p.read_text(encoding="utf-8", errors="replace").splitlines() if orig_p.is_file() else []
                    new_lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
                    udiff = list(
                        difflib.unified_diff(old_lines, new_lines, fromfile=f"a/{rel_posix}", tofile=f"b/{rel_posix}", n=2, lineterm="")
                    )
                    entry["diff"] = "\n".join(udiff[:160])
                modified.append(entry)

    for rel_posix in sorted(baseline.keys()):
        if rel_posix not in seen_now:
            deleted.append({"path": rel_posix, "status": "deleted", "bytes": 0})

    files = [*added, *modified, *deleted]
    return {
        "added": [x["path"] for x in added],
        "modified": [x["path"] for x in modified],
        "deleted": [x["path"] for x in deleted],
        "files": files[:120],
        "totalChanged": len(files),
    }


ROLE_PROFILES: dict[str, dict[str, str]] = {
    "modeling": {
        "label": "3D 建模工",
        "badge": "MODEL",
        "prefix": (
            "【并行分工角色：离线 3D 建模专员（独立沙盒副本隔离）】\n"
            "- 你正在独立副本工作区运行，完成后主工程将预览 Diff 再验收合入。\n"
            "- 专注目录：`assets/src/`、`assets/exported/<asset_name>/`、`docs/design/`、`assets/CATALOG.md`。\n"
            "- **严禁修改 `src/` 游戏脚本或通过 Studio MCP 改动主场景**；完成后输出四视图图并调用 `qa_check_model` 自检。"
        ),
    },
    "scripting": {
        "label": "脚本逻辑工",
        "badge": "CODE",
        "prefix": (
            "【并行分工角色：游戏玩法与脚本专员（独立沙盒副本隔离）】\n"
            "- 你正在独立副本工作区运行，改坏不会污染主工程，验收通过后一键合入。\n"
            "- 专注编写/修复 `src/` 下客户端、服务端与共享模块脚本，完成后主动运行 `qa_check_scripts` 确保 0 报错。"
        ),
    },
    "map": {
        "label": "地图场景工",
        "badge": "MAP",
        "prefix": (
            "【并行分工角色：实时场景与地图专员（独占 Studio 场景锁）】\n"
            "- 你当前持有本机 Roblox Studio 实时场景独占锁，按「全局光影→地形动线→主地标→植被分层→体检截图」执行。\n"
            "- 严禁删改未提及的已完成区域；完成后抓拍防遮挡检验截图并保存。"
        ),
    },
    "qa": {
        "label": "验收质检工",
        "badge": "QA",
        "prefix": (
            "【并行分工角色：只读验收与质检专员】\n"
            "- 优先使用 `qa_check_scripts`、`qa_check_model`、`qa_check_security`、`qa_check_ui`、`studio_audit_scene`、`studio_verify_gameplay` 做全量检查。\n"
            "- 客观列出至少 3 条可验证的问题，严禁跳过检查直接宣称完美。"
        ),
    },
}

_NEEDS_YOU_RE = re.compile(
    r"(需要你确认|请你确认|等你拍板|请选择|你想选哪|请告诉我|NEEDS_YOU|等待确认|授权权限|请提供)",
    re.IGNORECASE,
)


class WorkerManager:
    """Manages parallel background specialist workers with optional sandbox isolation & merge/discard."""

    def __init__(self, orchestrator: Any, db: Any, config_store: Any):
        self.orchestrator = orchestrator
        self.db = db
        self.config_store = config_store
        self._workers: dict[str, dict[str, Any]] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._studio_scene_lock = asyncio.Lock()
        self._hook_states: dict[str, dict[str, Any]] = {}

    def record_hook_status(
        self,
        *,
        session_id: str = "",
        worker_id: str = "",
        state: str = "working",
        message: str = "",
    ) -> dict[str, Any]:
        clean_state = state if state in ("working", "needs_you", "done", "error") else "working"
        entry = {
            "sessionId": session_id,
            "workerId": worker_id,
            "state": clean_state,
            "message": (message or "")[:240],
            "updatedAt": _now_iso(),
        }
        if session_id:
            self._hook_states[session_id] = entry
        if worker_id and worker_id in self._workers:
            wk = self._workers[worker_id]
            wk["status"] = clean_state
            wk["statusText"] = entry["message"] or wk.get("statusText", "")
            if clean_state == "needs_you" and message:
                wk["question"] = message[:400]
            wk["updatedAt"] = entry["updatedAt"]
        return entry

    def get_hook_states(self) -> dict[str, dict[str, Any]]:
        return dict(self._hook_states)

    def list_workers(self, project_id: str | None = None) -> list[dict[str, Any]]:
        items = list(self._workers.values())
        if project_id:
            items = [w for w in items if w.get("projectId") == project_id]
        items.sort(key=lambda w: w.get("updatedAt") or "", reverse=True)
        return [self._public(w) for w in items[:30]]

    def get_worker(self, worker_id: str) -> dict[str, Any] | None:
        wk = self._workers.get(worker_id)
        return self._public(wk) if wk else None

    def _public(self, wk: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": wk["id"],
            "projectId": wk["projectId"],
            "sessionId": wk["sessionId"],
            "role": wk["role"],
            "roleLabel": wk["roleLabel"],
            "badge": wk["badge"],
            "title": wk["title"],
            "prompt": wk["prompt"],
            "provider": wk["provider"],
            "model": wk["model"],
            "status": wk["status"],
            "statusText": wk["statusText"],
            "question": wk.get("question") or "",
            "summary": wk.get("summary") or "",
            "error": wk.get("error") or "",
            "snapshotId": wk.get("snapshotId") or "",
            "toolCount": len(wk.get("tools") or []),
            "recentTools": (wk.get("tools") or [])[-6:],
            "isolated": bool(wk.get("isolated", False)),
            "sandboxState": wk.get("sandboxState") or "none",
            "sandboxChangedCount": int(wk.get("sandboxChangedCount") or 0),
            "sandboxQaPassed": wk.get("sandboxQaPassed"),
            "sandboxQaSummary": wk.get("sandboxQaSummary") or "",
            "createdAt": wk["createdAt"],
            "updatedAt": wk["updatedAt"],
        }

    def spawn(
        self,
        *,
        project_id: str | None = None,
        role: str = "modeling",
        prompt: str,
        title: str = "",
        provider: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        isolated: bool | None = None,
    ) -> dict[str, Any]:
        proj = self.config_store.get_project(project_id)
        cfg = self.config_store.load()
        eng = cfg["engine"]
        clean_role = role if role in ROLE_PROFILES else "modeling"
        prof = ROLE_PROFILES[clean_role]

        # Resolve per-role model ("worker" slot in engine.roleModels -> fallback to main model)
        role_prov, role_model, role_eff = resolve_role_model(eng, "worker")
        use_provider = (provider or role_prov or "cli_agy").strip()
        use_model = (model if model is not None else role_model).strip()
        use_effort = (effort or role_eff or "high").strip()

        is_readonly_prompt = bool(_READONLY_TASK_RE.search(prompt or ""))
        use_isolated = (
            bool(isolated)
            if isolated is not None
            else (clean_role in ("modeling", "scripting") and not is_readonly_prompt)
        )

        wid = f"wk_{uuid.uuid4().hex[:8]}"
        short_title = title.strip() or f"{prof['label']} · {prompt.strip()[:22]}"
        sess = self.db.create_session(proj["id"], title=f"[Worker] {short_title}", provider=use_provider)
        now = _now_iso()
        wk: dict[str, Any] = {
            "id": wid,
            "projectId": proj["id"],
            "projectRoot": str(Path(proj["root"]).resolve()),
            "projectKind": str(proj.get("kind") or "roblox"),
            "sessionId": sess["id"],
            "role": clean_role,
            "roleLabel": prof["label"],
            "badge": prof["badge"],
            "title": short_title,
            "prompt": prompt.strip(),
            "provider": use_provider,
            "model": use_model,
            "effort": use_effort,
            "status": "queued",
            "statusText": "正在准备隔离副本…" if use_isolated else "排队等待启动…",
            "question": "",
            "summary": "",
            "error": "",
            "snapshotId": "",
            "tools": [],
            "isolated": use_isolated,
            "sandboxPath": "",
            "sandboxBaseline": {},
            "sandboxState": "preparing" if use_isolated else "none",
            "sandboxChangedCount": 0,
            "sandboxQaPassed": None,
            "sandboxQaSummary": "",
            "createdAt": now,
            "updatedAt": now,
        }
        self._workers[wid] = wk
        self._launch_task(wid, prompt.strip())
        return self._public(wk)

    def reply(self, worker_id: str, answer: str) -> dict[str, Any]:
        wk = self._workers.get(worker_id)
        if not wk:
            raise KeyError(f"Worker not found: {worker_id}")
        old_task = self._tasks.get(worker_id)
        if old_task and not old_task.done():
            raise RuntimeError("该 Worker 仍在运行中，请先等待完成或取消。")
        wk["question"] = ""
        wk["error"] = ""
        wk["status"] = "queued"
        wk["statusText"] = "已收到你的答复，正在继续推进…"
        wk["updatedAt"] = _now_iso()
        self._launch_task(worker_id, f"用户已针对你的确认请求给出决定：\n{answer.strip()}\n\n请按此继续完成任务。")
        return self._public(wk)

    def cancel(self, worker_id: str) -> dict[str, Any]:
        wk = self._workers.get(worker_id)
        if not wk:
            raise KeyError(f"Worker not found: {worker_id}")
        task = self._tasks.get(worker_id)
        if task and not task.done():
            task.cancel()
        wk["status"] = "cancelled"
        wk["statusText"] = "已手动终止"
        wk["updatedAt"] = _now_iso()
        return self._public(wk)

    def _cleanup_sandbox_dir(self, wk: dict[str, Any]) -> None:
        sp = str(wk.get("sandboxPath") or "").strip()
        if not sp:
            return
        try:
            p = Path(sp).resolve()
            base = SANDBOXES_DIR.resolve()
            if base in p.parents and p.exists():
                shutil.rmtree(p, ignore_errors=True)
        except Exception:
            pass

    def delete(self, worker_id: str) -> bool:
        task = self._tasks.pop(worker_id, None)
        if task and not task.done():
            task.cancel()
        wk = self._workers.pop(worker_id, None)
        if wk:
            self._cleanup_sandbox_dir(wk)
            return True
        return False

    def cancel_all(self) -> None:
        for wid, task in list(self._tasks.items()):
            if task and not task.done():
                task.cancel()
            wk = self._workers.get(wid)
            if wk and wk.get("status") in ("queued", "working", "running"):
                wk["status"] = "cancelled"
                wk["statusText"] = "已手动终止"
                wk["updatedAt"] = _now_iso()
        self._tasks.clear()

    def get_sandbox_diff(self, worker_id: str) -> dict[str, Any]:
        wk = self._workers.get(worker_id)
        if not wk:
            raise KeyError(f"Worker not found: {worker_id}")
        sp = str(wk.get("sandboxPath") or "").strip()
        if not wk.get("isolated") or not sp or not Path(sp).is_dir():
            return {
                "ok": True,
                "workerId": worker_id,
                "isolated": bool(wk.get("isolated")),
                "sandboxState": wk.get("sandboxState") or "none",
                "totalChanged": 0,
                "added": [],
                "modified": [],
                "deleted": [],
                "files": [],
                "qaPassed": wk.get("sandboxQaPassed"),
                "qaSummary": wk.get("sandboxQaSummary") or "",
            }
        diff = _compute_sandbox_diff(
            Path(sp),
            wk.get("sandboxBaseline") or {},
            Path(wk["projectRoot"]),
            include_text_diff=True,
        )
        wk["sandboxChangedCount"] = diff["totalChanged"]
        return {
            "ok": True,
            "workerId": worker_id,
            "isolated": True,
            "sandboxState": wk.get("sandboxState") or "ready_to_merge",
            "qaPassed": wk.get("sandboxQaPassed"),
            "qaSummary": wk.get("sandboxQaSummary") or "",
            **diff,
        }

    def merge_sandbox(self, worker_id: str) -> dict[str, Any]:
        """Atomically merge only changed files from worker sandbox into real project root (with backup)."""
        wk = self._workers.get(worker_id)
        if not wk:
            raise KeyError(f"Worker not found: {worker_id}")
        task = self._tasks.get(worker_id)
        if task and not task.done():
            raise RuntimeError("该 Worker 仍在执行中，请等完成后再合入主工程。")
        sp = str(wk.get("sandboxPath") or "").strip()
        if not sp or not Path(sp).is_dir():
            raise RuntimeError("该 Worker 没有可合入的沙盒副本。")

        sandbox_root = Path(sp).resolve()
        real_root = Path(wk["projectRoot"]).resolve()
        diff = _compute_sandbox_diff(sandbox_root, wk.get("sandboxBaseline") or {}, real_root, include_text_diff=False)
        if diff["totalChanged"] == 0:
            self._cleanup_sandbox_dir(wk)
            wk["sandboxState"] = "merged"
            wk["statusText"] = "无文件变更，已清理沙盒"
            wk["updatedAt"] = _now_iso()
            return {"ok": True, "mergedCount": 0, "files": [], "worker": self._public(wk)}

        # Pre-merge backup of overwritten/deleted files
        backup_dir = SANDBOXES_DIR / f"{worker_id}_premerge_backup"
        merged_files: list[str] = []
        deleted_files: list[str] = []

        for rel_posix in [*diff["added"], *diff["modified"]]:
            src_f = _safe_project_path(sandbox_root, rel_posix)
            dst_f = _safe_project_path(real_root, rel_posix)
            if not src_f.is_file():
                continue
            if dst_f.is_file():
                bkp = backup_dir / rel_posix
                bkp.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dst_f, bkp)
            dst_f.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_f, dst_f)
            merged_files.append(rel_posix)

        for rel_posix in diff["deleted"]:
            dst_f = _safe_project_path(real_root, rel_posix)
            if dst_f.is_file():
                bkp = backup_dir / rel_posix
                bkp.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dst_f, bkp)
                dst_f.unlink()
                deleted_files.append(rel_posix)

        self._cleanup_sandbox_dir(wk)
        wk["sandboxPath"] = ""
        wk["sandboxState"] = "merged"
        wk["sandboxChangedCount"] = len(merged_files) + len(deleted_files)
        wk["statusText"] = f"已安全合入 {len(merged_files)} 处新增/修改" + (f"、{len(deleted_files)} 处删除" if deleted_files else "")
        wk["updatedAt"] = _now_iso()
        return {
            "ok": True,
            "mergedCount": len(merged_files) + len(deleted_files),
            "mergedFiles": merged_files,
            "deletedFiles": deleted_files,
            "backupDir": str(backup_dir) if backup_dir.exists() else "",
            "worker": self._public(wk),
        }

    def discard_sandbox(self, worker_id: str) -> dict[str, Any]:
        """Discard worker sandbox completely without touching the real project root."""
        wk = self._workers.get(worker_id)
        if not wk:
            raise KeyError(f"Worker not found: {worker_id}")
        task = self._tasks.get(worker_id)
        if task and not task.done():
            task.cancel()
        self._cleanup_sandbox_dir(wk)
        wk["sandboxPath"] = ""
        wk["sandboxState"] = "discarded"
        wk["sandboxChangedCount"] = 0
        wk["statusText"] = "已丢弃沙盒副本（主工程零污染）"
        wk["updatedAt"] = _now_iso()
        return {"ok": True, "worker": self._public(wk)}

    def _launch_task(self, worker_id: str, turn_prompt: str) -> None:
        async def _runner() -> None:
            wk = self._workers.get(worker_id)
            if wk is None:
                return
            need_lock = wk["role"] == "map"

            async def _on_ev(ev: dict[str, Any]) -> None:
                etype = ev.get("type")
                wk["updatedAt"] = _now_iso()
                if etype == "status" and ev.get("text"):
                    wk["statusText"] = str(ev["text"])[:140]
                elif etype == "tool_start":
                    tname = str(ev.get("tool") or "tool")
                    wk["statusText"] = f"正在执行 {tname}…"
                    wk["tools"].append({"tool": tname, "status": "running"})
                elif etype == "tool_end":
                    tname = str(ev.get("tool") or "tool")
                    ok = bool(ev.get("ok", True))
                    if wk["tools"] and wk["tools"][-1]["tool"] == tname:
                        wk["tools"][-1]["status"] = "ok" if ok else "err"
                    else:
                        wk["tools"].append({"tool": tname, "status": "ok" if ok else "err"})

            try:
                if need_lock and self._studio_scene_lock.locked():
                    wk["status"] = "queued"
                    wk["statusText"] = "等待另一位地图 Worker 释放 Studio 场景独占锁…"
                if need_lock:
                    async with self._studio_scene_lock:
                        await self._execute_worker_turn(wk, turn_prompt, _on_ev)
                else:
                    await self._execute_worker_turn(wk, turn_prompt, _on_ev)
            except asyncio.CancelledError:
                wk["status"] = "cancelled"
                wk["statusText"] = "已取消"
                wk["updatedAt"] = _now_iso()
            except Exception as exc:
                wk["status"] = "error"
                wk["error"] = str(exc)[:300]
                wk["statusText"] = f"执行出错：{str(exc)[:100]}"
                wk["updatedAt"] = _now_iso()

        self._tasks[worker_id] = asyncio.create_task(_runner(), name=f"GAS-Worker-{worker_id}")

    async def _execute_worker_turn(self, wk: dict[str, Any], turn_prompt: str, on_ev) -> None:
        wk["status"] = "working"
        sandbox_root: Path | None = None
        if wk.get("isolated"):
            existing_sp = str(wk.get("sandboxPath") or "").strip()
            if existing_sp and Path(existing_sp).is_dir():
                sandbox_root = Path(existing_sp)
            else:
                wk["statusText"] = "正在创建独立沙盒副本（零污染主工程）…"
                wk["updatedAt"] = _now_iso()
                sandbox_root, baseline = await asyncio.to_thread(
                    _create_sandbox_copy, Path(wk["projectRoot"]), wk["id"]
                )
                wk["sandboxPath"] = str(sandbox_root)
                wk["sandboxBaseline"] = baseline
                wk["sandboxState"] = "active"

        wk["statusText"] = f"正在运行 {wk['roleLabel']}" + ("（沙盒隔离）…" if sandbox_root else "…")
        wk["updatedAt"] = _now_iso()
        prof = ROLE_PROFILES.get(wk["role"], ROLE_PROFILES["modeling"])
        is_ro_task = wk["role"] == "qa" or (bool(_READONLY_TASK_RE.search(wk.get("prompt") or "")) and not wk.get("isolated"))
        mode = "ask" if is_ro_task else "agent"
        if wk["role"] == "map":
            allow_studio = True
        elif wk["role"] == "qa":
            p_txt = wk.get("prompt") or ""
            allow_studio = bool(_NEED_STUDIO_HINT_RE.search(p_txt)) and not bool(_NO_STUDIO_HINT_RE.search(p_txt))
        else:
            # Isolated modeling/scripting workers must NEVER touch live Roblox Studio concurrently with Lead
            allow_studio = False

        res = await self.orchestrator.run_turn(
            session_id=wk["sessionId"],
            user_text=turn_prompt,
            provider_override=wk["provider"],
            model_override=wk["model"],
            effort_override=wk["effort"],
            mode=mode,
            speed="fast",
            project_root_override=sandbox_root,
            system_prompt_extra=prof["prefix"],
            allow_studio=allow_studio,
            emit=on_ev,
        )
        msg = res.get("assistantMessage") or {}
        reply_txt = str(msg.get("content") or "").strip()
        snap = res.get("snapshot")
        if snap and snap.get("id"):
            wk["snapshotId"] = str(snap["id"])
        wk["summary"] = reply_txt[:420]

        # Evaluate isolated sandbox diff + automatic pre-merge QA gate
        if sandbox_root is not None and sandbox_root.is_dir():
            diff = await asyncio.to_thread(
                _compute_sandbox_diff, sandbox_root, wk.get("sandboxBaseline") or {}, Path(wk["projectRoot"])
            )
            wk["sandboxChangedCount"] = diff["totalChanged"]
            if diff["totalChanged"] > 0:
                wk["sandboxState"] = "ready_to_merge"
                adapter = get_platform_adapter(wk.get("projectKind"))
                touched = [*diff["added"], *diff["modified"]]
                qa_notes: list[str] = []
                qa_ok = True
                if any(f.lower().endswith((".luau", ".lua")) for f in touched):
                    srep = await adapter.check_scripts(sandbox_root, changed_files=touched)
                    qa_ok = qa_ok and bool(srep.get("passed", True))
                    qa_notes.append(str(srep.get("summary") or ""))
                glb_touched = [f for f in touched if f.lower().endswith((".glb", ".gltf"))]
                if glb_touched:
                    mrep = await adapter.check_model(sandbox_root, rel_path=glb_touched[0])
                    qa_ok = qa_ok and bool(mrep.get("passed", True))
                    qa_notes.append(str(mrep.get("summary") or ""))
                wk["sandboxQaPassed"] = qa_ok
                wk["sandboxQaSummary"] = " | ".join(n for n in qa_notes if n)[:220]
            else:
                wk["sandboxState"] = "clean"
                self._cleanup_sandbox_dir(wk)
                wk["sandboxPath"] = ""

        wk["runtimeRunId"] = res.get("runId")
        if not res.get("ok") or res.get("status") == "waiting_user":
            if res.get("status") == "waiting_user":
                wk["status"] = "needs_you"
                wk["statusText"] = reply_txt[:220] or "等待你确认或拍板"
                wk["question"] = reply_txt[:260]
                wk["error"] = ""
            else:
                wk["status"] = "failed"
                wk["statusText"] = reply_txt[:220] or "任务未完成，请核对运行记录。"
                wk["error"] = reply_txt[:260] or "任务未完成"
                wk["question"] = ""
        elif wk["status"] != "needs_you":
            tail = reply_txt[-260:]
            if _NEEDS_YOU_RE.search(tail) and ("?" in tail or "？" in tail or "请选择" in tail or "NEEDS_YOU" in reply_txt):
                wk["status"] = "needs_you"
                wk["question"] = tail
                wk["statusText"] = "等待你确认或拍板"
            else:
                wk["status"] = "done"
                if wk.get("sandboxState") == "ready_to_merge":
                    qa_tag = "✓ QA 通过" if wk.get("sandboxQaPassed") is not False else "⚠ QA 发现问题"
                    wk["statusText"] = f"沙盒完成（{wk['sandboxChangedCount']} 处改动 · {qa_tag}）· 可验收合入或丢弃"
                else:
                    wk["statusText"] = "已完成，可点击查看结果"
        wk["updatedAt"] = _now_iso()
