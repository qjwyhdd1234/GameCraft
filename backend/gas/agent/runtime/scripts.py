"""AI-native Luau script static check, Studio inspect, guarded sync, and undo."""

from __future__ import annotations

import asyncio
import difflib
import hashlib
import json
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any

from ...engines.platforms.roblox import check_luau_scripts
from ...engines.studio_bridge import _luau_long_quote
from .playtest import _is_playing_state, is_playtest_write_locked
from .contracts import digest, normalize_target, uid

VALID_SCRIPT_CLASSES = frozenset({"Script", "LocalScript", "ModuleScript"})

SCHEMAS = {
    "script.check": (
        "{paths?:string[], allFiles?:boolean} run Luau static analysis (Selene/Luau-LSP) "
        "on local project scripts and return structured issues with file/line; read-only"
    ),
    "script.inspect": (
        "{studioPath:string, instanceHandle?:string, instanceId?:string, maxChars?:number} "
        "read a Studio script's className, verified instanceHandle/instanceId, and exact Source "
        "with sourceHash in Edit mode; read-only"
    ),
    "script.sync": (
        "{studioPath:string, className?:'Script'|'LocalScript'|'ModuleScript', "
        "localPath?:string, expectedLocalVersion?:string, source?:string, "
        "oldText?:string, newText?:string, "
        "expectedInstanceHandle?:string, expectedInstanceId?:string, "
        "expectedStudioSourceHash?:string, createIfMissing?:boolean, dryRun?:boolean} "
        "sync verified Luau script source (or unique oldText->newText patch preserving full file tail, "
        "Unicode, and CRLF) to Studio with Edit-mode, project-binding, identity, class-mismatch, "
        "source-conflict, diff-preview, readback, and undo protections"
    ),
    "script.undo": (
        "{undoToken:string} restore a Studio script previously modified by script.sync "
        "with Studio binding, Edit-mode, identity, and post-sync conflict protections"
    ),
}

_SCRIPT_LUAU = r"""
local http = game:GetService("HttpService")
local runService = game:GetService("RunService")

local function reply(value)
    value.request = q.request
    return "@@GAS_JSON@@" .. http:JSONEncode(value) .. "@@END_GAS_JSON@@"
end

local function fail(code, message, extra)
    local out = {ok = false, code = code, error = message}
    if type(extra) == "table" then
        for k, v in pairs(extra) do
            out[k] = v
        end
    end
    return reply(out)
end

local function debugId(o)
    local ok, id = pcall(function() return o:GetDebugId(32) end)
    return ok and id or ""
end

local function instanceHandle(o)
    local d = debugId(o)
    return d ~= "" and ("debug:" .. d) or ""
end

local function oid(o)
    local id = o:GetAttribute("GameCraftObjectId")
    if type(id) == "string" and id ~= "" then return id end
    local gc = o:GetAttribute("gc_id")
    if type(gc) == "string" and gc ~= "" then return gc end
    return instanceHandle(o)
end

local function same(a, b)
    if type(a) ~= type(b) then return false end
    if type(a) ~= "table" then return a == b end
    for k, v in pairs(a) do if not same(v, b[k]) then return false end end
    for k in pairs(b) do if a[k] == nil then return false end end
    return true
end

local function isScriptClass(cls)
    return cls == "Script" or cls == "LocalScript" or cls == "ModuleScript"
end

local function readSource(inst)
    local okSes, ses = pcall(function() return game:GetService("ScriptEditorService") end)
    if okSes and ses then
        local okRead, src = pcall(function() return ses:GetEditorSource(inst) end)
        if okRead and type(src) == "string" then
            return src
        end
    end
    return inst.Source
end

local function writeSource(inst, newSource, expectedSource)
    local okSes, ses = pcall(function() return game:GetService("ScriptEditorService") end)
    if okSes and ses then
        local conflict = false
        local observedCurrent = nil
        local okUpd, errUpd = pcall(function()
            ses:UpdateSourceAsync(inst, function(currentSource)
                observedCurrent = currentSource
                if expectedSource ~= nil and currentSource ~= expectedSource then
                    conflict = true
                    return nil
                end
                return newSource
            end)
        end)
        if conflict then
            return false, "STUDIO_SOURCE_CONFLICT", observedCurrent
        end
        if okUpd then
            return true, "ScriptEditorService", nil
        end
        return false, "SCRIPT_EDITOR_UPDATE_FAILED: " .. tostring(errUpd), observedCurrent
    end
    local currentSource = inst.Source
    if expectedSource ~= nil and currentSource ~= expectedSource then
        return false, "STUDIO_SOURCE_CONFLICT", currentSource
    end
    local okDirect, errDirect = pcall(function()
        inst.Source = newSource
    end)
    if okDirect then
        return true, "Source", nil
    end
    return false, tostring(errDirect), currentSource
end

local isEdit = runService:IsEdit()
local isRunning = runService:IsRunning()
if not isEdit or isRunning then
    return fail("STUDIO_NOT_IN_EDIT_MODE", "Studio is not in Edit mode", {
        isEditMode = isEdit,
        isRunning = isRunning,
    })
end

local identity = {
    workspace = debugId(workspace),
    place = tostring(game.PlaceId),
    universe = tostring(game.GameId),
    version = tostring(game.PlaceVersion),
}

if q.identity and not same(q.identity, identity) then
    return fail("STUDIO_IDENTITY_CHANGED", "Studio project identity changed", {
        identity = identity,
    })
end

local function splitPath(rawPath)
    local segs = {}
    for seg in string.gmatch(tostring(rawPath or ""), "[^%.]+") do
        if seg ~= "" then
            table.insert(segs, seg)
        end
    end
    if #segs > 0 and string.lower(segs[1]) == "game" then
        table.remove(segs, 1)
    end
    return segs
end

local function findExactChildren(parent, name)
    local matches = {}
    for _, ch in ipairs(parent:GetChildren()) do
        if ch.Name == name then
            table.insert(matches, ch)
        end
    end
    return matches
end

local function resolveTarget(rawPath, expectedHandle, expectedId)
    local segs = splitPath(rawPath)
    if #segs < 2 then
        return nil, nil, nil, "INVALID_STUDIO_PATH", "Studio script path must include a service and script name"
    end
    local okSvc, service = pcall(function() return game:GetService(segs[1]) end)
    if not okSvc or not service then
        service = game:FindFirstChild(segs[1])
    end
    if not service then
        return nil, nil, nil, "SERVICE_NOT_FOUND", "Service not found: " .. segs[1]
    end
    local parent = service
    for i = 2, #segs - 1 do
        local matches = findExactChildren(parent, segs[i])
        if #matches == 0 then
            return nil, parent, segs[#segs], "PARENT_NOT_FOUND", "Parent container not found: " .. segs[i]
        elseif #matches > 1 then
            return nil, parent, segs[#segs], "AMBIGUOUS_PARENT", "Multiple sibling containers share name: " .. segs[i]
        end
        parent = matches[1]
    end
    local leafName = segs[#segs]
    local leafMatches = findExactChildren(parent, leafName)
    if #leafMatches == 0 then
        return nil, parent, leafName, "NOT_FOUND", "Script not found at " .. tostring(rawPath)
    end
    if #leafMatches == 1 then
        local inst = leafMatches[1]
        if expectedHandle and expectedHandle ~= "" and instanceHandle(inst) ~= expectedHandle then
            return nil, parent, leafName, "INSTANCE_IDENTITY_MISMATCH", "Target instanceHandle does not match"
        end
        if expectedId and expectedId ~= "" and oid(inst) ~= expectedId then
            return nil, parent, leafName, "INSTANCE_IDENTITY_MISMATCH", "Target instanceId does not match"
        end
        return inst, parent, leafName, nil, nil
    end
    -- Multiple same-name siblings: require explicit handle or id match.
    local matched = {}
    for _, cand in ipairs(leafMatches) do
        local okH = (not expectedHandle or expectedHandle == "" or instanceHandle(cand) == expectedHandle)
        local okI = (not expectedId or expectedId == "" or oid(cand) == expectedId)
        if (expectedHandle and expectedHandle ~= "" or expectedId and expectedId ~= "") and okH and okI then
            table.insert(matched, cand)
        end
    end
    if #matched == 1 then
        return matched[1], parent, leafName, nil, nil
    end
    return nil, parent, leafName, "AMBIGUOUS_TARGET", "Multiple sibling instances share name: " .. leafName
end

local function describeScript(inst)
    local src = isScriptClass(inst.ClassName) and readSource(inst) or nil
    return {
        fullName = inst:GetFullName(),
        name = inst.Name,
        className = inst.ClassName,
        isScript = isScriptClass(inst.ClassName),
        instanceHandle = instanceHandle(inst),
        instanceId = oid(inst),
        source = src,
        isEditMode = isEdit,
        identity = identity,
    }
end

if q.op == "inspect" then
    local inst, _, _, errCode, errMsg = resolveTarget(q.studioPath, q.expectedHandle, q.expectedId)
    if not inst then
        return fail(errCode or "NOT_FOUND", errMsg or "Script not found", {
            studioPath = q.studioPath,
            identity = identity,
            isEditMode = isEdit,
        })
    end
    return reply({
        ok = true,
        exists = true,
        script = describeScript(inst),
        identity = identity,
        isEditMode = isEdit,
    })
end

if q.op == "sync" then
    local syncMode = tostring(q.syncMode or "")
    local inst, parent, leafName, errCode, errMsg = resolveTarget(q.studioPath, q.expectedHandle, q.expectedId)
    if syncMode == "create" then
        if inst or (parent and leafName and #findExactChildren(parent, leafName) > 0) then
            return fail("TARGET_EXISTS", "An object already exists at target path; refusing concurrent create overwrite", {
                studioPath = q.studioPath,
            })
        end
        if errCode ~= "NOT_FOUND" then
            return fail(errCode or "RESOLVE_FAILED", errMsg or "Failed to resolve parent for create")
        end
        if not q.createIfMissing then
            return fail("NOT_FOUND", "Script does not exist and createIfMissing is false")
        end
        local targetClass = q.className
        if not isScriptClass(targetClass) then
            return fail("INVALID_CLASS_NAME", "Creating a script requires className in Script/LocalScript/ModuleScript")
        end
        if not parent then
            return fail("PARENT_NOT_FOUND", "Parent container does not exist for new script")
        end
        local createdInst = Instance.new(targetClass)
        createdInst.Name = leafName
        createdInst.Parent = parent
        local okW, via = writeSource(createdInst, q.newSource, nil)
        if not okW then
            createdInst:Destroy()
            return fail("WRITE_FAILED", "Failed to write source on created script: " .. tostring(via))
        end
        local afterSource = readSource(createdInst)
        return reply({
            ok = true,
            created = true,
            writeMethod = via,
            beforeSource = "",
            afterSource = afterSource,
            script = describeScript(createdInst),
            identity = identity,
            isEditMode = isEdit,
        })
    end

    if syncMode == "update" and not inst then
        return fail(errCode or "NOT_FOUND", errMsg or "Target script no longer exists for update")
    end

    if inst then
        if not isScriptClass(inst.ClassName) then
            return fail("CLASS_MISMATCH", "Target is not a script (" .. inst.ClassName .. "); refusing overwrite", {
                actualClassName = inst.ClassName,
                expectedClassName = q.className,
                fullName = inst:GetFullName(),
                instanceHandle = instanceHandle(inst),
            })
        end
        if q.className and q.className ~= "" and inst.ClassName ~= q.className then
            return fail("CLASS_MISMATCH", "Target script class mismatch (" .. inst.ClassName .. " ~= " .. q.className .. "); refusing destroy/overwrite", {
                actualClassName = inst.ClassName,
                expectedClassName = q.className,
                fullName = inst:GetFullName(),
                instanceHandle = instanceHandle(inst),
            })
        end
        local currentSource = readSource(inst)
        if q.expectedSource ~= nil and currentSource ~= q.expectedSource then
            return fail("STUDIO_SOURCE_CONFLICT", "Studio script source changed since last inspect; refusing stale overwrite", {
                fullName = inst:GetFullName(),
                instanceHandle = instanceHandle(inst),
                currentSource = currentSource,
            })
        end
        local okW, via, observed = writeSource(inst, q.newSource, q.expectedSource)
        if not okW then
            if via == "STUDIO_SOURCE_CONFLICT" then
                return fail("STUDIO_SOURCE_CONFLICT", "Studio script source changed during atomic update; refusing overwrite", {
                    fullName = inst:GetFullName(),
                    instanceHandle = instanceHandle(inst),
                    currentSource = observed,
                })
            end
            return fail("WRITE_FAILED", "Failed to update script source: " .. tostring(via))
        end
        local afterSource = readSource(inst)
        return reply({
            ok = true,
            created = false,
            writeMethod = via,
            beforeSource = currentSource,
            afterSource = afterSource,
            script = describeScript(inst),
            identity = identity,
            isEditMode = isEdit,
        })
    end

    if errCode ~= "NOT_FOUND" then
        return fail(errCode or "RESOLVE_FAILED", errMsg or "Failed to resolve script target")
    end
    return fail("NOT_FOUND", "Script does not exist and syncMode was not create")
end

if q.op == "undo" then
    if q.removeCreated and (not q.expectedHandle or q.expectedHandle == "") and (not q.expectedId or q.expectedId == "") then
        return fail("MISSING_INSTANCE_IDENTITY", "Removing a created script requires verified expectedHandle or expectedId")
    end
    local inst, _, _, errCode, errMsg = resolveTarget(q.studioPath, q.expectedHandle, q.expectedId)
    if not inst then
        return fail(errCode or "NOT_FOUND", errMsg or "Target script missing for undo")
    end
    if not isScriptClass(inst.ClassName) then
        return fail("CLASS_MISMATCH", "Target is no longer a script; refusing undo")
    end
    local currentSource = readSource(inst)
    if q.expectedCurrentSource ~= nil and currentSource ~= q.expectedCurrentSource then
        return fail("UNDO_SOURCE_CONFLICT", "Studio script was modified after script.sync; refusing blind undo overwrite", {
            fullName = inst:GetFullName(),
            instanceHandle = instanceHandle(inst),
            currentSource = currentSource,
        })
    end
    if q.removeCreated then
        local childCount = #inst:GetChildren()
        if childCount > 0 then
            return fail("UNDO_CHILD_CONFLICT", "Created script now contains child instances; refusing destructive undo", {
                fullName = inst:GetFullName(),
                instanceHandle = instanceHandle(inst),
                childCount = childCount,
            })
        end
        local handleBefore = instanceHandle(inst)
        inst:Destroy()
        return reply({
            ok = true,
            removed = true,
            removedHandle = handleBefore,
            fullName = q.studioPath,
            identity = identity,
            isEditMode = isEdit,
        })
    end
    local okW, via, observed = writeSource(inst, q.restoreSource, q.expectedCurrentSource)
    if not okW then
        if via == "STUDIO_SOURCE_CONFLICT" then
            return fail("UNDO_SOURCE_CONFLICT", "Studio script changed during undo; refusing overwrite", {
                fullName = inst:GetFullName(),
                instanceHandle = instanceHandle(inst),
                currentSource = observed,
            })
        end
        return fail("UNDO_WRITE_FAILED", "Failed to restore script source: " .. tostring(via))
    end
    local afterSource = readSource(inst)
    return reply({
        ok = true,
        removed = false,
        writeMethod = via,
        afterSource = afterSource,
        script = describeScript(inst),
        identity = identity,
        isEditMode = isEdit,
    })
end

return fail("UNKNOWN_OP", "Unknown script operation: " .. tostring(q.op))
"""


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _parse_luau_reply(raw: str, request_id: str) -> dict[str, Any]:
    text = str(raw or "")
    match = re.findall(r"@@GAS_JSON@@(.*?)@@END_GAS_JSON@@", text, flags=re.S)
    if not match:
        return {
            "ok": False,
            "code": "INVALID_STUDIO_RESPONSE",
            "error": f"Studio did not return structured script JSON: {text[:240]}",
        }
    try:
        parsed = json.loads(match[-1])
    except (ValueError, TypeError) as exc:
        return {"ok": False, "code": "INVALID_STUDIO_RESPONSE", "error": f"Malformed Studio JSON: {exc}"}
    if not isinstance(parsed, dict) or parsed.get("request") != request_id:
        return {"ok": False, "code": "REQUEST_MISMATCH", "error": "Studio reply request ID mismatch"}
    return parsed


async def _run_script_luau(agent, ctx: dict[str, Any], payload: dict[str, Any], *, timeout: int = 25) -> dict[str, Any]:
    bridge = getattr(agent, "studio_bridge", None)
    studio_id = ctx.get("studioId")
    if bridge is None or not studio_id:
        return {
            "ok": False,
            "code": "STUDIO_UNAVAILABLE",
            "error": "Studio 未绑定或不可用。",
        }
    if payload.get("op") in ("sync", "undo"):
        locked, lock_reason = is_playtest_write_locked(agent, str(studio_id))
        if locked:
            return {
                "ok": False,
                "code": "STUDIO_STATE_UNCONFIRMED",
                "error": lock_reason,
            }
    # Check live Studio state first to catch Play/Run mode before sending Edit-only Luau.
    if hasattr(bridge, "get_studio_state"):
        try:
            state = await bridge.get_studio_state(studio_id=studio_id)
            if _is_playing_state(state):
                return {
                    "ok": False,
                    "code": "STUDIO_NOT_IN_EDIT_MODE",
                    "error": "Studio 当前处于试玩运行态（非 Edit 模式），禁止读写脚本。",
                }
        except Exception:
            # Fall through to Luau RunService:IsEdit() check which is authoritative in-engine.
            pass

    req_id = uid("script")
    body = dict(payload, request=req_id)
    if ctx.get("sceneIdentity") and "identity" not in body:
        body["identity"] = ctx["sceneIdentity"]
    script = (
        'local q = game:GetService("HttpService"):JSONDecode('
        + _luau_long_quote(json.dumps(body, ensure_ascii=False))
        + ")\n"
        + _SCRIPT_LUAU
    )
    raw = await bridge.execute_luau(script, studio_id=studio_id, timeout=timeout, datamodel_type="Edit")
    if isinstance(raw, dict):
        # Allow unit-test mock bridges to return structured dicts directly or raw strings.
        if "ok" in raw and raw.get("request") in (None, req_id):
            return raw
        raw = json.dumps(raw, ensure_ascii=False)
    return _parse_luau_reply(str(raw or ""), req_id)


def _resolve_local_file(root: Path, local_path: str) -> Path:
    norm = normalize_target(local_path)
    if not norm or "\0" in norm or norm.startswith("/") or ":" in norm:
        raise ValueError(f"非法本地脚本路径：{local_path}")
    parts = [p for p in norm.split("/") if p]
    if not parts or any(p == ".." for p in parts):
        raise ValueError(f"本地脚本路径超出工程根目录：{local_path}")
    root_resolved = root.resolve()
    candidate = (root_resolved / "/".join(parts)).resolve()
    if not candidate.is_relative_to(root_resolved):
        raise ValueError(f"本地脚本路径超出工程根目录：{local_path}")
    return candidate


def _compute_diff(before_source: str, after_source: str, label: str) -> dict[str, Any]:
    before_lines = before_source.splitlines(keepends=True)
    after_lines = after_source.splitlines(keepends=True)
    diff_lines = list(
        difflib.unified_diff(
            before_lines,
            after_lines,
            fromfile=f"studio:{label} (before)",
            tofile=f"target:{label} (after)",
            n=2,
        )
    )
    added = sum(1 for ln in diff_lines if ln.startswith("+") and not ln.startswith("+++"))
    removed = sum(1 for ln in diff_lines if ln.startswith("-") and not ln.startswith("---"))
    preview = "".join(diff_lines)
    if len(preview) > 4000:
        preview = preview[:4000] + "\n... (diff truncated)"
    return {
        "changed": before_source != after_source,
        "addedLines": added,
        "removedLines": removed,
        "diffPreview": preview,
    }


def _undo_store(agent) -> dict[str, dict[str, Any]]:
    store = getattr(agent, "_script_undo_tokens", None)
    if not isinstance(store, dict):
        store = {}
        agent._script_undo_tokens = store
    return store


def _script_ops_db_path(ctx: dict[str, Any]) -> Path | None:
    data_dir = ctx.get("dataDir")
    if not data_dir:
        return None
    p = Path(data_dir)
    p.mkdir(parents=True, exist_ok=True)
    return p / "script_operations.sqlite3"


def _ensure_script_ops_table(db: sqlite3.Connection) -> None:
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS script_ops (
            token TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            studio_id TEXT NOT NULL,
            status TEXT NOT NULL,
            record TEXT NOT NULL,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )
        """
    )


def _save_undo_record(agent, ctx: dict[str, Any], token: str, record: dict[str, Any]) -> None:
    _undo_store(agent)[token] = dict(record)
    db_path = _script_ops_db_path(ctx)
    if db_path is None:
        return
    now = time.time()
    with closing(sqlite3.connect(db_path)) as db:
        _ensure_script_ops_table(db)
        with db:
            db.execute(
                "INSERT OR REPLACE INTO script_ops(token, project_id, studio_id, status, record, created_at, updated_at) "
                "VALUES (?, ?, ?, 'verified', ?, ?, ?)",
                (
                    token,
                    str(record.get("projectId") or ""),
                    str(record.get("studioId") or ""),
                    json.dumps(record, ensure_ascii=False),
                    now,
                    now,
                ),
            )


def _load_undo_record(agent, ctx: dict[str, Any], token: str) -> dict[str, Any] | None:
    db_path = _script_ops_db_path(ctx)
    if db_path is not None and db_path.exists():
        with closing(sqlite3.connect(db_path)) as db:
            _ensure_script_ops_table(db)
            row = db.execute("SELECT status, record FROM script_ops WHERE token=?", (token,)).fetchone()
            if row is not None:
                status, raw_rec = row[0], row[1]
                if status != "verified":
                    return None
                try:
                    rec = json.loads(raw_rec)
                    return rec if isinstance(rec, dict) else None
                except (TypeError, ValueError):
                    return None
    mem = _undo_store(agent).get(token)
    return dict(mem) if isinstance(mem, dict) else None


def _mark_undo_status(agent, ctx: dict[str, Any], token: str, status: str) -> None:
    _undo_store(agent).pop(token, None)
    db_path = _script_ops_db_path(ctx)
    if db_path is None or not db_path.exists():
        return
    with closing(sqlite3.connect(db_path)) as db:
        _ensure_script_ops_table(db)
        with db:
            db.execute(
                "UPDATE script_ops SET status=?, updated_at=? WHERE token=?",
                (status, time.time(), token),
            )


async def _do_check(agent, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    root = ctx.get("root")
    if not root:
        return {
            "ok": False,
            "verified": False,
            "mutated": False,
            "code": "PROJECT_ROOT_MISSING",
            "summary": "当前未绑定本地工程目录，无法执行脚本静态检查。",
            "data": {},
        }
    root_path = Path(root).resolve()
    all_files = bool(args.get("allFiles", False))
    raw_paths = args.get("paths")
    changed_files: list[str] | None = None
    if isinstance(raw_paths, list) and raw_paths:
        changed_files = []
        for item in raw_paths:
            if isinstance(item, str) and item.strip():
                resolved = _resolve_local_file(root_path, item)
                changed_files.append(str(resolved.relative_to(root_path)).replace("\\", "/"))
    elif isinstance(args.get("path"), str) and args["path"].strip():
        resolved = _resolve_local_file(root_path, args["path"])
        changed_files = [str(resolved.relative_to(root_path)).replace("\\", "/")]

    report = await check_luau_scripts(
        root_path,
        all_files=all_files or not changed_files,
        changed_files=changed_files,
    )
    errors = list(report.get("errors") or [])
    warnings = list(report.get("warnings") or [])
    tools_used = list(report.get("toolsUsed") or [])
    missing_tools = list(report.get("missingTools") or [])
    passed = bool(report.get("passed", False))
    checked_count = int(report.get("checkedCount") or 0)
    data = {
        "passed": passed,
        "checkedCount": checked_count,
        "errorCount": len(errors),
        "warningCount": len(warnings),
        "errors": errors,
        "warnings": warnings,
        "toolsUsed": tools_used,
        "availableTools": list(report.get("availableTools") or []),
        "missingTools": missing_tools,
        "summary": report.get("summary") or "",
    }
    if not tools_used and checked_count > 0:
        summary = (
            f"检测到 {checked_count} 个 Luau 脚本，但本机未安装静态分析工具"
            f"（缺少：{', '.join(missing_tools) or 'selene/luau-lsp'}），静态检查未覆盖。"
        )
    elif passed:
        summary = f"Luau 静态检查通过：共检查 {checked_count} 个脚本，0 错误，{len(warnings)} 警告。"
    else:
        summary = f"Luau 静态检查发现 {len(errors)} 个错误、{len(warnings)} 个警告（共检查 {checked_count} 个脚本）。"
    return {
        "ok": True,
        "verified": True,
        "mutated": False,
        "data": data,
        "summary": summary,
    }


async def _do_inspect(agent, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    studio_path = str(args.get("studioPath") or args.get("path") or "").strip()
    if not studio_path:
        return {
            "ok": False,
            "verified": False,
            "mutated": False,
            "code": "MISSING_STUDIO_PATH",
            "summary": "script.inspect 需要指定 studioPath（例如 ServerScriptService.Main）。",
            "data": {},
        }
    expected_handle = str(args.get("instanceHandle") or "").strip()
    expected_id = str(args.get("instanceId") or "").strip()
    max_chars = max(500, min(60000, int(args.get("maxChars") or 20000)))

    reply = await _run_script_luau(
        agent,
        ctx,
        {
            "op": "inspect",
            "studioPath": studio_path,
            "expectedHandle": expected_handle,
            "expectedId": expected_id,
        },
    )
    if not reply.get("ok"):
        code = str(reply.get("code") or "INSPECT_FAILED")
        err = str(reply.get("error") or "读取 Studio 脚本失败")
        return {
            "ok": False,
            "verified": False,
            "mutated": False,
            "code": code,
            "error": err,
            "data": {"studioPath": studio_path, "code": code, "error": err},
            "summary": f"读取脚本 {studio_path} 失败（{code}）：{err}",
        }

    sc = reply.get("script") or {}
    source = str(sc.get("source") or "") if sc.get("isScript") else None
    source_hash = _sha256_text(source) if isinstance(source, str) else ""
    truncated = isinstance(source, str) and len(source) > max_chars
    shown_source = source[:max_chars] if isinstance(source, str) else None

    if sc.get("isScript"):
        cache = ctx.setdefault("inspectedScripts", {})
        entry = {
            "studioId": ctx.get("studioId"),
            "studioPath": sc.get("fullName") or studio_path,
            "className": sc.get("className"),
            "instanceHandle": sc.get("instanceHandle") or "",
            "instanceId": sc.get("instanceId") or "",
            "source": source,
            "sourceHash": source_hash,
        }
        cache[studio_path] = entry
        if sc.get("fullName"):
            cache[sc["fullName"]] = entry
        if sc.get("instanceHandle"):
            cache[sc["instanceHandle"]] = entry

    data = {
        "studioId": ctx.get("studioId"),
        "studioPath": sc.get("fullName") or studio_path,
        "name": sc.get("name") or "",
        "className": sc.get("className") or "",
        "isScript": bool(sc.get("isScript")),
        "instanceHandle": sc.get("instanceHandle") or "",
        "instanceId": sc.get("instanceId") or "",
        "source": shown_source,
        "sourceHash": source_hash,
        "sourceVersion": source_hash,
        "lineCount": len(source.splitlines()) if isinstance(source, str) else 0,
        "byteCount": len(source.encode("utf-8")) if isinstance(source, str) else 0,
        "sourceLength": len(source) if isinstance(source, str) else 0,
        "truncated": truncated,
        "isEditMode": bool(reply.get("isEditMode", True)),
    }
    if not sc.get("isScript"):
        summary = f"对象 {data['studioPath']} 类型为 {data['className']}（非脚本对象）。"
    else:
        summary = (
            f"已读取 Studio 脚本 {data['studioPath']}（{data['className']}，"
            f"{data['lineCount']} 行，hash={source_hash[:12]}）。"
        )
    return {
        "ok": True,
        "verified": True,
        "mutated": False,
        "target": data["studioPath"],
        "data": data,
        "summary": summary,
    }


async def _do_sync(agent, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    studio_path = str(args.get("studioPath") or args.get("path") or "").strip()
    if not studio_path:
        return {
            "ok": False,
            "verified": False,
            "mutated": False,
            "code": "MISSING_STUDIO_PATH",
            "summary": "script.sync 需要指定 studioPath。",
            "data": {},
        }

    req_class = str(args.get("className") or "").strip()
    if req_class and req_class not in VALID_SCRIPT_CLASSES:
        return {
            "ok": False,
            "verified": False,
            "mutated": False,
            "code": "INVALID_CLASS_NAME",
            "summary": f"不支持的脚本类型：{req_class}（仅支持 Script / LocalScript / ModuleScript）。",
            "data": {},
        }

    local_path = str(args.get("localPath") or "").strip()
    expected_local_ver = str(args.get("expectedLocalVersion") or "").strip()
    has_source_arg = "source" in args and args.get("source") is not None
    has_patch_arg = ("oldText" in args and args.get("oldText") is not None) or (
        "newText" in args and args.get("newText") is not None
    )
    target_source: str | None = None
    patch_old: str | None = None
    patch_new: str | None = None
    local_version = ""

    if has_patch_arg and (local_path or has_source_arg):
        return {
            "ok": False,
            "verified": False,
            "mutated": False,
            "code": "INVALID_PATCH_ARGS",
            "summary": "oldText/newText 局部编辑不能与 localPath 或 source 同时使用。",
            "data": {},
        }

    if local_path:
        root = ctx.get("root")
        if not root:
            return {
                "ok": False,
                "verified": False,
                "mutated": False,
                "code": "PROJECT_ROOT_MISSING",
                "summary": "未绑定本地工程目录，无法读取 localPath。",
                "data": {},
            }
        try:
            fp = _resolve_local_file(Path(root), local_path)
        except ValueError as exc:
            return {
                "ok": False,
                "verified": False,
                "mutated": False,
                "code": "PATH_ESCAPE",
                "summary": str(exc),
                "data": {},
            }
        if not fp.is_file():
            return {
                "ok": False,
                "verified": False,
                "mutated": False,
                "code": "LOCAL_FILE_NOT_FOUND",
                "summary": f"本地脚本文件不存在：{local_path}",
                "data": {},
            }
        try:
            target_source = fp.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            return {
                "ok": False,
                "verified": False,
                "mutated": False,
                "code": "INVALID_ENCODING",
                "summary": f"本地脚本 {local_path} 不是有效的 UTF-8 编码：{exc}",
                "data": {"localPath": local_path},
            }
        local_version = _sha256_text(target_source)
        if expected_local_ver and expected_local_ver != local_version:
            return {
                "ok": False,
                "verified": False,
                "mutated": False,
                "code": "LOCAL_FILE_VERSION_CONFLICT",
                "summary": (
                    f"本地脚本 {local_path} 已在同步前被修改（期望版本 {expected_local_ver[:12]}，"
                    f"当前版本 {local_version[:12]}），已拒绝写入 Studio。"
                ),
                "data": {
                    "localPath": local_path,
                    "expectedLocalVersion": expected_local_ver,
                    "actualLocalVersion": local_version,
                },
            }
    elif has_patch_arg:
        raw_old = args.get("oldText")
        raw_new = args.get("newText")
        if not isinstance(raw_old, str) or not isinstance(raw_new, str) or not raw_old or raw_old == raw_new:
            return {
                "ok": False,
                "verified": False,
                "mutated": False,
                "code": "INVALID_PATCH_ARGS",
                "summary": "局部编辑要求同时提供非空字符串 oldText 与不同的字符串 newText。",
                "data": {},
            }
        patch_old = raw_old
        patch_new = raw_new
    elif isinstance(args.get("source"), str):
        target_source = args["source"]
    else:
        return {
            "ok": False,
            "verified": False,
            "mutated": False,
            "code": "MISSING_SOURCE",
            "summary": "script.sync 需要提供 localPath、source 或 oldText/newText。",
            "data": {},
        }

    target_hash = _sha256_text(target_source) if target_source is not None else ""
    expected_handle = str(args.get("expectedInstanceHandle") or "").strip()
    expected_id = str(args.get("expectedInstanceId") or "").strip()
    expected_studio_hash = str(args.get("expectedStudioSourceHash") or "").strip()
    create_if_missing = bool(args.get("createIfMissing", False))
    dry_run = bool(args.get("dryRun", False))

    # Step 1: Pre-write live Studio inspect (Edit mode + identity + class + source hash + diff).
    pre = await _run_script_luau(
        agent,
        ctx,
        {
            "op": "inspect",
            "studioPath": studio_path,
            "expectedHandle": expected_handle,
            "expectedId": expected_id,
        },
    )

    exists = False
    before_source = ""
    before_hash = ""
    resolved_handle = expected_handle
    resolved_id = expected_id
    resolved_class = req_class
    full_name = studio_path

    if pre.get("ok"):
        exists = True
        sc = pre.get("script") or {}
        full_name = str(sc.get("fullName") or studio_path)
        actual_class = str(sc.get("className") or "")
        if not sc.get("isScript"):
            return {
                "ok": False,
                "verified": False,
                "mutated": False,
                "code": "CLASS_MISMATCH",
                "target": full_name,
                "summary": f"Studio 目标 {full_name} 是 {actual_class}（非脚本对象），已拒绝覆盖或销毁。",
                "data": {
                    "studioPath": full_name,
                    "actualClassName": actual_class,
                    "expectedClassName": req_class,
                },
            }
        if req_class and actual_class != req_class:
            return {
                "ok": False,
                "verified": False,
                "mutated": False,
                "code": "CLASS_MISMATCH",
                "target": full_name,
                "summary": (
                    f"Studio 目标 {full_name} 类型为 {actual_class}，与目标类型 {req_class} 不一致，"
                    "已拒绝销毁或覆盖。"
                ),
                "data": {
                    "studioPath": full_name,
                    "actualClassName": actual_class,
                    "expectedClassName": req_class,
                },
            }
        # Require explicit prior inspect identity & source hash for updates to existing scripts.
        if not expected_handle and not expected_id:
            return {
                "ok": False,
                "verified": False,
                "mutated": False,
                "code": "MISSING_INSTANCE_IDENTITY",
                "target": full_name,
                "summary": (
                    f"更新已有 Studio 脚本 {full_name} 必须先通过 script.inspect 获取 "
                    "expectedInstanceHandle 或 expectedInstanceId，已拒绝盲写。"
                ),
                "data": {"studioPath": full_name},
            }
        if not expected_studio_hash:
            return {
                "ok": False,
                "verified": False,
                "mutated": False,
                "code": "MISSING_STUDIO_SOURCE_HASH",
                "target": full_name,
                "summary": (
                    f"更新已有 Studio 脚本 {full_name} 必须提供 expectedStudioSourceHash "
                    "以防止覆盖手动编辑，已拒绝盲写。"
                ),
                "data": {"studioPath": full_name},
            }
        before_source = str(sc.get("source") or "")
        before_hash = _sha256_text(before_source)
        if before_hash != expected_studio_hash:
            return {
                "ok": False,
                "verified": False,
                "mutated": False,
                "code": "STUDIO_SOURCE_CONFLICT",
                "target": full_name,
                "summary": (
                    f"Studio 脚本 {full_name} 内容已变化（期望 hash={expected_studio_hash[:12]}，"
                    f"当前 hash={before_hash[:12]}），疑似已被手动编辑，已拒绝覆盖。"
                ),
                "data": {
                    "studioPath": full_name,
                    "expectedStudioSourceHash": expected_studio_hash,
                    "actualStudioSourceHash": before_hash,
                },
            }
        resolved_handle = str(sc.get("instanceHandle") or expected_handle)
        resolved_id = str(sc.get("instanceId") or expected_id)
        resolved_class = actual_class
        if patch_old is not None and patch_new is not None:
            first_idx = before_source.find(patch_old)
            if first_idx < 0:
                return {
                    "ok": False,
                    "verified": False,
                    "mutated": False,
                    "code": "PATCH_TARGET_NOT_FOUND",
                    "target": full_name,
                    "summary": f"在 Studio 脚本 {full_name} 中未找到指定的 oldText 片段，已拒绝写入。",
                    "data": {"studioPath": full_name},
                }
            last_idx = before_source.rfind(patch_old)
            if first_idx != last_idx:
                return {
                    "ok": False,
                    "verified": False,
                    "mutated": False,
                    "code": "PATCH_TARGET_AMBIGUOUS",
                    "target": full_name,
                    "summary": (
                        f"oldText 在 Studio 脚本 {full_name} 中匹配到多处（非唯一），"
                        "请补充更多上下文以确保唯一匹配后重试。"
                    ),
                    "data": {"studioPath": full_name},
                }
            target_source = before_source[:first_idx] + patch_new + before_source[first_idx + len(patch_old) :]
            target_hash = _sha256_text(target_source)
    else:
        pre_code = str(pre.get("code") or "INSPECT_FAILED")
        if pre_code != "NOT_FOUND":
            err = str(pre.get("error") or "同步前校验失败")
            return {
                "ok": False,
                "verified": False,
                "mutated": False,
                "code": pre_code,
                "target": studio_path,
                "summary": f"同步前校验失败（{pre_code}）：{err}",
                "data": {"studioPath": studio_path, "code": pre_code, "error": err},
            }
        if patch_old is not None:
            return {
                "ok": False,
                "verified": False,
                "mutated": False,
                "code": "NOT_FOUND",
                "target": studio_path,
                "summary": f"Studio 脚本 {studio_path} 不存在，无法执行 oldText/newText 局部编辑。",
                "data": {"studioPath": studio_path},
            }
        if not create_if_missing:
            return {
                "ok": False,
                "verified": False,
                "mutated": False,
                "code": "NOT_FOUND",
                "target": studio_path,
                "summary": f"Studio 脚本 {studio_path} 不存在，且未开启 createIfMissing。",
                "data": {"studioPath": studio_path},
            }
        if not req_class:
            return {
                "ok": False,
                "verified": False,
                "mutated": False,
                "code": "INVALID_CLASS_NAME",
                "target": studio_path,
                "summary": "新建 Studio 脚本时必须明确指定 className（Script / LocalScript / ModuleScript）。",
                "data": {"studioPath": studio_path},
            }

    diff_info = _compute_diff(before_source, target_source, full_name)
    if dry_run:
        return {
            "ok": True,
            "verified": True,
            "mutated": False,
            "target": full_name,
            "data": {
                "dryRun": True,
                "studioPath": full_name,
                "exists": exists,
                "className": resolved_class,
                "beforeSourceHash": before_hash,
                "targetSourceHash": target_hash,
                **diff_info,
            },
            "summary": (
                f"已生成脚本 {full_name} 的同步预览（+{diff_info['addedLines']} / -{diff_info['removedLines']} 行，未写入）。"
            ),
        }

    if exists and before_hash == target_hash:
        return {
            "ok": True,
            "verified": True,
            "mutated": False,
            "target": full_name,
            "data": {
                "studioPath": full_name,
                "noChange": True,
                "instanceHandle": resolved_handle,
                "instanceId": resolved_id,
                "className": resolved_class,
                "sourceHash": target_hash,
                **diff_info,
            },
            "summary": f"Studio 脚本 {full_name} 内容与目标一致，无需写入。",
        }

    # Step 2: Re-check commit boundary right before mutating Studio.
    boundary_cb = ctx.get("_checkCommitBoundary")
    if callable(boundary_cb):
        abort = boundary_cb()
        if abort is not None:
            return abort

    # Step 3: Atomic Luau write with explicit create/update mode + CAS on expectedSource + readback.
    write_payload: dict[str, Any] = {
        "op": "sync",
        "syncMode": "update" if exists else "create",
        "studioPath": studio_path,
        "className": resolved_class,
        "newSource": target_source,
        "createIfMissing": (not exists) and create_if_missing,
    }
    if exists:
        write_payload["expectedHandle"] = resolved_handle
        write_payload["expectedId"] = resolved_id
        write_payload["expectedSource"] = before_source

    if ctx.get("_recordWriteProof"):
        ctx["_recordWriteProof"]({"before":before_hash, "after":target_hash,
                                  "handle":resolved_handle if exists else None, "create":not exists})
    res = await _run_script_luau(agent, ctx, write_payload)
    if not res.get("ok"):
        code = str(res.get("code") or "SYNC_FAILED")
        if code in ("INVALID_STUDIO_RESPONSE", "REQUEST_MISMATCH", "SYNC_FAILED"):
            return dict(ok=False,verified=False,mutated=False,status="unknown",code=code,
                        target=full_name,summary="未收到有效同步回执，请先用 script.inspect 核对实机状态。")
        err = str(res.get("error") or "同步脚本失败")
        return {
            "ok": False,
            "verified": False,
            "mutated": False,
            "code": code,
            "target": full_name,
            "summary": f"同步脚本 {full_name} 失败（{code}）：{err}",
            "data": {"studioPath": full_name, "code": code, "error": err},
        }

    # Step 4: Verify post-write readback hash byte-for-byte.
    after_source = str(res.get("afterSource") or "")
    after_hash = _sha256_text(after_source)
    sc_after = res.get("script") or {}
    final_path = str(sc_after.get("fullName") or full_name)
    final_handle = str(sc_after.get("instanceHandle") or resolved_handle)
    final_id = str(sc_after.get("instanceId") or resolved_id)
    final_class = str(sc_after.get("className") or resolved_class)
    created = bool(res.get("created", False))

    if after_hash != target_hash:
        return {
            "ok": False,
            "verified": False,
            "mutated": True,
            "status": "unknown",
            "code": "READBACK_MISMATCH",
            "target": final_path,
            "summary": (
                f"脚本 {final_path} 写入后回读校验不一致（期望 {target_hash[:12]}，"
                f"回读 {after_hash[:12]}），状态未确认。"
            ),
            "data": {
                "studioPath": final_path,
                "expectedHash": target_hash,
                "readbackHash": after_hash,
            },
        }

    # Step 5: Persist undo token (server-issued string token bound to projectId + studioId + sceneIdentity).
    undo_token = uid("script_undo")
    undo_record = {
        "token": undo_token,
        "projectId": ctx.get("projectId"),
        "studioId": ctx.get("studioId"),
        "sceneIdentity": ctx.get("sceneIdentity"),
        "studioTarget": ctx.get("studioTarget"),
        "studioPath": final_path,
        "instanceHandle": final_handle,
        "instanceId": final_id,
        "className": final_class,
        "created": created,
        "beforeSource": before_source,
        "beforeSourceHash": before_hash,
        "afterSource": after_source,
        "afterSourceHash": after_hash,
        "localPath": local_path,
        "localVersion": local_version,
    }
    _save_undo_record(agent, ctx, undo_token, undo_record)

    # Update inspectedScripts cache so chained edits see the new verified state.
    cache = ctx.setdefault("inspectedScripts", {})
    cache_entry = {
        "studioId": ctx.get("studioId"),
        "studioPath": final_path,
        "className": final_class,
        "instanceHandle": final_handle,
        "instanceId": final_id,
        "source": after_source,
        "sourceHash": after_hash,
    }
    cache[final_path] = cache_entry
    if final_handle:
        cache[final_handle] = cache_entry

    return {
        "ok": True,
        "verified": True,
        "mutated": True,
        "target": final_path,
        "undoToken": undo_token,
        "version": after_hash,
        "data": {
            "studioId": ctx.get("studioId"),
            "studioPath": final_path,
            "className": final_class,
            "instanceHandle": final_handle,
            "instanceId": final_id,
            "created": created,
            "writeMethod": res.get("writeMethod") or "",
            "beforeSourceHash": before_hash,
            "afterSourceHash": after_hash,
            "localPath": local_path or None,
            "localVersion": local_version or None,
            "undoToken": undo_token,
            **diff_info,
        },
        "summary": (
            f"已{'创建并' if created else ''}同步脚本 {final_path}（{final_class}，"
            f"+{diff_info['addedLines']} / -{diff_info['removedLines']} 行），回读校验一致。"
        ),
    }


async def _do_undo(agent, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    token_arg = args.get("undoToken")
    if not isinstance(token_arg, str) or not token_arg.strip():
        return {
            "ok": False,
            "verified": False,
            "mutated": False,
            "code": "INVALID_UNDO_TOKEN",
            "summary": "脚本撤销仅接受服务端签发的字符串 undoToken，已拒绝非法凭据。",
            "data": {},
        }
    token_key = token_arg.strip()
    record = _load_undo_record(agent, ctx, token_key)
    if not isinstance(record, dict):
        return {
            "ok": False,
            "verified": False,
            "mutated": False,
            "code": "INVALID_UNDO_TOKEN",
            "summary": "未找到对应的脚本撤销记录或凭据已失效。",
            "data": {},
        }

    if record.get("projectId") and ctx.get("projectId") and record["projectId"] != ctx["projectId"]:
        return {
            "ok": False,
            "verified": False,
            "mutated": False,
            "code": "PROJECT_IDENTITY_CHANGED",
            "summary": "当前工程与原脚本同步工程不一致，已拒绝撤销。",
            "data": {},
        }
    if record.get("studioId") and ctx.get("studioId") and record["studioId"] != ctx["studioId"]:
        return {
            "ok": False,
            "verified": False,
            "mutated": False,
            "code": "STUDIO_IDENTITY_CHANGED",
            "summary": "当前 Studio 实例与原脚本同步实例不一致，已拒绝撤销。",
            "data": {},
        }
    if record.get("sceneIdentity") and ctx.get("sceneIdentity") and record["sceneIdentity"] != ctx["sceneIdentity"]:
        return {
            "ok": False,
            "verified": False,
            "mutated": False,
            "code": "STUDIO_IDENTITY_CHANGED",
            "summary": "当前 Studio 场景身份与原脚本同步时不一致，已拒绝撤销。",
            "data": {},
        }

    studio_path = str(record.get("studioPath") or "")
    created = bool(record.get("created", False))
    expected_handle = str(record.get("instanceHandle") or "")
    expected_id = str(record.get("instanceId") or "")
    if created and not expected_handle and not expected_id:
        return {
            "ok": False,
            "verified": False,
            "mutated": False,
            "code": "MISSING_INSTANCE_IDENTITY",
            "target": studio_path,
            "summary": "撤回新建脚本缺少可验证的实例句柄，已拒绝删除。",
            "data": {"studioPath": studio_path},
        }
    undo_payload: dict[str, Any] = {
        "op": "undo",
        "studioPath": studio_path,
        "expectedHandle": str(record.get("instanceHandle") or ""),
        "expectedId": str(record.get("instanceId") or ""),
        "expectedCurrentSource": str(record.get("afterSource") or ""),
        "restoreSource": str(record.get("beforeSource") or ""),
        "removeCreated": created,
    }
    if record.get("sceneIdentity"):
        undo_payload["identity"] = record["sceneIdentity"]
    res = await _run_script_luau(agent, ctx, undo_payload)
    if not res.get("ok"):
        code = str(res.get("code") or "UNDO_FAILED")
        err = str(res.get("error") or "脚本撤销失败")
        return {
            "ok": False,
            "verified": False,
            "mutated": False,
            "code": code,
            "target": studio_path,
            "summary": f"脚本 {studio_path} 撤销失败（{code}）：{err}",
            "data": {"studioPath": studio_path, "code": code, "error": err},
        }

    if created:
        if token_key:
            _mark_undo_status(agent, ctx, token_key, "undone")
        return {
            "ok": True,
            "verified": True,
            "mutated": True,
            "target": studio_path,
            "data": {"studioPath": studio_path, "removed": True},
            "summary": f"已撤回新建的 Studio 脚本 {studio_path}。",
        }

    after_source = str(res.get("afterSource") or "")
    after_hash = _sha256_text(after_source)
    expected_before_hash = str(record.get("beforeSourceHash") or "")
    if expected_before_hash and after_hash != expected_before_hash:
        return {
            "ok": False,
            "verified": False,
            "mutated": True,
            "status": "unknown",
            "code": "UNDO_READBACK_MISMATCH",
            "target": studio_path,
            "summary": f"脚本 {studio_path} 撤销后回读与原内容不一致，状态未确认。",
            "data": {
                "studioPath": studio_path,
                "expectedBeforeHash": expected_before_hash,
                "actualHash": after_hash,
            },
        }

    if token_key:
        _mark_undo_status(agent, ctx, token_key, "undone")
    return {
        "ok": True,
        "verified": True,
        "mutated": True,
        "target": studio_path,
        "data": {
            "studioPath": studio_path,
            "restoredSourceHash": after_hash,
            "instanceHandle": record.get("instanceHandle") or "",
        },
        "summary": f"已撤回脚本 {studio_path} 的同步修改并回读确认恢复原内容。",
    }


async def invoke(agent, name: str, args: dict[str, Any] | None, ctx: dict[str, Any]) -> dict[str, Any]:
    raw_args = args if isinstance(args, dict) else {}
    if name == "script.check":
        return await _do_check(agent, raw_args, ctx)
    if name == "script.inspect":
        return await _do_inspect(agent, raw_args, ctx)
    if name == "script.sync":
        return await _do_sync(agent, raw_args, ctx)
    if name == "script.undo":
        return await _do_undo(agent, raw_args, ctx)
    return {
        "ok": False,
        "verified": False,
        "mutated": False,
        "code": "UNKNOWN_TOOL",
        "summary": f"未知脚本工具：{name}",
        "data": {},
    }
