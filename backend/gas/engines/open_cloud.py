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
import json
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
) -> dict[str, Any]:
    """Upload a local 3D model / image / audio file via Open Cloud and optionally insert into Studio."""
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

    # Resolve creator (userId or groupId) from explicit args or live Studio place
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
            if c_type.lower() == "group":
                creation_context["creator"] = {"groupId": str(c_id)}
            else:
                creation_context["creator"] = {"userId": str(c_id)}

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

    # Poll async operation until Roblox returns final assetId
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
                break
            pdata = poll_res.get("data")
            asset_id = _extract_asset_id(pdata)
            done_flag = isinstance(pdata, dict) and bool(pdata.get("done"))
            if asset_id or done_flag:
                raw_data = pdata
                break
            poll_interval = min(poll_interval * 1.35, 4.0)
        if not asset_id:
            return {
                "ok": True,
                "pending": True,
                "operationId": op_id,
                "message": "资产已提交上传，Roblox 云端仍在处理/审核中，可稍后用 operationId 查询状态。",
                "lastPoll": last_poll,
            }

    out: dict[str, Any] = {
        "ok": True,
        "assetId": asset_id,
        "assetUri": f"rbxassetid://{asset_id}" if asset_id else "",
        "assetType": oc_type,
        "displayName": name_clean,
        "operationId": op_id,
        "file": str(abs_path),
        "inserted": False,
    }

    if insert_into_scene and asset_id:
        ins_res = await insert_roblox_asset(
            studio_bridge,
            asset_id=asset_id,
            asset_name=name_clean,
            asset_type=default_insert_type,
            parent_path=parent_path,
            position=position,
            studio_id=studio_id,
        )
        out["inserted"] = bool(ins_res.get("ok"))
        out["insertResult"] = ins_res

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
        data = await studio_bridge.insert_asset(
            asset_id=aid,
            asset_name=asset_name,
            asset_type=asset_type,
            parent_path=parent_path,
            studio_id=studio_id,
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

    moved = False
    if position and len(position) == 3 and asset_name:
        px, py, pz = float(position[0]), float(position[1]), float(position[2])
        target_parent = parent_path.strip() or "game.Workspace"
        luau = (
            f"local p = {target_parent}\n"
            f"local inst = p and p:FindFirstChild({json.dumps(asset_name)})\n"
            f"if inst and inst:IsA('PVInstance') then\n"
            f"  inst:PivotTo(CFrame.new({px}, {py}, {pz}))\n"
            f"  return 'MOVED'\n"
            f"end\n"
            f"return 'NOT_FOUND'"
        )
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
