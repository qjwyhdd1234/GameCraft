"""Deferred Godot 4 project inspection, scene editing, and verification tools."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import tempfile
from contextlib import suppress
from pathlib import Path
from typing import Any

from ...engines.godot4 import (
    inspect_godot_project,
    lint_godot_project_static,
    patch_tscn_scene,
    read_tscn_scene,
    run_godot4_headless_check,
)

SCHEMA_VERSION = "1.0"

TOOLS = [
    ("godot.inspect", "{} inspect Godot 4 project metadata, scenes, scripts, and resources"),
    ("godot.read_scene", "{path:str} read one Godot 4 .tscn scene structure and resources"),
    ("godot.verify", "{headless?:bool} run bounded Godot 4 static lint and optional headless verification"),
    ("godot.patch_scene", "{path:str,ops:obj[],expectedVersion?:str} apply CAS-checked deterministic .tscn node operations"),
]
SCHEMAS = dict(TOOLS)
READS = frozenset({"godot.inspect", "godot.read_scene", "godot.verify"})
LABELS = {
    "godot.inspect": "检查 Godot 4 工程",
    "godot.read_scene": "读取 Godot 场景",
    "godot.verify": "验证 Godot 工程",
    "godot.patch_scene": "修改 Godot 场景",
}
EFFECTS = {name: ("read" if name in READS else "modify") for name, _ in TOOLS}
_MAX_SCENE_BYTES = 8 * 1024 * 1024


def _err(code: str, message: str) -> dict[str, Any]:
    return {"ok": False, "verified": False, "mutated": False, "status": "rejected", "code": code, "errorCode": code, "error": message, "summary": message}


def _ok(summary: str, data: dict[str, Any], *, mutated=False, extra=None) -> dict[str, Any]:
    out = {"ok": True, "verified": True, "mutated": mutated, "status": "verified", "summary": summary, "data": data}
    if extra:
        out.update(extra)
    return out


def _scope(ctx):
    pid = str(ctx.get("projectId") or "").strip()
    root = ctx.get("root") or ctx.get("projectRoot")
    if not pid or not root:
        return None, _err("SCOPE_CHANGED", "缺少当前 Godot 工程作用域。")
    return Path(str(root)).resolve(), None


def _token(payload: dict[str, Any]) -> str:
    return "godotundo:" + base64.urlsafe_b64encode(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()).decode().rstrip("=")


def _decode(token: Any) -> dict[str, Any]:
    if not isinstance(token, str) or not token.startswith("godotundo:"):
        raise ValueError("无效的 Godot 撤销凭据。")
    body = token[len("godotundo:"):]
    body += "=" * ((4 - len(body) % 4) % 4)
    data = json.loads(base64.urlsafe_b64decode(body).decode())
    if not isinstance(data, dict) or not isinstance(data.get("path"), str) or not isinstance(data.get("before"), str):
        raise ValueError("损坏的 Godot 撤销凭据。")
    return data


def _version(raw):
    # Engine CAS uses universal newlines and UTF-8 without a BOM. Keep an
    # independent byte digest to protect even EOL-only edits during undo.
    text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _scene_change(root, ctx, args, *, undo):
    from . import project

    token = _decode(args.get("undoToken")) if undo else {}
    if undo and (token.get("projectId") != ctx.get("projectId")
                 or (token.get("sessionId") and token["sessionId"] != ctx.get("sessionId"))):
        return _err("WRONG_PROJECT", "撤销凭据不属于当前工程或会话。")
    path = (token if undo else args).get("path")
    if (not isinstance(path, str) or not path.lower().endswith(".tscn")
            or any(part in ("", ".", "..") for part in path.split("/")) or "\\" in path or ":" in path):
        return _err("INVALID_PATH", "需要工程内的 .tscn 相对路径。")
    target = root / path
    if target.resolve() != target or not target.is_relative_to(root):
        return _err("INVALID_PATH", "拒绝链接或工程外的场景。")
    sha, _, original = project._sha256_file(target, _MAX_SCENE_BYTES)
    if original is None:
        return _err("INVALID_PATH", "场景不可读、为链接或超过大小限制。")
    version = _version(original)
    if undo and (version != token.get("expectedAfter") or token.get("afterSha256", sha) != sha):
        return _err("VERSION_CONFLICT", "Godot 场景已被后续修改，拒绝撤销。")
    # Stage engine output off the live file. Commit via the same protected
    # byte-for-byte exchange as project.patch, including concurrent-save recovery.
    with tempfile.TemporaryDirectory(prefix=".gc-godot-", dir=target.parent) as tmp:
        staged = Path(tmp) / target.name
        if undo:
            staged.write_bytes(token["before"].encode())
            result = {"path": path, "undone": True}
        else:
            staged.write_bytes(original)
            result = patch_tscn_scene(Path(tmp), staged.name, expected_version=args.get("expectedVersion") or version,
                                      ops=args["ops"])
            if not result.get("ok"):
                return _err(str(result.get("code") or "PATCH_FAILED"), str(result.get("error") or "场景修改失败。"))
            result["path"] = path
        after_sha, _, candidate = project._sha256_file(staged, _MAX_SCENE_BYTES)
        if candidate is None:
            return _err("INVALID_SCENE", "场景输出超限。")
        if sha == after_sha:
            return _ok("场景内容未变化。", result)
        staged.chmod(target.stat().st_mode & 0o777)
        boundary = ctx.get("_checkCommitBoundary")
        if callable(boundary):
            abort = boundary()
            if abort is not None:
                return abort
        if target.resolve() != target or (callable(ctx.get("context_ok")) and not ctx["context_ok"]()):
            return _err("SCOPE_CHANGED", "工程或场景已变化。")
        backup = Path(tmp + ".backup")
        swapped = project._protected_swap_with_verification(
            src=staged, dst=target, backup_path=backup, expected_before_sha256=sha,
            expected_after_sha256=after_sha, data_dir=Path(ctx.get("dataDir") or root),
            rel_path=path, max_bytes=_MAX_SCENE_BYTES,
        )
        if not swapped["ok"]:
            conflict = _err("VERSION_CONFLICT", "场景发生并发编辑，已停止。")
            if swapped.get("partial"):
                conflict.update(status="unknown", mutated=True)
            return conflict
        if project._sha256_file(target, _MAX_SCENE_BYTES)[0] != after_sha:
            return dict(_err("READBACK_FAILED", "场景写入后回读不一致。"), status="unknown", mutated=True)
        with suppress(OSError):
            backup.unlink()
    result["version"] = _version(candidate)
    extra = {"path": path, "version": result["version"],
             "readback": {"path": path, "version": result["version"], "sha256": after_sha}}
    if not undo:
        extra["undoToken"] = _token({"projectId": ctx["projectId"], "sessionId": ctx.get("sessionId"),
                                     "path": path, "before": original.decode(), "afterSha256": after_sha,
                                     "expectedAfter": result["version"]})
    return _ok("已撤销场景修改并回读。" if undo else "已修改场景并回读。", result, mutated=True, extra=extra)


async def invoke(agent: Any, name: str, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    root, error = _scope(ctx)
    if error:
        return error
    args = dict(args or {})
    if name in ("godot.patch_scene", "godot.undo") and (
        ctx.get("mode", "agent") != "agent" or ctx.get("readOnly") or ctx.get("previewOnly") or ctx.get("worker")
    ):
        return _err("READ_ONLY", "当前上下文禁止修改 Godot 工程。")
    try:
        if name == "godot.inspect":
            return _ok("已检查 Godot 4 工程。", inspect_godot_project(root))
        if name == "godot.read_scene":
            if set(args) != {"path"}:
                return _err("INVALID_ARGUMENT", "godot.read_scene 需要 path。")
            result = read_tscn_scene(root, str(args["path"]))
            if not result.get("ok"):
                return dict(_err(result.get("code", "INVALID_SCENE"), result.get("error", "读取场景失败。")), data=result)
            return _ok("已读取 Godot 场景。", result)
        if name == "godot.verify":
            headless = args.get("headless", True)
            if set(args) - {"headless"} or not isinstance(headless, bool):
                return _err("INVALID_ARGUMENT", "godot.verify 参数无效。")
            if headless and (ctx.get("mode", "agent") != "agent" or ctx.get("readOnly")
                             or ctx.get("previewOnly") or ctx.get("worker")):
                return _err("READ_ONLY", "当前上下文不能启动 Godot。")
            check = run_godot4_headless_check if headless else lint_godot_project_static
            result = await asyncio.to_thread(check, root)
            evidence = {k: result[k] for k in ("cliRan", "exitCode", "diagnostics") if k in result}
            issues = result.get("diagnostics") or result.get("staticLint", result).get("errors") or []
            errors = [i for i in issues if isinstance(i, dict) and i.get("severity") == "error"]
            if errors or not result.get("ok") or (headless and (not result.get("cliRan") or result.get("exitCode") != 0)):
                reason = errors[0].get("message") if errors else None
                message = reason or result.get("error") or result.get("note") or "Godot 工程验证失败。"
                code = "HEADLESS_UNAVAILABLE" if headless and result.get("ok") and not result.get("cliRan") else "VERIFY_FAILED"
                return dict(_err(code, message), data=result, **evidence)
            return _ok("Godot 无头验证通过。" if headless else "Godot 静态检查通过。", result, extra=evidence)
        if name == "godot.patch_scene":
            if (set(args) - {"path", "ops", "expectedVersion"} or not isinstance(args.get("ops"), list)
                    or ("expectedVersion" in args and (not isinstance(args["expectedVersion"], str)
                                                      or not args["expectedVersion"].strip()))):
                return _err("INVALID_ARGUMENT", "godot.patch_scene 需要 path 和 ops。")
            return _scene_change(root, ctx, args, undo=False)
        if name == "godot.undo" and set(args) == {"undoToken"}:
            return _scene_change(root, ctx, args, undo=True)
    except (OSError, ValueError, TypeError) as exc:
        return _err("GODOT_RUNTIME_ERROR", str(exc))
    return _err("UNKNOWN_TOOL", f"未知 Godot 工具：{name}")
