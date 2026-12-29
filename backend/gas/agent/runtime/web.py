"""Batch 4.0 W1-W6 runtime tool handlers for Web Game projects (production 4-arg async contract)."""

from __future__ import annotations

import asyncio
from pathlib import Path
import threading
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
from ...engines.web.builder import verify_artifact_integrity
from ...engines.web.preview import start_ephemeral_preview, stop_ephemeral_preview
from .g0_contracts import ScopeRef, make_error, make_receipt

_PREVIEW_MGR = WebPreviewManager()
_EVENT_BROADCASTER: Any = None


def preview_context(project_id: str) -> dict[str, Any]:
    """Expose current preview availability without paths, URLs, logs or tool side effects."""
    return _PREVIEW_MGR.peek_availability(project_id=project_id)


def preview_capability_state(
    project_id: str,
    *,
    project_root: str | Path | None = None,
    source_revision: str = "",
) -> dict[str, Any]:
    """Non-blocking W6 projection combining live preview status with revision-matched verify receipt."""
    pid = str(project_id or "").strip()
    cur_rev = str(source_revision or "").strip()
    if not cur_rev and project_root:
        try:
            root_path = Path(project_root)
            if root_path.is_dir():
                from ...engines.web.builder import _compute_source_revision

                cur_rev = _compute_source_revision(root_path)
        except Exception:
            cur_rev = ""
    st = _PREVIEW_MGR.peek_capability_state(project_id=pid, current_source_revision=cur_rev)
    return {**st, "sourceRevision": cur_rev}


def set_web_event_broadcaster(cb: Any) -> None:
    global _EVENT_BROADCASTER
    _EVENT_BROADCASTER = cb


def emit_web_preview_event(project_id: str, reason: str, root: Path | None = None) -> None:
    cb = _EVENT_BROADCASTER
    if not callable(cb):
        return
    try:
        st = _PREVIEW_MGR.status(project_id=project_id)
        cur_rev = ""
        source = {}
        if root is not None and root.is_dir():
            try:
                inspection = inspect_web_project(root, project_id=project_id)
                cur_rev = str(inspection.get("sourceRevision") or "")
                source = {
                    "hasIndexHtml": inspection.get("entry") == "index.html",
                    "fileCount": int(inspection.get("fileCount") or 0),
                }
            except Exception:
                cur_rev = ""
        running_rev = str(st.get("sourceRevision") or "")
        stale = bool(st.get("running") and cur_rev and running_rev and cur_rev != running_rev)
        res = cb(
            {
                "type": "web_preview_updated",
                "projectId": project_id,
                "reason": reason,
                "state": {
                    **st,
                    **source,
                    "currentSourceRevision": cur_rev,
                    "stale": stale,
                },
            }
        )
        if asyncio.iscoroutine(res):
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(res)
            except RuntimeError:
                res.close()
    except Exception:
        pass


SCHEMAS: dict[str, str] = {
    "web.inspect": "{} inspect Web project profile, entry, moduleFormat, runtimeAssets, unsupported, expectedBuildStep, requiresUserApproval, runtimeAvailable & sourceRevision (read-only; never runs custom scripts)",
    "web.initialize": "{title?:str, overwrite?:bool} scaffold neutral Web shell",
    "web.build": "{expectedSourceRevision?:str} validate refs & build immutable snapshot bound to sourceRevision and buildRequestId",
    "web.preview": "{action?:'start'|'stop', artifactId?:str} control user preview (instanceKind='user_preview')",
    "web.status": "{} check user preview status (instanceKind, artifactDigest, previewGeneration, frameId, viewport, focusOwner)",
    "web.logs": "{limit?:int} read recent preview logs",
    "web.observe_frame": "{instanceKind?:'user_preview'|'isolated_verify', expectedArtifactDigest?:str, expectedPreviewGeneration?:int, includeState?:bool} read-only frame evidence, render rect, viewport, visible layers & focusOwner (never takes focus)",
    "web.input": "{event:{kind:'key_down'|'key_up'|'key_press'|'click'|'pointer_down'|'pointer_move'|'pointer_up'|'touch'|'scroll', key?:str, x?:num, y?:num, deltaX?:num, deltaY?:num, holdMs?:0..1500, pointerId?:int, touchId?:int, button?:int}, frameId?:str, expectedArtifactDigest?:str, expectedPreviewGeneration?:int, contentRect?:{x:num,y:num,width:num,height:num}, logicalSize?:{width:num,height:num}, viewport?:{dpr?:num,scale?:num,scrollX?:num,scrollY?:num,iframeOffsetX?:num,iframeOffsetY?:num,letterbox?:{x:num,y:num,width:num,height:num}}, windowFocused?:bool, occluded?:bool, cancel?:bool, escape?:bool} send controlled structured input to active local preview only (hard-rejects script/URL, letterbox, stale frame, unfocused, scope change, or user takeover)",
    "web.verify": "{artifactId?:str, inputKey?:str (e.g. 'Space'|'ArrowRight'), holdMs?:50..1500, observeSelector?:str, expect?:{path?:str,selector?:str,attr?:str,op:'increase'|'decrease'|'change'}, timeoutSeconds?:num, expectedArtifactDigest?:str, expectedPreviewGeneration?:int} isolated browser causal check (instanceKind='isolated_verify') + screenshot evidence; rejects self-reported PASS/silent/stale frames",
    "web.export": "{artifactId?:str} export clean static ZIP",
}

LABELS: dict[str, str] = {
    "web.inspect": "检查 Web 游戏工程状态与运行画像",
    "web.initialize": "初始化空白 Web 工程骨架",
    "web.build": "构建 Web 不可变快照",
    "web.preview": "启动/停止 Web 隔离预览服务",
    "web.status": "查看 Web 预览运行状态",
    "web.logs": "读取 Web 预览日志",
    "web.observe_frame": "只读观察 Web 预览帧与渲染区域",
    "web.input": "向受控 Web 本地预览发送结构化输入",
    "web.verify": "在隔离真实浏览器中验证 Web 游戏",
    "web.export": "导出 Web 静态游戏包",
}


def get_preview_manager() -> WebPreviewManager:
    return _PREVIEW_MGR


def _resolve_scope(ctx: dict[str, Any], stage: str) -> tuple[str, Path | None, dict[str, Any] | None]:
    pid = str(ctx.get("projectId") or "").strip()
    root_raw = ctx.get("projectRoot") or ctx.get("root")
    if not pid or not root_raw:
        err = make_error(
            "SCOPE_CHANGED",
            stage,
            "Active Web project scope (projectId and root) is required.",
            scope_ref=ScopeRef(projectId=pid, engineKind="web"),
        )
        err.update({"verified": False, "mutated": False, "status": "rejected", "summary": err["error"], "data": {}})
        return "", None, err
    return pid, Path(root_raw).resolve(), None


def _wrap_tx(res: dict[str, Any], *, mutated: bool, summary: str, verified: bool | None = None) -> dict[str, Any]:
    ok = bool(res.get("ok"))
    out = dict(res)
    out["ok"] = ok
    out["verified"] = bool(verified) if verified is not None else ok
    out["mutated"] = bool(mutated) if ok else False
    out["status"] = "verified" if out["verified"] else ("ok" if ok else str(res.get("status") or "rejected"))
    if not ok and (res.get("errorCode") or res.get("code")):
        out["errorCode"] = str(res.get("errorCode") or res.get("code") or "")
    out["summary"] = summary
    out["data"] = {k: v for k, v in out.items() if k not in ("data",)}
    return out


async def invoke(agent: Any, name: str, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    args = dict(args or {})
    pid, root, err = _resolve_scope(ctx, name)
    if err is not None or root is None:
        return err or make_error("SCOPE_CHANGED", name, "Invalid project scope.")

    op_id = f"op_{uuid.uuid4().hex[:10]}"
    if name == "web.inspect":
        res = inspect_web_project(root, project_id=pid)
        return _wrap_tx(res, mutated=False, summary=f"已检查 Web 工程 {pid}（{res.get('fileCount', 0)} 个文件）。")

    if name == "web.initialize":
        raw_overwrite = args.get("overwrite", False)
        if not isinstance(raw_overwrite, bool):
            err_res = make_error(
                "UNVERIFIED",
                name,
                "overwrite 参数必须为严格布尔值（true/false），禁止传入字符串或隐式真值以保护人工代码。",
                scope_ref=ScopeRef(projectId=pid, engineKind="web"),
            )
            return _wrap_tx(err_res, mutated=False, summary=err_res["error"])
        if raw_overwrite and not ctx.get("approval"):
            err_res = make_error(
                "APPROVAL_REQUIRED",
                name,
                "禁止未经人工确认直接覆盖已有 Web 工程文件；请使用 project.read + project.patch 增量修改已有代码。",
                scope_ref=ScopeRef(projectId=pid, engineKind="web"),
            )
            return _wrap_tx(err_res, mutated=False, summary=err_res["error"])
        res = initialize_web_project(
            root,
            title=str(args.get("title") or "GameCraft Web Project"),
            project_id=pid,
            overwrite=raw_overwrite,
        )
        written = list(res.get("writtenFiles") or [])
        if written:
            emit_web_preview_event(pid, "source_changed", root=root)
        res["receipt"] = make_receipt(
            operation_id=op_id,
            project_id=pid,
            source_revision=str(res.get("sourceRevision") or ""),
            target="web",
            source_saved=True,
            build_passed=False,
            verified_level="none",
        )
        return _wrap_tx(
            res,
            mutated=len(written) > 0,
            summary=f"已初始化中性 Web 工程骨架（写入 {len(written)} 个文件，跳过 {len(res.get('skippedFiles') or [])} 个已有文件）。",
        )

    if name == "web.build":
        seq = _PREVIEW_MGR.next_build_seq(project_id=pid)
        breq_id = f"breq_{op_id}"
        res = build_web_project(
            root,
            project_id=pid,
            build_request_id=breq_id,
            expected_source_revision=str(args.get("expectedSourceRevision") or "").strip(),
        )
        recorded = _PREVIEW_MGR.record_build(project_id=pid, build_result=res, build_seq=seq)
        res["buildSeq"] = seq
        res["appliedAsCurrent"] = bool(recorded)
        emit_web_preview_event(pid, "build" if res.get("ok") else "build_failed", root=root)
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
        return _wrap_tx(
            res,
            mutated=bool(res.get("ok")),
            summary=f"Web 构建{'成功' if res.get('ok') else '失败'}：{res.get('artifactId') or res.get('error', '')}",
        )

    if name == "web.preview":
        action = str(args.get("action") or "start").strip().lower()
        if action == "stop":
            res = _PREVIEW_MGR.stop(project_id=pid)
            emit_web_preview_event(pid, "stop", root=root)
            return _wrap_tx(res, mutated=bool(res.get("stopped")), summary=f"已停止 Web 预览服务（{pid}）。")
        artifact_id = str(args.get("artifactId") or "").strip()
        source_revision = ""
        artifact_digest = ""
        build_seq, control_epoch = _PREVIEW_MGR.begin_start_intent(project_id=pid)
        if artifact_id:
            serve_dir = root / ".gamecraft" / "builds" / artifact_id
            intact, manifest, err_msg = verify_artifact_integrity(serve_dir)
            if not intact:
                err_res = make_error("STALE_REVISION", name, f"构建快照校验失败：{err_msg}", scope_ref=ScopeRef(projectId=pid, engineKind="web"))
                return _wrap_tx(err_res, mutated=False, summary=err_res["error"])
            source_revision = str(manifest.get("sourceRevision") or "")
            artifact_digest = str(manifest.get("artifactDigest") or "")
        else:
            built = build_web_project(root, project_id=pid)
            _PREVIEW_MGR.record_build(project_id=pid, build_result=built, build_seq=build_seq)
            if not built.get("ok"):
                emit_web_preview_event(pid, "build_failed", root=root)
                return _wrap_tx(built, mutated=False, summary=str(built.get("error") or "Web 构建失败"))
            artifact_id = str(built["artifactId"])
            source_revision = str(built.get("sourceRevision") or "")
            artifact_digest = str(built.get("artifactDigest") or "")
            serve_dir = Path(built["snapshotDir"])
        res = _PREVIEW_MGR.start(
            project_id=pid,
            serve_dir=serve_dir,
            artifact_id=artifact_id,
            source_revision=source_revision,
            artifact_digest=artifact_digest,
            build_seq=build_seq,
            expected_control_epoch=control_epoch,
            force_reload=bool(args.get("forceReload", False)),
        )
        if res.get("ok"):
            emit_web_preview_event(
                pid,
                "deferred_reload_user_takeover" if res.get("deferredReload") else "start",
                root=root,
            )
        summary = (
            "用户正在接管预览，已保留当前可运行版本，新构建已就绪（未强制重载）。"
            if res.get("deferredReload")
            else (
                f"已启动 Web 用户预览：{res.get('url', '')}"
                if res.get("ok")
                else str(res.get("error") or "预览启动已取消")
            )
        )
        return _wrap_tx(
            res,
            mutated=bool(res.get("ok") and not res.get("deferredReload")),
            summary=summary,
        )

    if name == "web.status":
        res = _PREVIEW_MGR.status(project_id=pid)
        return _wrap_tx(res, mutated=False, summary=f"Web 预览状态：{'运行中' if res.get('running') else '未运行'}")

    if name == "web.logs":
        res = _PREVIEW_MGR.logs(project_id=pid, limit=int(args.get("limit") or 50))
        return _wrap_tx(res, mutated=False, summary=f"已读取 {len(res.get('logs') or [])} 条 Web 预览日志。")

    if name == "web.observe_frame":
        exp_gen_raw = args.get("expectedPreviewGeneration")
        exp_gen = int(exp_gen_raw) if isinstance(exp_gen_raw, int) and not isinstance(exp_gen_raw, bool) else None
        res = _PREVIEW_MGR.observe_frame(
            project_id=pid,
            expected_project_id=str(args.get("expectedProjectId") or "").strip(),
            expected_artifact_digest=str(args.get("expectedArtifactDigest") or "").strip(),
            expected_preview_generation=exp_gen,
            instance_kind=str(args.get("instanceKind") or "user_preview").strip() or "user_preview",
            include_state=bool(args.get("includeState", True)),
        )
        return _wrap_tx(
            res,
            mutated=False,
            verified=bool(res.get("ok") and res.get("pageConnected") and res.get("frameVisible")),
            summary=(
                f"已只读观察帧 {res.get('frameId')}（pageConnected={res.get('pageConnected')}, frameVisible={res.get('frameVisible')}, focusOwner={res.get('focusOwner')}）"
                if res.get("ok")
                else str(res.get("error") or "无法观察 Web 预览帧")
            ),
        )

    if name == "web.input":
        exp_gen_raw = args.get("expectedPreviewGeneration")
        exp_gen = int(exp_gen_raw) if isinstance(exp_gen_raw, int) and not isinstance(exp_gen_raw, bool) else None
        ack_to_raw = args.get("ackTimeoutSeconds")
        ack_to = float(ack_to_raw) if isinstance(ack_to_raw, (int, float)) and not isinstance(ack_to_raw, bool) else 2.5
        cancel_ev = threading.Event()
        try:
            res = await asyncio.to_thread(
                _PREVIEW_MGR.dispatch_input,
                project_id=pid,
                event=args.get("event") if isinstance(args.get("event"), dict) else args.get("event"),
                expected_project_id=str(args.get("expectedProjectId") or "").strip(),
                expected_artifact_digest=str(args.get("expectedArtifactDigest") or "").strip(),
                expected_preview_generation=exp_gen,
                frame_id=str(args.get("frameId") or "").strip(),
                content_rect=args.get("contentRect") if isinstance(args.get("contentRect"), dict) else None,
                logical_size=args.get("logicalSize") if isinstance(args.get("logicalSize"), dict) else None,
                viewport=args.get("viewport") if isinstance(args.get("viewport"), dict) else None,
                window_focused=args.get("windowFocused") if isinstance(args.get("windowFocused"), bool) else None,
                occluded=args.get("occluded") if isinstance(args.get("occluded"), bool) else None,
                active_window=args.get("activeWindow") if isinstance(args.get("activeWindow"), bool) else None,
                cancel=bool(args.get("cancel", False)),
                escape=bool(args.get("escape", False)),
                op_id=op_id,
                ack_timeout_seconds=ack_to,
                cancel_event=cancel_ev,
            )
        except asyncio.CancelledError:
            cancel_ev.set()
            _PREVIEW_MGR.cancel_input(project_id=pid, op_id=op_id, reason="task_cancelled")
            raise
        acked = bool(res.get("ok") and res.get("clientAcked") and res.get("inputDispatched"))
        res["receipt"] = make_receipt(
            operation_id=op_id,
            project_id=pid,
            source_revision=str(res.get("sourceRevision") or ""),
            target="web",
            artifact_id=str(res.get("artifactId") or ""),
            artifact_digest=str(res.get("artifactDigest") or ""),
            source_saved=True,
            build_passed=True,
            verified_level="none",
        )
        return _wrap_tx(
            res,
            mutated=acked,
            verified=acked,
            summary=(
                f"预览客户端已确认收到输入 {res.get('eventKind')} (seq={res.get('inputSeq')}, appStateChanged={res.get('appStateChanged')})"
                if acked
                else str(res.get("error") or "输入被拒绝或未获客户端确认")
            ),
        )

    if name == "web.verify":
        artifact_id = str(args.get("artifactId") or "").strip()
        artifact_digest = ""
        source_revision = ""
        if artifact_id:
            serve_dir = root / ".gamecraft" / "builds" / artifact_id
            if not serve_dir.is_dir():
                err_res = make_error("TARGET_UNAVAILABLE", name, f"Build artifact {artifact_id} not found.", scope_ref=ScopeRef(projectId=pid, engineKind="web"))
                return _wrap_tx(err_res, mutated=False, summary=err_res["error"])
            intact, manifest, err_msg = verify_artifact_integrity(serve_dir)
            if not intact:
                err_res = make_error("STALE_REVISION", name, f"构建快照校验失败：{err_msg}", scope_ref=ScopeRef(projectId=pid, engineKind="web"))
                return _wrap_tx(err_res, mutated=False, summary=err_res["error"])
            artifact_digest = str(manifest.get("artifactDigest") or "")
            source_revision = str(manifest.get("sourceRevision") or "")
        else:
            seq = _PREVIEW_MGR.next_build_seq(project_id=pid)
            built = await asyncio.to_thread(build_web_project, root, project_id=pid)
            _PREVIEW_MGR.record_build(project_id=pid, build_result=built, build_seq=seq)
            if not built.get("ok"):
                emit_web_preview_event(pid, "build_failed", root=root)
                return _wrap_tx(built, mutated=False, summary=str(built.get("error") or "Web 构建失败"))
            artifact_id = str(built["artifactId"])
            artifact_digest = str(built.get("artifactDigest") or "")
            source_revision = str(built.get("sourceRevision") or "")
            serve_dir = Path(built["snapshotDir"])

        # Always spin up an ephemeral isolated HTTP server and run Edge verification off the main asyncio event loop!
        ephemeral_url, ephemeral_srv = await asyncio.to_thread(start_ephemeral_preview, serve_dir)
        exp_gen_raw = args.get("expectedPreviewGeneration")
        exp_gen = int(exp_gen_raw) if isinstance(exp_gen_raw, int) and not isinstance(exp_gen_raw, bool) else None
        cancel_ev = threading.Event()
        try:
            ver = await asyncio.to_thread(
                verify_web_preview,
                url=ephemeral_url,
                evidence_dir=root / ".gamecraft" / "evidence",
                timeout_seconds=float(args.get("timeoutSeconds") or 15.0),
                input_key=str(args.get("inputKey") or "ArrowRight"),
                hold_ms=args.get("holdMs", 260),
                expect=args.get("expect"),
                observe_selector=args.get("observeSelector"),
                project_id=pid,
                artifact_id=artifact_id,
                artifact_digest=artifact_digest,
                preview_generation=1,
                expected_artifact_digest=str(args.get("expectedArtifactDigest") or "").strip(),
                expected_preview_generation=exp_gen,
                http_port=int(ephemeral_srv.server_address[1]),
                cancel_event=cancel_ev,
            )
            ver["resourceBytes"] = int(getattr(ephemeral_srv, "bytes_served", ver.get("resourceBytes") or 0))
            ev_refs = [ver["screenshotPath"]] if ver.get("screenshotPath") else []
            if ev_refs and ctx.get("dataDir") and ctx.get("sessionId") and ctx.get("runId"):
                from .evidence import save_screenshot_evidence
                def register():
                    return save_screenshot_evidence(
                        Path(ctx["dataDir"]), pid, str(ctx["sessionId"]), str(ctx["runId"]),
                        Path(ev_refs[0]).read_bytes(), source="web.verify", label=artifact_id,
                    )
                try:
                    record = await asyncio.to_thread(register)
                    ver["evidenceId"] = record["evidenceId"]
                    ev_refs = [record["evidenceId"]]
                except (OSError, ValueError):
                    ver["evidenceRegistrationFailed"] = True
                    ev_refs = []
            ver["artifactId"] = artifact_id
            ver["artifactDigest"] = artifact_digest
            ver["sourceRevision"] = source_revision
            _PREVIEW_MGR.record_verification(
                project_id=pid,
                source_revision=source_revision,
                artifact_id=artifact_id,
                artifact_digest=artifact_digest,
                verified_level=str(ver.get("verifiedLevel") or ("interaction_verified" if ver.get("ok") else "none")),
                ok=bool(ver.get("ok")),
            )
            ver["receipt"] = make_receipt(
                operation_id=op_id,
                project_id=pid,
                source_revision=source_revision,
                target="web",
                artifact_id=artifact_id,
                artifact_digest=artifact_digest,
                source_saved=True,
                build_passed=True,
                verified_level=str(ver.get("verifiedLevel") or ("interaction_verified" if ver.get("ok") else "none")),
                evidence_refs=ev_refs,
            )
            return _wrap_tx(
                ver,
                mutated=False,
                summary=(
                    f"真实浏览器交互验证通过（{ver.get('verifiedLevel')}）"
                    if ver.get("ok")
                    else f"真实浏览器验证未通过（{ver.get('verifiedLevel')}）：{ver.get('error', '')}"
                ),
            )
        except asyncio.CancelledError:
            cancel_ev.set()
            raise
        finally:
            await asyncio.to_thread(stop_ephemeral_preview, ephemeral_srv)

    if name == "web.export":
        res = export_web_project(root, artifact_id=str(args.get("artifactId") or "").strip(), project_id=pid)
        if res.get("ok") and res.get("exportZipPath"):
            _PREVIEW_MGR.record_export(project_id=pid, zip_path=str(res["exportZipPath"]))
            emit_web_preview_event(pid, "export", root=root)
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
        return _wrap_tx(
            res,
            mutated=bool(res.get("ok")),
            summary=f"Web 导出{'成功' if res.get('ok') else '失败'}：{res.get('exportZipPath') or res.get('error', '')}",
        )

    err_res = make_error("TARGET_UNAVAILABLE", name, f"Unknown web tool: {name}")
    return _wrap_tx(err_res, mutated=False, summary=err_res["error"])
