"""Batch 4.0 P1 runtime tool handlers for WeChat/Douyin Mini-Game portability inspection."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ...engines.portable2d import inspect_portable_compatibility
from .g0_contracts import ScopeRef, make_error

SCHEMAS: dict[str, str] = {
    "mini.check_portable": "{} scan project game logic for WeChat/Douyin Mini-Game portability blockers (DOM/window/eval/CDN)",
}

LABELS: dict[str, str] = {
    "mini.check_portable": "检查小游戏可移植性约束",
}


def invoke(name: str, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    pid = str(ctx.get("projectId") or "").strip()
    root_raw = ctx.get("projectRoot")
    if not pid or not root_raw:
        return make_error(
            "SCOPE_CHANGED",
            name,
            "Active project scope (projectId and projectRoot) is required.",
            scope_ref=ScopeRef(projectId=pid, engineKind=str(ctx.get("engineKind") or "web")),
        )
    if name == "mini.check_portable":
        res = inspect_portable_compatibility(Path(root_raw).resolve())
        res["projectId"] = pid
        return res
    return make_error("TARGET_UNAVAILABLE", name, f"Unknown mini tool: {name}")
