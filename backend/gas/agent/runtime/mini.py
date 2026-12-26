"""Batch 4.0 P1/Phase 2 Track E runtime tool handlers for WeChat/Douyin Mini-Game portability, independent export, and read-only target probe."""

from __future__ import annotations

from pathlib import Path
import uuid
from typing import Any

from ...engines.portable2d.contracts import (
    export_minigame_project,
    inspect_portable_compatibility,
)
from ...engines.portable2d.target_probe import inspect_minigame_target
from .g0_contracts import ScopeRef, VALID_VERIFIED_LEVELS, make_error, make_receipt

SCHEMAS: dict[str, str] = {
    "mini.check_portable": "{platform?:'mini_wx'|'mini_tt'} scan project game logic (including custom ports/) and src/main.js bootGame export for Mini-Game portability blockers",
    "mini.export": "{platform:'mini_wx'|'mini_tt', appId?:string, assetManifest?:string[]} export an independent WeChat or Douyin Mini-Game project from reachable portable core logic",
    "mini.inspect_target": "{platform:'mini_wx'|'mini_tt', exportDir?:string} read-only probe of local WeChat/Douyin DevTools install, project layout, config, and device status (never logs in, uploads, or publishes)",
}

LABELS: dict[str, str] = {
    "mini.check_portable": "检查小游戏可移植性约束",
    "mini.export": "导出微信/抖音独立小游戏工程",
    "mini.inspect_target": "探测微信/抖音小游戏目标环境（只读）",
}


def _wrap_tx(res: dict[str, Any], *, mutated: bool, summary: str, status_override: str | None = None, verified_override: bool | None = None) -> dict[str, Any]:
    ok = bool(res.get("ok"))
    out = dict(res)
    out["ok"] = ok
    out["verified"] = bool(verified_override) if verified_override is not None else ok
    out["mutated"] = bool(mutated) if ok else False
    out["status"] = status_override if status_override is not None else ("verified" if ok else str(res.get("status") or "rejected"))
    out["summary"] = summary
    out["data"] = {k: v for k, v in res.items() if k != "data"}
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
        return _wrap_tx(err, mutated=False, summary=err["error"], verified_override=False, status_override="rejected")

    root = Path(root_raw).resolve()
    if name == "mini.check_portable":
        platform_arg = str(args.get("platform") or args.get("target") or "").strip().lower() or None
        res = inspect_portable_compatibility(root, platform=platform_arg)
        res["projectId"] = pid
        ready = bool(res.get("ok") and res.get("portableReady"))
        return _wrap_tx(
            res,
            mutated=False,
            summary=f"小游戏静态兼容扫描完成（状态：{res.get('status')}，阻碍项：{res.get('blockerCount', 0)}）。",
            status_override=str(res.get("status") or ("static_clean" if ready else "rejected")),
            verified_override=ready,
        )

    if name == "mini.export":
        platform = str(args.get("platform") or args.get("target") or "").strip().lower()
        asset_manifest_raw = args.get("assetManifest")
        asset_manifest = [str(x) for x in asset_manifest_raw if isinstance(x, str)] if isinstance(asset_manifest_raw, list) else None
        res = export_minigame_project(
            root,
            platform=platform,
            project_id=pid,
            app_id=str(args.get("appId") or "").strip(),
            asset_manifest=asset_manifest,
        )
        export_ok = bool(res.get("ok"))
        receipt_level = (
            ("static_export" if "static_export" in VALID_VERIFIED_LEVELS else "static")
            if export_ok
            else "none"
        )
        res["receipt"] = make_receipt(
            operation_id=f"op_{uuid.uuid4().hex[:10]}",
            project_id=pid,
            source_revision=str(res.get("coreRevision") or ""),
            target=platform or "mini_wx",
            artifact_id=str(res.get("targetBuildId") or res.get("exportId") or ""),
            artifact_digest=str(res.get("artifactDigest") or ""),
            source_saved=False,
            build_passed=export_ok,
            verified_level=receipt_level,
            simulator="not_run",
            device="not_run",
            published=False,
            evidence_refs=[res["exportDir"]] if res.get("exportDir") else [],
        )
        return _wrap_tx(
            res,
            mutated=export_ok,
            summary=f"{platform} 小游戏工程静态导出{'成功' if export_ok else '失败'}：{res.get('exportDir') or res.get('error', '')}",
            status_override="static_export" if export_ok else "rejected",
            verified_override=False,  # Static export is NEVER runtime-verified
        )

    if name == "mini.inspect_target":
        platform = str(args.get("platform") or args.get("target") or "").strip().lower()
        export_dir_raw = str(args.get("exportDir") or "").strip() or None
        res = inspect_minigame_target(root, platform=platform, export_dir=export_dir_raw)
        res["projectId"] = pid
        probe_ok = bool(res.get("ok"))
        return _wrap_tx(
            res,
            mutated=False,
            summary=f"{platform} 小游戏目标环境探测完成（status={res.get('status')}，reason={res.get('reason')}，真机未运行）。",
            status_override=str(res.get("status") or "blocked"),
            verified_override=False,
        )

    err = make_error("TARGET_UNAVAILABLE", name, f"Unknown mini tool: {name}")
    return _wrap_tx(err, mutated=False, summary=err["error"], verified_override=False, status_override="rejected")
