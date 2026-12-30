"""Runtime handlers for live Studio VFX attach/trigger/remove and entity inspect/apply/undo.

Follows the agent runtime contract:
- ToolResult dicts with ok/verified/mutated/status/effect/summary/data/(undoToken)
- Explicit separation of preview vs. studioApplied vs. behaviorVerified
- Live Studio readback verification and persistent project/session-scoped undo tokens
- No keyword routing; caller invokes tools explicitly by schema name
"""

from __future__ import annotations

import json
import math
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any

from ...engines.asset_vfx_workbench import (
    VfxWorkbenchManager,
    _coerce_vfx_number,
    _coerce_vfx_range,
    _extract_bridge_json,
    _lua_str,
    _normalize_vfx_layers_input,
    _validate_finite_vfx_value,
    build_attach_vfx_luau,
    build_remove_vfx_luau,
    build_vfx_target_resolver_luau,
    validate_studio_target_refs,
)
from ...engines.entity_inspector import _validate as _validate_entity_changes, build_inspector_luau
from ..creator_workbench_tools import workbench_service
from .contracts import uid

READS: frozenset[str] = frozenset({"entity.inspect"})
WRITES: frozenset[str] = frozenset({"vfx.attach", "vfx.trigger", "vfx.remove", "entity.apply"})
UNDOS: frozenset[str] = frozenset({"vfx.undo", "entity.undo"})

EFFECTS: dict[str, str] = {
    "entity.inspect": "read",
    "vfx.attach": "create",
    "vfx.trigger": "run",
    "vfx.remove": "delete",
    "vfx.undo": "undo",
    "entity.apply": "patch",
    "entity.undo": "undo",
}

LABELS: dict[str, str] = {
    "vfx.attach": "实机挂载特效到目标挂点",
    "vfx.trigger": "实机触发已挂接特效播放",
    "vfx.remove": "移除指定挂接特效并保留公共资源",
    "vfx.undo": "撤回本次实机特效挂接",
    "entity.inspect": "读取实机角色或实体属性与锁定状态",
    "entity.apply": "修改并回读实机角色或实体属性",
    "entity.undo": "撤回实机角色或实体属性修改",
}

SCHEMAS: dict[str, str] = {
    "vfx.attach": (
        "{targetObjectId:string, socketName?:string, vfxId?:string, name?:string, "
        "layers?:object[]|object, attachPartName?:string, localOffset?:[x,y,z]} "
        "mount VFX nodes onto a live Studio Attachment socket, verify parent/socket/layers via readback, "
        "and record exact cleanup undo data (studio write, not preview)."
    ),
    "vfx.trigger": (
        "{targetObjectId:string, socketName?:string, vfxId:string, count?:1..10, emitCount?:1..200} "
        "trigger a live mounted Studio VFX playback 'count' times with real triggerCount readback "
        "(studio write, not preview)."
    ),
    "vfx.remove": (
        "{undoToken?:string, targetObjectId?:string, socketName?:string, vfxId?:string, "
        "removeEmptyCreatedAttachment?:boolean} remove only the VFX nodes (and empty created Attachment) "
        "owned by this binding; strictly preserves shared presets, unrelated children, and the host object."
    ),
    "vfx.undo": "{undoToken:string} remove only the VFX nodes/attachment created by one vfx.attach call.",
    "entity.inspect": (
        "{path?:string, id?:string, handle?:string, query?:string} read live Studio character/entity "
        "fields, color, locks and identity. Use unique full path, path with id/handle, query for a list, or {} for selection. "
        "Property read only; does not verify gameplay behavior."
    ),
    "entity.apply": (
        "{path:string, id?:string, handle?:string, changes:object, lockedFields?:string[], expected?:object} "
        "requires path and id or handle from entity.inspect. Apply numeric/boolean/string field edits to one uniquely identified Studio entity/character, "
        "respecting object and per-field locks, with live readback and undo. "
        "Scope boundary: property edit only (behaviorVerified=false)."
    ),
    "entity.undo": "{undoToken:string} restore entity fields changed by one entity.apply call if unmodified.",
}


def specs() -> list[dict[str, Any]]:
    """Export public tool metadata for integration into tools.py / authz.py."""
    return [
        {
            "name": name,
            "description": desc,
            "label": LABELS.get(name, name),
            "group": name.split(".", 1)[0],
            "effect": EFFECTS.get(name, "write"),
            "readOnly": name in READS,
            "isUndo": name in UNDOS,
            "requiresStudioEdit": True,
        }
        for name, desc in SCHEMAS.items()
    ]


def _reject(
    summary: str,
    *,
    code: str = "rejected",
    effect: str = "read",
    target: str = "",
    data: dict[str, Any] | None = None,
    status: str = "rejected",
    mutated: bool = False,
) -> dict[str, Any]:
    return {
        "ok": False,
        "verified": False,
        "mutated": mutated,
        "status": status,
        "code": code,
        "effect": effect,
        "target": target,
        "error": summary,
        "studioApplied": False,
        "preview": False,
        "data": data or {},
        "summary": summary,
    }


def _db_path(ctx: dict[str, Any]) -> Path:
    base = Path(ctx.get("dataDir") or ".")
    base.mkdir(parents=True, exist_ok=True)
    return base / "vfx_entities_runtime.sqlite3"


def _connect(ctx: dict[str, Any]) -> sqlite3.Connection:
    conn = sqlite3.connect(str(_db_path(ctx)))
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS undo_records (
            token TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            project_id TEXT NOT NULL,
            session_id TEXT NOT NULL,
            studio_id TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            undone INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL,
            undone_at REAL
        )
        """
    )
    return conn


def _save_undo(ctx: dict[str, Any], *, token: str, kind: str, studio_id: str, payload: dict[str, Any]) -> None:
    with closing(_connect(ctx)) as conn:
        conn.execute(
            """
            INSERT INTO undo_records (token, kind, project_id, session_id, studio_id, payload_json, undone, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 0, ?)
            """,
            (
                token,
                kind,
                str(ctx.get("projectId") or ""),
                str(ctx.get("sessionId") or ""),
                str(studio_id or ""),
                json.dumps(payload, ensure_ascii=False),
                time.time(),
            ),
        )
        conn.commit()


def _load_undo(ctx: dict[str, Any], token: str, *, kind: str | None = None) -> tuple[dict[str, Any] | None, str]:
    with closing(_connect(ctx)) as conn:
        row = conn.execute("SELECT * FROM undo_records WHERE token = ?", (token,)).fetchone()
    if row is None:
        return None, "undo_token_not_found"
    if kind and row["kind"] != kind:
        return None, "undo_kind_mismatch"
    if row["project_id"] != str(ctx.get("projectId") or "") or row["session_id"] != str(ctx.get("sessionId") or ""):
        return None, "undo_scope_mismatch"
    cur_sid = str(ctx.get("studioId") or "")
    if cur_sid and row["studio_id"] and row["studio_id"] != cur_sid:
        return None, "undo_studio_mismatch"
    if int(row["undone"]) != 0:
        return None, "already_undone"
    try:
        payload = json.loads(row["payload_json"])
    except (ValueError, TypeError):
        return None, "corrupt_undo_record"
    return payload, ""


def _mark_undone(ctx: dict[str, Any], token: str) -> None:
    with closing(_connect(ctx)) as conn:
        conn.execute(
            "UPDATE undo_records SET undone = 1, undone_at = ? WHERE token = ?",
            (time.time(), token),
        )
        conn.commit()


def _find_active_vfx_bindings(
    ctx: dict[str, Any],
    *,
    studio_id: str,
    target_object_id: str,
    socket_name: str,
    vfx_id: str,
    binding_id: str = "",
) -> list[tuple[str, dict[str, Any]]]:
    """Find active (undone=0) host-registered VFX binding records for safe removal."""
    req_pid = str(ctx.get("projectId") or "")
    req_sid = str(studio_id or ctx.get("studioId") or "")
    req_bid = str(binding_id or "").strip()
    matches: list[tuple[str, dict[str, Any]]] = []
    with closing(_connect(ctx)) as conn:
        rows = conn.execute(
            """
            SELECT token, studio_id, payload_json
            FROM undo_records
            WHERE kind = 'vfx' AND undone = 0 AND project_id = ?
            ORDER BY created_at DESC
            """,
            (req_pid,),
        ).fetchall()
    for row in rows:
        row_sid = str(row["studio_id"] or "")
        if req_sid and row_sid and row_sid != req_sid:
            continue
        try:
            payload = json.loads(row["payload_json"])
        except (ValueError, TypeError):
            continue
        if not isinstance(payload, dict):
            continue
        if (
            str(payload.get("targetObjectId") or "") == target_object_id
            and str(payload.get("socketName") or "") == socket_name
            and str(payload.get("vfxId") or "") == vfx_id
        ):
            if req_bid and str(payload.get("bindingId") or "").strip() != req_bid:
                continue
            matches.append((str(row["token"]), payload))
    return matches


def _check_studio_edit(agent: Any, ctx: dict[str, Any], *, is_write: bool) -> tuple[Any, str, dict[str, Any] | None]:
    if is_write and (ctx.get("mode", "agent") != "agent" or ctx.get("previewOnly") is True):
        return None, "", _reject(
            "当前为只读/预览模式，禁止执行实机写入操作。",
            code="read_only_mode",
        )
    if not ctx.get("allowStudio", True):
        return None, "", _reject("当前环境已禁用 Studio 访问。", code="studio_disabled")
    bridge = getattr(agent, "studio_bridge", None)
    studio_id = str(ctx.get("studioId") or "").strip()
    if bridge is None or not studio_id:
        return None, "", _reject("未连接可用的 Roblox Studio。", code="studio_unavailable")
    if (
        ctx.get("studioEditBound") is False
        or ctx.get("playtestCrossTurn")
        or str(ctx.get("studioMode") or "Edit") != "Edit"
    ):
        return None, "", _reject("Studio 当前不在 Edit 编辑模式，禁止修改。", code="STUDIO_NOT_IN_EDIT_MODE")
    return bridge, studio_id, None


def _check_commit_boundary(ctx: dict[str, Any], *, target: str = "", effect: str = "") -> dict[str, Any] | None:
    """Re-verify commit boundary after async pre-checks and immediately before any Studio write."""
    cb = ctx.get("_checkCommitBoundary")
    if callable(cb):
        res = cb()
        if res is not None:
            if isinstance(res, dict):
                return dict(
                    res,
                    ok=False,
                    verified=False,
                    mutated=False,
                    studioApplied=False,
                    preview=False,
                    target=str(res.get("target") or target),
                    effect=str(res.get("effect") or effect),
                    error=str(res.get("error") or res.get("summary") or "提交边界校验未通过，已放弃写入。"),
                )
            return _reject(
                "提交边界校验未通过，已放弃写入。",
                code="CONTEXT_CHANGED",
                effect=effect,
                target=target,
            )
    ctx_ok = ctx.get("context_ok")
    if callable(ctx_ok) and not ctx_ok():
        return _reject(
            "工程、会话或指令已改变，已取消本次写入。",
            code="CONTEXT_CHANGED",
            effect=effect,
            target=target,
        )
    return None


def _norm_ident(args: dict[str, Any]) -> str:
    raw = str(args.get("id") or "").strip()
    handle = str(args.get("handle") or "").strip()
    if handle.startswith("debug:"):
        handle = handle[6:]
    if raw and handle and raw != handle:
        return ""
    return raw or handle


def _parse_bridge_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict) and "ok" in raw and "output" not in raw and "stdout" not in raw:
        return raw
    parsed = _extract_bridge_json(raw)
    if isinstance(parsed, dict):
        return parsed
    return {}


def build_probe_socket_luau(*, target_object_id: str, socket_name: str, vfx_id: str) -> str:
    """Read-only probe checking whether target/socket already existed before vfx.attach."""
    oid_s, sk_s, vid_s = _lua_str(target_object_id), _lua_str(socket_name), _lua_str(vfx_id)
    return "\n".join([
        'local HttpService = game:GetService("HttpService")',
        'local function result(v) return "@@GAS_JSON@@" .. HttpService:JSONEncode(v) .. "@@END_GAS_JSON@@" end',
        *build_vfx_target_resolver_luau(oid_s),
        'if not target then return result({ok=false, error="target_not_found"}) end',
        'if target:GetAttribute("GameCraftLocked") then return result({ok=false, error="locked"}) end',
        f"local att = target:FindFirstChild({sk_s}, true)",
        'local existed = (att ~= nil and att:IsA("Attachment"))',
        "local otherCount, ownedCount = 0, 0",
        "if existed then",
        "  for _, c in ipairs(att:GetChildren()) do",
        f'    if c:GetAttribute("GameCraftVfxId") == {vid_s} then ownedCount = ownedCount + 1 else otherCount = otherCount + 1 end',
        "  end",
        "end",
        f'return result({{ok=true, targetObjectId={oid_s}, targetPath=target:GetFullName(), socketName={sk_s}, socketExisted=existed, ownedCount=ownedCount, otherChildrenCount=otherCount}})',
    ])


def build_trigger_vfx_luau(
    *,
    target_object_id: str,
    socket_name: str,
    vfx_id: str,
    count: int = 1,
    emit_count: int = 12,
) -> str:
    """Trigger live mounted VFX playback on a Studio Attachment and read back trigger counts."""
    oid_s, sk_s, vid_s = _lua_str(target_object_id), _lua_str(socket_name), _lua_str(vfx_id)
    n_count = max(1, min(10, int(count)))
    n_emit = max(1, min(200, int(emit_count)))
    return "\n".join([
        'local HttpService = game:GetService("HttpService")',
        'local function fp(i) if i:IsA("BasePart") then return i end if i:IsA("Model") then return i.PrimaryPart or i:FindFirstChildWhichIsA("BasePart", true) end end',
        'local function result(v) return "@@GAS_JSON@@" .. HttpService:JSONEncode(v) .. "@@END_GAS_JSON@@" end',
        *build_vfx_target_resolver_luau(oid_s),
        'if not target then return result({ok=false, error="target_not_found"}) end',
        "local part = fp(target)",
        'if not part then return result({ok=false, error="no_basepart"}) end',
        'if target:GetAttribute("GameCraftLocked") or part:GetAttribute("GameCraftLocked") then return result({ok=false, error="locked"}) end',
        f"local att = target:FindFirstChild({sk_s}, true)",
        f'if not (att and att:IsA("Attachment")) then att = part:FindFirstChild({sk_s}) end',
        'if not (att and att:IsA("Attachment")) then return result({ok=false, error="socket_not_found"}) end',
        f"local times = {n_count}",
        f"local emitPerTrigger = {n_emit}",
        "local triggered = {}",
        "for _, c in ipairs(att:GetChildren()) do",
        f'  if c:GetAttribute("GameCraftVfxId") == {vid_s} then',
        '    local prev = tonumber(c:GetAttribute("GameCraftTriggerCount")) or 0',
        '    local emitted = 0',
        '    if c:IsA("ParticleEmitter") then',
        '      for _ = 1, times do c:Emit(emitPerTrigger); emitted = emitted + emitPerTrigger end',
        '    else',
        '      pcall(function() c.Enabled = true end)',
        '    end',
        '    c:SetAttribute("GameCraftTriggerCount", prev + times)',
        '    local after = tonumber(c:GetAttribute("GameCraftTriggerCount")) or 0',
        '    table.insert(triggered, {name=c.Name, className=c.ClassName, layerId=tostring(c:GetAttribute("GameCraftVfxLayerId") or ""), beforeCount=prev, afterCount=after, emittedParticles=emitted, parentPath=c.Parent and c.Parent:GetFullName() or ""})',
        '  end',
        'end',
        f'if #triggered == 0 then return result({{ok=false, error="vfx_binding_not_found", targetObjectId={oid_s}, socketName={sk_s}, vfxId={vid_s}}}) end',
        f'return result({{ok=true, targetObjectId={oid_s}, targetPath=target:GetFullName(), socketName={sk_s}, socketPath=att:GetFullName(), vfxId={vid_s}, triggerTimes=times, triggeredNodes=triggered, triggeredCount=#triggered}})',
    ])


def build_safe_remove_vfx_luau(
    *,
    target_object_id: str,
    socket_name: str,
    vfx_id: str,
    binding_id: str = "",
    expected_layer_ids: list[str] | None = None,
    expected_nodes: list[dict[str, Any]] | None = None,
    remove_empty_attachment: bool = False,
) -> str:
    """Remove ONLY unmodified nodes owned by this binding_id/vfx_id; never delete user edits or sockets."""
    oid_s, sk_s, vid_s = _lua_str(target_object_id), _lua_str(socket_name), _lua_str(vfx_id)
    bid_s = _lua_str(str(binding_id or "").strip())
    exp_layers = [str(x) for x in (expected_layer_ids or [])]
    exp_layers_lua = _lua_str(json.dumps(exp_layers, ensure_ascii=False))
    check_layers_lua = "true" if expected_layer_ids is not None else "false"
    exp_nodes = [dict(n) for n in (expected_nodes or []) if isinstance(n, dict)]
    exp_nodes_lua = _lua_str(json.dumps(exp_nodes, ensure_ascii=False))
    check_nodes_lua = "true" if expected_nodes is not None else "false"
    rm_att_lua = "true" if (remove_empty_attachment and str(binding_id or "").strip()) else "false"
    return "\n".join([
        'local HttpService = game:GetService("HttpService")',
        'local function fp(i) if i:IsA("BasePart") then return i end if i:IsA("Model") then return i.PrimaryPart or i:FindFirstChildWhichIsA("BasePart", true) end end',
        'local function hexOf(c) return string.format("#%02x%02x%02x", math.floor(c.R*255+0.5), math.floor(c.G*255+0.5), math.floor(c.B*255+0.5)) end',
        'local function numNear(a, b, eps) return type(a) == "number" and type(b) == "number" and math.abs(a - b) <= (eps or 0.05) end',
        'local function result(v) return "@@GAS_JSON@@" .. HttpService:JSONEncode(v) .. "@@END_GAS_JSON@@" end',
        *build_vfx_target_resolver_luau(oid_s),
        'if not target then return result({ok=false, error="target_not_found"}) end',
        "local part = fp(target)",
        'if not part then return result({ok=false, error="no_basepart"}) end',
        'if target:GetAttribute("GameCraftLocked") or part:GetAttribute("GameCraftLocked") then return result({ok=false, error="locked"}) end',
        f"local reqBindingId = {bid_s}",
        f"local checkLayers = {check_layers_lua}",
        f"local expectedLayers = HttpService:JSONDecode({exp_layers_lua})",
        f"local checkNodes = {check_nodes_lua}",
        f"local expectedNodes = HttpService:JSONDecode({exp_nodes_lua})",
        f"local att = target:FindFirstChild({sk_s}, true)",
        f'if not (att and att:IsA("Attachment")) then att = part:FindFirstChild({sk_s}) end',
        f'if not (att and att:IsA("Attachment")) then return result({{ok=true, removed=0, remainingOwnedNodes=0, preservedOtherChildren=0, removedAttachment=false, hostPreserved=true, targetObjectId={oid_s}, socketName={sk_s}, vfxId={vid_s}, bindingId=reqBindingId}}) end',
        'local ownedNodes, otherCount = {}, 0',
        'local foreignSameVfx = 0',
        'for _, c in ipairs(att:GetChildren()) do',
        f'  if c:GetAttribute("GameCraftVfxId") == {vid_s} then',
        '    local nodeBid = tostring(c:GetAttribute("GameCraftVfxBindingId") or "")',
        '    if reqBindingId ~= "" then',
        '      if nodeBid == reqBindingId then table.insert(ownedNodes, c)',
        '      else foreignSameVfx = foreignSameVfx + 1; otherCount = otherCount + 1 end',
        '    else',
        '      table.insert(ownedNodes, c)',
        '    end',
        '  else',
        '    otherCount = otherCount + 1',
        '  end',
        'end',
        'if reqBindingId ~= "" and foreignSameVfx > 0 then',
        f'  return result({{ok=false, error="binding_conflict_replaced", status="binding_conflict_replaced", targetObjectId={oid_s}, socketName={sk_s}, vfxId={vid_s}, bindingId=reqBindingId, foreignCount=foreignSameVfx, hostPreserved=true}})',
        'end',
        'if reqBindingId ~= "" and #ownedNodes == 0 then',
        f'  return result({{ok=false, error="binding_not_found", status="binding_not_found", targetObjectId={oid_s}, socketName={sk_s}, vfxId={vid_s}, bindingId=reqBindingId, hostPreserved=true}})',
        'end',
        'if checkLayers and #ownedNodes > 0 then',
        '  local foundSet = {}',
        '  for _, c in ipairs(ownedNodes) do foundSet[tostring(c:GetAttribute("GameCraftVfxLayerId") or "")] = true end',
        '  if #ownedNodes ~= #expectedLayers then',
        f'    return result({{ok=false, error="binding_fingerprint_mismatch", status="manual_edit_conflict", targetObjectId={oid_s}, socketName={sk_s}, vfxId={vid_s}, bindingId=reqBindingId, hostPreserved=true}})',
        '  end',
        '  for _, lid in ipairs(expectedLayers) do',
        '    if not foundSet[tostring(lid)] then',
        f'      return result({{ok=false, error="binding_fingerprint_mismatch", status="manual_edit_conflict", targetObjectId={oid_s}, socketName={sk_s}, vfxId={vid_s}, bindingId=reqBindingId, hostPreserved=true}})',
        '    end',
        '  end',
        'end',
        'if checkNodes and #expectedNodes > 0 then',
        '  local byLayer = {}',
        '  for _, c in ipairs(ownedNodes) do byLayer[tostring(c:GetAttribute("GameCraftVfxLayerId") or "")] = c end',
        '  for _, snap in ipairs(expectedNodes) do',
        '    local lid = tostring(snap.layerId or "")',
        '    local c = byLayer[lid]',
        f'    if not c then return result({{ok=false, error="manual_edit_conflict", status="manual_edit_conflict", reason="missing_layer", layerId=lid, targetObjectId={oid_s}, socketName={sk_s}, vfxId={vid_s}, bindingId=reqBindingId, hostPreserved=true}}) end',
        '    if snap.instanceId and tostring(snap.instanceId) ~= "" then',
        '      local okId, curId = pcall(function() return c:GetDebugId(32) end)',
        f'      if okId and curId ~= "" and curId ~= tostring(snap.instanceId) then return result({{ok=false, error="manual_edit_conflict", status="manual_edit_conflict", reason="instance_replaced", layerId=lid, hostPreserved=true}}) end',
        '    end',
        f'    if snap.name ~= nil and tostring(c.Name) ~= tostring(snap.name) then return result({{ok=false, error="manual_edit_conflict", status="manual_edit_conflict", reason="renamed", layerId=lid, expected=snap.name, actual=c.Name, hostPreserved=true}}) end',
        f'    if snap.className ~= nil and tostring(c.ClassName) ~= tostring(snap.className) then return result({{ok=false, error="manual_edit_conflict", status="manual_edit_conflict", reason="class_changed", layerId=lid, hostPreserved=true}}) end',
        f'    if snap.childCount ~= nil and #c:GetChildren() ~= tonumber(snap.childCount) then return result({{ok=false, error="manual_edit_conflict", status="manual_edit_conflict", reason="children_modified", layerId=lid, hostPreserved=true}}) end',
        '    if c:IsA("ParticleEmitter") then',
        '      local _sRate = type(snap.rate) == "table" and tonumber(snap.rate[2] or snap.rate[1] or snap.rate.max or snap.rate.min) or tonumber(snap.rate)',
        '      local _sSpeed = type(snap.speed) == "table" and tonumber(snap.speed[2] or snap.speed[1] or snap.speed.max or snap.speed.min) or tonumber(snap.speed)',
        '      local _sLife = type(snap.lifetime) == "table" and tonumber(snap.lifetime[2] or snap.lifetime[1] or snap.lifetime.max or snap.lifetime.min) or tonumber(snap.lifetime)',
        '      local _sSize = type(snap.size) == "table" and tonumber(snap.size[1] or snap.size.min or snap.size[2] or snap.size.max) or tonumber(snap.size)',
        f'      if _sRate ~= nil and not numNear(c.Rate, _sRate, 0.1) then return result({{ok=false, error="manual_edit_conflict", status="manual_edit_conflict", reason="rate_modified", layerId=lid, hostPreserved=true}}) end',
        f'      if _sSpeed ~= nil and not numNear(c.Speed.Max, _sSpeed, 0.1) then return result({{ok=false, error="manual_edit_conflict", status="manual_edit_conflict", reason="speed_modified", layerId=lid, hostPreserved=true}}) end',
        f'      if _sLife ~= nil and not numNear(c.Lifetime.Max, _sLife, 0.1) then return result({{ok=false, error="manual_edit_conflict", status="manual_edit_conflict", reason="lifetime_modified", layerId=lid, hostPreserved=true}}) end',
        f'      if _sSize ~= nil and not numNear(c.Size.Keypoints[1].Value, _sSize, 0.05) then return result({{ok=false, error="manual_edit_conflict", status="manual_edit_conflict", reason="size_modified", layerId=lid, hostPreserved=true}}) end',
        f'      if snap.color ~= nil and string.lower(hexOf(c.Color.Keypoints[1].Value)) ~= string.lower(tostring(snap.color)) then return result({{ok=false, error="manual_edit_conflict", status="manual_edit_conflict", reason="color_modified", layerId=lid, hostPreserved=true}}) end',
        '    elseif c:IsA("PointLight") then',
        f'      if snap.brightness ~= nil and not numNear(c.Brightness, tonumber(snap.brightness), 0.1) then return result({{ok=false, error="manual_edit_conflict", status="manual_edit_conflict", reason="brightness_modified", layerId=lid, hostPreserved=true}}) end',
        f'      if snap.range ~= nil and not numNear(c.Range, tonumber(snap.range), 0.2) then return result({{ok=false, error="manual_edit_conflict", status="manual_edit_conflict", reason="range_modified", layerId=lid, hostPreserved=true}}) end',
        f'      if snap.color ~= nil and string.lower(hexOf(c.Color)) ~= string.lower(tostring(snap.color)) then return result({{ok=false, error="manual_edit_conflict", status="manual_edit_conflict", reason="color_modified", layerId=lid, hostPreserved=true}}) end',
        '    end',
        '  end',
        'end',
        "local removed = 0",
        "for _, c in ipairs(ownedNodes) do c:Destroy(); removed = removed + 1 end",
        "local remainingOwned, otherChildren = 0, 0",
        "for _, c in ipairs(att:GetChildren()) do",
        f'  if c:GetAttribute("GameCraftVfxId") == {vid_s} then',
        '    if reqBindingId == "" or tostring(c:GetAttribute("GameCraftVfxBindingId") or "") == reqBindingId then remainingOwned = remainingOwned + 1 else otherChildren = otherChildren + 1 end',
        '  else otherChildren = otherChildren + 1 end',
        "end",
        "local removedAtt = false",
        'local attOwner = tostring(att:GetAttribute("GameCraftVfxCreatedByBindingId") or "")',
        f"if {rm_att_lua} and attOwner == reqBindingId and remainingOwned == 0 and otherChildren == 0 then",
        "  att:Destroy()",
        "  removedAtt = true",
        "end",
        f'return result({{ok=true, removed=removed, remainingOwnedNodes=remainingOwned, preservedOtherChildren=otherChildren, removedAttachment=removedAtt, hostPreserved=(target.Parent ~= nil), targetObjectId={oid_s}, socketName={sk_s}, vfxId={vid_s}, bindingId=reqBindingId}})',
    ])


def _verify_vfx_mount_readback(
    *,
    parsed: dict[str, Any],
    target_object_id: str,
    socket_name: str,
    vfx_id: str,
    enabled_layers: list[dict[str, Any]],
) -> str:
    if (
        parsed.get("targetObjectId") != target_object_id
        or parsed.get("socketName") != socket_name
        or parsed.get("vfxId") != vfx_id
    ):
        return "mount_target_or_socket_mismatch"
    if not parsed.get("socketPath") or not parsed.get("parentPartName"):
        return "missing_parent_or_socket_readback"
    mounted = list(parsed.get("mountedLayers") or [])
    expected_ids = [str(ly.get("layerId") or "") for ly in enabled_layers]
    actual_ids = [str(m.get("layerId") or "") for m in mounted]
    if actual_ids != expected_ids:
        return "mounted_layers_mismatch"
    for req_ly, mnt in zip(enabled_layers, mounted):
        pr = req_ly.get("params") or {}
        ltype = req_ly.get("type", "particle")
        if ltype == "light":
            req_b = _coerce_vfx_number(pr.get("brightness", pr.get("intensity")))
            mnt_b = _coerce_vfx_number(mnt.get("brightness"))
            if req_b is not None and (mnt_b is None or abs(mnt_b - req_b) > 0.1):
                return f"{req_ly.get('layerId')}.brightness"
            req_r = _coerce_vfx_number(pr.get("range"))
            mnt_r = _coerce_vfx_number(mnt.get("range"))
            if req_r is not None and (mnt_r is None or abs(mnt_r - req_r) > 0.2):
                return f"{req_ly.get('layerId')}.range"
        elif ltype == "particle":
            req_rate = _coerce_vfx_number(pr.get("rate"))
            mnt_rate = _coerce_vfx_number(mnt.get("rate"))
            if req_rate is not None and (mnt_rate is None or abs(mnt_rate - req_rate) > 0.5):
                return f"{req_ly.get('layerId')}.rate"
            req_op = _coerce_vfx_number(pr.get("opacity"))
            mnt_op = _coerce_vfx_number(mnt.get("opacity"))
            if req_op is not None and (mnt_op is None or abs(mnt_op - req_op) > 0.05):
                return f"{req_ly.get('layerId')}.opacity"
        if pr.get("color") and (not mnt.get("color") or str(mnt["color"]).lower() != str(pr["color"]).lower()):
            return f"{req_ly.get('layerId')}.color"
    return ""


async def _handle_vfx_attach(agent: Any, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    allowed = {"targetObjectId", "socketName", "vfxId", "name", "layers", "attachPartName", "localOffset"}
    unknown = sorted(set(args) - allowed)
    if unknown:
        return _reject(f"vfx.attach 包含未知参数：{', '.join(unknown)}。", effect="create")
    bridge, studio_id, err = _check_studio_edit(agent, ctx, is_write=True)
    if err:
        return err
    target_oid = str(args.get("targetObjectId") or "").strip()
    if not target_oid:
        return _reject("vfx.attach 必须提供 targetObjectId。", effect="create")
    socket_name = str(args.get("socketName") or "Socket_VFX").strip() or "Socket_VFX"
    vfx_id = str(args.get("vfxId") or "").strip() or f"vfx_{uid('m')[-8:]}"
    vfx_name = str(args.get("name") or vfx_id).strip() or vfx_id

    raw_layers = args.get("layers")
    effective_layers: list[dict[str, Any]] = []
    preset_reused = False
    if raw_layers is not None:
        effective_layers = _normalize_vfx_layers_input(raw_layers)
    elif ctx.get("dataDir"):
        vw = workbench_service(VfxWorkbenchManager, Path(ctx["dataDir"]))
        # None selects the manager's legacy unscoped lookup. An empty ID denies private presets.
        preset = vw.get_preset(vfx_id, project_id=str(ctx.get("projectId") or "").strip())
        if preset:
            effective_layers = list(preset.get("layers") or [])
            vfx_name = str(args.get("name") or preset.get("name") or vfx_name)
            preset_reused = True
    if not effective_layers:
        return _reject("vfx.attach 需要提供 layers 或有效的已有 vfxId 预设。", effect="create", target=target_oid)
    for idx, ly in enumerate(effective_layers):
        val_err = _validate_finite_vfx_value(ly, f"layers[{idx}]")
        if val_err:
            return _reject(f"特效参数无效：{val_err}", effect="create", target=target_oid)
        if not ly.get("layerId"):
            ly["layerId"] = f"layer_{idx + 1}"

    guard = await validate_studio_target_refs(
        [target_oid],
        bridge=bridge,
        instance_refs=ctx.get("instanceRefs"),
        expected_studio_id=studio_id,
        expected_project_id=str(ctx.get("projectId") or ""),
    )
    if not guard.get("ok"):
        return _reject(str(guard.get("message") or guard.get("error") or "目标校验失败。"), code=str(guard.get("error") or "target_guard_failed"), effect="create", target=target_oid, data=guard)

    # Probe socket existence BEFORE attach so cleanup only deletes an Attachment WE created.
    probe_raw = await bridge.execute_luau(
        build_probe_socket_luau(target_object_id=target_oid, socket_name=socket_name, vfx_id=vfx_id),
        studio_id=studio_id,
    )
    probe = _parse_bridge_dict(probe_raw)
    if not probe.get("ok"):
        return _reject(f"挂点预检失败：{probe.get('error') or 'target_probe_failed'}", code=str(probe.get("error") or "target_probe_failed"), effect="create", target=target_oid)
    socket_existed = bool(probe.get("socketExisted"))
    existing_owned_count = int(probe.get("ownedCount") or 0)
    if existing_owned_count > 0:
        return _reject(
            f"挂点 {socket_name} 已存在同 ID 特效 {vfx_id}（{existing_owned_count} 个节点）；为保护已有内容，拒绝隐式覆盖，请先移除或使用新 vfxId。",
            code="vfx_already_mounted",
            effect="create",
            target=target_oid,
            data={"targetObjectId": target_oid, "socketName": socket_name, "vfxId": vfx_id, "existingCount": existing_owned_count},
        )
    created_attachment = not socket_existed
    binding_id = uid("vbind")

    if socket_existed and args.get("localOffset") is not None:
        return _reject(
            f"挂点 {socket_name} 为已有共享挂点，禁止隐式修改其位置。",
            code="shared_socket_offset_protected",
            effect="create",
            target=target_oid,
        )

    boundary_err = _check_commit_boundary(ctx, target=target_oid, effect="create")
    if boundary_err:
        return boundary_err

    luau = build_attach_vfx_luau(
        target_object_id=target_oid,
        socket_name=socket_name,
        vfx_id=vfx_id,
        vfx_name=vfx_name,
        layers=effective_layers,
        attach_part_name=str(args.get("attachPartName") or ""),
        local_offset=args.get("localOffset"),
        binding_id=binding_id,
        allow_replace=False,
        allow_offset_update=False,
    )
    raw = await bridge.execute_luau(luau, studio_id=studio_id)
    parsed = _parse_bridge_dict(raw)
    if not parsed.get("ok"):
        return _reject(f"实机挂载特效失败：{parsed.get('error') or 'attach_vfx_failed'}", code=str(parsed.get("error") or "attach_vfx_failed"), effect="create", target=target_oid, data=parsed)

    enabled_layers = [ly for ly in effective_layers if ly.get("enabled", True)]
    mismatch = _verify_vfx_mount_readback(
        parsed=parsed,
        target_object_id=target_oid,
        socket_name=socket_name,
        vfx_id=vfx_id,
        enabled_layers=enabled_layers,
    )
    if mismatch:
        rolled_back = False
        rb_err = ""
        try:
            rb_raw = await bridge.execute_luau(
                build_safe_remove_vfx_luau(
                    target_object_id=target_oid,
                    socket_name=str(parsed.get("socketName") or socket_name),
                    vfx_id=vfx_id,
                    binding_id=binding_id,
                    remove_empty_attachment=created_attachment,
                ),
                studio_id=studio_id,
            )
            rb_parsed = _parse_bridge_dict(rb_raw)
            rolled_back = rb_parsed.get("ok") is True and int(rb_parsed.get("remainingOwnedNodes", 0)) == 0
            if not rolled_back:
                rb_err = str(rb_parsed.get("error") or "rollback_incomplete")
        except Exception as exc:
            rb_err = str(exc)
        return _reject(
            f"挂载回读不匹配（{mismatch}），已尝试清理。",
            code="mount_readback_mismatch",
            effect="create",
            target=target_oid,
            mutated=not rolled_back,
            status="unknown" if not rolled_back else "rejected",
            data={"detail": mismatch, "rolledBack": rolled_back, "rollbackError": rb_err},
        )

    token = uid("vfx")
    mounted_list = list(parsed.get("mountedLayers") or [])
    layer_ids = [str(m.get("layerId") or "") for m in mounted_list]
    node_snapshots = []
    for m in mounted_list:
        if not isinstance(m, dict):
            continue
        snap: dict[str, Any] = {}
        for k in (
            "layerId", "instanceId", "name", "className", "type",
            "childCount", "rate", "speed", "lifetime", "size",
            "opacity", "brightness", "range", "color",
        ):
            val = m.get(k)
            if val is None:
                continue
            if k in ("speed", "lifetime"):
                snap[k] = _coerce_vfx_range(val, 1.0)[1]
            elif k == "size":
                snap[k] = _coerce_vfx_range(val, 0.3)[0]
            elif k in ("rate", "opacity", "brightness", "range"):
                num = _coerce_vfx_number(val)
                snap[k] = num if num is not None else _coerce_vfx_range(val, 1.0)[1]
            else:
                snap[k] = val
        node_snapshots.append(snap)
    undo_payload = {
        "targetObjectId": target_oid,
        "socketName": socket_name,
        "socketPath": str(parsed.get("socketPath") or ""),
        "parentPartName": str(parsed.get("parentPartName") or ""),
        "vfxId": vfx_id,
        "bindingId": binding_id,
        "createdAttachment": created_attachment,
        "socketExistedBefore": socket_existed,
        "socketPosBefore": parsed.get("socketPosBefore"),
        "socketPosAfter": parsed.get("socketPosAfter"),
        "layerIds": layer_ids,
        "nodeSnapshots": node_snapshots,
    }
    _save_undo(ctx, token=token, kind="vfx", studio_id=studio_id, payload=undo_payload)
    data = {
        "targetObjectId": target_oid,
        "socketName": socket_name,
        "socketPath": parsed.get("socketPath"),
        "parentPartName": parsed.get("parentPartName"),
        "vfxId": vfx_id,
        "bindingId": binding_id,
        "vfxName": vfx_name,
        "createdAttachment": created_attachment,
        "presetReused": preset_reused,
        "sharedAssetPreserved": True,
        "mountedLayers": list(parsed.get("mountedLayers") or []),
        "socketWorldPos": parsed.get("socketWorldPos"),
        "socketLocalPos": parsed.get("socketLocalPos"),
        "studioApplied": True,
        "preview": False,
        "liveVerified": True,
    }
    return {
        "ok": True,
        "verified": True,
        "mutated": True,
        "status": "verified",
        "effect": "create",
        "target": f"{target_oid}:{socket_name}:{vfx_id}",
        "studioApplied": True,
        "preview": False,
        "liveVerified": True,
        "undoToken": token,
        "data": data,
        "summary": f"已实机将特效 {vfx_id} 挂载到 {parsed.get('parentPartName')}.{socket_name}（{len(data['mountedLayers'])} 层）并完成回读校验。",
    }


async def _handle_vfx_trigger(agent: Any, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    allowed = {"targetObjectId", "socketName", "vfxId", "count", "emitCount"}
    unknown = sorted(set(args) - allowed)
    if unknown:
        return _reject(f"vfx.trigger 包含未知参数：{', '.join(unknown)}。", effect="run")
    bridge, studio_id, err = _check_studio_edit(agent, ctx, is_write=True)
    if err:
        return err
    target_oid = str(args.get("targetObjectId") or "").strip()
    vfx_id = str(args.get("vfxId") or "").strip()
    socket_name = str(args.get("socketName") or "Socket_VFX").strip() or "Socket_VFX"
    if not target_oid or not vfx_id:
        return _reject("vfx.trigger 必须提供 targetObjectId 与 vfxId。", effect="run")
    count = args.get("count", 1)
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 10:
        return _reject("count 必须为 1 到 10 之间的整数。", effect="run", target=target_oid)
    emit_count = args.get("emitCount", 12)
    if isinstance(emit_count, bool) or not isinstance(emit_count, int) or not 1 <= emit_count <= 200:
        return _reject("emitCount 必须为 1 到 200 之间的整数。", effect="run", target=target_oid)

    guard = await validate_studio_target_refs(
        [target_oid],
        bridge=bridge,
        instance_refs=ctx.get("instanceRefs"),
        expected_studio_id=studio_id,
        expected_project_id=str(ctx.get("projectId") or ""),
    )
    if not guard.get("ok"):
        return _reject(str(guard.get("message") or guard.get("error") or "目标校验失败。"), code=str(guard.get("error") or "target_guard_failed"), effect="run", target=target_oid, data=guard)

    boundary_err = _check_commit_boundary(ctx, target=target_oid, effect="run")
    if boundary_err:
        return boundary_err

    raw = await bridge.execute_luau(
        build_trigger_vfx_luau(
            target_object_id=target_oid,
            socket_name=socket_name,
            vfx_id=vfx_id,
            count=count,
            emit_count=emit_count,
        ),
        studio_id=studio_id,
    )
    parsed = _parse_bridge_dict(raw)
    if not parsed.get("ok"):
        return _reject(f"实机触发特效失败：{parsed.get('error') or 'trigger_vfx_failed'}", code=str(parsed.get("error") or "trigger_vfx_failed"), effect="run", target=target_oid, data=parsed)

    nodes = list(parsed.get("triggeredNodes") or [])
    if not nodes or int(parsed.get("triggeredCount") or 0) != len(nodes):
        return _reject("触发回读缺少有效节点确认。", code="trigger_readback_mismatch", effect="run", target=target_oid, status="unknown", mutated=True, data=parsed)
    for node in nodes:
        before_c = int(node.get("beforeCount") or 0)
        after_c = int(node.get("afterCount") or 0)
        if after_c < before_c + count:
            return _reject(f"特效节点 {node.get('name')} 触发计数回读未达到预期。", code="trigger_count_mismatch", effect="run", target=target_oid, status="unknown", mutated=True, data=parsed)

    return {
        "ok": True,
        "verified": True,
        "mutated": True,
        "status": "verified",
        "effect": "run",
        "target": f"{target_oid}:{socket_name}:{vfx_id}",
        "studioApplied": True,
        "preview": False,
        "liveVerified": True,
        "data": {
            "targetObjectId": target_oid,
            "targetPath": parsed.get("targetPath"),
            "socketName": socket_name,
            "socketPath": parsed.get("socketPath"),
            "vfxId": vfx_id,
            "triggerTimes": count,
            "triggeredCount": len(nodes),
            "triggeredNodes": nodes,
            "studioApplied": True,
            "preview": False,
            "liveVerified": True,
        },
        "summary": f"已实机触发 {vfx_id} 播放 {count} 次（命中 {len(nodes)} 个特效节点）并完成回读校验。",
    }


async def _handle_vfx_remove(agent: Any, args: dict[str, Any], ctx: dict[str, Any], *, is_undo: bool = False) -> dict[str, Any]:
    allowed = {"undoToken"} if is_undo else {"undoToken", "targetObjectId", "socketName", "vfxId", "bindingId", "removeEmptyCreatedAttachment"}
    unknown = sorted(set(args) - allowed)
    if unknown:
        return _reject(f"{'vfx.undo' if is_undo else 'vfx.remove'} 包含未知参数：{', '.join(unknown)}。", effect="undo" if is_undo else "delete")
    bridge, studio_id, err = _check_studio_edit(agent, ctx, is_write=True)
    if err:
        return err

    undo_token = str(args.get("undoToken") or "").strip()
    resolved_undo_token = undo_token
    record: dict[str, Any] | None = None
    binding_id = ""
    expected_layer_ids: list[str] | None = None
    expected_nodes: list[dict[str, Any]] | None = None
    if is_undo and not undo_token:
        return _reject("vfx.undo 必须提供 undoToken。", code="missing_undo_token", effect="undo")
    if undo_token:
        record, load_err = _load_undo(ctx, undo_token, kind="vfx")
        if not record:
            return _reject(f"撤销凭据不可用：{load_err}", code=load_err, effect="undo" if is_undo else "delete")
        target_oid = str(record["targetObjectId"])
        socket_name = str(record["socketName"])
        vfx_id = str(record["vfxId"])
        binding_id = str(record.get("bindingId") or "").strip()
        if not binding_id:
            return _reject("撤销记录缺少独立 bindingId 归属，已保护现场并拒绝删除。", code="missing_binding_id", effect="undo" if is_undo else "delete", target=target_oid)
        if isinstance(record.get("layerIds"), list):
            expected_layer_ids = [str(x) for x in record["layerIds"]]
        if isinstance(record.get("nodeSnapshots"), list):
            expected_nodes = [dict(x) for x in record["nodeSnapshots"] if isinstance(x, dict)]
        remove_empty_att = bool(record.get("createdAttachment", False))
    else:
        target_oid = str(args.get("targetObjectId") or "").strip()
        socket_name = str(args.get("socketName") or "Socket_VFX").strip() or "Socket_VFX"
        vfx_id = str(args.get("vfxId") or "").strip()
        req_binding_id = str(args.get("bindingId") or "").strip()
        if not target_oid or not vfx_id:
            return _reject("vfx.remove 必须提供 undoToken 或同时提供 targetObjectId 与 vfxId。", effect="delete")
        early_boundary_err = _check_commit_boundary(ctx, target=target_oid, effect="delete")
        if early_boundary_err:
            return early_boundary_err
        matches = _find_active_vfx_bindings(
            ctx,
            studio_id=studio_id,
            target_object_id=target_oid,
            socket_name=socket_name,
            vfx_id=vfx_id,
            binding_id=req_binding_id,
        )
        if not matches:
            return _reject(
                "未找到当前宿主登记的有效特效挂载记录，已保护现场并拒绝删除。",
                code="vfx_binding_record_not_found",
                status="rejected",
                effect="delete",
                target=target_oid,
            )
        if len(matches) > 1:
            return _reject(
                "当前目标存在多条未撤销的同类特效挂载记录，请指定 bindingId 或使用对应撤销操作，已拒绝模糊删除。",
                code="ambiguous_vfx_binding",
                status="rejected",
                effect="delete",
                target=target_oid,
                data={"candidateBindingIds": [str(m[1].get("bindingId") or "") for m in matches]},
            )
        resolved_undo_token, record = matches[0]
        binding_id = str(record.get("bindingId") or "").strip()
        if not binding_id:
            return _reject("挂载记录缺少独立 bindingId 归属，已保护现场并拒绝删除。", code="missing_binding_id", effect="delete", target=target_oid)
        if isinstance(record.get("layerIds"), list):
            expected_layer_ids = [str(x) for x in record["layerIds"]]
        if isinstance(record.get("nodeSnapshots"), list):
            expected_nodes = [dict(x) for x in record["nodeSnapshots"] if isinstance(x, dict)]
        # Never delete a pre-existing user socket; only allow removing an empty attachment created by this binding.
        remove_empty_att = bool(args.get("removeEmptyCreatedAttachment", False)) and bool(record.get("createdAttachment", False))

    guard = await validate_studio_target_refs(
        [target_oid],
        bridge=bridge,
        instance_refs=ctx.get("instanceRefs"),
        expected_studio_id=studio_id,
        expected_project_id=str(ctx.get("projectId") or ""),
    )
    if not guard.get("ok"):
        return _reject(str(guard.get("message") or guard.get("error") or "目标校验失败。"), code=str(guard.get("error") or "target_guard_failed"), effect="undo" if is_undo else "delete", target=target_oid, data=guard)

    boundary_err = _check_commit_boundary(ctx, target=target_oid, effect="undo" if is_undo else "delete")
    if boundary_err:
        return boundary_err

    raw = await bridge.execute_luau(
        build_safe_remove_vfx_luau(
            target_object_id=target_oid,
            socket_name=socket_name,
            vfx_id=vfx_id,
            binding_id=binding_id,
            expected_layer_ids=expected_layer_ids,
            expected_nodes=expected_nodes,
            remove_empty_attachment=remove_empty_att,
        ),
        studio_id=studio_id,
    )
    parsed = _parse_bridge_dict(raw)
    if not parsed.get("ok"):
        err_code = str(parsed.get("error") or "remove_vfx_failed")
        err_status = str(parsed.get("status") or ("manual_edit_conflict" if err_code == "manual_edit_conflict" else "rejected"))
        return _reject(
            f"移除特效失败：{err_code}",
            code=err_code,
            status=err_status,
            effect="undo" if is_undo else "delete",
            target=target_oid,
            data=parsed,
        )
    if int(parsed.get("remainingOwnedNodes", 0)) != 0 or parsed.get("hostPreserved") is False:
        return _reject("清理回读未通过：仍有残留节点或宿主状态异常。", code="remove_readback_mismatch", effect="undo" if is_undo else "delete", target=target_oid, status="unknown", mutated=True, data=parsed)
    if resolved_undo_token:
        _mark_undone(ctx, resolved_undo_token)

    return {
        "ok": True,
        "verified": True,
        "mutated": True,
        "status": "verified",
        "effect": "undo" if is_undo else "delete",
        "target": f"{target_oid}:{socket_name}:{vfx_id}",
        "studioApplied": True,
        "preview": False,
        "liveVerified": True,
        "data": {
            "targetObjectId": target_oid,
            "socketName": socket_name,
            "vfxId": vfx_id,
            "removed": int(parsed.get("removed") or 0),
            "remainingOwnedNodes": 0,
            "removedAttachment": bool(parsed.get("removedAttachment")),
            "preservedOtherChildren": int(parsed.get("preservedOtherChildren") or 0),
            "hostPreserved": True,
            "sharedAssetPreserved": True,
            "studioApplied": True,
            "preview": False,
            "liveVerified": True,
        },
        "summary": f"已移除特效 {vfx_id}（{int(parsed.get('removed') or 0)} 个节点"
        + ("，并清理了本次新建的空挂点" if parsed.get("removedAttachment") else "，已保留挂点与其它复用资源")
        + "）。",
    }


async def _handle_entity_inspect(agent: Any, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    allowed = {"path", "id", "handle", "query"}
    unknown = sorted(set(args) - allowed)
    if unknown:
        return _reject(f"entity.inspect 包含未知参数：{', '.join(unknown)}。", effect="read")
    if any(k in args and (not isinstance(args[k], str) or not args[k].strip()) for k in ("path", "id", "handle")):
        return _reject("实体路径及标识不得为空。", code="invalid_target", effect="read")
    if ("id" in args or "handle" in args) and not _norm_ident(args):
        return _reject("实体标识缺失或不一致。", code="identity_mismatch", effect="read")
    if "query" in args and len(args) != 1:
        return _reject("列表查询与精确读取不能混用。", code="invalid_target", effect="read")
    bridge, studio_id, err = _check_studio_edit(agent, ctx, is_write=False)
    if err:
        return err

    if "query" in args and not args.get("path"):
        payload: dict[str, Any] = {"op": "list", "query": str(args.get("query") or "")[:100]}
        raw = await bridge.execute_luau(build_inspector_luau(payload), studio_id=studio_id, timeout=10)
        parsed = _parse_bridge_dict(raw)
        if parsed.get("ok") is not True:
            return _reject(str(parsed.get("error") or "实体列表读取失败。"), effect="read")
        items = list(parsed.get("items") or [])
        return {
            "ok": True,
            "verified": True,
            "mutated": False,
            "status": "verified",
            "effect": "read",
            "studioApplied": False,
            "preview": False,
            "data": {
                "items": items,
                "count": len(items),
                "scopeBoundary": "property_only",
                "behaviorVerified": False,
            },
            "summary": f"已列出 {len(items)} 个可检视实体（仅用于身份区分与属性读取）。",
        }

    payload = {"op": "inspect", "byIdentity": True}
    path = str(args.get("path") or "").strip()
    ident = _norm_ident(args)
    if path:
        payload["path"] = path
    if ident:
        payload["id"] = ident
    raw = await bridge.execute_luau(build_inspector_luau(payload), studio_id=studio_id, timeout=10)
    parsed = _parse_bridge_dict(raw)
    if parsed.get("ok") is not True or not isinstance(parsed.get("entity"), dict):
        return _reject(str(parsed.get("error") or "实体属性读取失败。"), effect="read", target=path)
    entity = dict(parsed["entity"])
    fields = entity.get("fields") or {}
    locked_fields = sorted(k for k, v in fields.items() if isinstance(v, dict) and v.get("locked") is True)
    return {
        "ok": True,
        "verified": True,
        "mutated": False,
        "status": "verified",
        "effect": "read",
        "target": str(entity.get("path") or path),
        "studioApplied": False,
        "preview": False,
        "data": {
            "entity": entity,
            "locked": bool(entity.get("locked")),
            "lockedFields": locked_fields,
            "scopeBoundary": "property_only",
            "behaviorVerified": False,
        },
        "summary": f"已读取实体 {entity.get('path') or entity.get('name')}（{len(fields)} 个字段，锁定 {len(locked_fields)} 个；仅属性范围）。",
    }


def _fields_match(expected_val: Any, actual_val: Any) -> bool:
    if isinstance(expected_val, bool) or isinstance(actual_val, bool):
        return type(expected_val) is type(actual_val) and expected_val == actual_val
    if isinstance(expected_val, (int, float)) and isinstance(actual_val, (int, float)):
        return math.isfinite(float(expected_val)) and math.isfinite(float(actual_val)) and math.isclose(
            float(actual_val), float(expected_val), abs_tol=1e-5, rel_tol=1e-6
        )
    return type(expected_val) is type(actual_val) and actual_val == expected_val


async def _handle_entity_apply(agent: Any, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    allowed = {"path", "id", "handle", "changes", "lockedFields", "expected"}
    unknown = sorted(set(args) - allowed)
    if unknown:
        return _reject(f"entity.apply 包含未知参数：{', '.join(unknown)}。", effect="patch")
    bridge, studio_id, err = _check_studio_edit(agent, ctx, is_write=True)
    if err:
        return err
    path = str(args.get("path") or "").strip()
    ident = _norm_ident(args)
    if not path or not ident:
        return _reject("entity.apply 必须同时提供 path 与 id/handle 以避免误改同名实体。", code="ambiguous_target", effect="patch", target=path)
    changes = args.get("changes")
    if not isinstance(changes, dict) or not changes:
        return _reject("changes 必须为非空对象。", effect="patch", target=path)
    req_locked = args.get("lockedFields") or ()
    if not isinstance(req_locked, (list, tuple, set)):
        return _reject("lockedFields 必须为字符串数组。", effect="patch", target=path)

    # 1. Inspect exact target instance by path + id
    pre_raw = await bridge.execute_luau(
        build_inspector_luau({"op": "inspect", "path": path, "id": ident}),
        studio_id=studio_id,
        timeout=10,
    )
    pre = _parse_bridge_dict(pre_raw)
    if pre.get("ok") is not True or not isinstance(pre.get("entity"), dict):
        return _reject(str(pre.get("error") or "无法定位指定句柄的实体。"), code="target_not_found", effect="patch", target=path)
    original = pre["entity"]
    if original.get("path") != path or original.get("id") != ident:
        return _reject("实体身份与请求不匹配，已拒绝写入。", code="identity_mismatch", effect="patch", target=path)
    if original.get("locked") is True:
        return _reject("目标实体已锁定，禁止修改属性。", code="entity_locked", effect="patch", target=path)

    fields = original.get("fields") or {}
    ctx_locked = list(ctx.get("lockedFields") or ()) + list(req_locked)
    try:
        _validate_entity_changes(fields, changes, locked_fields=ctx_locked)
    except ValueError as exc:
        return _reject(str(exc), code="field_validation_or_locked", effect="patch", target=path)

    expected = args.get("expected")
    if isinstance(expected, dict):
        for k, exp_v in expected.items():
            if k not in fields or not _fields_match(exp_v, fields[k].get("value")):
                return _reject(f"字段 {k} 当前值与预期不符，已拒绝覆盖。", code="stale_entity_value", effect="patch", target=path)

    keys = set(changes)
    if keys & {"Health", "MaxHealth"}:
        keys.update(("Health", "MaxHealth"))
    before = {k: fields[k]["value"] for k in keys if k in fields}
    write_payload: dict[str, Any] = {
        "op": "write",
        "byIdentity": True,
        "id": original["id"],
        "path": original["path"],
        "className": original["className"],
        "objectId": original.get("objectId", ""),
        "before": before,
        "changes": changes,
    }
    if "component" in original:
        write_payload["component"] = original["component"]
    if ctx_locked:
        write_payload["lockedFields"] = sorted({str(k).strip() for k in ctx_locked if str(k).strip()})

    boundary_err = _check_commit_boundary(ctx, target=path, effect="patch")
    if boundary_err:
        return boundary_err

    w_raw = await bridge.execute_luau(build_inspector_luau(write_payload), studio_id=studio_id, timeout=10)
    w_parsed = _parse_bridge_dict(w_raw)
    if w_parsed.get("ok") is not True or w_parsed.get("written") is not True:
        return _reject(str(w_parsed.get("error") or "实机未确认属性写入。"), code="write_rejected", effect="patch", target=path, data=w_parsed)

    # 2. Mandatory readback verification
    post_raw = await bridge.execute_luau(
        build_inspector_luau({"op": "inspect", "path": original["path"], "id": original["id"]}),
        studio_id=studio_id,
        timeout=10,
    )
    post = _parse_bridge_dict(post_raw)
    if post.get("ok") is not True or not isinstance(post.get("entity"), dict):
        return _reject("属性写入后回读失败。", code="readback_failed", effect="patch", target=path, status="unknown", mutated=True)
    current = post["entity"]
    for key in ("id", "objectId", "component", "path", "className"):
        if current.get(key) != original.get(key):
            return _reject(f"回读实体标识 {key} 不匹配。", code="readback_identity_mismatch", effect="patch", target=path, status="unknown", mutated=True)
    post_fields = current.get("fields") or {}
    for k, v in changes.items():
        if k not in post_fields or not _fields_match(v, post_fields[k].get("value")):
            return _reject(f"实机回读字段 {k} 数值不匹配。", code="readback_value_mismatch", effect="patch", target=path, status="unknown", mutated=True)

    token = uid("ent")
    undo_payload = {
        "path": original["path"],
        "id": original["id"],
        "objectId": original.get("objectId", ""),
        "className": original["className"],
        **({"component": original["component"]} if "component" in original else {}),
        "before": {k: before[k] for k in changes},
        "after": {k: post_fields[k]["value"] for k in changes},
    }
    _save_undo(ctx, token=token, kind="entity", studio_id=studio_id, payload=undo_payload)
    return {
        "ok": True,
        "verified": True,
        "mutated": True,
        "status": "verified",
        "effect": "patch",
        "target": original["path"],
        "studioApplied": True,
        "preview": False,
        "undoToken": token,
        "data": {
            "entity": current,
            "changed": undo_payload["after"],
            "previous": undo_payload["before"],
            "studioApplied": True,
            "preview": False,
            "scopeBoundary": "property_only",
            "behaviorVerified": False,
        },
        "summary": f"已修改并回读校验 {original['path']} 的 {len(changes)} 个属性（仅属性修改，未验证运行时玩法行为）。",
    }


async def _handle_entity_undo(agent: Any, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    unknown = sorted(set(args) - {"undoToken"})
    if unknown:
        return _reject(f"entity.undo 包含未知参数：{', '.join(unknown)}。", effect="undo")
    bridge, studio_id, err = _check_studio_edit(agent, ctx, is_write=True)
    if err:
        return err
    undo_token = str(args.get("undoToken") or "").strip()
    if not undo_token:
        return _reject("entity.undo 必须提供 undoToken。", code="missing_undo_token", effect="undo")
    record, load_err = _load_undo(ctx, undo_token, kind="entity")
    if not record:
        return _reject(f"撤销凭据不可用：{load_err}", code=load_err, effect="undo")

    path = str(record["path"])
    ident = str(record["id"])
    pre_raw = await bridge.execute_luau(
        build_inspector_luau({"op": "inspect", "path": path, "id": ident}),
        studio_id=studio_id,
        timeout=10,
    )
    pre = _parse_bridge_dict(pre_raw)
    if pre.get("ok") is not True or not isinstance(pre.get("entity"), dict):
        return _reject("撤回前无法定位原实体，已保留现场。", code="undo_target_missing", effect="undo", target=path)
    cur = pre["entity"]
    for key in ("id", "objectId", "component", "path", "className"):
        if cur.get(key) != record.get(key):
            return _reject(f"撤回目标 {key} 已变化，已中止撤回。", code="undo_identity_mismatch", effect="undo", target=path)
    cur_fields = cur.get("fields") or {}
    expected_after = record.get("after") or {}
    restore_vals = record.get("before") or {}
    for k, exp_v in expected_after.items():
        if k not in cur_fields or not _fields_match(exp_v, cur_fields[k].get("value")):
            return _reject(f"字段 {k} 在修改后被手动改动，已保护人工修改并中止撤回。", code="undo_manual_conflict", effect="undo", target=path)

    write_payload: dict[str, Any] = {
        "op": "write",
        "byIdentity": True,
        "id": ident,
        "path": path,
        "className": record["className"],
        "objectId": record.get("objectId", ""),
        "before": expected_after,
        "changes": restore_vals,
    }
    if "component" in record:
        write_payload["component"] = record["component"]

    boundary_err = _check_commit_boundary(ctx, target=path, effect="undo")
    if boundary_err:
        return boundary_err

    w_raw = await bridge.execute_luau(build_inspector_luau(write_payload), studio_id=studio_id, timeout=10)
    w_parsed = _parse_bridge_dict(w_raw)
    if w_parsed.get("ok") is not True or w_parsed.get("written") is not True:
        return _reject(str(w_parsed.get("error") or "撤回写入失败。"), code="undo_write_failed", effect="undo", target=path)

    post_raw = await bridge.execute_luau(
        build_inspector_luau({"op": "inspect", "path": path, "id": ident}),
        studio_id=studio_id,
        timeout=10,
    )
    post = _parse_bridge_dict(post_raw)
    if post.get("ok") is not True or not isinstance(post.get("entity"), dict):
        return _reject("撤回后回读失败。", code="undo_readback_failed", effect="undo", target=path, status="unknown", mutated=True)
    post_fields = post["entity"].get("fields") or {}
    if any(post["entity"].get(k) != record.get(k) for k in ("id", "objectId", "component", "path", "className")):
        return _reject("撤回后回读目标已变化。", code="undo_readback_identity_mismatch", effect="undo", target=path, status="unknown", mutated=True)
    for k, exp_v in restore_vals.items():
        if k not in post_fields or not _fields_match(exp_v, post_fields[k].get("value")):
            return _reject(f"撤回回读字段 {k} 不匹配。", code="undo_readback_mismatch", effect="undo", target=path, status="unknown", mutated=True)

    _mark_undone(ctx, undo_token)
    return {
        "ok": True,
        "verified": True,
        "mutated": True,
        "status": "verified",
        "effect": "undo",
        "target": path,
        "studioApplied": True,
        "preview": False,
        "data": {
            "entity": post["entity"],
            "restored": restore_vals,
            "scopeBoundary": "property_only",
            "behaviorVerified": False,
        },
        "summary": f"已撤回 {path} 的 {len(restore_vals)} 个属性修改并完成回读校验。",
    }


async def invoke(agent: Any, name: str, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    if name not in SCHEMAS or not isinstance(args, dict):
        return _reject("未知工具或无效参数。")
    if name == "vfx.attach":
        return await _handle_vfx_attach(agent, args, ctx)
    if name == "vfx.trigger":
        return await _handle_vfx_trigger(agent, args, ctx)
    if name == "vfx.remove":
        return await _handle_vfx_remove(agent, args, ctx, is_undo=False)
    if name == "vfx.undo":
        return await _handle_vfx_remove(agent, args, ctx, is_undo=True)
    if name == "entity.inspect":
        return await _handle_entity_inspect(agent, args, ctx)
    if name == "entity.apply":
        return await _handle_entity_apply(agent, args, ctx)
    if name == "entity.undo":
        return await _handle_entity_undo(agent, args, ctx)
    return _reject(f"未实现的工具：{name}")
