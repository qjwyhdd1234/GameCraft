"""Batch 4.0 W1-W6 runtime tool handlers for Web Game projects."""

from __future__ import annotations

from pathlib import Path
import uuid
from typing import Any

from ...engines.web import (
    WebPreviewManager,
    build_web_project,
    export_web_project,
    initialize_web_project,
    inspect_web_project,
    verify_web_preview,
)
from .g0_contracts import ScopeRef, make_error, make_receipt

_PREVIEW_MGR = WebPreviewManager()

SCHEMAS: dict[str, str] = {
    "web.inspect": "{} inspect current Web game project structure, source revision, and PortablePort compatibility",
    "web.initialize": "{title?:string, overwrite?:boolean} scaffold a minimal playable Canvas 2D Web game with PortablePort",
    "web.build": "{} validate references and emit an immutable Web build snapshot",
    "web.preview": "{action?:'start'|'stop', artifactId?:string} start or stop isolated loopback preview server for the current Web build",
    "web.status": "{} check current Web preview server status",
    "web.logs": "{limit?:number} read recent HTTP/preview logs for the current Web project",
    "web.verify": "{artifactId?:string, timeoutSeconds?:number} run real headless browser verification (JS errors, canvas render, real input progression)",
    "web.export": "{artifactId?:string} export a clean self-contained static ZIP from the built snapshot",
}

LABELS: dict[str, str] = {
    "web.inspect": "检查 Web 游戏工程状态",
    "web.initialize": "初始化 Web 游戏工程",
    "web.build": "构建 Web 不可变快照",
    "web.preview": "启动/停止 Web 隔离预览服务",
    "web.status": "查看 Web 预览运行状态",
    "web.logs": "读取 Web 预览日志",
    "web.verify": "在真实浏览器中验证 Web 游戏",
    "web.export": "导出 Web 静态游戏包",
}


def get_preview_manager() -> WebPreviewManager:
    return _PREVIEW_MGR


def _resolve_scope(ctx: dict[str, Any], stage: str) -> tuple[str, Path | None, dict[str, Any] | None]:
    pid = str(ctx.get("projectId") or "").strip()
    root_raw = ctx.get("projectRoot")
    if not pid or not root_raw:
        return (
            "",
            None,
            make_error(
                "SCOPE_CHANGED",
                stage,
                "Active Web project scope (projectId and projectRoot) is required.",
                scope_ref=ScopeRef(projectId=pid, engineKind="web"),
            ),
        )
    return pid, Path(root_raw).resolve(), None


def invoke(name: str, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    pid, root, err = _resolve_scope(ctx, name)
    if err is not None or root is None:
        return err or make_error("SCOPE_CHANGED", name, "Invalid project scope.")

    op_id = f"op_{uuid.uuid4().hex[:10]}"
    if name == "web.inspect":
        return inspect_web_project(root, project_id=pid)

    if name == "web.initialize":
        res = initialize_web_project(
            root,
            title=str(args.get("title") or "GameCraft Web Game"),
            project_id=pid,
            overwrite=bool(args.get("overwrite", False)),
        )
        res["receipt"] = make_receipt(
            operation_id=op_id,
            project_id=pid,
            source_revision=str(res.get("sourceRevision") or ""),
            target="web",
            source_saved=True,
            build_passed=False,
            verified_level="none",
        )
        return res

    if name == "web.build":
        res = build_web_project(root, project_id=pid)
        res["receipt"] = make_receipt(
            operation_id=op_id,
            project_id=pid,
            source_revision=str(res.get("sourceRevision") or ""),
            target="web",
            artifact_id=str(res.get("artifactId") or ""),
            artifact_digest=str(res.get("artifactDigest") or ""),
            source_saved=True,
            build_passed=bool(res.get("buildPassed")),
            verified_level="static" if res.get("ok") else "none",
        )
        return res

    if name == "web.preview":
        action = str(args.get("action") or "start").strip().lower()
        if action == "stop":
            return _PREVIEW_MGR.stop(project_id=pid)
        artifact_id = str(args.get("artifactId") or "").strip()
        if artifact_id:
            serve_dir = root / ".gamecraft" / "builds" / artifact_id
        else:
            built = build_web_project(root, project_id=pid)
            if not built.get("ok"):
                return built
            artifact_id = str(built["artifactId"])
            serve_dir = Path(built["snapshotDir"])
        return _PREVIEW_MGR.start(project_id=pid, serve_dir=serve_dir, artifact_id=artifact_id)

    if name == "web.status":
        return _PREVIEW_MGR.status(project_id=pid)

    if name == "web.logs":
        return _PREVIEW_MGR.logs(project_id=pid, limit=int(args.get("limit") or 50))

    if name == "web.verify":
        artifact_id = str(args.get("artifactId") or "").strip()
        st = _PREVIEW_MGR.status(project_id=pid)
        started_here = False
        if not st.get("running") or (artifact_id and st.get("artifactId") != artifact_id):
            if not artifact_id:
                built = build_web_project(root, project_id=pid)
                if not built.get("ok"):
                    return built
                artifact_id = str(built["artifactId"])
                serve_dir = Path(built["snapshotDir"])
            else:
                serve_dir = root / ".gamecraft" / "builds" / artifact_id
            st = _PREVIEW_MGR.start(project_id=pid, serve_dir=serve_dir, artifact_id=artifact_id)
            if not st.get("ok"):
                return st
            started_here = True
        try:
            ver = verify_web_preview(
                url=str(st["url"]),
                evidence_dir=root / ".gamecraft" / "evidence",
                timeout_seconds=float(args.get("timeoutSeconds") or 15.0),
            )
            ev_refs = [ver["screenshotPath"]] if ver.get("screenshotPath") else []
            ver["receipt"] = make_receipt(
                operation_id=op_id,
                project_id=pid,
                target="web",
                artifact_id=str(st.get("artifactId") or artifact_id),
                source_saved=True,
                build_passed=True,
                verified_level=str(ver.get("verifiedLevel") or "none"),
                evidence_refs=ev_refs,
            )
            return ver
        finally:
            if started_here:
                _PREVIEW_MGR.stop(project_id=pid)

    if name == "web.export":
        res = export_web_project(root, artifact_id=str(args.get("artifactId") or "").strip(), project_id=pid)
        res["receipt"] = make_receipt(
            operation_id=op_id,
            project_id=pid,
            source_revision=str(res.get("sourceRevision") or ""),
            target="web",
            artifact_id=str(res.get("artifactId") or ""),
            artifact_digest=str(res.get("artifactDigest") or ""),
            source_saved=True,
            build_passed=bool(res.get("ok")),
            verified_level="static" if res.get("ok") else "none",
            evidence_refs=[res["exportZipPath"]] if res.get("exportZipPath") else [],
        )
        return res

    return make_error("TARGET_UNAVAILABLE", name, f"Unknown web tool: {name}")
