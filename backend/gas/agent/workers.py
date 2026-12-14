"""Orca-inspired Parallel Specialist Worker Fleet with game-domain isolation & Needs-You inbox."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import re
from typing import Any
import uuid


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


ROLE_PROFILES: dict[str, dict[str, str]] = {
    "modeling": {
        "label": "3D 建模工",
        "badge": "MODEL",
        "prefix": (
            "【并行分工角色：离线 3D 建模专员（目录隔离）】\n"
            "- 允许写入目录：`assets/src/`、`assets/exported/<asset_name>/`、`docs/design/`、`assets/CATALOG.md`。\n"
            "- **严禁修改 `src/` 游戏脚本或通过 Studio MCP 改动 `place1.rbxl` 主场景**，避免与场景/代码 Worker 冲突。\n"
            "- 完成后必须输出四视图对比图并登记 `assets/CATALOG.md`。"
        ),
    },
    "scripting": {
        "label": "脚本逻辑工",
        "badge": "CODE",
        "prefix": (
            "【并行分工角色：游戏玩法与脚本专员（脚本域隔离）】\n"
            "- 专注编写/修复 `src/` 下客户端、服务端与共享模块脚本，尽量不破坏性改动 `Workspace` 地形与美术摆件。\n"
            "- 完成后说明改动的脚本路径、验证要点与是否有待确认交互。"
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
            "- 优先使用 `studio_audit_scene`、`studio_verify_gameplay`、`studio_capture_motion_preview` 或 `dreamcraft` CLI 做实机检查。\n"
            "- 客观列出至少 3 条可验证的几何/光影/穿模/报错问题，严禁跳过检查直接宣称完美。"
        ),
    },
}

_NEEDS_YOU_RE = re.compile(
    r"(需要你确认|请你确认|等你拍板|请选择|你想选哪|请告诉我|NEEDS_YOU|等待确认|授权权限|请提供)",
    re.IGNORECASE,
)


class WorkerManager:
    """Manages parallel background specialist workers & Orca-style hook status notifications."""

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
    ) -> dict[str, Any]:
        proj = self.config_store.get_project(project_id)
        cfg = self.config_store.load()
        eng = cfg["engine"]
        clean_role = role if role in ROLE_PROFILES else "modeling"
        prof = ROLE_PROFILES[clean_role]
        use_provider = (provider or eng.get("provider") or "cli_agy").strip()
        use_model = (model if model is not None else eng.get("model") or "").strip()
        use_effort = (effort or eng.get("effort") or "high").strip()

        wid = f"wk_{uuid.uuid4().hex[:8]}"
        short_title = title.strip() or f"{prof['label']} · {prompt.strip()[:22]}"
        sess = self.db.create_session(proj["id"], title=f"[Worker] {short_title}", provider=use_provider)
        now = _now_iso()
        wk: dict[str, Any] = {
            "id": wid,
            "projectId": proj["id"],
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
            "statusText": "排队等待启动…",
            "question": "",
            "summary": "",
            "error": "",
            "snapshotId": "",
            "tools": [],
            "createdAt": now,
            "updatedAt": now,
        }
        self._workers[wid] = wk
        self._launch_task(wid, f"{prof['prefix']}\n\n=== 派发给你的具体任务 ===\n{prompt.strip()}")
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

    def delete(self, worker_id: str) -> bool:
        task = self._tasks.pop(worker_id, None)
        if task and not task.done():
            task.cancel()
        return self._workers.pop(worker_id, None) is not None

    def _launch_task(self, worker_id: str, turn_prompt: str) -> None:
        async def _runner() -> None:
            wk = self._workers[worker_id]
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
        wk["statusText"] = f"正在运行 {wk['roleLabel']}…"
        wk["updatedAt"] = _now_iso()
        mode = "ask" if wk["role"] == "qa" else "agent"
        res = await self.orchestrator.run_turn(
            session_id=wk["sessionId"],
            user_text=turn_prompt,
            provider_override=wk["provider"],
            model_override=wk["model"],
            effort_override=wk["effort"],
            mode=mode,
            emit=on_ev,
        )
        msg = res.get("assistantMessage") or {}
        reply_txt = str(msg.get("content") or "").strip()
        snap = res.get("snapshot")
        if snap and snap.get("id"):
            wk["snapshotId"] = str(snap["id"])
        wk["summary"] = reply_txt[:420]
        if wk["status"] != "needs_you":
            # Detect whether the worker explicitly paused asking for user confirmation / decision
            tail = reply_txt[-260:]
            if _NEEDS_YOU_RE.search(tail) and ("?" in tail or "？" in tail or "请选择" in tail or "NEEDS_YOU" in reply_txt):
                wk["status"] = "needs_you"
                wk["question"] = tail
                wk["statusText"] = "等待你确认或拍板"
            else:
                wk["status"] = "done"
                wk["statusText"] = "已完成，可点击查看结果"
        wk["updatedAt"] = _now_iso()
