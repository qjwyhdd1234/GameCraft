"""Controlled workspace command/build/test sandbox runtime tools (`exec.capabilities`, `exec.run`).

Uniform runtime tool contract (`TOOLS`, `SCHEMAS`, `DETAILED_SCHEMAS`,
`READS`, `LABELS`, `EFFECTS`, `invoke`). Zero shell execution (`shell=False`),
strict executable allowlist, secret env scrubbing, cwd containment, and read-only enforcement.
"""

from __future__ import annotations

import asyncio
import inspect
import shlex
from pathlib import Path
from typing import Any

from ...engines.workspace_exec import (
    ALLOWED_EXECUTABLES,
    DEFAULT_TIMEOUT_SEC,
    MAX_OUTPUT_CHARS,
    MAX_TIMEOUT_SEC,
    SandboxPolicyError,
    run_sandboxed_command,
)
from .. import editor_tasks as tasks
from .provider_contracts import strip_sensitive_payload

SCHEMA_VERSION = "1.0"

_RUN_ALLOWED = frozenset({"argv", "cwd", "timeoutSec"})

TOOLS: list[tuple[str, str]] = [
    (
        "exec.capabilities",
        "{} read-only probe of allowed sandboxed build/test commands and limits for active project",
    ),
    (
        "exec.run",
        "{argv:str[],cwd?:str,timeoutSec?:num} "
        "run one allowlisted, shell-free build/test/lint command inside projectRoot (secret env scrubbed)",
    ),
]

SCHEMAS: dict[str, str] = dict(TOOLS)
READS: frozenset[str] = frozenset({"exec.capabilities"})
LABELS: dict[str, str] = {
    "exec.capabilities": "查看受控工作区命令沙箱白名单与限制",
    "exec.run": "在工程沙箱内执行白名单构建或测试命令",
}
EFFECTS: dict[str, str] = {
    "exec.capabilities": "read",
    "exec.run": "execute",
}

DETAILED_SCHEMAS: dict[str, dict[str, Any]] = {
    "exec.capabilities": {
        "description": "List allowed build/test/lint executables and timeout/output limits of the shell-free workspace command sandbox.",
        "args": {},
    },
    "exec.run": {
        "description": (
            "Execute one allowlisted dev/build/test command directly with shell=False inside projectRoot. "
            "Shell interpreters, inline eval (`python -c`, `node -e`), and OS destructive commands are always blocked. "
            "Read-only / ask / preview / worker modes only permit read-only check commands (e.g. git status/diff, tsc --noEmit, vitest, pytest, python -m unittest)."
        ),
        "args": {
            "argv": {"type": "array", "required": True, "items": {"type": "string"}},
            "cwd": {"type": "string", "required": False, "default": "."},
            "timeoutSec": {"type": "number", "required": False, "min": 1, "max": MAX_TIMEOUT_SEC, "default": DEFAULT_TIMEOUT_SEC},
        },
        "example": {"argv": ["git", "status", "--short"], "cwd": "."},
        "errorCodes": [
            "INVALID_ARGUMENT",
            "SCOPE_CHANGED",
            "USER_STEER_PENDING",
            "PATH_OUT_OF_SCOPE",
            "COMMAND_FORBIDDEN",
            "COMMAND_NOT_ALLOWED",
            "EVAL_FORBIDDEN",
            "READ_ONLY_DENIED",
            "EXECUTABLE_NOT_FOUND",
            "EXEC_TIMEOUT",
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


def _ok(summary: str, data: dict[str, Any], *, mutated: bool = False, verified: bool = True, status: str = "verified", extra: dict[str, Any] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"ok": True, "verified": verified, "mutated": mutated, "status": status, "summary": summary, "data": data}
    if extra:
        out.update(extra)
    return out


def _check_commit_boundary(ctx: dict[str, Any], stage: str) -> dict[str, Any] | None:
    boundary_fn = ctx.get("_checkCommitBoundary")
    if callable(boundary_fn):
        verdict = boundary_fn()
        if isinstance(verdict, dict) and verdict.get("ok") is False:
            return _err(str(verdict.get("code") or "SCOPE_CHANGED"), str(verdict.get("error") or verdict.get("message") or "提交边界已变更。"), stage=stage)
    ctx_ok = ctx.get("context_ok")
    if (callable(ctx_ok) and not ctx_ok()) or ctx_ok is False:
        return _err("SCOPE_CHANGED", "工程上下文已失效，已中止命令执行。", stage=stage)
    guard = tasks.check_task_guard(ctx, stage=stage, initial_steering_seq=ctx.get("_initialSteeringSeq"))
    if guard is not None:
        return _err(str(guard.get("code") or "USER_STEER_PENDING"), str(guard.get("summary") or "检测到新用户指令，已中止命令执行。"), stage=stage)
    return None


_CHUNK_CHARS = 2048
_STREAM_CHARS = 16_384
_STREAM_EVENTS = 64


def _streams_output(runner):
    try:
        param = inspect.signature(runner).parameters.get("on_output_chunk")
        return param is not None and param.kind in (param.POSITIONAL_OR_KEYWORD, param.KEYWORD_ONLY)
    except (TypeError, ValueError):
        return False


async def _run_command(ctx, **kwargs):
    """Bridge the runner's synchronous pipe callback to one bounded, ordered async sender."""
    emit = ctx.get("emit")
    runner = run_sandboxed_command
    if not callable(emit) or not _streams_output(runner):
        return await runner(**kwargs)

    argv = kwargs["argv"]
    command = (shlex.join([arg[:256] for arg in argv[:64] if isinstance(arg, str)])[:256]
               if isinstance(argv, list) else "")
    command = strip_sensitive_payload(command)
    call_id = ctx.get("toolCallId") or ctx.get("callId")
    queue = asyncio.Queue(maxsize=_STREAM_EVENTS + 1)  # one slot reserved for EOF
    chars_left, events_left = _STREAM_CHARS, _STREAM_EVENTS
    cancel = ctx.get("_cancelEvent")

    def on_output_chunk(stream, chunk):
        nonlocal chars_left, events_left
        if (not events_left or not chars_left or stream not in ("stdout", "stderr")
                or not isinstance(chunk, str) or not chunk or (cancel and cancel.is_set())):
            return
        text = strip_sensitive_payload(chunk[:chars_left])[:chars_left]
        for start in range(0, len(text), _CHUNK_CHARS):
            if not events_left:
                break
            piece = text[start:start + _CHUNK_CHARS]
            queue.put_nowait(dict(type="exec_output", stream=stream, chunk=piece,
                                  command=command, toolCallId=call_id))
            chars_left -= len(piece)
            events_left -= 1

    async def send():
        while (event := await queue.get()) is not None:
            if cancel and cancel.is_set():
                return
            try:
                result = emit(event)
                if inspect.isawaitable(result):
                    await result
            except Exception:
                # A disconnected consumer must not change a command's outcome.
                return

    sender = asyncio.create_task(send())
    try:
        return await runner(**kwargs, on_output_chunk=on_output_chunk)
    finally:
        queue.put_nowait(None)
        try:
            await asyncio.wait_for(sender, timeout=1.0)
        except asyncio.TimeoutError:
            pass  # wait_for cancelled and joined the stalled sender.


async def invoke(agent: Any, name: str, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    if name == "exec.capabilities":
        data = {
            "ok": True,
            "shellExecutionAllowed": False,
            "inlineEvalAllowed": False,
            "secretEnvScrubbed": True,
            "allowedExecutables": sorted(ALLOWED_EXECUTABLES),
            "defaultTimeoutSec": DEFAULT_TIMEOUT_SEC,
            "maxTimeoutSec": MAX_TIMEOUT_SEC,
            "maxOutputChars": MAX_OUTPUT_CHARS,
        }
        return _ok("受控工作区命令沙箱就绪（无 shell、白名单校验、密钥环境变量清洗）。", data, mutated=False, verified=True, extra=data)

    if name != "exec.run":
        return _err("UNKNOWN_TOOL", f"未知沙箱执行工具：{name}", stage=name)

    if not isinstance(args, dict) or (set(args.keys()) - _RUN_ALLOWED):
        return _err("INVALID_ARGUMENT", "exec.run 仅支持 argv、cwd、timeoutSec 参数。", stage=name)

    pid = str(ctx.get("projectId") or "").strip()
    raw_root = ctx.get("projectRoot") or ctx.get("root")
    if not pid or not raw_root:
        return _err("SCOPE_CHANGED", "缺少当前工程 projectId 或 projectRoot。", stage=name)
    proj_root = Path(str(raw_root)).resolve()

    if "_initialSteeringSeq" not in ctx:
        ctx["_initialSteeringSeq"] = tasks.read_steering_seq(ctx)
    berr = _check_commit_boundary(ctx, name)
    if berr is not None:
        return berr

    mode = str(ctx.get("mode") or "agent").strip().lower()
    ro = bool(mode != "agent" or ctx.get("readOnly") or ctx.get("previewOnly") or ctx.get("worker"))
    try:
        res = await _run_command(
            ctx,
            project_root=proj_root,
            argv=args.get("argv"),
            rel_cwd=args.get("cwd"),
            timeout_sec=float(args.get("timeoutSec", DEFAULT_TIMEOUT_SEC)),
            read_only_mode=ro,
        )
    except SandboxPolicyError as exc:
        return _err(exc.code, str(exc), stage=name)
    except Exception as exc:
        return _err("EXEC_FAILED", f"沙箱执行异常：{exc}", stage=name)

    if res["timedOut"]:
        return _err("EXEC_TIMEOUT", f"命令 '{res['exe']}' 执行超时并已终止。", stage=name, data=res)

    mutated = not bool(res["readOnly"])
    ok_exit = res["exitCode"] == 0
    if not ok_exit:
        return _err(
            "NONZERO_EXIT",
            f"命令 '{res['exe']}' 退出码 {res['exitCode']}（耗时 {res['durationMs']}ms）。",
            stage=name,
            data={**res, "undoable": False},
        )
    summary = f"沙箱命令 '{res['exe']}' 执行成功（exit=0，耗时 {res['durationMs']}ms）。"
    return _ok(
        summary,
        {**res, "undoable": False},
        mutated=mutated,
        verified=True,
        extra={**res, "undoable": False},
    )
