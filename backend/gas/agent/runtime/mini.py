"""Batch 4.0 P1/Wave 1 runtime tool handlers for WeChat/Douyin Mini-Game portability & independent export."""

from __future__ import annotations

from pathlib import Path
import uuid
from typing import Any

from ...engines.portable2d.contracts import (
    export_minigame_project,
    inspect_portable_compatibility,
)
from .g0_contracts import ScopeRef, make_error, make_receipt

SCHEMAS: dict[str, str] = {
    "mini.check_portable": "{} scan project game logic for WeChat/Douyin Mini-Game portability blockers (DOM/window/eval/CDN)",
    "mini.export": "{platform:'mini_wx'|'mini_tt', appId?:string} export an independent WeChat or Douyin Mini-Game project from portable core logic",
}

LABELS: dict[str, str] = {
    "mini.check_portable": "检查小游戏可移植性约束",
    "mini.export": "导出微信/抖音独立小游戏工程",
}


def _wrap_tx(res: dict[str, Any], *, mutated: bool, summary: str) -> dict[str, Any]:
    ok = bool(res.get("ok"))
    out = dict(res)
    out["ok"] = ok
    out["verified"] = ok
    out["mutated"] = bool(mutated) if ok else False
    out["status"] = "verified" if ok else str(res.get("status") or "rejected")
    out["summary"] = summary
    out["data"] = {k: v for k, v in res.items() if k not in ("data",)}
    return out


async def invoke(agent: Any, name: str, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    args = dict(args or {})
    pid = str(ctx.get("projectId") or "").strip()
    root_raw = ctx.get("projectRoot") or ctx.get("root")
    if not pid or not root_raw:
        err = make_error(
            "SCOPE_CHANGED",
            name,
            "Active project scope (projectId and root) is required.",
            scope_ref=ScopeRef(projectId=pid, engineKind=str(ctx.get("engineKind") or "web")),
        )
        return _wrap_tx(err, mutated=False, summary=err["error"])

    root = Path(root_raw).resolve()
    if name == "mini.check_portable":
        res = inspect_portable_compatibility(root)
        res["projectId"] = pid
        return _wrap_tx(
            res,
            mutated=False,
            summary=f"小游戏静态兼容扫描完成（状态：{res.get('status')}，阻碍项：{res.get('blockerCount', 0)}）。",
        )

    if name == "mini.export":
        platform = str(args.get("platform") or args.get("target") or "").strip().lower()
        res = export_minigame_project(
            root,
            platform=platform,
            project_id=pid,
            app_id=str(args.get("appId") or "").strip(),
        )
        res["receipt"] = make_receipt(
            operation_id=f"op_{uuid.uuid4().hex[:10]}",
            project_id=pid,
            target=platform or "mini_wx",
            source_saved=True,
            build_passed=bool(res.get("ok")),
            verified_level="static" if res.get("ok") else "none",
            simulator="not_run",
            device="not_run",
            evidence_refs=[res["exportDir"]] if res.get("exportDir") else [],
        )
        return _wrap_tx(
            res,
            mutated=bool(res.get("ok")),
            summary=f"{platform} 小游戏工程导出{'成功' if res.get('ok') else '失败'}：{res.get('exportDir') or res.get('error', '')}",
        )

    err = make_error("TARGET_UNAVAILABLE", name, f"Unknown mini tool: {name}")
    return _wrap_tx(err, mutated=False, summary=err["error"])
