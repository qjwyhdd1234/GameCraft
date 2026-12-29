"""Deferred Godot 4 project inspection, scene editing, and verification tools."""

from __future__ import annotations

import base64
import json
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
SCHEMAS["godot.undo"] = "{undoToken:str} host-private Godot scene undo"
READS = frozenset({"godot.inspect", "godot.read_scene", "godot.verify"})
LABELS = {
    "godot.inspect": "检查 Godot 4 工程",
    "godot.read_scene": "读取 Godot 场景",
    "godot.verify": "验证 Godot 工程",
    "godot.patch_scene": "修改 Godot 场景",
}
EFFECTS = {name: ("read" if name in READS else "modify") for name, _ in TOOLS}
_UNDO_ALLOWED = frozenset({"undoToken"})


def _err(code: str, message: str) -> dict[str, Any]:
    return {"ok": False, "verified": False, "mutated": False, "status": "rejected", "code": code, "errorCode": code, "error": message, "summary": message}


def _ok(summary: str, data: dict[str, Any], *, mutated=False, extra=None) -> dict[str, Any]:
    out = {"ok": True, "verified": True, "mutated": mutated, "status": "verified", "summary": summary, "data": data}
    if extra:
        out.update(extra)
    return out


def _scope(ctx):
    pid = str(ctx.get("projectId") or "").strip()
    root = ctx.get("projectRoot") or ctx.get("root")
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


async def invoke(agent: Any, name: str, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    root, error = _scope(ctx)
    if error:
        return error
    args = dict(args or {})
    if name in ("godot.patch_scene", "godot.undo") and (ctx.get("mode", "agent") != "agent" or ctx.get("previewOnly") is True or ctx.get("worker") is True):
        return _err("READ_ONLY", "当前上下文禁止修改 Godot 工程。")
    try:
        if name == "godot.inspect":
            return _ok("已检查 Godot 4 工程。", inspect_godot_project(root))
        if name == "godot.read_scene":
            if set(args) != {"path"}:
                return _err("INVALID_ARGUMENT", "godot.read_scene 需要 path。")
            return _ok("已读取 Godot 场景。", read_tscn_scene(root, str(args["path"])))
        if name == "godot.verify":
            if set(args) - {"headless"}:
                return _err("INVALID_ARGUMENT", "godot.verify 参数无效。")
            result = run_godot4_headless_check(root) if args.get("headless", True) else lint_godot_project_static(root)
            return _ok("已完成 Godot 工程验证。", result)
        if name == "godot.patch_scene":
            if not isinstance(args.get("ops"), list) or not str(args.get("path") or "").strip():
                return _err("INVALID_ARGUMENT", "godot.patch_scene 需要 path 和 ops。")
            target = (root / str(args["path"])).resolve()
            if not target.is_relative_to(root) or not target.is_file():
                return _err("INVALID_PATH", "场景路径无效。")
            before = target.read_text(encoding="utf-8-sig")
            result = patch_tscn_scene(root, str(args["path"]), expected_version=args.get("expectedVersion"), ops=args["ops"])
            if not result.get("ok"):
                return _err(str(result.get("code") or "PATCH_FAILED"), str(result.get("error") or "Godot 场景修改失败。"))
            data = dict(result)
            data["undoToken"] = _token({"projectId": ctx.get("projectId"), "path": str(args["path"]), "before": before, "expectedAfter": result.get("version")})
            return _ok("已修改 Godot 场景并完成回读。", data, mutated=True, extra=data)
        if name == "godot.undo":
            tok = _decode(args.get("undoToken"))
            if str(tok.get("projectId")) != str(ctx.get("projectId") or ""):
                return _err("WRONG_PROJECT", "撤销凭据不属于当前工程。")
            target = (root / tok["path"]).resolve()
            if not target.is_relative_to(root) or not target.is_file():
                return _err("INVALID_PATH", "撤销目标路径无效。")
            current = target.read_text(encoding="utf-8-sig")
            import hashlib
            if hashlib.sha256(current.encode()).hexdigest()[:16] != str(tok.get("expectedAfter") or ""):
                return _err("VERSION_CONFLICT", "Godot 场景已被后续修改，拒绝撤销。")
            target.write_text(tok["before"], encoding="utf-8")
            return _ok("已撤销 Godot 场景修改。", {"path": tok["path"], "undone": True}, mutated=True)
    except (OSError, ValueError, TypeError) as exc:
        return _err("GODOT_RUNTIME_ERROR", str(exc))
    return _err("UNKNOWN_TOOL", f"未知 Godot 工具：{name}")
