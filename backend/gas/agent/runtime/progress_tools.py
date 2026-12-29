"""Runtime tools for cross-session long-running game-development feature & verification tracking.

Uniform runtime tool contract:
`TOOLS`, `SCHEMAS`, `DETAILED_SCHEMAS`, `READS`, `LABELS`, `EFFECTS`, `invoke`.
Host-private undo: `progress.undo` (prefix `progundo:`), never exposed in `TOOLS`/`SCHEMAS`.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

from ...engines.progress_ledger import ProgressLedgerStore, VALID_PRIORITIES, VALID_STATUSES
from .. import editor_tasks as tasks

SCHEMA_VERSION = "1.0"
_UNDO_PREFIX = "progundo:"

_READ_ALLOWED = frozenset({"status"})
_PLAN_ALLOWED = frozenset({"goal", "features", "baseVersion", "replace"})
_UPDATE_ALLOWED = frozenset({"featureId", "status", "baseVersion", "evidence", "note", "allowUnmetDependencies"})
_UNDO_ALLOWED = frozenset({"undoToken"})

TOOLS: list[tuple[str, str]] = [
    (
        "progress.read",
        "{status?:'pending'|'in_progress'|'verified'|'blocked'|'dropped'} "
        "read cross-session project feature checklist, counts, next ready items, and versionId",
    ),
    (
        "progress.plan",
        "{goal?:str,features:Feature[],baseVersion?:str,replace?:bool} "
        "atomically initialize or upsert structured game-dev features with dependencies and acceptance criteria",
    ),
    (
        "progress.update",
        "{featureId:str,status:'pending'|'in_progress'|'verified'|'blocked'|'dropped',"
        "baseVersion?:str,evidence?:obj,note?:str,allowUnmetDependencies?:bool} "
        "update one feature status (status='verified' strictly requires concrete evidence)",
    ),
]

SCHEMAS: dict[str, str] = dict(TOOLS)

READS: frozenset[str] = frozenset({"progress.read"})

LABELS: dict[str, str] = {
    "progress.read": "读取当前工程跨会话功能进度账本",
    "progress.plan": "规划或更新工程结构化功能与验收清单",
    "progress.update": "更新单个功能进度并记录实证结果",
}

EFFECTS: dict[str, str] = {
    "progress.read": "read",
    "progress.plan": "create",
    "progress.update": "modify",
}

DETAILED_SCHEMAS: dict[str, dict[str, Any]] = {
    "progress.read": {
        "description": "Read the active project's persistent cross-session feature progress ledger (`.gamecraft/progress_ledger.json`).",
        "args": {
            "status": {"type": "string", "required": False, "enum": sorted(VALID_STATUSES)},
        },
        "example": {},
    },
    "progress.plan": {
        "description": "Initialize or upsert project features with priority (P0/P1/P2), dependsOn, and acceptanceCriteria. Preserves already-verified statuses unless replace=true with matching baseVersion.",
        "args": {
            "goal": {"type": "string", "required": False},
            "features": {
                "type": "array",
                "required": True,
                "description": "[{id, title, category?, priority?:'P0'|'P1'|'P2', dependsOn?:string[], acceptanceCriteria?:string[]}]",
            },
            "baseVersion": {"type": "string", "required": False},
            "replace": {"type": "boolean", "required": False, "default": False},
        },
        "example": {
            "goal": "Playable 2D Knight Platformer",
            "features": [
                {"id": "F01_sprite", "title": "32x32 knight walk cycle", "priority": "P0", "acceptanceCriteria": ["4 frames, 0 QA errors"]},
                {"id": "F02_movement", "title": "Keyboard movement & jump", "priority": "P0", "dependsOn": ["F01_sprite"]},
            ],
        },
    },
    "progress.update": {
        "description": "Update one feature status under CAS. Setting status='verified' REQUIRES concrete proof inside `evidence` (at least one of evidenceId, testCommand, artifactPath, verifiedLevel, operationId).",
        "args": {
            "featureId": {"type": "string", "required": True},
            "status": {"type": "string", "required": True, "enum": sorted(VALID_STATUSES)},
            "baseVersion": {"type": "string", "required": False},
            "evidence": {"type": "object", "required": False, "description": "{evidenceId?, testCommand?, artifactPath?, verifiedLevel?, operationId?}"},
            "note": {"type": "string", "required": False},
            "allowUnmetDependencies": {"type": "boolean", "required": False, "default": False},
        },
        "errorCodes": [
            "INVALID_ARGUMENT",
            "VERIFICATION_EVIDENCE_REQUIRED",
            "DEPENDENCY_NOT_VERIFIED",
            "VERSION_CONFLICT",
            "NOT_FOUND",
            "WRONG_PROJECT",
            "USER_STEER_PENDING",
        ],
    },
}


def _err(code: str, message: str, *, stage: str = "", data: dict[str, Any] | None = None) -> dict[str, Any]:
    payload = dict(data or {})
    payload.setdefault("ok", False)
    payload.setdefault("code", code)
    payload.setdefault("errorCode", code)
    payload.setdefault("error", message)
    if stage:
        payload.setdefault("stage", stage)
    return {
        "ok": False,
        "verified": False,
        "mutated": False,
        "status": "rejected",
        "code": code,
        "errorCode": code,
        "error": message,
        "summary": message,
        "data": payload,
    }


def _ok(
    summary: str,
    data: dict[str, Any],
    *,
    mutated: bool = False,
    verified: bool = True,
    status: str = "verified",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": True,
        "verified": verified,
        "mutated": mutated,
        "status": status,
        "summary": summary,
        "data": data,
    }
    if extra:
        out.update(extra)
    return out


def _encode_undo_token(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return _UNDO_PREFIX + base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_undo_token(token: Any) -> dict[str, Any]:
    if not isinstance(token, str) or not token.startswith(_UNDO_PREFIX):
        raise ValueError("无效的进度账本撤销凭据。")
    body = token[len(_UNDO_PREFIX) :]
    pad = "=" * ((4 - len(body) % 4) % 4)
    try:
        doc = json.loads(base64.urlsafe_b64decode((body + pad).encode("ascii")).decode("utf-8"))
    except Exception as exc:
        raise ValueError("进度账本撤销凭据已损坏。") from exc
    if not isinstance(doc, dict) or not doc.get("projectId") or not doc.get("expectedCurrentVersionId"):
        raise ValueError("进度账本撤销凭据缺少必要字段。")
    return doc


def _check_keys(args: Any, allowed: frozenset[str], stage: str) -> dict[str, Any] | None:
    if not isinstance(args, dict):
        return _err("INVALID_ARGUMENT", f"{stage} 参数必须为对象。", stage=stage)
    extra = sorted(set(args.keys()) - allowed)
    if extra:
        return _err("INVALID_ARGUMENT", f"{stage} 包含不支持的参数：{', '.join(extra)}", stage=stage)
    return None


def _resolve_store(ctx: dict[str, Any]) -> tuple[str, ProgressLedgerStore | None, dict[str, Any] | None]:
    pid = str(ctx.get("projectId") or "").strip()
    raw_root = ctx.get("projectRoot") or ctx.get("root")
    if not pid or not raw_root:
        return "", None, _err("SCOPE_CHANGED", "缺少当前工程 projectId 或 projectRoot。")
    return pid, ProgressLedgerStore(Path(str(raw_root)).resolve(), pid), None


def _check_commit_boundary(ctx: dict[str, Any], stage: str) -> dict[str, Any] | None:
    boundary_fn = ctx.get("_checkCommitBoundary")
    if callable(boundary_fn):
        verdict = boundary_fn()
        if isinstance(verdict, dict) and verdict.get("ok") is False:
            return _err(str(verdict.get("code") or "SCOPE_CHANGED"), str(verdict.get("error") or verdict.get("message") or "提交边界变更。"), stage=stage)
    ctx_ok = ctx.get("context_ok")
    if (callable(ctx_ok) and not ctx_ok()) or ctx_ok is False:
        return _err("SCOPE_CHANGED", "当前工程上下文已失效，已中止进度更新。", stage=stage)
    guard = tasks.check_task_guard(ctx, stage=stage, initial_steering_seq=ctx.get("_initialSteeringSeq"))
    if guard is not None:
        return _err(str(guard.get("code") or "USER_STEER_PENDING"), str(guard.get("summary") or "检测到新用户指令，已中止进度更新。"), stage=stage)
    return None


async def invoke(agent: Any, name: str, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    if name not in SCHEMAS and name != "progress.undo":
        return _err("UNKNOWN_TOOL", f"未知进度账本工具：{name}", stage=name)

    pid, store, scope_err = _resolve_store(ctx)
    if scope_err is not None or store is None:
        return scope_err or _err("SCOPE_CHANGED", "无法解析工程作用域。")

    if name == "progress.read":
        kerr = _check_keys(args, _READ_ALLOWED, name)
        if kerr:
            return kerr
        try:
            res = store.read(status_filter=str(args.get("status") or ""))
        except PermissionError as exc:
            return _err("WRONG_PROJECT", str(exc), stage=name)
        except ValueError as exc:
            return _err("CORRUPT_LEDGER", str(exc), stage=name)
        if not res.get("ok"):
            return _err(str(res.get("code") or "INVALID_ARGUMENT"), str(res.get("message") or "读取失败"), stage=name)
        cnt = res["counts"]
        return _ok(
            f"已读取工程进度账本（{res['versionId']}：已验证 {cnt['verified']}/{cnt['total']}，待办 {cnt['pending']}，进行中 {cnt['in_progress']}）。",
            res,
            mutated=False,
            verified=True,
            extra=res,
        )

    if "_initialSteeringSeq" not in ctx:
        ctx["_initialSteeringSeq"] = tasks.read_steering_seq(ctx)
    boundary_cb = lambda: _check_commit_boundary(ctx, name)

    if name == "progress.plan":
        kerr = _check_keys(args, _PLAN_ALLOWED, name)
        if kerr:
            return kerr
        if "replace" in args and not isinstance(args["replace"], bool):
            return _err("INVALID_ARGUMENT", "replace 必须为布尔值。", stage=name)
        try:
            res = store.plan_features(
                goal=args.get("goal"),
                features=args.get("features") or [],
                base_version=args.get("baseVersion"),
                replace=bool(args.get("replace", False)),
                commit_boundary=boundary_cb,
            )
        except PermissionError as exc:
            return _err("WRONG_PROJECT", str(exc), stage=name)
        if not res.get("ok"):
            return _err(str(res.get("code") or "INVALID_ARGUMENT"), str(res.get("message") or res.get("summary") or "规划失败"), stage=name, data=res)
        token = _encode_undo_token(
            {
                "projectId": pid,
                "expectedCurrentVersionId": res["versionId"],
                "existedBefore": bool(res["existedBefore"]),
                "previousSnapshot": res["previousSnapshot"],
            }
        )
        data = {
            "projectId": pid,
            "versionId": res["versionId"],
            "previousVersionId": res["previousVersionId"],
            "counts": res["counts"],
            "ledgerPath": ".gamecraft/progress_ledger.json",
            "markdownPath": ".gamecraft/PROGRESS.md",
        }
        return _ok(
            f"已更新跨会话进度账本（{res['versionId']}，共 {res['counts']['total']} 项）。",
            data,
            mutated=True,
            verified=True,
            extra={**data, "undoToken": token},
        )

    if name == "progress.update":
        kerr = _check_keys(args, _UPDATE_ALLOWED, name)
        if kerr:
            return kerr
        if "allowUnmetDependencies" in args and not isinstance(args["allowUnmetDependencies"], bool):
            return _err("INVALID_ARGUMENT", "allowUnmetDependencies 必须为布尔值。", stage=name)
        evidence = args.get("evidence")
        if evidence is not None and not isinstance(evidence, dict):
            return _err("INVALID_ARGUMENT", "evidence 必须为对象。", stage=name)
        if str(args.get("status") or "").strip() == "verified" and ("_turnEvidence" in ctx or "_turnFailures" in ctx):
            live = [e for e in (ctx.get("_turnEvidence") or []) if isinstance(e, dict) and e.get("ok", True) is not False]
            if not live:
                return _err("VERIFICATION_EVIDENCE_REQUIRED", "本轮没有已验证的真实工具证据，不能标记为已完成。", stage=name)
            if isinstance(evidence, dict):
                refs = [str(evidence.get(k) or "").strip() for k in ("evidenceId", "operationId", "artifactPath", "testCommand", "verifiedLevel")]
                refs = [x for x in refs if x]
                if refs and not any(any(x in json.dumps(ev, ensure_ascii=False) for x in refs) for ev in live):
                    return _err("VERIFICATION_EVIDENCE_STALE", "提供的实证不属于本轮已验证结果，请先取得新的真实实证。", stage=name)
            if any(e.get("ok") is False for e in (ctx.get("_turnFailures") or []) if isinstance(e, dict)):
                return _err("VERIFICATION_EVIDENCE_STALE", "本轮存在失败实证，需先重新执行并取得成功回执。", stage=name)
        try:
            res = store.update_feature(
                feature_id=str(args.get("featureId") or ""),
                status=str(args.get("status") or ""),
                base_version=args.get("baseVersion"),
                evidence=args.get("evidence"),
                note=str(args.get("note") or ""),
                allow_unmet_dependencies=bool(args.get("allowUnmetDependencies", False)),
                commit_boundary=boundary_cb,
            )
        except PermissionError as exc:
            return _err("WRONG_PROJECT", str(exc), stage=name)
        if not res.get("ok"):
            return _err(str(res.get("code") or "INVALID_ARGUMENT"), str(res.get("message") or res.get("summary") or "更新失败"), stage=name, data=res)
        token = _encode_undo_token(
            {
                "projectId": pid,
                "expectedCurrentVersionId": res["versionId"],
                "existedBefore": True,
                "previousSnapshot": res["previousSnapshot"],
            }
        )
        data = {
            "projectId": pid,
            "versionId": res["versionId"],
            "previousVersionId": res["previousVersionId"],
            "feature": res["feature"],
            "counts": res["counts"],
        }
        return _ok(
            f"已更新功能 '{res['feature']['id']}' 状态为 {res['feature']['status']}（{res['versionId']}）。",
            data,
            mutated=True,
            verified=True,
            extra={**data, "undoToken": token},
        )

    # Host-private progress.undo
    kerr = _check_keys(args, _UNDO_ALLOWED, name)
    if kerr:
        return kerr
    try:
        tok = _decode_undo_token(args.get("undoToken"))
    except ValueError as exc:
        return _err("INVALID_UNDO_TOKEN", str(exc), stage=name)
    if str(tok.get("projectId")) != pid:
        return _err("WRONG_PROJECT", "进度账本撤销凭据不属于当前工程，已拒绝跨工程撤销。", stage=name)
    res = store.restore_snapshot(
        expected_current_version_id=str(tok["expectedCurrentVersionId"]),
        existed_before=bool(tok.get("existedBefore", True)),
        previous_snapshot=tok.get("previousSnapshot"),
        commit_boundary=boundary_cb,
    )
    if not res.get("ok"):
        return _err(str(res.get("code") or "UNDO_CONFLICT"), str(res.get("message") or res.get("summary") or "撤销失败"), stage=name, data=res)
    return _ok(
        f"已撤回进度账本修改（恢复至 {res['restoredVersionId']}）。",
        res,
        mutated=True,
        verified=True,
        extra=res,
    )
