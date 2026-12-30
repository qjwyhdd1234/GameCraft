"""Roblox Open Cloud adapter powered by Studio MCP `open_cloud_invoke` (zero API-key setup).

Supports:
1. One-shot 3D / image / audio asset upload (`POST /assets/v1/assets`) + operation polling +
   optional automatic insertion into the live Roblox Studio scene (`insert_asset`).
2. General-purpose invocation of any of the 350+ Roblox Open Cloud endpoints through Studio MCP
   with automatic Studio-managed OAuth scopes and high-risk operation safeguards.
3. Asset inventory / Creator Store search (`search_asset`) and direct asset insertion (`insert_asset`).
"""

from __future__ import annotations

import asyncio
from functools import wraps
import hashlib
import os
import json
import math
import mimetypes
from pathlib import Path
import re
import time
from typing import Any

from .studio_bridge import StudioBridge

_EXT_ASSET_MAP: dict[str, tuple[str, str, str]] = {
    # ext: (open_cloud_assetType, mime_type, insert_asset_type)
    ".glb": ("Model", "model/gltf-binary", "Model"),
    ".fbx": ("Model", "model/fbx", "Model"),
    ".rbxm": ("Model", "application/octet-stream", "Model"),
    ".rbxmx": ("Model", "application/xml", "Model"),
    ".png": ("Decal", "image/png", "Image"),
    ".jpg": ("Decal", "image/jpeg", "Image"),
    ".jpeg": ("Decal", "image/jpeg", "Image"),
    ".webp": ("Decal", "image/webp", "Image"),
    ".bmp": ("Decal", "image/bmp", "Image"),
    ".mp3": ("Audio", "audio/mpeg", "Audio"),
    ".ogg": ("Audio", "audio/ogg", "Audio"),
}

_HIGH_RISK_SCOPE_TOKENS = (
    "publish",
    "monetization",
    "game-pass:write",
    "developer-product:write",
    "universe:write",
    "universe-places:write",
    "user-restriction",
    "security",
)


def _extract_permission_hint(error_text: str) -> str:
    low = (error_text or "").lower()
    if any(tok in low for tok in ("unpublished", "local place", "gameid", "universe", "not published")):
        return (
            "Roblox Studio MCP 的 Open Cloud 接口仅支持已发布的游戏（本地未发布 .rbxl 不可用）。"
            "请先在 Roblox Studio 中 File → Publish to Roblox 发布到测试工程后再试。"
        )
    if any(tok in low for tok in ("approved", "folder", "directory", "upload path", "not allowed path")):
        return (
            "请在 Roblox Studio 右下角点击 MCP → MCP Permissions → 批准导出文件夹"
            "（把当前项目目录或资产导出目录加入信任上传目录）后再试。"
        )
    if any(tok in low for tok in ("permission", "scope", "forbidden", "unauthorized", "denied", "403", "401")):
        return (
            "请在 Roblox Studio 右下角点击 MCP → MCP Permissions（或 Start Page → MCP → Permissions），"
            "开启所需权限（资产上传需勾选 Publish & manage assets → asset:read 与 asset:write）后再重试。"
        )
    return ""


def _parse_open_cloud_error(raw: Any) -> str:
    if raw is None:
        return ""
    if isinstance(raw, dict):
        if raw.get("ok") is False and raw.get("error"):
            return str(raw.get("error"))
        if raw.get("isError") is True:
            return str(raw.get("error") or raw.get("message") or raw)
        err = raw.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or err.get("code") or err)
        if isinstance(err, str) and err.strip():
            return err.strip()
        code = raw.get("code")
        msg = raw.get("message")
        if code and msg and str(code).upper() not in ("OK", "200", "201"):
            return f"{code}: {msg}"
        status = raw.get("status") or raw.get("statusCode") or raw.get("httpStatus")
        if isinstance(status, int) and status >= 400:
            return str(raw.get("body") or raw.get("message") or f"HTTP {status}")
        return ""
    txt = str(raw).strip()
    low = txt.lower()
    if any(
        tok in low
        for tok in (
            "permission denied",
            "not enabled",
            "missing scope",
            "unauthorized",
            "forbidden",
            "failed to invoke",
            "error:",
            "invalid_argument",
            "permission_denied",
            "unauthenticated",
        )
    ):
        return txt[:600]
    return ""


async def _detect_studio_creator(studio_bridge: StudioBridge, studio_id: str | None = None) -> dict[str, Any]:
    """Query live Roblox Studio for CreatorType, CreatorId, GameId, and PlaceId."""
    luau = (
        "local HttpService = game:GetService('HttpService')\n"
        "return HttpService:JSONEncode({\n"
        "  creatorType = tostring(game.CreatorType.Name),\n"
        "  creatorId = tonumber(game.CreatorId) or 0,\n"
        "  gameId = tonumber(game.GameId) or 0,\n"
        "  placeId = tonumber(game.PlaceId) or 0,\n"
        "})"
    )
    res = await studio_bridge.execute_luau(luau, studio_id=studio_id, timeout=15.0)
    if isinstance(res, dict):
        return res
    if isinstance(res, str):
        try:
            parsed = json.loads(res)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
    return {}


def _extract_operation_id(payload: Any) -> str:
    if isinstance(payload, dict):
        for k in ("operationId", "operation_id"):
            v = payload.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip()
        path = str(payload.get("path") or "").strip()
        if path:
            m = re.search(r"operations/([^/?#]+)", path)
            if m:
                return m.group(1)
        inner = payload.get("body") or payload.get("data") or payload.get("response")
        if isinstance(inner, str):
            try:
                inner = json.loads(inner)
            except ValueError:
                inner = None
        if isinstance(inner, dict):
            return _extract_operation_id(inner)
    return ""


def _extract_asset_id(payload: Any) -> str:
    if isinstance(payload, dict):
        for k in ("assetId", "asset_id"):
            v = payload.get(k)
            if v is not None and str(v).strip().isdigit():
                return str(v).strip()
        for nest in ("response", "body", "data", "result"):
            inner = payload.get(nest)
            if isinstance(inner, str):
                try:
                    inner = json.loads(inner)
                except ValueError:
                    inner = None
            if isinstance(inner, dict):
                found = _extract_asset_id(inner)
                if found:
                    return found
        path = str(payload.get("path") or "")
        m = re.search(r"assets/(\d+)", path)
        if m:
            return m.group(1)
    return ""


def _is_high_risk_call(method: str, endpoint: str, scopes: list[str]) -> str | None:
    m = method.upper()
    ep = (endpoint or "").lower()
    sc_joined = " ".join(s.lower() for s in scopes)
    if m == "DELETE":
        return "DELETE 请求会删除云端资源"
    for tok in _HIGH_RISK_SCOPE_TOKENS:
        if tok in sc_joined or tok in ep:
            return f"涉及高风险权限/操作 ({tok})"
    return None


async def invoke_open_cloud(
    studio_bridge: StudioBridge,
    *,
    endpoint: str,
    method: str = "GET",
    body: Any = None,
    body_encoding: str | None = None,
    files: list[dict[str, str]] | None = None,
    scopes: list[str] | None = None,
    confirm_high_risk: bool = False,
    studio_id: str | None = None,
    timeout: float = 60.0,
) -> dict[str, Any]:
    """Invoke any Roblox Open Cloud endpoint via Studio MCP `open_cloud_invoke`."""
    ep = str(endpoint or "").strip()
    if not ep.startswith("/"):
        ep = "/" + ep
    m = str(method or "GET").strip().upper()
    if m not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
        return {"ok": False, "error": f"Unsupported HTTP method: {m}"}
    scope_list = [str(s).strip() for s in (scopes or []) if str(s).strip()]

    risk_reason = _is_high_risk_call(m, ep, scope_list)
    if risk_reason and not confirm_high_risk:
        return {
            "ok": False,
            "requiresConfirmation": True,
            "riskReason": risk_reason,
            "error": f"安全门禁拦截：{risk_reason}。请先向用户确认后再携带 confirm_high_risk=true 调用。",
        }

    body_str: str | None = None
    if body is not None and m in {"POST", "PUT", "PATCH"}:
        body_str = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)

    enc = body_encoding
    if files and not enc:
        enc = "multipart"

    try:
        res = await studio_bridge.open_cloud_invoke(
            endpoint=ep,
            method=m,
            body=body_str,
            body_encoding=enc,
            files=files,
            scopes=scope_list or None,
            studio_id=studio_id,
            timeout=timeout,
        )
    except Exception as exc:
        err_msg = str(exc)
        hint = _extract_permission_hint(err_msg)
        return {"ok": False, "endpoint": ep, "method": m, "error": err_msg, "permissionHint": hint}

    err = _parse_open_cloud_error(res)
    if err:
        return {
            "ok": False,
            "endpoint": ep,
            "method": m,
            "error": err,
            "permissionHint": _extract_permission_hint(err),
            "raw": res,
        }
    return {"ok": True, "endpoint": ep, "method": m, "data": res}




def _ledger_write(method):
    @wraps(method)
    def locked(self, *args, **kwargs):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.with_suffix(".lock").open("a+b") as lock:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX)
            return method(self, *args, **kwargs)
    return locked


class OpenCloudAssetCache:
    """SHA-256 upload deduplication cache & pending operation ledger (Stage 4)."""

    def __init__(self, cache_dir: Path | None = None) -> None:
        if cache_dir is None:
            try:
                from ..config import SNAPSHOTS_DIR
                cache_dir = SNAPSHOTS_DIR.parent
            except Exception:
                cache_dir = Path.home() / ".gamecraft"
        self.path = Path(cache_dir) / "open_cloud_assets.json"

    @staticmethod
    def sha256_file(file_path: Path) -> str:
        h = hashlib.sha256()
        with Path(file_path).open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()

    def _load(self) -> dict[str, Any]:
        if self.path.is_file():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    data.setdefault("uploaded", {})
                    data.setdefault("pending", {})
                    data.setdefault("operations", {})
                    return data
            except Exception:
                pass
        return {"uploaded": {}, "pending": {}, "operations": {}}

    def _save(self, data: dict[str, Any]) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    @staticmethod
    def _cache_key(sha256: str, scope: str = "") -> str:
        return f"{scope}:{sha256}" if scope else sha256

    @staticmethod
    def compute_scope(*, creator_user_id: str = "", creator_group_id: str = "", asset_type: str = "Model") -> str:
        t = str(asset_type or "Model").strip() or "Model"
        cg, cu = str(creator_group_id or "").strip(), str(creator_user_id or "").strip()
        if cg.isdigit(): return f"group:{cg}:{t}"
        if cu.isdigit(): return f"user:{cu}:{t}"
        return ""

    def lookup(self, sha256: str, *, scope: str = "") -> dict[str, Any] | None:
        uploaded = self._load()["uploaded"]
        entry = uploaded.get(self._cache_key(sha256, scope)) if scope else uploaded.get(sha256)
        return dict(entry) if isinstance(entry, dict) and entry.get("assetId") else None

    @_ledger_write
    def record_uploaded(self, sha256: str, entry: dict[str, Any], *, operation_id: str = "", scope: str = "") -> None:
        data = self._load()
        now = round(time.time(), 3)
        data["uploaded"][self._cache_key(sha256, scope)] = {**entry, "sha256": sha256, "cacheScope": scope, "uploadedAt": now}
        if operation_id:
            prev = data["pending"].pop(operation_id, None) or data["operations"].get(operation_id) or {}
            status = prev.get("status") if prev.get("insertions") else "uploaded"
            data["operations"][operation_id] = {**prev, **entry, "sha256": sha256, "cacheScope": scope,
                                                "operationId": operation_id, "status": status, "updatedAt": now}
        self._save(data)

    @_ledger_write
    def record_pending(self, operation_id: str, meta: dict[str, Any]) -> None:
        if not operation_id: return
        data = self._load()
        previous = data["operations"].get(operation_id)
        if previous and previous.get("sha256") == meta.get("sha256"):
            return
        now = round(time.time(), 3)
        rec = {**meta, "operationId": operation_id, "status": "pending", "createdAt": now, "updatedAt": now}
        data["pending"][operation_id] = rec
        data["operations"][operation_id] = rec
        self._save(data)

    def get_pending(self, operation_id: str) -> dict[str, Any] | None:
        row = self._load()["pending"].get(operation_id)
        return dict(row) if isinstance(row, dict) else None

    def get_operation(self, operation_id: str) -> dict[str, Any] | None:
        d = self._load()
        row = d["operations"].get(operation_id) or d["pending"].get(operation_id)
        return dict(row) if isinstance(row, dict) else None

    @_ledger_write
    def mark_operation_failed(self, operation_id: str, error: Any, raw_data: Any = None) -> None:
        if not operation_id: return
        data = self._load()
        prev = data["pending"].pop(operation_id, None) or data["operations"].get(operation_id) or {}
        data["operations"][operation_id] = {**prev, "operationId": operation_id, "status": "failed", "error": error, "rawData": raw_data, "updatedAt": round(time.time(), 3)}
        self._save(data)

    @_ledger_write
    def mark_insertion(self, operation_id: str, target_key: str, state: str, result: Any = None) -> dict[str, Any] | None:
        if not operation_id: return
        data = self._load()
        op = dict(data["operations"].get(operation_id) or data["pending"].get(operation_id) or {"operationId": operation_id})
        ins = dict(op.get("insertions") or {})
        if state == "inserting" and target_key in ins:
            return ins[target_key]
        ins[target_key] = {"state": state, "updatedAt": round(time.time(), 3), "result": result}
        op["insertions"] = ins
        op["status"] = state
        data["operations"][operation_id] = op
        self._save(data)

    def list_summary(self) -> dict[str, Any]:
        data = self._load()
        return {"cachedCount": len(data["uploaded"]), "pending": list(data["pending"].values())}


async def _insert_once(bridge: StudioBridge, cache: OpenCloudAssetCache, op_id: str, asset_id: str,
                       name: str, meta: dict[str, Any], studio_id: str | None) -> dict[str, Any]:
    parent = str(meta.get("parentPath") or "")
    original = meta.get("studioId")
    if original and studio_id and original != studio_id:
        return {"ok": False, "inserted": False, "error": "原上传目标与当前 Studio 不一致"}
    studio_id = original or studio_id
    key = f"{studio_id or 'default'}::{parent}::{name}"
    previous = await asyncio.to_thread(cache.mark_insertion, op_id, key, "inserting") if op_id else None
    if previous:
        done = previous["state"] == "inserted"
        return {"ok": done, "inserted": done, "alreadyInserted": done,
                "status": previous["state"], "insertResult": previous.get("result"),
                **({} if done else {"error": "此前插入未确认，请先核对场景，未重复插入"})}
    result = await insert_roblox_asset(bridge, asset_id=asset_id, asset_name=name,
                                       asset_type=str(meta.get("insertType") or "Model"),
                                       parent_path=parent, position=meta.get("position"), studio_id=studio_id)
    success = bool(result.get("ok"))
    state = "inserted" if success else "insert_failed"
    if op_id:
        await asyncio.to_thread(cache.mark_insertion, op_id, key, state, result)
    return {"ok": success, "inserted": success, "status": state, "insertResult": result,
            **({} if success else {"error": result.get("error") or "插入未确认"})}


def _poll_error(cache: OpenCloudAssetCache, op_id: str, result: dict[str, Any]) -> dict[str, Any]:
    raw = result.get("raw") or result.get("data")
    if isinstance(raw, dict) and raw.get("done") is True:
        error = result.get("error") or "云端处理已结束但未返回资产编号"
        cache.mark_operation_failed(op_id, error, raw)
        return {"ok": False, "pending": False, "status": "failed", "operationId": op_id, "error": error}
    return {**result, "operationId": op_id, "pending": True}


def _asset_placement(parent_path: str, position: list[float] | None) -> tuple[list[str], list[float] | None]:
    """Accept a dotted DataModel path, never a Luau expression."""
    if not isinstance(parent_path, str):
        raise ValueError("无效的 Roblox parent_path。")
    parts = (parent_path or "Workspace").split(".")
    if parts[0] == "game":
        parts.pop(0)
    if not parts or any(not part.strip() or not re.fullmatch(r"[\w ()'-]+", part) for part in parts):
        raise ValueError("parent_path 必须是以点分隔的 Roblox 实例路径。")
    if position is None:
        return parts, None
    if not isinstance(position, (list, tuple)) or len(position) != 3:
        raise ValueError("position 必须包含三个有限坐标。")
    try:
        coords = [float(value) for value in position]
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("position 必须包含三个有限坐标。") from exc
    if not all(math.isfinite(value) for value in coords):
        raise ValueError("position 必须包含三个有限坐标。")
    return parts, coords


def _asset_move_luau(parts: list[str], name: str, coords: list[float]) -> str:
    payload = json.dumps({"path": parts, "name": name, "position": coords}, ensure_ascii=False, allow_nan=False)
    eq = "====="
    while f"]{eq}]" in payload:
        eq += "="
    return f"""
local args = game:GetService("HttpService"):JSONDecode([{eq}[{payload}]{eq}])
local function resolvePath(parts)
  local cur = game
  for i, segment in ipairs(parts) do
    if i == 1 and string.lower(segment) == "workspace" then
      cur = game:GetService("Workspace")
    else
      cur = cur:FindFirstChild(segment)
    end
    if not cur then return nil end
  end
  return cur
end
local p = resolvePath(args.path)
local inst = p and p:FindFirstChild(args.name)
if inst and inst:IsA("PVInstance") then
  local pos = args.position
  inst:PivotTo(CFrame.new(pos[1], pos[2], pos[3]))
  return "MOVED"
end
return "NOT_FOUND"
"""


async def upload_and_insert_asset(
    studio_bridge: StudioBridge,
    file_path: Path,
    *,
    display_name: str = "",
    description: str = "",
    asset_type: str = "",
    creator_user_id: str = "",
    creator_group_id: str = "",
    insert_into_scene: bool = True,
    parent_path: str = "",
    position: list[float] | None = None,
    poll_timeout_sec: float = 45.0,
    studio_id: str | None = None,
    skip_preflight: bool = False,
    force_reupload: bool = False,
    cache_dir: Path | None = None,
) -> dict[str, Any]:
    """Upload a local 3D model / image / audio file via Open Cloud and optionally insert into Studio."""
    if insert_into_scene:
        try:
            _asset_placement(parent_path, position)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
    abs_path = file_path.resolve()
    if not abs_path.is_file():
        return {"ok": False, "error": f"本地资产文件不存在: {abs_path}"}

    ext = abs_path.suffix.lower()
    if ext not in _EXT_ASSET_MAP:
        return {
            "ok": False,
            "error": f"不支持的上传文件格式 `{ext}`，支持: {', '.join(sorted(_EXT_ASSET_MAP))}",
        }

    default_oc_type, default_mime, default_insert_type = _EXT_ASSET_MAP[ext]
    oc_type = str(asset_type or default_oc_type).strip() or default_oc_type
    mime = default_mime or (mimetypes.guess_type(str(abs_path))[0] or "application/octet-stream")
    name_clean = str(display_name or abs_path.stem).strip()[:50] or "GameCraftAsset"
    desc_clean = str(description or f"Uploaded by GameCraft ({abs_path.name})").strip()[:900]

    preflight_report: dict[str, Any] | None = None
    if ext == ".glb" and not skip_preflight:
        from .glb_preflight import inspect_glb_preflight
        preflight_report = await asyncio.to_thread(inspect_glb_preflight, abs_path)
        if not preflight_report.get("passed"):
            return {
                "ok": False,
                "preflightBlocked": True,
                "preflight": preflight_report,
                "error": "上传前 3D 预检未通过: " + "; ".join(preflight_report.get("errors") or []),
            }

    # Resolve creator (userId or groupId) before cache lookup so cross-account uploads never collide
    creation_context: dict[str, Any] = {}
    if creator_group_id and str(creator_group_id).strip().isdigit():
        creation_context["creator"] = {"groupId": str(creator_group_id).strip()}
    elif creator_user_id and str(creator_user_id).strip().isdigit():
        creation_context["creator"] = {"userId": str(creator_user_id).strip()}
    else:
        meta = await _detect_studio_creator(studio_bridge, studio_id=studio_id)
        game_id = int(meta.get("gameId") or 0)
        c_id = int(meta.get("creatorId") or 0)
        c_type = str(meta.get("creatorType") or "User")
        if game_id <= 0:
            return {
                "ok": False,
                "error": "当前打开的是未发布的本地 .rbxl 场景，Roblox Studio MCP 的 Open Cloud 权限仅对已发布游戏生效。",
                "permissionHint": _extract_permission_hint("unpublished local place"),
                "placeMeta": meta,
            }
        if c_id > 0:
            creation_context["creator"] = {"groupId": str(c_id)} if c_type.lower() == "group" else {"userId": str(c_id)}

    _cr = creation_context.get("creator") or {}
    _cr_tag = f"group:{_cr['groupId']}" if _cr.get("groupId") else (f"user:{_cr['userId']}" if _cr.get("userId") else "default")
    cache_scope = f"{_cr_tag}:{oc_type}"

    asset_cache = OpenCloudAssetCache(cache_dir=cache_dir)
    file_sha = await asyncio.to_thread(asset_cache.sha256_file, abs_path)
    if not force_reupload:
        hit = asset_cache.lookup(file_sha, scope=cache_scope)
        if hit:
            cached_id = str(hit["assetId"])
            out_hit: dict[str, Any] = {
                "ok": True, "cacheHit": True, "sha256": file_sha,
                "assetId": cached_id, "assetUri": f"rbxassetid://{cached_id}",
                "assetType": hit.get("assetType") or oc_type,
                "displayName": name_clean, "file": str(abs_path),
                "preflight": preflight_report, "inserted": False,
            }
            if insert_into_scene and cached_id:
                ins_res = await insert_roblox_asset(
                    studio_bridge, asset_id=cached_id, asset_name=name_clean,
                    asset_type=default_insert_type, parent_path=parent_path,
                    position=position, studio_id=studio_id,
                )
                out_hit["inserted"] = bool(ins_res.get("ok"))
                out_hit["insertResult"] = ins_res
            return out_hit



    req_obj: dict[str, Any] = {
        "assetType": oc_type,
        "displayName": name_clean,
        "description": desc_clean,
    }
    if creation_context:
        req_obj["creationContext"] = creation_context

    upload_res = await invoke_open_cloud(
        studio_bridge,
        endpoint="/assets/v1/assets",
        method="POST",
        body={"request": json.dumps(req_obj, ensure_ascii=False)},
        body_encoding="multipart",
        files=[{"name": "fileContent", "path": str(abs_path), "contentType": mime}],
        scopes=["asset:write", "asset:read"],
        studio_id=studio_id,
        timeout=90.0,
    )
    if not upload_res.get("ok"):
        return upload_res

    raw_data = upload_res.get("data")
    asset_id = _extract_asset_id(raw_data)
    op_id = _extract_operation_id(raw_data)

    # Persist pending operation immediately before polling
    metadata = {"sha256": file_sha, "cacheScope": cache_scope, "file": str(abs_path), "displayName": name_clean,
                "assetType": oc_type, "insertType": default_insert_type, "studioId": studio_id,
                "parentPath": parent_path, "position": position}
    if op_id:
        asset_cache.record_pending(op_id, metadata)
    if not asset_id and op_id:
        deadline = time.monotonic() + max(5.0, min(float(poll_timeout_sec), 120.0))
        poll_interval = 1.5
        last_poll: Any = None
        while time.monotonic() < deadline:
            await asyncio.sleep(poll_interval)
            poll_res = await invoke_open_cloud(
                studio_bridge,
                endpoint=f"/assets/v1/operations/{op_id}",
                method="GET",
                scopes=["asset:read"],
                studio_id=studio_id,
                timeout=20.0,
            )
            last_poll = poll_res
            if not poll_res.get("ok"):
                return _poll_error(asset_cache, op_id, poll_res)
            pdata = poll_res.get("data")
            asset_id = _extract_asset_id(pdata)
            done_flag = isinstance(pdata, dict) and bool(pdata.get("done"))
            if done_flag and not asset_id:
                return _poll_error(asset_cache, op_id, poll_res)
            if asset_id:
                raw_data = pdata
                break
            poll_interval = min(poll_interval * 1.35, 4.0)
        if not asset_id:
            return {
                "ok": True,
                "pending": True,
                "sha256": file_sha,
                "operationId": op_id,
                "message": "资产已提交上传，Roblox 云端仍在处理/审核中，可稍后用 operationId 查询状态。",
                "lastPoll": last_poll,
            }

    if asset_id:
        asset_cache.record_uploaded(file_sha, {
            "assetId": asset_id, "assetUri": f"rbxassetid://{asset_id}",
            "assetType": oc_type, "displayName": name_clean, "file": str(abs_path),
        }, operation_id=op_id, scope=cache_scope)
    out: dict[str, Any] = {
        "ok": True,
        "cacheHit": False,
        "sha256": file_sha,
        "preflight": preflight_report,
        "assetId": asset_id,
        "assetUri": f"rbxassetid://{asset_id}" if asset_id else "",
        "assetType": oc_type,
        "displayName": name_clean,
        "operationId": op_id,
        "file": str(abs_path),
        "inserted": False,
    }

    if insert_into_scene and asset_id:
        out.update(await _insert_once(studio_bridge, asset_cache, op_id, asset_id, name_clean, metadata, studio_id))

    return out


async def search_roblox_assets(
    studio_bridge: StudioBridge,
    *,
    query: str = "",
    asset_type: str = "",
    scope: str = "auto",
    max_results: int = 8,
    studio_id: str | None = None,
) -> dict[str, Any]:
    """Search user/group/universe inventory or Creator Store via Studio MCP `search_asset`."""
    try:
        data = await studio_bridge.search_asset(
            query=query,
            asset_type=asset_type,
            scope=scope,
            max_results=max_results,
            studio_id=studio_id,
        )
        return {"ok": True, "data": data}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


async def insert_roblox_asset(
    studio_bridge: StudioBridge,
    *,
    asset_id: str,
    asset_name: str = "",
    asset_type: str = "",
    parent_path: str = "",
    position: list[float] | None = None,
    studio_id: str | None = None,
) -> dict[str, Any]:
    """Insert an existing Roblox asset by numeric ID into the open Studio place."""
    aid = re.sub(r"^\D+", "", str(asset_id or "").strip())
    if not aid.isdigit():
        return {"ok": False, "error": f"无效的 Roblox assetId: {asset_id!r}"}
    try:
        parts, coords = _asset_placement(parent_path, position)
        luau = _asset_move_luau(parts, asset_name, coords) if coords is not None and asset_name else ""
        data = await studio_bridge.insert_asset(
            asset_id=aid,
            asset_name=asset_name,
            asset_type=asset_type,
            parent_path=parent_path,
            studio_id=studio_id,
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

    if data is None or _parse_open_cloud_error(data) or (isinstance(data, dict) and (data.get("ok") is False or data.get("inserted") is False)):
        return {"ok": False, "error": _parse_open_cloud_error(data) or "未收到插入成功确认"}
    moved = False
    if luau:
        try:
            mv = await studio_bridge.execute_luau(luau, studio_id=studio_id, timeout=15.0)
            moved = "MOVED" in str(mv)
        except Exception:
            moved = False

    return {
        "ok": True,
        "assetId": aid,
        "assetUri": f"rbxassetid://{aid}",
        "assetName": asset_name,
        "movedToPosition": moved,
        "data": data,
    }


async def resume_pending_operation(
    studio_bridge: StudioBridge,
    operation_id: str,
    *,
    insert_into_scene: bool = True,
    studio_id: str | None = None,
    cache_dir: Path | None = None,
) -> dict[str, Any]:
    """Resume polling a previously timed-out Open Cloud upload operation and optionally insert into Studio."""
    op_id = str(operation_id or "").strip()
    if not op_id:
        return {"ok": False, "error": "缺少 operation_id"}
    cache = OpenCloudAssetCache(cache_dir=cache_dir)
    meta = cache.get_operation(op_id) or {}
    if meta.get("status") == "failed":
        return {"ok": False, "pending": False, "status": "failed", "operationId": op_id, "error": meta.get("error")}
    if meta.get("studioId") and studio_id and studio_id != meta["studioId"]:
        return {"ok": False, "operationId": op_id, "error": "原上传目标与当前 Studio 不一致"}
    studio_id = meta.get("studioId") or studio_id
    name = str(meta.get("displayName") or op_id)
    sha = str(meta.get("sha256") or "")
    asset_id = str(meta.get("assetId") or "")
    if not asset_id:
        poll = await invoke_open_cloud(
            studio_bridge, endpoint=f"/assets/v1/operations/{op_id}", method="GET",
            scopes=["asset:read"], studio_id=studio_id, timeout=20.0,
        )
        if not poll.get("ok"):
            return _poll_error(cache, op_id, poll)
        data = poll.get("data")
        asset_id = _extract_asset_id(data)
        if not asset_id:
            if isinstance(data, dict) and data.get("done"):
                return _poll_error(cache, op_id, poll)
            return {"ok": True, "pending": True, "status": "pending", "operationId": op_id, "data": data}
        if sha:
            cache.record_uploaded(sha, {
                "assetId": asset_id, "assetUri": f"rbxassetid://{asset_id}",
                "assetType": str(meta.get("assetType") or "Model"),
                "displayName": name, "file": str(meta.get("file") or ""),
            }, operation_id=op_id, scope=str(meta.get("cacheScope") or ""))
    out = {"ok": True, "pending": False, "status": "uploaded", "operationId": op_id,
           "assetId": asset_id, "assetUri": f"rbxassetid://{asset_id}", "inserted": False}
    if insert_into_scene:
        if not (sha or meta.get("displayName") or meta.get("file") or meta.get("parentPath")):
            out["skippedInsertReason"] = "missing_operation_metadata"
        else:
            out.update(await _insert_once(studio_bridge, cache, op_id, asset_id, name, meta, studio_id))
    return out
