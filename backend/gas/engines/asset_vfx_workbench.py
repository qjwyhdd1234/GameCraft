"""Batch 4: Modeling Workbench & Layered VFX Editor."""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import math
import os
import re
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Union

try:
    import fcntl as _fcntl
except ImportError:
    _fcntl = None

try:
    import msvcrt as _msvcrt
except ImportError:
    _msvcrt = None

logger = logging.getLogger(__name__)
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_PATH_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: Dict[str, threading.RLock] = {}
_THREAD_FILE_LOCK_DEPTH = threading.local()


def _norm_lock_key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _get_path_lock(path: Path) -> threading.RLock:
    key = _norm_lock_key(path)
    with _PATH_LOCKS_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _PATH_LOCKS[key] = lock
        return lock


@contextmanager
def _cross_instance_lock(path: Path, timeout_sec: float = 10.0) -> Iterator[None]:
    """Serialize mutations across separate manager instances and processes (re-entrant per thread)."""
    key = _norm_lock_key(path)
    tlock = _get_path_lock(path)
    depths: Dict[str, int] = getattr(_THREAD_FILE_LOCK_DEPTH, "depths", None)
    if depths is None:
        depths = {}
        _THREAD_FILE_LOCK_DEPTH.depths = depths
    with tlock:
        depth = depths.get(key, 0)
        if depth > 0:
            depths[key] = depth + 1
            try:
                yield
            finally:
                depths[key] = depth
            return
        lock_path = path.with_name(f"{path.name}.lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fh = None
        locked = False
        deadline = time.monotonic() + max(0.5, float(timeout_sec))
        try:
            fh = open(lock_path, "a+b")
            if fh.tell() == 0:
                fh.write(b"\0")
                fh.flush()
            while True:
                try:
                    if _msvcrt is not None:
                        fh.seek(0)
                        _msvcrt.locking(fh.fileno(), _msvcrt.LK_NBLCK, 1)
                        locked = True
                        break
                    if _fcntl is not None:
                        _fcntl.flock(fh.fileno(), _fcntl.LOCK_EX | _fcntl.LOCK_NB)
                        locked = True
                        break
                    locked = False
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"workbench_lock_timeout:{path.name}")
                    time.sleep(0.01)
            depths[key] = 1
            yield
        finally:
            depths.pop(key, None)
            if fh is not None:
                if locked:
                    try:
                        if _msvcrt is not None:
                            fh.seek(0)
                            _msvcrt.locking(fh.fileno(), _msvcrt.LK_UNLCK, 1)
                        elif _fcntl is not None:
                            _fcntl.flock(fh.fileno(), _fcntl.LOCK_UN)
                    except OSError:
                        pass
                try:
                    fh.close()
                except OSError:
                    pass


def _is_finite_number(val: Any) -> bool:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return False
    return math.isfinite(float(val))


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _load_json_or_backup(path: Path, default: Dict[str, Any]) -> Dict[str, Any]:
    if not path.exists():
        return copy.deepcopy(default)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
        raise ValueError(f"Expected JSON object in {path.name}, got {type(data).__name__}")
    except Exception as exc:
        ts = int(time.time())
        backup = path.with_name(f"{path.name}.corrupt.{ts}")
        if backup.exists():
            backup = path.with_name(f"{path.name}.corrupt.{ts}.{uuid.uuid4().hex[:6]}")
        try:
            os.replace(path, backup)
            logger.warning("Corrupt JSON in %s backed up to %s: %s", path, backup, exc)
        except OSError as move_exc:
            logger.warning("Corrupt JSON in %s (backup failed: %s): %s", path, move_exc, exc)
        return copy.deepcopy(default)


def _validate_finite_vfx_value(val: Any, field_name: str) -> Optional[str]:
    if isinstance(val, bool):
        return None
    if isinstance(val, float) and not math.isfinite(val):
        return f"non_finite_numeric_value:{field_name}"
    if isinstance(val, dict):
        for k, v in val.items():
            err = _validate_finite_vfx_value(v, f"{field_name}.{k}" if field_name else str(k))
            if err:
                return err
    elif isinstance(val, (list, tuple)):
        for i, v in enumerate(val):
            err = _validate_finite_vfx_value(v, f"{field_name}[{i}]")
            if err:
                return err
    return None

def _extract_bridge_json(raw: Any) -> Optional[Dict[str, Any]]:
    if isinstance(raw, dict):
        if "ok" in raw and (
            "replaced" in raw
            or "mountedLayers" in raw
            or "error" in raw
            or "parts" in raw
            or "after" in raw
            or "pivotPreserved" in raw
            or "removed" in raw
            or "updatedParts" in raw
            or "updatedCount" in raw
            or "states" in raw
        ) and "output" not in raw:
            return raw
        text = str(raw.get("output") or raw.get("stdout") or "")
    else:
        text = str(raw or "")
    if "@@GAS_JSON@@" in text and "@@END_GAS_JSON@@" in text:
        start = text.rfind("@@GAS_JSON@@") + len("@@GAS_JSON@@")
        end = text.find("@@END_GAS_JSON@@", start)
        if end != -1:
            try:
                parsed = json.loads(text[start:end].strip())
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                pass
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                parsed = json.loads(line)
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                continue
    return None

VALID_ORIGIN_ANCHORS = ("bottom_center", "center", "pivot_custom")
VALID_COLLISION_MODES = ("box", "hull", "none")
VALID_REPLACE_SCOPES = ("instance_only", "selected_references")
VALID_VFX_LAYER_TYPES = ("particle", "light", "trail", "shockwave")

STUDIO_PLACEMENT_MAX_PARTS = 96
STUDIO_WORKBENCH_WRITEBACK_WARN_PARTS = 64
STUDIO_PLACEMENT_SUPPORTED_SHAPES = frozenset({
    "block",
    "box",
    "cube",
    "ball",
    "sphere",
    "cylinder",
    "wedge",
    "cornerwedge",
})
_EMBEDDED_SCRIPT_KEYS = frozenset({
    "script",
    "scripts",
    "code",
    "luau",
    "lua",
    "python",
    "command",
    "commands",
    "hook",
    "hooks",
    "onimport",
    "onload",
    "exec",
    "eval",
    "shell",
})


def compute_studio_placement_preflight(parts: Any) -> Dict[str, Any]:
    """Compute Studio direct-placement preflight without mutating, truncating, or substituting parts."""
    if not isinstance(parts, list):
        return {
            "compatible": False,
            "maxParts": STUDIO_PLACEMENT_MAX_PARTS,
            "partCount": 0,
            "exceedsPartLimit": False,
            "unsupportedShapes": [],
            "warnings": ["invalid_parts_container"],
            "reason": "草稿部件列表无效，无法直接入场 Studio；原草稿已保留。",
        }
    part_count = len(parts)
    exceeds_limit = part_count > STUDIO_PLACEMENT_MAX_PARTS
    unsupported_shapes: List[str] = []
    unsupported_parts: List[str] = []
    invalid_entries = 0
    seen_names: set[str] = set()
    dup_names: set[str] = set()
    warnings: List[str] = []
    reasons: List[str] = []

    if part_count == 0:
        warnings.append("no_parts")
        reasons.append("草稿不包含可入场部件")

    for idx, part in enumerate(parts):
        if not isinstance(part, dict):
            invalid_entries += 1
            continue
        pname = str(part.get("name") or f"Part_{idx + 1}").strip()
        if pname:
            if pname in seen_names:
                dup_names.add(pname)
            seen_names.add(pname)
        shape_key = str(part.get("shape") or "block").strip().lower()
        if shape_key not in STUDIO_PLACEMENT_SUPPORTED_SHAPES:
            if shape_key not in unsupported_shapes:
                unsupported_shapes.append(shape_key)
            unsupported_parts.append(f"{pname}({shape_key})")

    unsupported_shapes.sort()
    if invalid_entries:
        warnings.append(f"invalid_part_entries:{invalid_entries}")
        reasons.append(f"存在 {invalid_entries} 个无效部件条目")
    if exceeds_limit:
        warnings.append(f"exceeds_part_limit:{part_count}>{STUDIO_PLACEMENT_MAX_PARTS}")
        reasons.append(
            f"部件数 {part_count} 超过 Studio 单次入场上限 {STUDIO_PLACEMENT_MAX_PARTS}（原草稿已完整保留，未截断）"
        )
    if unsupported_shapes:
        for shp in unsupported_shapes:
            warnings.append(f"unsupported_shape:{shp}")
        sample = ", ".join(unsupported_parts[:8])
        if len(unsupported_parts) > 8:
            sample += f" 等共 {len(unsupported_parts)} 件"
        reasons.append(
            f"包含 Studio 原生基础部件暂不支持无损转换的形状：{sample}（原草稿已完整保留，未自动替换）"
        )
    # Advisory warnings that do not block scene.place_model directly.
    if not exceeds_limit and part_count > STUDIO_WORKBENCH_WRITEBACK_WARN_PARTS:
        warnings.append(f"workbench_writeback_limit:{part_count}>{STUDIO_WORKBENCH_WRITEBACK_WARN_PARTS}")
    if dup_names:
        warnings.append(f"duplicate_part_names:{','.join(sorted(dup_names)[:8])}")

    compatible = (part_count > 0) and (not exceeds_limit) and (not unsupported_shapes) and (invalid_entries == 0)
    return {
        "compatible": compatible,
        "maxParts": STUDIO_PLACEMENT_MAX_PARTS,
        "partCount": part_count,
        "exceedsPartLimit": exceeds_limit,
        "unsupportedShapes": unsupported_shapes,
        "warnings": warnings,
        "reason": "；".join(reasons) + "。" if reasons else "",
    }


def _strip_embedded_scripts(obj: Any, path: str = "$") -> tuple[Any, List[str]]:
    """Strip executable/script fields from untrusted imported packages without running them."""
    stripped: List[str] = []
    if isinstance(obj, dict):
        cleaned: Dict[str, Any] = {}
        for k, v in obj.items():
            key_s = str(k)
            if key_s.casefold() in _EMBEDDED_SCRIPT_KEYS:
                stripped.append(f"{path}.{key_s}")
                continue
            cv, sub = _strip_embedded_scripts(v, f"{path}.{key_s}")
            cleaned[k] = cv
            stripped.extend(sub)
        return cleaned, stripped
    if isinstance(obj, list):
        cleaned_list: List[Any] = []
        for idx, item in enumerate(obj):
            ci, sub = _strip_embedded_scripts(item, f"{path}[{idx}]")
            cleaned_list.append(ci)
            stripped.extend(sub)
        return cleaned_list, stripped
    return obj, stripped


def _draft_with_preflight(draft: Dict[str, Any]) -> Dict[str, Any]:
    """Return a deep copy of a draft enriched with fresh preflight, revision, and delivery flags."""
    out = copy.deepcopy(draft)
    parts = out.get("parts") or []
    ov = out.get("manualOverlay")
    has_manual = isinstance(ov, dict) and bool(ov.get("added") or ov.get("overrides") or ov.get("removed"))
    out["revision"] = max(1, int(out.get("revision") or 1))
    out["localSaved"] = bool(out.get("localSaved", out.get("status") == "ready" and bool(parts)))
    out["previewRendered"] = bool(out.get("previewRendered", False))
    out["studioApplied"] = bool(out.get("studioApplied", False))
    out["hasManualChanges"] = has_manual
    out["studioPlacementPreflight"] = compute_studio_placement_preflight(parts)
    return out


def _make_recovery(
    *,
    stage: str,
    preserved: str = "",
    not_done: Optional[List[str]] = None,
    completed_object_ids: Optional[List[str]] = None,
    next_actions: Optional[List[str]] = None,
) -> Dict[str, Any]:
    actions = list(next_actions or [])
    nd = [str(x) for x in (not_done or []) if str(x)]
    comp = [str(x) for x in (completed_object_ids or []) if str(x)]
    return {
        "stage": str(stage),
        "preserved": str(preserved),
        "completedObjectIds": comp,
        "notDone": nd,
        "nextActions": actions,
        "nextAction": actions[0] if actions else "",
    }


def _lua_str(val: Any) -> str:
    return json.dumps("" if val is None else str(val), ensure_ascii=False)


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _asset_command(spec: dict[str, Any]) -> str:
    # The comparison and mutation run in a single non-yielding Studio call.
    return "local HttpService = game:GetService(\"HttpService\")\nlocal edit = HttpService:JSONDecode(" + _lua_str(json.dumps(spec)) + ")\n" + """
local function result(t)
    return "@@GAS_JSON@@" .. HttpService:JSONEncode(t) .. "@@END_GAS_JSON@@"
end
local function equal(a, b)
    if type(a) ~= type(b) then return false end
    if type(a) == "number" then return math.abs(a-b) < 0.00001 end
    if type(a) ~= "table" then return a == b end
    for k, v in pairs(a) do if not equal(v, b[k]) then return false end end
    for k in pairs(b) do if a[k] == nil then return false end end
    return true
end
local keys = {assetName="GameCraftAssetName", versionId="GameCraftAssetVersionId",
    originAnchor="GameCraftOriginAnchor", collisionMode="GameCraftCollisionMode", scope="GameCraftReplaceScope"}
local function xyz(v) return {v.X,v.Y,v.Z} end
local function snapshot(obj,p,id,names)
    local s = {objectId=id, dimensions=xyz(p.Size), colorHex="#"..string.lower(p.Color:ToHex()),
        canCollide=p.CanCollide, pos=xyz(p.Position), transform={p.CFrame:GetComponents()},
        path=obj:GetFullName(), part=p:GetFullName(), layer=obj:GetAttribute("GameCraftLayer"), sockets={}}
    for key, attr in pairs(keys) do s[key] = obj:GetAttribute(attr) end
    for name in pairs(names) do
        local a = p:FindFirstChild(name)
        if a then
            if not a:IsA("Attachment") then return nil end
            s.sockets[name]={offset=xyz(a.Position),children=#a:GetDescendants(),attrs=next(a:GetAttributes()) ~= nil}
        else
            s.sockets[name]=false
        end
    end
    return s
end
local targets, ids, jobs, blocked, missing, replaced = {}, {}, {}, {}, {}, {}
for _,id in ipairs(edit.ids) do ids[id] = true end
for _,obj in ipairs(workspace:GetDescendants()) do
    local id = obj:GetAttribute("GameCraftObjectId")
    if ids[id] then
        if targets[id] then return result({ok=false,error="duplicate_id"}) end
        targets[id]=obj
    end
end
for _,id in ipairs(edit.ids) do
    local obj = targets[id]
    local p = obj and (obj:IsA("BasePart") and obj or obj:IsA("Model") and (obj.PrimaryPart or obj:FindFirstChildWhichIsA("BasePart",true)))
    if not p then table.insert(missing,id)
    elseif obj:GetAttribute("GameCraftLocked") or p:GetAttribute("GameCraftLocked") then
        table.insert(blocked,{objectId=id,reason="locked"})
    else
        local data = edit.restore and edit.restore[id] or edit.draft
        local prev = snapshot(obj,p,id,data.sockets)
        if not prev or (edit.expected and not equal(prev,edit.expected[id])) then
            return result({ok=false,error="conflict",objectId=id})
        end
        table.insert(jobs,{obj=obj,p=p,id=id,prev=prev,data=data})
    end
end
if edit.restore and (#blocked>0 or #missing>0) then return result({ok=false,error="conflict"}) end
local function hexColor(hex)
    local ok, col = pcall(function() return Color3.fromHex(tostring(hex or "#c8a97e")) end)
    if ok and col then return col end
    return Color3.fromRGB(200, 169, 126)
end
for _,job in ipairs(jobs) do
    local d,p,obj = job.data,job.p,job.obj
    local cf = p.CFrame
    local addedParts, updatedParts, removedParts = 0, 0, 0
    local updatedWithParts = false
    if type(d.parts) == "table" and #d.parts > 0 and obj:IsA("Model") then
        updatedWithParts = true
        local okBB, bcf, bsz = pcall(function() return obj:GetBoundingBox() end)
        local basePos = (okBB and bcf and bsz) and Vector3.new(bcf.Position.X, bcf.Position.Y - bsz.Y * 0.5, bcf.Position.Z) or cf.Position
        local _, yaw, _ = cf:ToOrientation()
        local attrYaw = obj:GetAttribute("GameCraftBaseRotY")
        local baseYaw = (type(attrYaw) == "number") and math.rad(attrYaw) or yaw
        local baseCF = CFrame.new(basePos) * CFrame.Angles(0, baseYaw, 0)
        local keepNames = {}
        local existing = {}
        for _, child in ipairs(obj:GetChildren()) do
            if child:IsA("BasePart") then existing[child.Name] = child end
        end
        for idx, pt in ipairs(d.parts) do
            local pname = tostring(pt.name or ("Part_" .. tostring(idx)))
            keepNames[pname] = true
            local shp = string.lower(tostring(pt.shape or "block"))
            local part = existing[pname]
            local isNew = (part == nil)
            if isNew then
                part = Instance.new(shp == "wedge" and "WedgePart" or "Part")
                part.Name = pname
                part.Anchored = true
                part:SetAttribute("GameCraftManaged", true)
                part.Parent = obj
                addedParts = addedParts + 1
            else
                updatedParts = updatedParts + 1
            end
            local pPos = pt.pos or {0, 0, 0}
            local pSz = pt.size or {1, 1, 1}
            local pRot = pt.rot or {0, 0, 0}
            local localCF = CFrame.new(tonumber(pPos[1]) or 0, tonumber(pPos[2]) or 0, tonumber(pPos[3]) or 0)
                * CFrame.Angles(tonumber(pRot[1]) or 0, tonumber(pRot[2]) or 0, tonumber(pRot[3]) or 0)
            local pw = math.max(0.05, tonumber(pSz[1]) or 1)
            local ph = math.max(0.05, tonumber(pSz[2]) or 1)
            local pd = math.max(0.05, tonumber(pSz[3]) or 1)
            if shp ~= "cone" then
                local oldMesh = part:FindFirstChildOfClass("SpecialMesh")
                if oldMesh and part:GetAttribute("GameCraftShape") == "cone" then oldMesh:Destroy() end
                if part:GetAttribute("GameCraftShape") == "cone" then part:SetAttribute("GameCraftShape", nil) end
            end
            if shp == "ball" then
                if part:IsA("Part") then part.Shape = Enum.PartType.Ball end
                part.Size = Vector3.new(pw, ph, pd)
            elseif shp == "cylinder" then
                if part:IsA("Part") then part.Shape = Enum.PartType.Cylinder end
                part.Size = Vector3.new(ph, pw, pd)
                localCF = localCF * CFrame.Angles(0, 0, math.rad(90))
            elseif shp == "cone" then
                if part:IsA("Part") then part.Shape = Enum.PartType.Block end
                part.Size = Vector3.new(pw, ph, pd)
                part:SetAttribute("GameCraftShape", "cone")
                local mesh = part:FindFirstChildOfClass("SpecialMesh") or Instance.new("SpecialMesh")
                mesh.MeshType = Enum.MeshType.FileMesh
                mesh.MeshId = "rbxassetid://1033714"
                mesh.Scale = Vector3.new(pw * 0.5, ph * 0.5, pd * 0.5)
                mesh.Parent = part
            else
                if part:IsA("Part") then part.Shape = Enum.PartType.Block end
                part.Size = Vector3.new(pw, ph, pd)
            end
            part.CFrame = baseCF * localCF
            part.Color = hexColor(pt.color or d.colorHex)
            part.CanCollide = (pt.canCollide ~= nil) and (pt.canCollide == true) or d.canCollide
            pcall(function() part.Material = Enum.Material[tostring(pt.material or "SmoothPlastic")] end)
            if idx == 1 then
                obj.PrimaryPart = part
                p = part
            end
        end
        for ename, epart in pairs(existing) do
            if not keepNames[ename] and epart:GetAttribute("GameCraftManaged") == true then
                epart:Destroy()
                removedParts = removedParts + 1
            end
        end
    else
        p.Size=Vector3.new(table.unpack(d.dimensions))
        p.CFrame=cf
        p.Color=hexColor(d.colorHex)
        p.CanCollide=d.canCollide
    end
    for key,attr in pairs(keys) do obj:SetAttribute(attr,d[key]) end
    if d.proceduralType and tostring(d.proceduralType) ~= "" then
        obj:SetAttribute("GameCraftProceduralType", tostring(d.proceduralType))
    end
    if type(d.treeRecipe) == "table" then
        pcall(function() obj:SetAttribute("GameCraftTreeRecipe", HttpService:JSONEncode(d.treeRecipe)) end)
    end
    for name,socket in pairs(d.sockets) do
        local a=p:FindFirstChild(name)
        if not socket then
            if a then a:Destroy() end
        else
            a=a or Instance.new("Attachment")
            a.Name=name
            a.Position=Vector3.new(table.unpack(socket.offset))
            a.Parent=p
        end
    end
    local after=snapshot(obj,p,job.id,d.sockets)
    if not after or (edit.restore and not equal(after,d)) then return result({ok=false,error="restore_mismatch"}) end
    table.insert(replaced,{objectId=job.id,assetName=after.assetName,versionId=after.versionId,
        pos=after.pos,layer=after.layer,previous=job.prev,after=after,
        updatedWithParts=updatedWithParts,addedParts=addedParts,updatedParts=updatedParts,
        removedParts=removedParts,partCount=updatedWithParts and #d.parts or 1})
end
return result({ok=true,replaced=replaced,blocked=blocked,missing=missing})
"""


def build_replace_in_place_luau(
    *, target_object_ids: List[str], asset_name: str, asset_version_id: str, dimensions: List[float],
    color_hex: str = "#c8a97e", origin_anchor: str = "bottom_center", collision_mode: str = "box",
    vfx_sockets: Optional[List[Dict[str, Any]]] = None, scope: str = "instance_only",
    parts: Optional[List[Dict[str, Any]]] = None, procedural_type: str = "",
    tree_recipe: Optional[Dict[str, Any]] = None,
) -> str:
    return _asset_command({"ids": list(dict.fromkeys(target_object_ids)), "draft": {
        "assetName": asset_name, "versionId": asset_version_id, "dimensions": dimensions,
        "colorHex": color_hex, "originAnchor": origin_anchor, "collisionMode": collision_mode,
        "canCollide": collision_mode != "none", "scope": scope,
        "sockets": {s["name"]: {"offset": s.get("offset", [0, 0, 0])} for s in vfx_sockets or []},
        "parts": copy.deepcopy(parts) if parts else None,
        "proceduralType": str(procedural_type or ""),
        "treeRecipe": copy.deepcopy(tree_recipe) if tree_recipe else None,
    }})


async def _single_studio_info(bridge) -> tuple[str, str]:
    studios = await bridge.list_studios(poll_attempts=1, poll_delay=0.06)
    usable = [s for s in (studios or []) if isinstance(s, dict) and s.get("id") and s.get("mode") != "Unavailable"]
    if len(usable) != 1:
        return "", ""
    st = usable[0]
    place_file = str(st.get("file") or st.get("placeName") or st.get("name") or "").strip()
    return str(st["id"]), place_file


def _norm_place_path(raw: str) -> str:
    """Normalize a place path preserving directory hierarchy (never collapses to basename!)."""
    txt = str(raw or "").strip()
    if not txt:
        return ""
    norm = txt.replace("\\", "/")
    norm = re.sub(r"/+", "/", norm)
    # Remove trailing slash unless root
    if len(norm) > 1 and norm.endswith("/"):
        norm = norm[:-1]
    return norm.casefold()


def _is_full_place_path(raw: str) -> bool:
    txt = str(raw or "").strip()
    if not txt:
        return False
    return ("/" in txt) or ("\\" in txt) or bool(re.match(r"^[A-Za-z]:", txt))


def _compare_place_identity(
    expected_raw: str,
    live_raw: str,
    *,
    allow_unverified_basename: bool = False,
) -> tuple[bool, str]:
    """Compare recorded/expected place identity against live Studio place string.

    Returns (ok, error_code).
    - Full path vs full path: requires exact normalized full path match (rejects same-name copy in another folder).
    - Full path vs bare filename: rejects as `place_identity_unverified` unless `allow_unverified_basename=True` AND basenames match.
    - Bare filename vs full path: rejects as `place_identity_unverified` unless `allow_unverified_basename=True` AND basenames match.
    - Bare filename vs bare filename: requires exact casefold match.
    """
    exp = str(expected_raw or "").strip()
    live = str(live_raw or "").strip()
    if not exp:
        return True, ""
    if not live:
        return False, "place_identity_unverified"
    exp_full = _is_full_place_path(exp)
    live_full = _is_full_place_path(live)
    exp_norm = _norm_place_path(exp)
    live_norm = _norm_place_path(live)
    if exp_full and live_full:
        return (exp_norm == live_norm), ("" if exp_norm == live_norm else "place_file_mismatch")
    if exp_full != live_full:
        exp_base = exp_norm.rsplit("/", 1)[-1]
        live_base = live_norm.rsplit("/", 1)[-1]
        if allow_unverified_basename and exp_base == live_base:
            return True, ""
        return False, ("place_identity_unverified" if exp_base == live_base else "place_file_mismatch")
    return (exp_norm == live_norm), ("" if exp_norm == live_norm else "place_file_mismatch")


def _norm_place_basename(raw: str) -> str:
    txt = str(raw or "").strip()
    if not txt:
        return ""
    return txt.replace("\\", "/").rsplit("/", 1)[-1].casefold()


async def _single_studio(bridge):
    sid, _ = await _single_studio_info(bridge)
    return sid


async def validate_studio_target_refs(
    target_object_ids: List[str],
    *,
    bridge: Any,
    instance_refs: Optional[Dict[str, Any]] = None,
    expected_studio_id: str = "",
    expected_project_id: str = "",
    active_only: bool = True,
) -> Dict[str, Any]:
    """Shared ResolveTarget -> ValidateTarget -> Execute guard for Studio writes.

    Verifies that exactly one Studio is connected, matches ``expected_studio_id``,
    and that EVERY target object's recorded ``instanceRefs`` studio/project matches
    the currently connected Studio BEFORE any draft mutation or Studio write occurs.
    """
    oids = [str(oid or "").strip() for oid in (target_object_ids or []) if str(oid or "").strip()]
    if bridge is None:
        return {
            "ok": False,
            "error": "studio_unavailable",
            "message": "请先连接唯一的 Studio。",
            "targetObjectIds": oids,
        }
    studios = await bridge.list_studios(poll_attempts=1, poll_delay=0.06)
    usable = [s for s in (studios or []) if isinstance(s, dict) and s.get("id") and s.get("mode") != "Unavailable"]
    live_sid = str(usable[0]["id"]) if len(usable) == 1 else ""
    live_place_file = (
        str(usable[0].get("file") or usable[0].get("placeName") or usable[0].get("name") or "").strip()
        if len(usable) == 1
        else ""
    )
    if not live_sid:
        return {
            "ok": False,
            "error": "studio_unavailable",
            "message": "请先连接唯一的 Studio。",
            "targetObjectIds": oids,
        }
    exp_sid = str(expected_studio_id or "").strip()
    if exp_sid and live_sid != exp_sid:
        return {
            "ok": False,
            "error": "studio_mismatch",
            "message": f"工程已切换（期望 {exp_sid}，当前 {live_sid}），已阻止跨工程操作。",
            "expectedStudioId": exp_sid,
            "liveStudioId": live_sid,
            "livePlaceFile": live_place_file,
            "rebindRequired": True,
            "targetObjectIds": oids,
        }
    exp_pid = str(expected_project_id or "").strip()
    refs = instance_refs if isinstance(instance_refs, dict) else {}
    for oid in oids:
        ref = refs.get(oid) if isinstance(refs.get(oid), dict) else {}
        if active_only and ref.get("status") == "removed":
            return {
                "ok": False,
                "error": "target_instance_removed",
                "message": f"物件 {oid} 已被撤回移除，无法对其执行写回或挂载。",
                "objectId": oid,
                "targetObjectIds": oids,
            }
        ref_sid = str(ref.get("studioId") or "").strip()
        if ref_sid and ref_sid != live_sid:
            ref_place = str(ref.get("placeFile") or "").strip()
            same_place_ok, same_place_err = (
                _compare_place_identity(ref_place, live_place_file)
                if (ref_place and live_place_file)
                else (False, "place_identity_unverified")
            )
            return {
                "ok": False,
                "error": "cross_project_target_mismatch",
                "message": f"物件 {oid} 属于工程 {ref_sid}，当前连接工程为 {live_sid}，已阻止跨工程操作。",
                "objectId": oid,
                "expectedStudioId": ref_sid,
                "recordedStudioId": ref_sid,
                "liveStudioId": live_sid,
                "recordedPlaceFile": ref_place,
                "livePlaceFile": live_place_file,
                "samePlaceFile": same_place_ok,
                "placeIdentityError": same_place_err,
                "rebindRequired": True,
                "targetObjectIds": oids,
            }
        ref_pid = str(ref.get("projectId") or "").strip()
        if exp_pid and ref_pid and ref_pid != exp_pid:
            return {
                "ok": False,
                "error": "project_mismatch",
                "message": f"物件 {oid} 属于项目 {ref_pid}，当前项目为 {exp_pid}，已阻止跨项目操作。",
                "objectId": oid,
                "expectedProjectId": ref_pid,
                "liveProjectId": exp_pid,
                "targetObjectIds": oids,
            }
    return {
        "ok": True,
        "liveStudioId": live_sid,
        "livePlaceFile": live_place_file,
        "expectedStudioId": exp_sid or live_sid,
        "expectedProjectId": exp_pid,
        "targetObjectIds": oids,
    }


def _vec_close(a: Any, b: Any, eps: float = 0.005) -> bool:
    if not isinstance(a, (list, tuple)) or not isinstance(b, (list, tuple)) or len(a) != len(b):
        return False
    try:
        vals_a = [float(x) for x in a]
        vals_b = [float(x) for x in b]
    except (TypeError, ValueError):
        return False
    if not all(math.isfinite(x) for x in vals_a) or not all(math.isfinite(x) for x in vals_b):
        return False
    return all(abs(vals_a[i] - vals_b[i]) <= eps for i in range(len(a)))


def _compute_stage_parts_diff(prev_snap: Dict[str, Any], after_snap: Dict[str, Any]) -> Dict[str, Any]:
    """Compute surgical per-part field-level diff so rollback only touches fields modified by this task."""
    prev_parts = {str(p.get("name")): p for p in (prev_snap.get("parts") or []) if isinstance(p, dict) and p.get("name")}
    after_parts = {str(p.get("name")): p for p in (after_snap.get("parts") or []) if isinstance(p, dict) and p.get("name")}
    added_parts: List[Dict[str, Any]] = []
    removed_parts: List[Dict[str, Any]] = []
    modified_parts: List[Dict[str, Any]] = []

    for name, ap in after_parts.items():
        if name not in prev_parts:
            added_parts.append(copy.deepcopy(ap))
            continue
        pp = prev_parts[name]
        fields: List[str] = []
        prev_vals: Dict[str, Any] = {}
        after_vals: Dict[str, Any] = {}
        if not _vec_close(pp.get("size"), ap.get("size"), 0.005):
            fields.append("size")
            prev_vals["size"] = list(pp.get("size") or [1, 1, 1])
            after_vals["size"] = list(ap.get("size") or [1, 1, 1])
        if not _vec_close(pp.get("pos"), ap.get("pos"), 0.005):
            fields.append("pos")
            prev_vals["pos"] = list(pp.get("pos") or [0, 0, 0])
            after_vals["pos"] = list(ap.get("pos") or [0, 0, 0])
        if not _vec_close(pp.get("rot"), ap.get("rot"), 0.005):
            fields.append("rot")
            prev_vals["rot"] = list(pp.get("rot") or [0, 0, 0])
            after_vals["rot"] = list(ap.get("rot") or [0, 0, 0])
        if str(pp.get("color") or "").lower() != str(ap.get("color") or "").lower():
            fields.append("color")
            prev_vals["color"] = str(pp.get("color") or "#c8a97e").lower()
            after_vals["color"] = str(ap.get("color") or "#c8a97e").lower()
        if abs(float(pp.get("transparency", 0.0) or 0.0) - float(ap.get("transparency", 0.0) or 0.0)) > 0.005:
            fields.append("transparency")
            prev_vals["transparency"] = float(pp.get("transparency", 0.0) or 0.0)
            after_vals["transparency"] = float(ap.get("transparency", 0.0) or 0.0)
        if str(pp.get("shape") or "block") != str(ap.get("shape") or "block"):
            fields.append("shape")
            prev_vals["shape"] = str(pp.get("shape") or "block")
            after_vals["shape"] = str(ap.get("shape") or "block")
        if fields:
            modified_parts.append({
                "name": name,
                "fields": fields,
                "prev": prev_vals,
                "after": after_vals,
            })

    for name, pp in prev_parts.items():
        if name not in after_parts:
            removed_parts.append(copy.deepcopy(pp))

    prev_sockets = {str(s.get("name")): s for s in (prev_snap.get("sockets") or []) if isinstance(s, dict) and s.get("name")}
    after_sockets = {str(s.get("name")): s for s in (after_snap.get("sockets") or []) if isinstance(s, dict) and s.get("name")}
    added_sockets = [name for name in after_sockets if name not in prev_sockets]
    modified_sockets = [
        {"name": name, "prev": prev_sockets[name].get("offset"), "after": after_sockets[name].get("offset")}
        for name in after_sockets
        if name in prev_sockets and not _vec_close(prev_sockets[name].get("offset"), after_sockets[name].get("offset"), 0.005)
    ]
    return {
        "addedParts": added_parts,
        "removedParts": removed_parts,
        "modifiedParts": modified_parts,
        "addedSockets": added_sockets,
        "modifiedSockets": modified_sockets,
    }


def _coerce_vfx_number(val: Any, default: Optional[float] = None) -> Optional[float]:
    """Safely coerce scalar number or numeric string to finite float; never crashes on list/dict."""
    if isinstance(val, bool) or val is None:
        return default
    if isinstance(val, (int, float)):
        f = float(val)
        return f if math.isfinite(f) else default
    if isinstance(val, str):
        try:
            f = float(val.strip())
            return f if math.isfinite(f) else default
        except ValueError:
            return default
    return default


def _coerce_vfx_range(val: Any, default_lo: float, default_hi: Optional[float] = None) -> List[float]:
    """Parse scalar, numeric string, [min, max] list/tuple, or {min, max} dict into [lo, hi]."""
    d_hi = default_lo if default_hi is None else default_hi
    if isinstance(val, (list, tuple)):
        if len(val) >= 2:
            a = _coerce_vfx_number(val[0])
            b = _coerce_vfx_number(val[1])
            if a is not None and b is not None:
                return [min(a, b), max(a, b)]
        elif len(val) == 1:
            a = _coerce_vfx_number(val[0])
            if a is not None:
                return [a, a]
    elif isinstance(val, dict):
        a = _coerce_vfx_number(val.get("min"))
        b = _coerce_vfx_number(val.get("max"))
        if a is not None and b is not None:
            return [min(a, b), max(a, b)]
        if a is not None:
            return [a, a]
        if b is not None:
            return [b, b]
    else:
        a = _coerce_vfx_number(val)
        if a is not None:
            return [a, a]
    return [default_lo, d_hi]


def _normalize_vfx_layers_input(raw_layers: Any) -> List[Dict[str, Any]]:
    """Accept either canonical layer list or frontend stage dict ({core, sparks, smoke, light})."""
    if isinstance(raw_layers, list):
        out_list: List[Dict[str, Any]] = []
        for x in raw_layers:
            if not isinstance(x, dict):
                continue
            ly = copy.deepcopy(x)
            pr = ly.get("params")
            if isinstance(pr, dict):
                norm_pr = dict(pr)
                for rk in ("lifetime", "speed", "size"):
                    if rk in norm_pr and isinstance(norm_pr[rk], (list, tuple, dict)):
                        lo, hi = _coerce_vfx_range(norm_pr[rk], 1.0 if rk != "size" else 0.3)
                        norm_pr[rk] = [lo, hi] if lo != hi else lo
                for sk in ("rate", "opacity", "intensity", "brightness", "range"):
                    if sk in norm_pr and norm_pr[sk] is not None:
                        num = _coerce_vfx_number(norm_pr[sk])
                        if num is not None:
                            norm_pr[sk] = num
                        elif isinstance(norm_pr[sk], (list, tuple, dict)):
                            _, hi = _coerce_vfx_range(norm_pr[sk], 1.0)
                            norm_pr[sk] = hi
                ly["params"] = norm_pr
            out_list.append(ly)
        return out_list
    if isinstance(raw_layers, dict):
        mapping = [
            ("core", "layer_core", "核心火焰", "particle"),
            ("sparks", "layer_sparks", "火星层", "particle"),
            ("smoke", "layer_smoke", "烟雾层", "particle"),
            ("light", "layer_light", "随风火光", "light"),
        ]
        out: List[Dict[str, Any]] = []
        for key, lid, label, ltype in mapping:
            val = raw_layers.get(key)
            if not isinstance(val, dict):
                continue
            params: Dict[str, Any] = {}
            if ltype == "light":
                if val.get("color"):
                    params["color"] = str(val["color"])
                raw_b = val.get("brightness") if val.get("brightness") is not None else val.get("intensity")
                if raw_b is not None:
                    num_b = _coerce_vfx_number(raw_b)
                    params["brightness"] = num_b if num_b is not None else _coerce_vfx_range(raw_b, 2.0)[1]
                if val.get("range") is not None:
                    num_r = _coerce_vfx_number(val["range"])
                    params["range"] = num_r if num_r is not None else _coerce_vfx_range(val["range"], 14.0)[1]
            else:
                for pk in ("rate", "speed", "lifetime", "size", "opacity", "intensity"):
                    if val.get(pk) is None:
                        continue
                    if pk in ("speed", "lifetime", "size") and isinstance(val[pk], (list, tuple, dict)):
                        lo, hi = _coerce_vfx_range(val[pk], 1.0 if pk != "size" else 0.3)
                        params[pk] = [lo, hi] if lo != hi else lo
                    else:
                        num = _coerce_vfx_number(val[pk])
                        params[pk] = num if num is not None else _coerce_vfx_range(val[pk], 1.0)[1]
                if val.get("color"):
                    params["color"] = str(val["color"])
            delay_num = _coerce_vfx_number(val.get("delaySec"), 0.0) or 0.0
            out.append({
                "layerId": lid,
                "name": str(val.get("name") or label),
                "type": ltype,
                "enabled": bool(val.get("enabled", True)),
                "delaySec": delay_num,
                "loop": bool(val.get("loop", True)),
                "trigger": str(val.get("trigger") or "always"),
                "windSensitive": bool(val.get("windSensitive", True)),
                "params": params,
            })
        return out
    return []


def build_vfx_target_resolver_luau(target_ref_lua: str) -> List[str]:
    """Shared strict Studio target locator for VFX Luau scripts.

    Resolution priority:
    1) exact GameCraftObjectId attribute
    2) exact GetDebugId(32) handle (accepts 'debug:<id>' or raw '<id>')
    3) exact GetFullName() hierarchy path (rejects same-path duplicates as AMBIGUOUS_TARGET)
    """
    return [
        f"local _reqTargetRef = tostring({target_ref_lua} or \"\")",
        "local _normDebugId = _reqTargetRef",
        "if string.sub(_normDebugId, 1, 6) == \"debug:\" then _normDebugId = string.sub(_normDebugId, 7) end",
        "local target = nil",
        "local _byDebug, _byPath = {}, {}",
        "for _, inst in ipairs(workspace:GetDescendants()) do",
        f"  if inst:GetAttribute(\"GameCraftObjectId\") == {target_ref_lua} then",
        "    if target then return result({ok=false, error=\"duplicate_id\"}) end",
        "    target = inst",
        "  end",
        "  local _okD, _dId = pcall(function() return inst:GetDebugId(32) end)",
        "  if _okD and _dId and _dId ~= \"\" and (_dId == _normDebugId or (\"debug:\" .. _dId) == _reqTargetRef) then",
        "    table.insert(_byDebug, inst)",
        "  end",
        "  if _reqTargetRef ~= \"\" and inst:GetFullName() == _reqTargetRef then",
        "    table.insert(_byPath, inst)",
        "  end",
        "end",
        "if not target then",
        "  if #_byDebug > 1 then return result({ok=false, error=\"AMBIGUOUS_TARGET\", reason=\"duplicate_debug_id\"}) end",
        "  if #_byDebug == 1 then target = _byDebug[1] end",
        "end",
        "if not target then",
        "  if #_byPath > 1 then return result({ok=false, error=\"AMBIGUOUS_TARGET\", reason=\"duplicate_full_path\"}) end",
        "  if #_byPath == 1 then target = _byPath[1] end",
        "end",
    ]


def build_attach_vfx_luau(
    *,
    target_object_id: str,
    socket_name: str,
    vfx_id: str,
    vfx_name: str,
    layers: List[Dict[str, Any]],
    attach_part_name: str = "",
    local_offset: Optional[List[float]] = None,
    binding_id: str = "",
    allow_replace: bool = False,
    allow_offset_update: bool = False,
) -> str:
    layers_j = _lua_str(json.dumps(layers, ensure_ascii=False, allow_nan=False))
    oid_s, sk_s = _lua_str(target_object_id), _lua_str(socket_name)
    vid_s, vn_s = _lua_str(vfx_id), _lua_str(vfx_name)
    bid_s = _lua_str(str(binding_id or "").strip())
    allow_replace_lua = "true" if allow_replace else "false"
    allow_offset_lua = "true" if allow_offset_update else "false"
    part_s = _lua_str(str(attach_part_name or "").strip())
    off_vec = None
    if isinstance(local_offset, (list, tuple)) and len(local_offset) == 3:
        try:
            vals = [float(x) for x in local_offset]
            if all(math.isfinite(x) for x in vals):
                off_vec = vals
        except (TypeError, ValueError):
            off_vec = None
    off_lua = f"Vector3.new({off_vec[0]}, {off_vec[1]}, {off_vec[2]})" if off_vec is not None else "nil"
    return "\n".join([
        'local HttpService = game:GetService("HttpService")',
        f"local layers = HttpService:JSONDecode({layers_j})",
        'local function fp(i) if i:IsA("BasePart") then return i end if i:IsA("Model") then return i.PrimaryPart or i:FindFirstChildWhichIsA("BasePart", true) end end',
        'local function hexOf(c) return string.format("#%02x%02x%02x", math.floor(c.R*255+0.5), math.floor(c.G*255+0.5), math.floor(c.B*255+0.5)) end',
        'local function r3(v) return {math.floor(v.X*1000+0.5)/1000, math.floor(v.Y*1000+0.5)/1000, math.floor(v.Z*1000+0.5)/1000} end',
        'local function result(v) return "@@GAS_JSON@@" .. HttpService:JSONEncode(v) .. "@@END_GAS_JSON@@" end',
        'local function isDoorSocket(n) local l = string.lower(tostring(n or "")) return string.find(l, "door", 1, true) ~= nil or string.find(l, "entrance", 1, true) ~= nil or string.find(l, "lantern", 1, true) ~= nil or string.find(tostring(n or ""), "门", 1, true) ~= nil end',
        'local function findDoorPart(t) for _, d in ipairs(t:GetDescendants()) do if d:IsA("BasePart") then local l = string.lower(d.Name); if string.find(l, "door", 1, true) ~= nil or string.find(l, "entrance", 1, true) ~= nil or string.find(d.Name, "门", 1, true) ~= nil then return d end end end return nil end',
        *build_vfx_target_resolver_luau(oid_s),
        'if not target then return result({ok=false, error="target_not_found"}) end',
        "local part = fp(target)",
        'if not part then return result({ok=false, error="no_basepart"}) end',
        'if target:GetAttribute("GameCraftLocked") or part:GetAttribute("GameCraftLocked") then return result({ok=false,error="locked"}) end',
        f"local reqPartName = {part_s}",
        f"local explicitOffset = {off_lua}",
        f"local reqBindingId = {bid_s}",
        f"local allowReplace = {allow_replace_lua}",
        f"local allowOffsetUpdate = {allow_offset_lua}",
        f'local att = target:FindFirstChild({sk_s}, true)',
        'if att and not att:IsA("Attachment") then att = nil end',
        'local socketExisted = (att ~= nil)',
        'local attachPart = (att and att.Parent and att.Parent:IsA("BasePart")) and att.Parent or nil',
        'local socketPosBefore = att and r3(att.Position) or nil',
        'if not att then',
        '  local autoDoor = false',
        '  if reqPartName ~= "" then',
        '    local foundP = target:FindFirstChild(reqPartName, true)',
        '    if foundP and foundP:IsA("BasePart") then attachPart = foundP end',
        '  elseif isDoorSocket(' + sk_s + ') then',
        '    local doorP = findDoorPart(target)',
        '    if doorP then attachPart = doorP; autoDoor = true end',
        '  end',
        '  if not attachPart then attachPart = part end',
        '  att = Instance.new("Attachment")',
        f'  att.Name = {sk_s}',
        '  if reqBindingId ~= "" then att:SetAttribute("GameCraftVfxCreatedByBindingId", reqBindingId) end',
        '  -- Parent FIRST before setting local Position / WorldPosition (prevents double-offset bug)',
        '  att.Parent = attachPart',
        '  if explicitOffset ~= nil then',
        '    att.Position = explicitOffset',
        '  elseif autoDoor then',
        '    local okB, bcf = pcall(function() return target:IsA("Model") and target:GetBoundingBox() or attachPart.CFrame end)',
        '    local centerPos = (okB and bcf) and bcf.Position or attachPart.Position',
        '    local rel = Vector3.new(attachPart.Position.X - centerPos.X, 0, attachPart.Position.Z - centerPos.Z)',
        '    local outWorld = (rel.Magnitude > 0.05) and rel.Unit or Vector3.new(attachPart.CFrame.LookVector.X, 0, attachPart.CFrame.LookVector.Z).Unit',
        '    local outLocal = attachPart.CFrame:VectorToObjectSpace(outWorld)',
        '    local halfDepth = math.min(attachPart.Size.X, attachPart.Size.Z) * 0.5',
        '    att.Position = outLocal * (halfDepth + 0.75) + Vector3.new(0, attachPart.Size.Y * 0.35, 0)',
        '  end',
        'elseif explicitOffset ~= nil then',
        '  if not allowOffsetUpdate then',
        f'    return result({{ok=false, error="shared_socket_offset_protected", targetObjectId={oid_s}, socketName={sk_s}, socketPosBefore=socketPosBefore}})',
        '  end',
        '  att.Position = explicitOffset',
        'end',
        'local existingSame = {}',
        f'for _, c in ipairs(att:GetChildren()) do if c:GetAttribute("GameCraftVfxId") == {vid_s} then table.insert(existingSame, c) end end',
        'if #existingSame > 0 and not allowReplace then',
        f'  return result({{ok=false, error="vfx_already_mounted", targetObjectId={oid_s}, socketName={sk_s}, vfxId={vid_s}, existingCount=#existingSame, socketExisted=socketExisted}})',
        'end',
        'if allowReplace then',
        '  for _, c in ipairs(existingSame) do c:Destroy() end',
        'end',
        'local function toNumberRange(v, defLo, defHi)',
        '  local lo, hi = defLo, (defHi ~= nil and defHi or defLo)',
        '  if type(v) == "number" then return NumberRange.new(v, v)',
        '  elseif type(v) == "string" then local n = tonumber(v); if n then return NumberRange.new(n, n) end',
        '  elseif type(v) == "table" then',
        '    local a = tonumber(v[1] ~= nil and v[1] or v.min)',
        '    local b = tonumber(v[2] ~= nil and v[2] or v.max)',
        '    if a ~= nil and b ~= nil then return NumberRange.new(math.min(a, b), math.max(a, b)) end',
        '    if a ~= nil then return NumberRange.new(a, a) end',
        '    if b ~= nil then return NumberRange.new(b, b) end',
        '  end',
        '  return NumberRange.new(lo, hi)',
        'end',
        'local function toNumberSequence(v, defVal)',
        '  if type(v) == "number" then return NumberSequence.new(v)',
        '  elseif type(v) == "string" then local n = tonumber(v); if n then return NumberSequence.new(n) end',
        '  elseif type(v) == "table" then',
        '    local a = tonumber(v[1] ~= nil and v[1] or v.min)',
        '    local b = tonumber(v[2] ~= nil and v[2] or v.max)',
        '    if a ~= nil and b ~= nil then return NumberSequence.new(a, b) end',
        '    if a ~= nil then return NumberSequence.new(a) end',
        '    if b ~= nil then return NumberSequence.new(b) end',
        '  end',
        '  return NumberSequence.new(defVal)',
        'end',
        'local function toScalar(v, defVal)',
        '  if type(v) == "number" then return v end',
        '  if type(v) == "string" then local n = tonumber(v); if n then return n end end',
        '  if type(v) == "table" then local n = tonumber(v[2] ~= nil and v[2] or (v[1] ~= nil and v[1] or (v.max ~= nil and v.max or v.min))); if n then return n end end',
        '  return defVal',
        'end',
        "local mounted = {}",
        "for _, ly in ipairs(layers) do",
        "  if ly.enabled ~= false then",
        '    local lt = tostring(ly.type or "particle")',
        '    local pr = ly.params or {}',
        "    local node = nil",
        '    if lt == "light" then node = Instance.new("PointLight"); node.Enabled = true; node.Brightness = toScalar(pr.brightness ~= nil and pr.brightness or pr.intensity, 2); node.Range = toScalar(pr.range, 14); if pr.color and tostring(pr.color) ~= "" then node.Color = Color3.fromHex(tostring(pr.color)) end',
        '    elseif lt == "trail" then node = Instance.new("Trail"); node.Enabled = true; if pr.color and tostring(pr.color) ~= "" then node.Color = ColorSequence.new(Color3.fromHex(tostring(pr.color))) end',
        '    else node = Instance.new("ParticleEmitter"); node.Enabled = true; node.Rate = toScalar(pr.rate, 10); node.Lifetime = toNumberRange(pr.lifetime, 1); node.Speed = toNumberRange(pr.speed, 1); node.Size = toNumberSequence(pr.size, 0.3); node.Transparency = NumberSequence.new(1 - math.clamp(toScalar(pr.opacity, 1), 0, 1)); if pr.color and tostring(pr.color) ~= "" then node.Color = ColorSequence.new(Color3.fromHex(tostring(pr.color))) end; node.WindAffectsDrag = ly.windSensitive == true; node.Drag = ly.windSensitive and 1 or 0; if pr.intensity ~= nil then node:SetAttribute("GameCraftVfxIntensity", toScalar(pr.intensity, 1)) end end',
        '    node.Name = tostring(ly.name or ly.layerId or "layer")',
        f'    node:SetAttribute("GameCraftVfxId", {vid_s}); node:SetAttribute("GameCraftVfxName", {vn_s})',
        '    if reqBindingId ~= "" then node:SetAttribute("GameCraftVfxBindingId", reqBindingId) end',
        '    node:SetAttribute("GameCraftVfxLayerId", tostring(ly.layerId or ""))',
        '    node:SetAttribute("GameCraftDelaySec", tonumber(ly.delaySec) or 0)',
        '    node:SetAttribute("GameCraftLoop", ly.loop ~= false)',
        '    node:SetAttribute("GameCraftTrigger", tostring(ly.trigger or "always"))',
        '    node:SetAttribute("GameCraftWindSensitive", ly.windSensitive == true)',
        "    node.Parent = att",
        '    local _okNodeId, _nodeId = pcall(function() return node:GetDebugId(32) end)',
        '    local rec = {layerId=ly.layerId, name=node.Name, type=lt, className=node.ClassName, enabled=node.Enabled, socketName=att.Name, socketPath=att:GetFullName(), bindingId=reqBindingId, instanceId=(_okNodeId and _nodeId or ""), childCount=#node:GetChildren()}',
        '    if node:IsA("ParticleEmitter") then rec.rate = node.Rate; rec.speed = node.Speed.Max; rec.lifetime = node.Lifetime.Max; rec.size = node.Size.Keypoints[1].Value; rec.color = hexOf(node.Color.Keypoints[1].Value); rec.opacity = math.floor((1 - node.Transparency.Keypoints[1].Value)*1000+0.5)/1000; local iv = node:GetAttribute("GameCraftVfxIntensity"); if iv ~= nil then rec.intensity = tonumber(iv) end',
        '    elseif node:IsA("PointLight") then rec.brightness = node.Brightness; rec.range = node.Range; rec.color = hexOf(node.Color)',
        '    elseif node:IsA("Trail") then rec.color = hexOf(node.Color.Keypoints[1].Value) end',
        "    table.insert(mounted, rec)",
        "  end",
        "end",
        'local okP, piv = pcall(function() return target:IsA("Model") and target:GetPivot() or part.CFrame end)',
        'local pivotCF = (okP and piv) or part.CFrame',
        'local lightCount = 0',
        'for _, desc in ipairs(target:GetDescendants()) do if desc:IsA("Light") then lightCount = lightCount + 1 end end',
        f'return result({{ok=true, targetObjectId={oid_s}, socketName={sk_s}, socketPath=att:GetFullName(), parentPartName=(att.Parent and att.Parent.Name or ""), socketWorldPos=r3(att.WorldPosition), socketLocalPos=r3(pivotCF:PointToObjectSpace(att.WorldPosition)), socketExisted=socketExisted, socketPosBefore=socketPosBefore, socketPosAfter=r3(att.Position), lightCount=lightCount, vfxId={vid_s}, bindingId=reqBindingId, mountedLayers=mounted, previewFidelity="live_engine_verified"}})',
    ])



MODELING_SUBCATEGORY_CATALOG: List[Dict[str, Any]] = [
    {"id": "character", "domain": "modeling_material", "label": "角色与类人模型", "rigDefault": "R15", "collisionDefault": "hull", "recommendedSockets": ["Socket_RightHand", "Socket_LeftHand", "Socket_Head", "Socket_Root"]},
    {"id": "creature", "domain": "modeling_material", "label": "怪物与生物", "rigDefault": "CustomSkinned", "collisionDefault": "hull", "recommendedSockets": ["Socket_Mouth", "Socket_Weakpoint", "Socket_Root"]},
    {"id": "weapon", "domain": "modeling_material", "label": "武器与工具", "rigDefault": "None", "collisionDefault": "box", "recommendedSockets": ["Socket_Grip", "Socket_Muzzle", "Socket_BladeTip", "Socket_VFX"]},
    {"id": "vegetation", "domain": "modeling_material", "label": "植被与自然", "rigDefault": "None", "collisionDefault": "cylinder", "recommendedSockets": ["Socket_Canopy", "Socket_TrunkBase"]},
    {"id": "architecture", "domain": "modeling_material", "label": "建筑与模块化构件", "rigDefault": "None", "collisionDefault": "box", "recommendedSockets": ["Socket_Doorway", "Socket_RoofLight", "Socket_SnapA", "Socket_SnapB"]},
    {"id": "vehicle", "domain": "modeling_material", "label": "车辆与载具", "rigDefault": "VehicleRig", "collisionDefault": "hull", "recommendedSockets": ["Socket_DriverSeat", "Socket_Exhaust", "Socket_HeadlightL", "Socket_HeadlightR"]},
    {"id": "mechanism", "domain": "modeling_material", "label": "机关与交互道具", "rigDefault": "MechanicalRig", "collisionDefault": "box", "recommendedSockets": ["Socket_Trigger", "Socket_Hinge", "Socket_VFX"]},
    {"id": "water_surface", "domain": "modeling_material", "label": "水面与流体材质", "rigDefault": "None", "collisionDefault": "none", "recommendedSockets": ["Socket_RippleCenter", "Socket_FoamEdge"]},
    {"id": "props", "domain": "modeling_material", "label": "通用场景道具", "rigDefault": "None", "collisionDefault": "box", "recommendedSockets": ["Socket_Top", "Socket_VFX"]},
    {"id": "pbr_material", "domain": "modeling_material", "label": "PBR 材质与贴图", "rigDefault": "None", "collisionDefault": "box", "recommendedSockets": ["Socket_Preview"]},
    {"id": "rig_animation", "domain": "modeling_material", "label": "骨骼绑定与挂点", "rigDefault": "R15", "collisionDefault": "hull", "recommendedSockets": ["Socket_Root", "Socket_Weapon", "Socket_Back"]},
    {"id": "damage_lod", "domain": "modeling_material", "label": "破损状态与 LOD 优化", "rigDefault": "None", "collisionDefault": "box", "recommendedSockets": ["Socket_FractureCore", "Socket_Debris"]},
]

VFX_SUBCATEGORY_CATALOG: List[Dict[str, Any]] = [
    {"id": "rigging_skindef", "domain": "animation_vfx", "label": "骨骼绑定与蒙皮", "recommendedTrigger": "KeyframeMarker", "budgetTier": "medium"},
    {"id": "action_blending", "domain": "animation_vfx", "label": "动作混合与状态机", "recommendedTrigger": "OnCast", "budgetTier": "low"},
    {"id": "ragdoll_physics", "domain": "animation_vfx", "label": "布娃娃与物理反馈", "recommendedTrigger": "OnDeath", "budgetTier": "medium"},
    {"id": "particle_vfx", "domain": "animation_vfx", "label": "粒子与体积特效", "recommendedTrigger": "OnHit", "budgetTier": "high"},
    {"id": "shader_material_fx", "domain": "animation_vfx", "label": "材质溶解与着色器特效", "recommendedTrigger": "OnDestroy", "budgetTier": "medium"},
    {"id": "vfx_performance", "domain": "animation_vfx", "label": "特效性能预算与分级降级", "recommendedTrigger": "OnWeatherChange", "budgetTier": "low"},
]

VALID_TIMELINE_CUE_TYPES = {"emit", "light_pulse", "shader_param", "camera_shake", "hitstop", "sfx_cue"}
VALID_VFX_EVENT_TYPES = {"KeyframeMarker", "OnHit", "OnCast", "OnDeath", "OnDestroy", "OnWeatherChange", "OnFootstep"}


def build_remove_vfx_luau(
    *,
    target_object_id: str,
    socket_name: str,
    vfx_id: str,
) -> str:
    oid_s, sk_s, vid_s = _lua_str(target_object_id), _lua_str(socket_name), _lua_str(vfx_id)
    return "\n".join([
        'local HttpService = game:GetService("HttpService")',
        'local function fp(i) if i:IsA("BasePart") then return i end if i:IsA("Model") then return i.PrimaryPart or i:FindFirstChildWhichIsA("BasePart", true) end end',
        'local function result(v) return "@@GAS_JSON@@" .. HttpService:JSONEncode(v) .. "@@END_GAS_JSON@@" end',
        "local target = nil",
        f'for _, inst in ipairs(workspace:GetDescendants()) do if inst:GetAttribute("GameCraftObjectId") == {oid_s} then target = inst break end end',
        'if not target then return result({ok=false, error="target_not_found"}) end',
        "local part = fp(target)",
        'if not part then return result({ok=false, error="no_basepart"}) end',
        f'local att = target:FindFirstChild({sk_s}, true)',
        f'if not (att and att:IsA("Attachment")) then att = part:FindFirstChild({sk_s}) end',
        'if not (att and att:IsA("Attachment")) then return result({ok=true, removed=0}) end',
        "local removed = 0",
        f'for _, c in ipairs(att:GetChildren()) do if c:GetAttribute("GameCraftVfxId") == {vid_s} then c:Destroy(); removed = removed + 1 end end',
        f'return result({{ok=true, removed=removed, targetObjectId={oid_s}, socketName={sk_s}, vfxId={vid_s}}})',
    ])


def build_set_vfx_enabled_luau(
    *,
    target_object_id: str,
    socket_name: str,
    vfx_id: str,
    enabled: bool,
) -> str:
    oid_s, sk_s, vid_s = _lua_str(target_object_id), _lua_str(socket_name), _lua_str(vfx_id)
    en_lua = "true" if enabled else "false"
    return "\n".join([
        'local HttpService = game:GetService("HttpService")',
        'local function fp(i) if i:IsA("BasePart") then return i end if i:IsA("Model") then return i.PrimaryPart or i:FindFirstChildWhichIsA("BasePart", true) end end',
        'local function result(v) return "@@GAS_JSON@@" .. HttpService:JSONEncode(v) .. "@@END_GAS_JSON@@" end',
        "local target = nil",
        f'for _, inst in ipairs(workspace:GetDescendants()) do if inst:GetAttribute("GameCraftObjectId") == {oid_s} then if target then return result({{ok=false, error="duplicate_id"}}) end; target = inst end end',
        'if not target then return result({ok=false, error="target_not_found"}) end',
        "local part = fp(target)",
        'if not part then return result({ok=false, error="no_basepart"}) end',
        'if target:GetAttribute("GameCraftLocked") or part:GetAttribute("GameCraftLocked") then return result({ok=false, error="locked"}) end',
        f'local att = target:FindFirstChild({sk_s}, true)',
        f'if not (att and att:IsA("Attachment")) then att = part:FindFirstChild({sk_s}) end',
        'if not (att and att:IsA("Attachment")) then return result({ok=false, error="socket_not_found"}) end',
        "local updated = 0",
        "local states = {}",
        f'for _, c in ipairs(att:GetChildren()) do if c:GetAttribute("GameCraftVfxId") == {vid_s} then pcall(function() c.Enabled = {en_lua} end); local okE, curE = pcall(function() return c.Enabled end); if okE then updated = updated + 1; table.insert(states, {{name=c.Name, layerId=tostring(c:GetAttribute("GameCraftVfxLayerId") or ""), enabled=curE == true}}) end end end',
        f'if updated == 0 then return result({{ok=false, error="vfx_binding_not_found", targetObjectId={oid_s}, socketName={sk_s}, vfxId={vid_s}}}) end',
        f'return result({{ok=true, targetObjectId={oid_s}, socketName={sk_s}, vfxId={vid_s}, enabled={en_lua}, updatedCount=updated, states=states}})',
    ])


def build_apply_material_luau(object_id: str, material_profile: Dict[str, Any], target_part: str = "") -> str:
    """Generate Luau snippet to apply PBR / Roblox Material updates to a target Model or BasePart."""
    oid = _lua_str(object_id)
    part_filter = _lua_str(target_part)
    mat_name = _lua_str(str(material_profile.get("robloxMaterial") or "SmoothPlastic"))
    raw_hex = str(material_profile.get("baseColor") or "#c8a97e").strip()
    if not _HEX_COLOR_RE.match(raw_hex):
        raw_hex = "#c8a97e"
    color_hex = raw_hex.lstrip("#")
    r = int(color_hex[0:2], 16)
    g = int(color_hex[2:4], 16)
    b = int(color_hex[4:6], 16)
    roughness = float(material_profile.get("roughness", 0.5))
    metallic = float(material_profile.get("metallic", 0.0))
    if not math.isfinite(roughness):
        roughness = 0.5
    if not math.isfinite(metallic):
        metallic = 0.0
    return (
        "local HS=game:GetService('HttpService'); "
        "local function result(t) return '@@GAS_JSON@@'..HS:JSONEncode(t)..'@@END_GAS_JSON@@' end; "
        "local function f(root, id) for _,d in ipairs(root:GetDescendants()) do if d:GetAttribute('GameCraftObjectId')==id then return d end end return nil end; "
        f"local tgt=f(workspace, {oid}); if not tgt then return result({{ok=false,error='target_not_found'}}) end; "
        f"local pf={part_filter}; local updated=0; "
        f"local matEnum=Enum.Material[{mat_name}] or Enum.Material.SmoothPlastic; "
        f"local col=Color3.fromRGB({r},{g},{b}); "
        "local list=tgt:IsA('BasePart') and {tgt} or tgt:GetDescendants(); "
        "for _,p in ipairs(list) do if p:IsA('BasePart') and (pf=='' or p.Name==pf) then "
        "p.Material=matEnum; p.Color=col; "
        f"p:SetAttribute('GC_Roughness', {roughness:.3f}); p:SetAttribute('GC_Metallic', {metallic:.3f}); "
        "updated=updated+1 end end; "
        "return result({ok=true,updatedParts=updated})"
    )


def build_vfx_event_binding_luau(preset: Dict[str, Any], binding: Dict[str, Any]) -> str:
    """Generate pooled Roblox Luau runtime script for an event-driven VFX binding."""
    vid = _lua_str(str(preset.get("vfxId") or "vfx"))
    ev = _lua_str(str(binding.get("eventType") or "OnHit"))
    sock = _lua_str(str(binding.get("socketName") or "Socket_VFX"))
    tag = _lua_str(str(binding.get("sourceTag") or ""))
    cooldown = max(0.0, float(binding.get("cooldownSec", 0.0)))
    pool_size = max(1, int(binding.get("poolSize", 8)))
    cleanup = max(0.2, float(binding.get("autoCleanupSec", 3.0)))
    return (
        "-- Auto-generated by GameCraft VFX Workbench (Pooled Event Binding)\n"
        f"local VFX_ID = {vid}\n"
        f"local EVENT_TYPE = {ev}\n"
        f"local SOCKET_NAME = {sock}\n"
        f"local SOURCE_TAG = {tag}\n"
        f"local COOLDOWN_SEC = {cooldown:.3f}\n"
        f"local POOL_SIZE = {pool_size}\n"
        f"local AUTO_CLEANUP_SEC = {cleanup:.3f}\n"
        "local CollectionService = game:GetService('CollectionService')\n"
        "local lastFired = 0\n"
        "local pool = {}\n"
        "local function triggerVfxAt(targetModel)\n"
        "    local now = os.clock()\n"
        "    if (now - lastFired) < COOLDOWN_SEC then return false end\n"
        "    lastFired = now\n"
        "    local socket = targetModel and targetModel:FindFirstChild(SOCKET_NAME, true) or targetModel\n"
        "    if not socket then return false end\n"
        "    if #pool >= POOL_SIZE then table.remove(pool, 1) end\n"
        "    table.insert(pool, {socket = socket, startedAt = now, vfxId = VFX_ID, eventType = EVENT_TYPE})\n"
        "    task.delay(AUTO_CLEANUP_SEC, function()\n"
        "        for i, item in ipairs(pool) do if item.startedAt == now then table.remove(pool, i) break end end\n"
        "    end)\n"
        "    return true\n"
        "end\n"
        "return {vfxId = VFX_ID, eventType = EVENT_TYPE, sourceTag = SOURCE_TAG, trigger = triggerVfxAt}\n"
    )


class AssetWorkbenchManager:
    """Modeling workbench: preflight validation, scoped in-place replacement & rollback."""

    def __init__(self, data_dir: Path) -> None:
        self.path = Path(data_dir) / "asset_workbench.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = _get_path_lock(self.path)
        self._state = self._load()

    def _load(self) -> Dict[str, Any]:
        with self._lock:
            return _load_json_or_backup(self.path, {"drafts": {}, "replacements": []})

    def _save(self) -> None:
        with self._lock:
            _atomic_write_json(self.path, self._state)

    @staticmethod
    def preflight_asset(
        *,
        dimensions: List[float],
        origin_anchor: str,
        collision_mode: str,
        uv_verified: bool,
        vfx_sockets: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        errors: List[str] = []
        warnings: List[str] = []
        if not isinstance(dimensions, (list, tuple)) or len(dimensions) != 3:
            errors.append("dimensions must be a 3-element list [x, y, z]")
        else:
            for idx, val in enumerate(dimensions):
                if not isinstance(val, (int, float)) or val <= 0.05 or val > 500.0:
                    errors.append(f"dimension[{idx}]={val} out of valid range (0.05..500)")
        if origin_anchor not in VALID_ORIGIN_ANCHORS:
            errors.append(f"invalid origin_anchor: {origin_anchor}")
        if collision_mode not in VALID_COLLISION_MODES:
            errors.append(f"invalid collision_mode: {collision_mode}")
        if not uv_verified:
            warnings.append("uv_unverified: texture UVs not verified before import")
        seen = set()
        for sk in (vfx_sockets or []):
            sname = str((sk or {}).get("name") or "").strip()
            if not sname:
                errors.append("vfx_socket missing non-empty name")
            elif sname in seen:
                errors.append(f"duplicate vfx_socket name: {sname}")
            seen.add(sname)
        return {"ok": len(errors) == 0, "errors": errors, "warnings": warnings}

    def create_asset_draft(
        self,
        *,
        name: str,
        category: str = "props",
        dimensions: List[float],
        color_hex: str = "#c8a97e",
        origin_anchor: str = "bottom_center",
        collision_mode: str = "box",
        uv_verified: bool = True,
        vfx_sockets: Optional[List[Dict[str, Any]]] = None,
        tags: Optional[List[str]] = None,
        parts: Optional[List[Dict[str, Any]]] = None,
        scale_xyz: Optional[List[float]] = None,
        tint_hex: str = "",
        loaded_target: Optional[Dict[str, Any]] = None,
        project_id: Optional[str] = None,
        task_id: Optional[str] = None,
        operation_id: Optional[str] = None,
        materials: Optional[Dict[str, Any]] = None,
        rig: Optional[Dict[str, Any]] = None,
        damage_states: Optional[List[Dict[str, Any]]] = None,
        toon_profile: Optional[Dict[str, Any]] = None,
        mesh_source: Optional[Dict[str, Any]] = None,
        procedural_type: str = "",
        tree_recipe: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        preflight = self.preflight_asset(
            dimensions=dimensions,
            origin_anchor=origin_anchor,
            collision_mode=collision_mode,
            uv_verified=uv_verified,
            vfx_sockets=vfx_sockets,
        )
        draft_id = f"draft_{uuid.uuid4().hex[:8]}"
        version_id = f"ver_{uuid.uuid4().hex[:8]}"
        parts_copy = copy.deepcopy(parts) if isinstance(parts, list) else []
        studio_preflight = compute_studio_placement_preflight(parts_copy)
        draft = {
            "draftId": draft_id,
            "versionId": version_id,
            "revision": 1,
            "name": name,
            "category": category,
            "dimensions": [float(x) for x in dimensions] if len(dimensions) == 3 else dimensions,
            "colorHex": color_hex,
            "originAnchor": origin_anchor,
            "collisionMode": collision_mode,
            "uvVerified": bool(uv_verified),
            "vfxSockets": copy.deepcopy(vfx_sockets or []),
            "parts": parts_copy,
            "baseParts": copy.deepcopy(parts_copy),
            "materials": copy.deepcopy(materials) if isinstance(materials, dict) else {},
            "rig": (
                copy.deepcopy(rig)
                if isinstance(rig, dict)
                else {"rigType": "None", "bones": [], "sockets": copy.deepcopy(vfx_sockets or [])}
            ),
            "damageStates": copy.deepcopy(damage_states) if isinstance(damage_states, list) else [],
            "scaleXYZ": [float(x) for x in scale_xyz] if isinstance(scale_xyz, (list, tuple)) and len(scale_xyz) == 3 else [1.0, 1.0, 1.0],
            "tintHex": str(tint_hex or ""),
            "loadedTarget": copy.deepcopy(loaded_target) if isinstance(loaded_target, dict) else None,
            "tags": list(tags or [category]),
            "preflight": preflight,
            "studioPlacementPreflight": studio_preflight,
            "manualEditHistory": [],
            "localSaved": True,
            "previewRendered": False,
            "studioApplied": False,
            "status": "ready" if preflight["ok"] else "needs_fix",
            "createdAt": _now_iso(),
            **({"toonProfile": copy.deepcopy(toon_profile)} if isinstance(toon_profile, dict) else {}),
            **({"meshSource": copy.deepcopy(mesh_source)} if isinstance(mesh_source, dict) else {}),
            **({"proceduralType": str(procedural_type)} if procedural_type else {}),
            **({"treeRecipe": copy.deepcopy(tree_recipe)} if isinstance(tree_recipe, dict) else {}),
            **({"projectId": project_id} if project_id else {}),
            **({"taskId": task_id} if task_id else {}),
            **({"operationId": operation_id} if operation_id else {}),
        }
        with self._lock:
            self._state.setdefault("drafts", {})[draft_id] = draft
            self._save()
            return _draft_with_preflight(draft)

    def canvas_entries(self, project_id: str) -> List[Dict[str, Any]]:
        """Return just the handles and display fields for this project's saved models."""
        with self._lock:
            return [
                {"kind": "model", "id": d["draftId"], "version": d["versionId"],
                 "name": d.get("name") or "模型草稿", "count": len(d.get("parts") or []),
                 "date": d.get("updatedAt") or d.get("createdAt"),
                 "modelPath": (d.get("meshSource") or {}).get("glbPath")}
                for d in self._state.get("drafts", {}).values()
                if project_id and d.get("projectId") == project_id and d.get("draftId")
                and d.get("versionId") and not (d.get("isShared") or d.get("shared"))
            ]

    def canvas_geometry(self, project_id: str, draft_id: str, version_id: str) -> Optional[Dict[str, Any]]:
        """Only visible model cards request geometry. Never serialize full histories or mesh proxies."""
        with self._lock:
            d = self._state.get("drafts", {}).get(draft_id)
            if (not project_id or not version_id or not d or d.get("projectId") != project_id
                    or d.get("shared") or d.get("isShared") or d.get("versionId") != version_id
                    or d.get("meshSource")):
                return None
            parts = d.get("parts")
            if not isinstance(parts, list) or not 0 < len(parts) <= 256:
                return None
            fields = ("pos", "size", "rot", "shape", "color", "transparency")
            if not all(isinstance(p, dict) for p in parts):
                return None
            return {"draftId": draft_id, "versionId": version_id, "projectId": project_id,
                    "scaleXYZ": copy.deepcopy(d.get("scaleXYZ")), "tintHex": d.get("tintHex") or "",
                    "parts": [{k: copy.deepcopy(p[k]) for k in fields if k in p} for p in parts]}

    def list_drafts(
        self,
        *,
        project_id: str | None = None,
        include_shared: bool = False,
    ) -> List[Dict[str, Any]]:
        all_drafts = [_draft_with_preflight(d) for d in self._state.get("drafts", {}).values()]
        if project_id is None:
            return all_drafts
        req_pid = str(project_id).strip()
        filtered: List[Dict[str, Any]] = []
        for item in all_drafts:
            item_pid = str(item.get("projectId") or "").strip()
            is_shared = bool(item.get("shared") or item.get("isShared") or item_pid == "shared")
            if not req_pid:
                if include_shared and is_shared:
                    filtered.append(item)
                continue
            if item_pid == req_pid or (include_shared and is_shared):
                filtered.append(item)
        return filtered

    def check_draft_project_access(
        self,
        draft_id: str,
        active_project_id: str,
        *,
        allow_shared_read: bool = False,
    ) -> tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """Verify draft ownership against the trusted host active project (fail-closed when active project is missing)."""
        draft = self.get_draft(draft_id)
        if draft is None:
            return None, None
        req_pid = str(active_project_id or "").strip()
        item_pid = str(draft.get("projectId") or "").strip()
        is_shared = bool(draft.get("shared") or draft.get("isShared") or item_pid == "shared")
        if not req_pid:
            if allow_shared_read and is_shared:
                return draft, None
            return None, {
                "ok": False,
                "error": "missing_active_project",
                "code": "MISSING_ACTIVE_PROJECT",
                "status": "missing_active_project",
                "draftId": draft_id,
                "draftProjectId": item_pid,
                "activeProjectId": "",
                "detail": "当前未激活工程，禁止读取或修改其他工程的私有草稿。",
            }
        if not item_pid:
            if allow_shared_read and is_shared:
                return draft, None
            return None, {
                "ok": False,
                "error": "unowned_draft",
                "code": "UNOWNED_DRAFT",
                "status": "unowned_draft",
                "draftId": draft_id,
                "draftProjectId": "",
                "activeProjectId": req_pid,
                "detail": "历史无归属草稿须先由用户显式认领，禁止自动读取、编辑或入场。",
            }
        if item_pid == req_pid or (allow_shared_read and is_shared):
            return draft, None
        return None, {
            "ok": False,
            "error": "wrong_project",
            "code": "WRONG_PROJECT",
            "status": "wrong_project",
            "draftId": draft_id,
            "draftProjectId": item_pid,
            "activeProjectId": req_pid,
            "detail": "草稿不属于当前工程，已拒绝跨工程访问或修改。",
        }

    def get_draft(self, draft_id: str) -> Optional[Dict[str, Any]]:
        d = self._state.get("drafts", {}).get(draft_id)
        return _draft_with_preflight(d) if d else None

    def get_draft_version(self, draft_id: str, version_id: str) -> Dict[str, Any]:
        """Read an immutable saved version snapshot without modifying the active draft."""
        draft = self._state.get("drafts", {}).get(draft_id)
        if not draft:
            return {"ok": False, "error": f"draft not found: {draft_id}"}
        self._ensure_draft_meta(draft)
        cur_vid = str(draft.get("versionId") or "")
        cur_rev = max(1, int(draft.get("revision") or 1))
        req_vid = str(version_id or "").strip()
        if not req_vid:
            return {"ok": False, "error": "missing_version_id"}
        if req_vid == cur_vid:
            active = _draft_with_preflight(draft)
            return {
                "ok": True,
                "draftId": draft_id,
                "versionId": cur_vid,
                "currentVersionId": cur_vid,
                "currentRevision": cur_rev,
                "isHistoricalVersion": False,
                "name": active.get("name"),
                "status": active.get("status"),
                "parts": active.get("parts") or [],
                "studioPlacementPreflight": active["studioPlacementPreflight"],
                "localSaved": active["localSaved"],
                "previewRendered": active["previewRendered"],
                "studioApplied": active["studioApplied"],
                "hasManualChanges": active["hasManualChanges"],
                "draft": active,
            }
        target = next((v for v in (draft.get("versions") or []) if v.get("versionId") == req_vid), None)
        if not target:
            return {
                "ok": False,
                "error": "version_not_found",
                "draftId": draft_id,
                "versionId": req_vid,
                "currentVersionId": cur_vid,
                "currentRevision": cur_rev,
            }
        state = copy.deepcopy(target.get("state") or {})
        parts = state.get("parts") or []
        return {
            "ok": True,
            "draftId": draft_id,
            "versionId": req_vid,
            "versionNumber": target.get("versionNumber"),
            "label": target.get("label"),
            "note": target.get("note"),
            "author": target.get("author"),
            "savedAt": target.get("savedAt"),
            "currentVersionId": cur_vid,
            "currentRevision": cur_rev,
            "isHistoricalVersion": True,
            "name": state.get("name") or draft.get("name"),
            "status": draft.get("status") or "ready",
            "parts": parts,
            "studioPlacementPreflight": compute_studio_placement_preflight(parts),
            "localSaved": True,
            "previewRendered": False,
            "studioApplied": False,
            "hasManualChanges": False,
            "version": copy.deepcopy(target),
        }

    def find_draft_by_operation(
        self,
        operation_id: str,
        project_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        op_id = str(operation_id or "").strip()
        if not op_id:
            return None
        pid = str(project_id or "").strip()
        with self._lock:
            drafts = list(self._state.get("drafts", {}).values())
            for draft in reversed(drafts):
                if not isinstance(draft, dict):
                    continue
                if str(draft.get("operationId") or "").strip() != op_id:
                    continue
                draft_pid = str(draft.get("projectId") or "").strip()
                if pid and draft_pid and draft_pid != pid:
                    continue
                return _draft_with_preflight(draft)
        return None

    async def replace_in_place(
        self,
        bridge: Any,
        *,
        target_object_ids: List[str],
        draft_id: str,
        scope: str = "instance_only",
        register_to_library: bool = False,
        library: Any = None,
        expected_studio_id: str = "",
    ) -> Dict[str, Any]:
        if scope not in VALID_REPLACE_SCOPES:
            return {"ok": False, "error": f"invalid scope: {scope}"}
        if not target_object_ids:
            return {"ok": False, "error": "target_object_ids cannot be empty"}
        if scope == "instance_only" and len(target_object_ids) != 1:
            return {"ok": False, "error": "instance_only scope requires exactly 1 target_object_id"}
        draft = self.get_draft(draft_id)
        if not draft:
            return {"ok": False, "error": f"draft not found: {draft_id}"}
        if not draft["preflight"]["ok"]:
            return {"ok": False, "error": "draft failed preflight", "preflight": draft["preflight"]}
        luau = build_replace_in_place_luau(
            target_object_ids=target_object_ids,
            asset_name=draft["name"],
            asset_version_id=draft["versionId"],
            dimensions=draft["dimensions"],
            color_hex=draft["colorHex"],
            origin_anchor=draft["originAnchor"],
            collision_mode=draft["collisionMode"],
            vfx_sockets=draft["vfxSockets"],
            scope=scope,
            parts=draft.get("parts") or None,
            procedural_type=str(draft.get("proceduralType") or ""),
            tree_recipe=draft.get("treeRecipe"),
        )
        sid, live_place_file = await _single_studio_info(bridge)
        if not sid:
            return {"ok": False, "error": "请先连接唯一的 Studio。"}
        if expected_studio_id and sid != expected_studio_id:
            return {"ok": False, "error": f"工程已切换（期望 {expected_studio_id}，当前 {sid}），已阻止跨工程写回。"}
        raw = await bridge.execute_luau(luau, studio_id=sid)
        parsed = _extract_bridge_json(raw) or {}
        if not parsed.get("ok"):
            return {"ok": False, "error": parsed.get("error") or "studio_replace_failed", "raw": parsed}
        replaced = list(parsed.get("replaced") or [])
        blocked = list(parsed.get("blocked") or [])
        missing = list(parsed.get("missing") or [])
        if not replaced or not all(r.get("previous") and r.get("after") and
                                   r["after"].get("versionId") == draft["versionId"] and
                                   r["after"].get("objectId") == r.get("objectId") in target_object_ids for r in replaced):
            return {"ok": False, "error": "未验证资产替换。", "blocked": blocked, "missing": missing}
        rep_id = f"rep_{uuid.uuid4().hex[:8]}"
        record = {
            "replacementId": rep_id,
            "draftId": draft_id,
            "versionId": draft["versionId"],
            "scope": scope,
            "targetObjectIds": list(target_object_ids),
            "studioId": sid,
            "placeFile": live_place_file,
            "after": {r["objectId"]: r["after"] for r in replaced},
            "previousVersions": [r.get("previous") for r in replaced if isinstance(r.get("previous"), dict)],
            "blocked": blocked,
            "missing": missing,
            "rolledBack": False,
            "createdAt": _now_iso(),
        }
        if replaced:
            self._state.setdefault("replacements", []).append(record)
            self._save()
        lib_entry = None
        if register_to_library and library is not None and replaced:
            lib_entry = library.register_asset({
                "assetId": f"wb_{draft['versionId']}",
                "name": f"{draft['name']} ({draft['versionId']})",
                "category": draft["category"],
                "size": draft["dimensions"],
                "color": draft["colorHex"],
                "tags": list(draft.get("tags") or []) + ["workbench", draft["versionId"]],
                "source": "workbench_modeling",
                "metadata": {"draftId": draft_id, "versionId": draft["versionId"], "vfxSockets": draft["vfxSockets"]},
            })
        return {
            "ok": True,
            "replacementId": rep_id,
            "scope": scope,
            "replaced": replaced,
            "blocked": blocked,
            "missing": missing,
            "libraryEntry": lib_entry,
        }

    @staticmethod
    def _part_field_differs(p1: Dict[str, Any], p2: Dict[str, Any], field: str) -> bool:
        if field == "color":
            return str(p1.get("color") or "").lower() != str(p2.get("color") or "").lower()
        if field == "size":
            return not _vec_close(p1.get("size"), p2.get("size"), 0.02)
        if field == "pos":
            return not _vec_close(p1.get("pos"), p2.get("pos"), 0.05)
        if field == "rot":
            return not _vec_close(p1.get("rot"), p2.get("rot"), 0.02)
        if field == "transparency":
            try:
                t1 = float(p1.get("transparency", 0.0) or 0.0)
                t2 = float(p2.get("transparency", 0.0) or 0.0)
            except (TypeError, ValueError):
                return True
            if not (math.isfinite(t1) and math.isfinite(t2)):
                return True
            return abs(t1 - t2) > 0.02
        if field == "shape":
            return str(p1.get("shape") or "block") != str(p2.get("shape") or "block")
        if field == "material":
            return str(p1.get("material") or "") != str(p2.get("material") or "")
        if field == "parent":
            return str(p1.get("parent") or "") != str(p2.get("parent") or "")
        return False

    @classmethod
    def _part_changed_fields(cls, p1: Dict[str, Any], p2: Dict[str, Any]) -> List[str]:
        return [
            fld for fld in ("color", "size", "pos", "rot", "transparency", "shape", "material", "parent")
            if cls._part_field_differs(p1, p2, fld)
        ]

    @classmethod
    def _snapshot_parts_match(cls, expected_snap: Any, actual_snap: Any) -> bool:
        if not isinstance(expected_snap, dict) or not isinstance(actual_snap, dict):
            return False
        exp_oid = str(expected_snap.get("objectId") or "").strip()
        if exp_oid and str(actual_snap.get("objectId") or "").strip() != exp_oid:
            return False
        exp_path = str(expected_snap.get("path") or "").strip()
        if exp_path and str(actual_snap.get("path") or "").strip() != exp_path:
            return False
        exp_pivot = expected_snap.get("pivot")
        if isinstance(exp_pivot, (list, tuple)) and len(exp_pivot) > 0:
            if not _vec_close(exp_pivot, actual_snap.get("pivot"), 0.02):
                return False
        exp_sockets = expected_snap.get("sockets")
        if isinstance(exp_sockets, list):
            act_sockets = actual_snap.get("sockets")
            if not isinstance(act_sockets, list) or len(exp_sockets) != len(act_sockets):
                return False
            act_sock_by_name = {
                str(s.get("name") or ""): s
                for s in act_sockets
                if isinstance(s, dict) and s.get("name")
            }
            for es in exp_sockets:
                if not isinstance(es, dict):
                    return False
                sname = str(es.get("name") or "")
                a_s = act_sock_by_name.get(sname)
                if not a_s:
                    return False
                if isinstance(es.get("offset"), (list, tuple)) and not _vec_close(es.get("offset"), a_s.get("offset"), 0.02):
                    return False
        exp_parts = expected_snap.get("parts")
        act_parts = actual_snap.get("parts")
        if not isinstance(exp_parts, list) or not isinstance(act_parts, list) or len(exp_parts) != len(act_parts):
            return False
        act_by_name = {str(p.get("name") or ""): p for p in act_parts if isinstance(p, dict) and p.get("name")}
        for ep in exp_parts:
            if not isinstance(ep, dict):
                return False
            pname = str(ep.get("name") or "")
            ap = act_by_name.get(pname)
            if not ap:
                return False
            if cls._part_changed_fields(ep, ap):
                return False
        return True

    def record_studio_baseline(
        self,
        snap: Dict[str, Any],
        *,
        studio_id: str = "",
        from_writeback: bool = False,
        previous_parts: Optional[List[Dict[str, Any]]] = None,
    ) -> str:
        if not isinstance(snap, dict) or not snap.get("ok"):
            return ""
        with self._lock:
            baselines = self._state.setdefault("studioBaselines", {})
            oid = str(snap.get("objectId") or "").strip()
            path = str(snap.get("path") or "").strip()
            new_parts = copy.deepcopy(snap.get("parts") or [])
            new_names = {str(p.get("name") or "") for p in new_parts if isinstance(p, dict) and p.get("name")}
            ver_id = f"bl_{uuid.uuid4().hex[:10]}"
            prev_entry = baselines.get(f"oid:{oid}") or baselines.get(f"path:{path}")
            drift_parts: Dict[str, Dict[str, Any]] = {}
            writeback_drift_parts: Dict[str, Dict[str, Any]] = {}
            structural_drift: Dict[str, Any] = {}
            if from_writeback:
                prev_source = previous_parts if isinstance(previous_parts, list) else (prev_entry.get("parts") if isinstance(prev_entry, dict) else [])
                prev_by_name = {str(p.get("name") or ""): p for p in (prev_source or []) if isinstance(p, dict) and p.get("name")}
                if isinstance(prev_entry, dict):
                    writeback_drift_parts = copy.deepcopy(prev_entry.get("writebackDriftParts") or {})
                    structural_drift = copy.deepcopy(prev_entry.get("structuralDrift") or {})
                for np in new_parts:
                    if not isinstance(np, dict):
                        continue
                    pname = str(np.get("name") or "")
                    op = prev_by_name.get(pname)
                    if not op:
                        continue
                    changed = self._part_changed_fields(op, np)
                    if changed:
                        existing = writeback_drift_parts.get(pname)
                        if isinstance(existing, dict) and isinstance(existing.get("before"), dict):
                            prev_fields = list(existing.get("changedFields") or [])
                            writeback_drift_parts[pname] = {
                                "before": existing["before"],
                                "current": copy.deepcopy(np),
                                "changedFields": sorted(set(prev_fields) | set(changed)),
                            }
                        else:
                            writeback_drift_parts[pname] = {
                                "before": copy.deepcopy(op),
                                "current": copy.deepcopy(np),
                                "changedFields": changed,
                            }
            elif isinstance(prev_entry, dict):
                # Preserve earlier external drift so a later reload never silently authorizes an older stale draft
                drift_parts = copy.deepcopy(prev_entry.get("externalDriftParts") or {})
                structural_drift = copy.deepcopy(prev_entry.get("structuralDrift") or {})
                prev_by_name = {str(p.get("name") or ""): p for p in (prev_entry.get("parts") or []) if isinstance(p, dict) and p.get("name")}
                prev_names = set(prev_by_name.keys())
                added_names = sorted(new_names - prev_names)
                removed_names = sorted(prev_names - new_names)
                if added_names or removed_names:
                    prev_added = list(structural_drift.get("addedParts") or [])
                    prev_removed = list(structural_drift.get("removedParts") or [])
                    structural_drift["addedParts"] = sorted(set(prev_added) | set(added_names))
                    structural_drift["removedParts"] = sorted(set(prev_removed) | set(removed_names))
                prev_path = str(prev_entry.get("path") or "").strip()
                if prev_path and path and prev_path != path:
                    structural_drift["pathChanged"] = True
                    structural_drift["prevPath"] = prev_path
                    structural_drift["currentPath"] = path
                for np in new_parts:
                    if not isinstance(np, dict):
                        continue
                    pname = str(np.get("name") or "")
                    op = prev_by_name.get(pname)
                    if not op:
                        continue
                    changed = self._part_changed_fields(op, np)
                    if changed:
                        existing = drift_parts.get(pname)
                        if isinstance(existing, dict) and isinstance(existing.get("before"), dict):
                            prev_fields = list(existing.get("changedFields") or [])
                            drift_parts[pname] = {
                                "before": existing["before"],
                                "current": copy.deepcopy(np),
                                "changedFields": sorted(set(prev_fields) | set(changed)),
                            }
                        else:
                            drift_parts[pname] = {
                                "before": copy.deepcopy(op),
                                "current": copy.deepcopy(np),
                                "changedFields": changed,
                            }
            entry = {
                "baselineVersionId": ver_id,
                "studioId": str(studio_id or snap.get("studioId") or ""),
                "path": path,
                "pivot": copy.deepcopy(snap.get("pivot") or []),
                "parts": new_parts,
                "externalDriftParts": drift_parts,
                "writebackDriftParts": writeback_drift_parts,
                "structuralDrift": structural_drift,
            }
            if oid:
                baselines[f"oid:{oid}"] = entry
            if path:
                baselines[f"path:{path}"] = entry
            self._save()
            return ver_id

    async def apply_stage_parts_in_place(
        self,
        bridge: Any,
        *,
        target_object_id: str = "",
        target_path: str = "",
        parts: List[Dict[str, Any]],
        sockets: Optional[List[Dict[str, Any]]] = None,
        scale_xyz: Optional[List[float]] = None,
        tint_hex: str = "",
        selected_part_name: str = "",
        scope: str = "instance_only",
        register_to_library: bool = False,
        asset_name: str = "",
        library: Any = None,
        expected_snapshot: Optional[Dict[str, Any]] = None,
        allow_delete_unlisted: bool = False,
        baseline_version_id: str = "",
        expected_studio_id: str = "",
        idempotency_key: str = "",
    ) -> Dict[str, Any]:
        idem_k = str(idempotency_key or "").strip()
        if idem_k:
            cached = (self._state.get("idempotencyReceipts") or {}).get(idem_k)
            if isinstance(cached, dict):
                return {**copy.deepcopy(cached), "alreadyExecuted": True}
        if scope != "instance_only":
            return {"ok": False, "error": "单物件多部件精修仅支持 instance_only（仅替换当前实例，不影响同款物件）。"}
        oid = str(target_object_id or "").strip()
        tpath = str(target_path or "").strip()
        if not oid and not tpath:
            return {"ok": False, "error": "缺少目标物件 ID 或路径。"}
        if tpath and not tpath.startswith("Workspace."):
            return {"ok": False, "error": "目标路径必须位于 Workspace 下。"}
        if not isinstance(parts, list) or not parts:
            return {"ok": False, "error": "部件列表不能为空。"}
        if len(parts) > 64:
            return {"ok": False, "error": "部件数量超过 64 上限，暂不支持原位写回。"}
        sx, sy, sz = 1.0, 1.0, 1.0
        if isinstance(scale_xyz, (list, tuple)) and len(scale_xyz) == 3:
            try:
                sx, sy, sz = (float(scale_xyz[0]), float(scale_xyz[1]), float(scale_xyz[2]))
            except (TypeError, ValueError):
                return {"ok": False, "error": "缩放比例必须为有效数字。"}
            if not (math.isfinite(sx) and math.isfinite(sy) and math.isfinite(sz)):
                return {"ok": False, "error": "缩放比例不能为 NaN 或 Inf。"}
            if min(sx, sy, sz) <= 0.05 or max(sx, sy, sz) > 20.0:
                return {"ok": False, "error": "缩放比例超出允许范围 (0.05..20)。"}
        tint = str(tint_hex or "").strip().lower()
        if tint and not _HEX_COLOR_RE.match(tint):
            return {"ok": False, "error": f"无效的染色十六进制值: {tint}"}
        sel = str(selected_part_name or "").strip()
        baked_parts: List[Dict[str, Any]] = []
        seen_part_names: set[str] = set()
        for idx, pt in enumerate(parts):
            if not isinstance(pt, dict):
                return {"ok": False, "error": f"第 {idx + 1} 个部件格式无效。"}
            pname = str(pt.get("name") or "").strip()
            if not pname:
                return {"ok": False, "error": f"第 {idx + 1} 个部件缺少名称。"}
            if pname in seen_part_names:
                return {"ok": False, "error": f"部件列表存在同名部件「{pname}」，无法安全原位写回。"}
            seen_part_names.add(pname)
            raw_size = pt.get("size")
            raw_pos = pt.get("pos") or [0.0, 0.0, 0.0]
            raw_rot = pt.get("rot") or [0.0, 0.0, 0.0]
            if not isinstance(raw_size, (list, tuple)) or len(raw_size) != 3:
                return {"ok": False, "error": f"部件 {pname} 缺少有效尺寸。"}
            if not isinstance(raw_pos, (list, tuple)) or len(raw_pos) != 3:
                return {"ok": False, "error": f"部件 {pname} 缺少有效位置。"}
            if not isinstance(raw_rot, (list, tuple)) or len(raw_rot) != 3:
                return {"ok": False, "error": f"部件 {pname} 缺少有效旋转。"}
            try:
                sz_raw_f = [float(raw_size[i]) for i in range(3)]
                pos_raw_f = [float(raw_pos[i]) for i in range(3)]
                rot_raw_f = [float(raw_rot[i]) for i in range(3)]
                trans_raw_f = float(pt.get("transparency", 0.0) or 0.0)
            except (TypeError, ValueError):
                return {"ok": False, "error": f"部件 {pname} 含无效数值字段。"}
            if not all(math.isfinite(v) for v in (*sz_raw_f, *pos_raw_f, *rot_raw_f, trans_raw_f)):
                return {"ok": False, "error": f"部件 {pname} 数值字段不能为 NaN 或 Inf。"}
            sz_baked = [
                round(sz_raw_f[0] * sx, 4),
                round(sz_raw_f[1] * sy, 4),
                round(sz_raw_f[2] * sz, 4),
            ]
            if any(v <= 0.02 or v > 500.0 for v in sz_baked):
                return {"ok": False, "error": f"部件 {pname} 尺寸超出允许范围 (0.02..500)。"}
            pos_baked = [
                round(pos_raw_f[0] * sx, 4),
                round(pos_raw_f[1] * sy, 4),
                round(pos_raw_f[2] * sz, 4),
            ]
            rot_baked = [round(rot_raw_f[0], 5), round(rot_raw_f[1], 5), round(rot_raw_f[2], 5)]
            raw_col = pt.get("color")
            if raw_col is not None and str(raw_col).strip() != "":
                col = str(raw_col).strip().lower()
                if not _HEX_COLOR_RE.match(col):
                    return {"ok": False, "error": f"部件 {pname} 颜色十六进制值无效: {col}"}
            else:
                col = "#c8a97e"
            if tint and (not sel or sel == pname):
                col = tint
            baked_item: Dict[str, Any] = {
                "name": pname,
                "size": sz_baked,
                "pos": pos_baked,
                "rot": rot_baked,
                "color": col,
                "transparency": max(0.0, min(1.0, trans_raw_f)),
                "shape": str(pt.get("shape") or "block"),
            }
            if pt.get("material"):
                baked_item["material"] = str(pt["material"])
            if pt.get("parent"):
                baked_item["parent"] = str(pt["parent"])
            baked_parts.append(baked_item)
        baked_sockets: List[Dict[str, Any]] = []
        for sk in (sockets or []):
            if not isinstance(sk, dict):
                continue
            sname = str(sk.get("name") or "").strip()
            off = sk.get("offset") or [0.0, 0.0, 0.0]
            if sname and isinstance(off, (list, tuple)) and len(off) == 3:
                try:
                    off_f = [float(off[i]) for i in range(3)]
                except (TypeError, ValueError):
                    return {"ok": False, "error": f"挂点 {sname} 偏移值无效。"}
                if not all(math.isfinite(v) for v in off_f):
                    return {"ok": False, "error": f"挂点 {sname} 偏移值不能为 NaN 或 Inf。"}
                baked_sockets.append({
                    "name": sname,
                    "offset": [round(off_f[0] * sx, 4), round(off_f[1] * sy, 4), round(off_f[2] * sz, 4)],
                })
        sid = await _single_studio(bridge)
        if not sid:
            return {"ok": False, "error": "请先连接唯一的 Studio。"}
        if expected_studio_id and sid != str(expected_studio_id).strip():
            return {
                "ok": False,
                "error": "studio_mismatch",
                "message": f"当前连接的 Studio（{sid}）与载入快照时的 Studio（{expected_studio_id}）不一致，已阻止跨工程写回。",
            }
        baselines = self._state.get("studioBaselines") or {}
        stored_baseline = baselines.get(f"oid:{oid}") or baselines.get(f"path:{tpath}")
        if isinstance(stored_baseline, dict) and stored_baseline.get("studioId") and str(stored_baseline["studioId"]) != sid:
            return {
                "ok": False,
                "error": "studio_mismatch",
                "message": f"当前连接的 Studio（{sid}）与基线快照所属 Studio（{stored_baseline['studioId']}）不一致，已阻止跨工程写回。",
            }
        if (
            baseline_version_id
            and isinstance(stored_baseline, dict)
            and stored_baseline.get("baselineVersionId")
            and str(baseline_version_id).strip() != str(stored_baseline["baselineVersionId"])
        ):
            return {
                "ok": False,
                "error": "baseline_version_mismatch",
                "message": "当前草稿基线版本已过期，实机对象已更新或重新载入，请先同步最新快照后再写回。",
            }
        eff_expected = expected_snapshot or stored_baseline
        # Reject stale draft that reverts a part changed externally between reloads, or reverts a prior writeback without a matching baselineVersionId
        if expected_snapshot is None and isinstance(stored_baseline, dict):
            drift_sources = []
            if stored_baseline.get("externalDriftParts"):
                drift_sources.append(("external", stored_baseline["externalDriftParts"]))
            if not baseline_version_id and stored_baseline.get("writebackDriftParts"):
                drift_sources.append(("writeback", stored_baseline["writebackDriftParts"]))
            for kind, drift_map in drift_sources:
                for bp in baked_parts:
                    dinfo = drift_map.get(bp["name"])
                    if not isinstance(dinfo, dict):
                        continue
                    old_p = dinfo.get("before") or {}
                    cur_p = dinfo.get("current") or {}
                    fields_to_check = dinfo.get("changedFields") or ("color", "size", "pos", "rot", "transparency", "shape", "material", "parent")
                    for fld in fields_to_check:
                        if (
                            self._part_field_differs(old_p, cur_p, fld)
                            and not self._part_field_differs(bp, old_p, fld)
                            and self._part_field_differs(bp, cur_p, fld)
                        ):
                            if kind == "writeback":
                                return {
                                    "ok": False,
                                    "error": "baseline_version_mismatch",
                                    "message": f"部件 {bp['name']}（{fld}）将回退上一次已写回的改动，当前草稿基于旧基线，请先同步最新快照后再写回。",
                                }
                            return {
                                "ok": False,
                                "error": f"实机部件 {bp['name']} 在重载前已被人工修改（{fld}），当前草稿基于旧基线，为避免覆盖人工改动已阻止写回。",
                            }
            s_drift = stored_baseline.get("structuralDrift")
            if not str(baseline_version_id or "").strip() and isinstance(s_drift, dict) and (
                s_drift.get("addedParts") or s_drift.get("removedParts") or s_drift.get("pathChanged")
            ):
                return {
                    "ok": False,
                    "error": "baseline_version_mismatch",
                    "message": "实机目标结构（部件增删/重命名或父路径）已发生变更，当前草稿未携带最新 baselineVersionId，已阻止写回。",
                    "structuralDrift": copy.deepcopy(s_drift),
                }
            # Enforce optimistic lock whenever a studio baseline exists (blocks third-value stale-draft overwrites)
            if stored_baseline.get("baselineVersionId") and not str(baseline_version_id or "").strip():
                return {
                    "ok": False,
                    "error": "baseline_version_mismatch",
                    "message": "实机对象已有同步基线，缺少 baselineVersionId，请先同步最新快照后再提交写回。",
                }
        # Pre-write sibling check: do not silently destroy unlisted Studio parts unless explicitly allowed
        if not allow_delete_unlisted:
            try:
                pre_luau = build_studio_mesh_snapshot_luau(path=tpath, object_id=oid, assign_id=False)
                pre_raw = await bridge.execute_luau(pre_luau, studio_id=sid)
                pre_snap = _extract_bridge_json(pre_raw) or {}
                if pre_snap.get("ok") and isinstance(pre_snap.get("parts"), list):
                    if pre_snap.get("isSingleMesh") and len(baked_parts) > 1:
                        return {
                            "ok": False,
                            "error": "当前目标是单一 MeshPart，不支持拆分为多部件局部写回，请改用整体缩放/染色或替换整件模型。",
                            "raw": pre_snap,
                        }
                    unlisted = [
                        str(p.get("name") or "")
                        for p in pre_snap["parts"]
                        if isinstance(p, dict) and str(p.get("name") or "") and str(p.get("name") or "") not in seen_part_names
                    ]
                    if unlisted:
                        return {
                            "ok": False,
                            "error": f"实机目标存在工作台未载入的新增部件（{'、'.join(unlisted[:4])}），为避免覆盖人工修改已拒绝写回。",
                            "unlistedParts": unlisted,
                        }
            except Exception as exc:
                return {
                    "ok": False,
                    "error": f"写回前实机快照预检失败，已阻止覆盖: {exc}",
                }
        version_id = f"ver_{uuid.uuid4().hex[:8]}"
        cmd_payload: Dict[str, Any] = {
            "objectId": oid,
            "path": tpath,
            "parts": baked_parts,
            "sockets": baked_sockets,
            "versionId": version_id,
            "scope": scope,
            "restore": False,
        }
        if isinstance(eff_expected, dict) and eff_expected.get("parts"):
            cmd_payload["expected"] = eff_expected
        luau = _stage_parts_command(cmd_payload)
        raw = await bridge.execute_luau(luau, studio_id=sid)
        parsed = _extract_bridge_json(raw) or {}
        if not parsed.get("ok"):
            err = parsed.get("error") or "studio_stage_parts_apply_failed"
            if err == "conflict":
                return {"ok": False, "error": "实机目标在载入后已被修改，为避免覆盖人工改动已阻止写回，请先重新同步实机快照。", "raw": parsed}
            if err == "single_mesh_split_unsupported":
                return {"ok": False, "error": "当前目标是单一 MeshPart，不支持拆分为多部件局部写回，请改用整体缩放/染色或替换整件模型。", "raw": parsed}
            if err == "part_count_exceeds_limit":
                return {"ok": False, "error": "实机目标部件超过 64 个已被截断，为避免覆盖未载入部件已拒绝写回。", "raw": parsed}
            if err == "duplicate_part_names_unsupported":
                return {"ok": False, "error": "实机目标存在同名部件，无法安全按名称局部写回。", "raw": parsed}
            if err == "object_id_not_found":
                return {"ok": False, "error": "目标物件 ID 已失效或不存在，已拒绝按路径降级写回。", "raw": parsed}
            return {"ok": False, "error": err, "raw": parsed}
        prev_snap = parsed.get("previous")
        after_snap = parsed.get("after")
        if not isinstance(prev_snap, dict) or not isinstance(after_snap, dict) or not parsed.get("pivotPreserved"):
            return {"ok": False, "error": "未验证原位坐标保持或回读结果不完整。", "raw": parsed}
        resolved_oid = str(after_snap.get("objectId") or oid)
        resolved_path = str(after_snap.get("path") or tpath)
        readback_err = ""
        if oid and after_snap.get("objectId") and str(after_snap.get("objectId")) != oid:
            readback_err = "回读校验失败：写回目标物件 ID 与请求不一致。"
        elif not oid and tpath and after_snap.get("path") and str(after_snap.get("path")) != tpath:
            readback_err = "回读校验失败：写回目标路径与请求不一致。"
        if not readback_err:
            after_by_name = {str(p.get("name")): p for p in (after_snap.get("parts") or []) if isinstance(p, dict)}
            for bp in baked_parts:
                ap = after_by_name.get(bp["name"])
                if not ap:
                    readback_err = f"回读校验失败：缺少部件 {bp['name']}。"
                    break
                asize = ap.get("size")
                if not _vec_close(asize, bp["size"], 0.02):
                    readback_err = f"回读校验失败：部件 {bp['name']} 尺寸未对齐。"
                    break
                apos = ap.get("pos")
                if not isinstance(apos, (list, tuple)) or len(apos) != 3 or not _vec_close(apos, bp["pos"], 0.05):
                    readback_err = f"回读校验失败：部件 {bp['name']} 位置缺失或未对齐。"
                    break
                arot = ap.get("rot")
                if not isinstance(arot, (list, tuple)) or len(arot) != 3 or not _vec_close(arot, bp["rot"], 0.02):
                    readback_err = f"回读校验失败：部件 {bp['name']} 旋转缺失或未对齐。"
                    break
                if str(ap.get("color") or "").lower() != bp["color"].lower():
                    readback_err = f"回读校验失败：部件 {bp['name']} 颜色未对齐。"
                    break
                if "transparency" not in ap or ap.get("transparency") is None:
                    readback_err = f"回读校验失败：部件 {bp['name']} 透明度缺失。"
                    break
                try:
                    atrans = float(ap.get("transparency"))
                except (TypeError, ValueError):
                    atrans = math.nan
                if not math.isfinite(atrans) or abs(atrans - float(bp["transparency"])) > 0.02:
                    readback_err = f"回读校验失败：部件 {bp['name']} 透明度未对齐。"
                    break
                if bp["shape"] in ("block", "ball", "cylinder", "wedge"):
                    ashape = ap.get("shape")
                    if not ashape or str(ashape) != bp["shape"]:
                        readback_err = f"回读校验失败：部件 {bp['name']} 形状缺失或未对齐。"
                        break
        if readback_err:
            # Auto-rollback to previous snapshot and persist recovery record honestly even on rollback failure/timeout/mismatch
            rolled_back = False
            rollback_status = "rollback_failed"
            rb_error = ""
            try:
                rb_luau = _stage_parts_command({
                    "objectId": resolved_oid,
                    "path": resolved_path,
                    "parts": prev_snap.get("parts") or [],
                    "sockets": prev_snap.get("sockets") or [],
                    "versionId": f"rb_{version_id}",
                    "scope": scope,
                    "restore": True,
                })
                rb_raw = await bridge.execute_luau(rb_luau, studio_id=sid)
                rb_parsed = _extract_bridge_json(rb_raw) or {}
                if rb_parsed.get("ok") is True:
                    if self._snapshot_parts_match(prev_snap, rb_parsed.get("after")):
                        rolled_back = True
                        rollback_status = "restored"
                    else:
                        rolled_back = False
                        rollback_status = "rollback_mismatch"
                        rb_error = "rollback_after_mismatch"
                else:
                    rb_error = str(rb_parsed.get("error") or "rollback_rejected")
                    rollback_status = "rollback_failed"
            except Exception as exc:
                rb_error = str(exc) or "rollback_timeout"
                rollback_status = "unverified"
            rep_id = f"rep_{uuid.uuid4().hex[:8]}"
            recovery_record = {
                "replacementId": rep_id,
                "kind": "stage_parts",
                "versionId": version_id,
                "scope": scope,
                "targetObjectId": resolved_oid,
                "targetPath": resolved_path,
                "targetObjectIds": [resolved_oid] if resolved_oid else [],
                "studioId": sid,
                "previous": copy.deepcopy(prev_snap),
                "after": copy.deepcopy(after_snap),
                "pivotPreserved": bool(parsed.get("pivotPreserved")),
                "status": "restored" if rolled_back else rollback_status,
                "rolledBack": rolled_back,
                "rollbackStatus": rollback_status,
                "rollbackError": rb_error,
                "readbackError": readback_err,
                "createdAt": _now_iso(),
            }
            with self._lock:
                self._state.setdefault("replacements", []).append(recovery_record)
                self._save()
            return {
                "ok": False,
                "replacementId": rep_id,
                "error": readback_err,
                "rolledBack": rolled_back,
                "rollbackStatus": rollback_status,
                "rollbackError": rb_error,
                "raw": parsed,
            }
        # Advance stored baseline after verified writeback so consecutive tweaks succeed
        new_baseline_ver = self.record_studio_baseline(
            {**after_snap, "ok": True, "objectId": resolved_oid, "path": resolved_path},
            studio_id=sid,
            from_writeback=True,
            previous_parts=prev_snap.get("parts") if isinstance(prev_snap, dict) else None,
        )
        stage_diff = _compute_stage_parts_diff(prev_snap, after_snap)
        rep_id = f"rep_{uuid.uuid4().hex[:8]}"
        record = {
            "replacementId": rep_id,
            "kind": "stage_parts",
            "versionId": version_id,
            "scope": scope,
            "targetObjectId": resolved_oid,
            "targetPath": resolved_path,
            "targetObjectIds": [resolved_oid] if resolved_oid else [],
            "studioId": sid,
            "previous": prev_snap,
            "after": after_snap,
            "diff": stage_diff,
            "pivotPreserved": True,
            "rolledBack": False,
            "createdAt": _now_iso(),
        }
        with self._lock:
            self._state.setdefault("replacements", []).append(record)
            if idem_k:
                receipts = self._state.setdefault("idempotencyReceipts", {})
                receipts[idem_k] = {
                    "ok": True,
                    "replacementId": rep_id,
                    "kind": "stage_parts",
                    "scope": scope,
                    "targetObjectId": resolved_oid,
                    "targetPath": resolved_path,
                    "studioId": sid,
                    "baselineVersionId": new_baseline_ver,
                    "pivotPreserved": True,
                    "readbackVerified": True,
                }
                if len(receipts) > 100:
                    for old_k in list(receipts.keys())[: len(receipts) - 100]:
                        receipts.pop(old_k, None)
            self._save()
        lib_entry = None
        if register_to_library and library is not None:
            lib_entry = library.register_asset({
                "assetId": f"wb_{version_id}",
                "name": f"{asset_name or after_snap.get('name') or 'RefinedAsset'} ({version_id})",
                "category": "props",
                "tags": ["workbench", "stage_parts", version_id],
                "source": "workbench_stage_parts",
                "metadata": {"versionId": version_id, "parts": baked_parts, "sockets": baked_sockets},
            })
        return {
            "ok": True,
            "replacementId": rep_id,
            "kind": "stage_parts",
            "scope": scope,
            "targetObjectId": resolved_oid,
            "targetPath": resolved_path,
            "studioId": sid,
            "baselineVersionId": new_baseline_ver,
            "pivotPreserved": True,
            "readbackVerified": True,
            "alreadyExecuted": False,
            "previous": prev_snap,
            "after": after_snap,
            "diff": stage_diff,
            "libraryEntry": lib_entry,
        }

    def reload_state(self) -> None:
        with self._lock:
            self._state = _load_json_or_backup(self.path, {"drafts": {}, "replacements": []})

    async def patch_instance_parts_in_place(
        self,
        bridge: Any,
        *,
        target_object_id: str,
        patch_parts: List[Dict[str, Any]],
        target_path: str = "",
        expected_studio_id: str = "",
        expected_project_id: str = "",
        instance_refs: Optional[Dict[str, Any]] = None,
        idempotency_key: str = "",
        draft_id: str = "",
        draft_version_id: str = "",
    ) -> Dict[str, Any]:
        """Surgically patch ONLY specified fields of specified parts on ONE live instance.

        Preserves all unlisted parts (e.g. manual blue roof), preserves VFX Attachments
        on the instance, preserves the latest manual Studio pivot/position, and enforces
        lock + cross-project + idempotency checks.
        """
        oid = str(target_object_id or "").strip()
        if not oid:
            return {
                "ok": False,
                "error": "missing_target_object_id",
                "recovery": _make_recovery(
                    stage="resolve_target",
                    preserved="实机与本地草稿均未修改",
                    next_actions=["先选中一个具有稳定 objectId 的地图实例"],
                ),
            }
        if not isinstance(patch_parts, list) or not patch_parts:
            return {
                "ok": False,
                "error": "empty_part_patches",
                "recovery": _make_recovery(
                    stage="validate_patch",
                    preserved="目标实例未修改",
                    next_actions=["至少指定一个部件与字段变更"],
                ),
            }
        idem_k = str(idempotency_key or "").strip()
        if idem_k:
            with self._lock:
                cached = (self._state.get("idempotencyReceipts") or {}).get(idem_k)
            if isinstance(cached, dict):
                return {**copy.deepcopy(cached), "alreadyExecuted": True}

        sanitized_patches: List[Dict[str, Any]] = []
        allowed_fields = {"color", "transparency", "size", "pos", "rot", "shape", "material"}
        for idx, item in enumerate(patch_parts):
            if not isinstance(item, dict):
                return {"ok": False, "error": f"invalid_patch_entry:{idx}"}
            pname = str(item.get("name") or "").strip()
            raw_fields = item.get("fields") if isinstance(item.get("fields"), dict) else {
                k: v for k, v in item.items() if k in allowed_fields
            }
            if not pname or not raw_fields:
                return {"ok": False, "error": f"invalid_patch_entry:{idx}"}
            clean_fields: Dict[str, Any] = {}
            for fk, fv in raw_fields.items():
                if fk not in allowed_fields:
                    continue
                if fk == "color":
                    hx = str(fv or "").strip().lower()
                    if not _HEX_COLOR_RE.match(hx):
                        return {"ok": False, "error": f"invalid_color:{pname}:{hx}"}
                    clean_fields["color"] = hx
                elif fk == "transparency":
                    tv = float(fv)
                    if not math.isfinite(tv):
                        return {"ok": False, "error": f"invalid_transparency:{pname}"}
                    clean_fields["transparency"] = max(0.0, min(1.0, tv))
                elif fk in ("size", "pos", "rot"):
                    if not isinstance(fv, (list, tuple)) or len(fv) != 3:
                        return {"ok": False, "error": f"invalid_{fk}:{pname}"}
                    vals = [float(x) for x in fv]
                    if not all(math.isfinite(x) for x in vals):
                        return {"ok": False, "error": f"non_finite_{fk}:{pname}"}
                    if fk == "size" and any(v <= 0.02 or v > 500.0 for v in vals):
                        return {"ok": False, "error": f"size_out_of_range:{pname}"}
                    clean_fields[fk] = vals
                elif fk == "shape":
                    clean_fields["shape"] = str(fv or "block").strip().lower()
                elif fk == "material":
                    clean_fields["material"] = str(fv or "SmoothPlastic").strip()
            if clean_fields:
                sanitized_patches.append({"name": pname, "fields": clean_fields})
        if not sanitized_patches:
            return {"ok": False, "error": "no_supported_patch_fields"}

        guard = await validate_studio_target_refs(
            [oid],
            bridge=bridge,
            instance_refs=instance_refs,
            expected_studio_id=expected_studio_id,
            expected_project_id=expected_project_id,
        )
        if not guard.get("ok"):
            return {
                **guard,
                "recovery": _make_recovery(
                    stage="validate_target",
                    preserved="原工程与其他实例均未修改",
                    not_done=[oid],
                    next_actions=["切回原 Studio 工程后再执行局部写回", "或重新在当前工程选定目标实例"],
                ),
            }
        sid = str(guard["liveStudioId"])
        version_id = f"patch_{uuid.uuid4().hex[:8]}"
        luau = _stage_parts_command({
            "objectId": oid,
            "path": str(target_path or "").strip(),
            "patchDiff": sanitized_patches,
            "versionId": version_id,
            "scope": "instance_only",
            "restore": False,
        })
        raw = await bridge.execute_luau(luau, studio_id=sid)
        parsed = _extract_bridge_json(raw) or {}
        if not parsed.get("ok"):
            err = str(parsed.get("error") or "patch_parts_failed")
            return {
                "ok": False,
                "error": err,
                "targetObjectId": oid,
                "raw": parsed,
                "recovery": _make_recovery(
                    stage="apply_patch",
                    preserved="未修改屋顶、其他部件、特效与位置",
                    not_done=[oid],
                    next_actions=["解锁目标实例后重试" if err == "locked" else "重新同步目标快照后重试"],
                ),
            }
        prev_snap = parsed.get("previous")
        after_snap = parsed.get("after")
        if not isinstance(prev_snap, dict) or not isinstance(after_snap, dict) or not parsed.get("pivotPreserved"):
            return {
                "ok": False,
                "error": "readback_incomplete",
                "targetObjectId": oid,
                "recovery": _make_recovery(
                    stage="readback_verify",
                    preserved="请核对目标当前属性",
                    not_done=[oid],
                    next_actions=["重新读取目标实例状态确认结果"],
                ),
            }
        # Independent readback verification on patched fields ONLY
        after_by_name = {str(p.get("name")): p for p in (after_snap.get("parts") or []) if isinstance(p, dict)}
        for sp in sanitized_patches:
            ap = after_by_name.get(sp["name"])
            if not ap:
                return {"ok": False, "error": f"readback_missing_part:{sp['name']}", "readbackVerified": False}
            for fk, fv in sp["fields"].items():
                if fk == "color" and str(ap.get("color") or "").lower() != str(fv).lower():
                    return {"ok": False, "error": f"readback_mismatch:{sp['name']}.color", "readbackVerified": False}
                if fk == "transparency" and abs(float(ap.get("transparency", 0.0) or 0.0) - float(fv)) > 0.02:
                    return {"ok": False, "error": f"readback_mismatch:{sp['name']}.transparency", "readbackVerified": False}
                if fk in ("size", "pos", "rot") and not _vec_close(ap.get(fk), fv, 0.05):
                    return {"ok": False, "error": f"readback_mismatch:{sp['name']}.{fk}", "readbackVerified": False}

        stage_diff = _compute_stage_parts_diff(prev_snap, after_snap)
        rep_id = f"rep_{uuid.uuid4().hex[:8]}"
        resolved_path = str(after_snap.get("path") or target_path or "")
        record = {
            "replacementId": rep_id,
            "kind": "stage_parts",
            "mode": "patch_diff",
            "draftId": str(draft_id or ""),
            "draftVersionId": str(draft_version_id or ""),
            "versionId": version_id,
            "scope": "instance_only",
            "targetObjectId": oid,
            "targetPath": resolved_path,
            "targetObjectIds": [oid],
            "studioId": sid,
            "placeFile": str(guard.get("livePlaceFile") or ""),
            "projectId": str(expected_project_id or ""),
            "previous": prev_snap,
            "after": after_snap,
            "diff": stage_diff,
            "pivotPreserved": True,
            "rolledBack": False,
            "createdAt": _now_iso(),
        }
        receipt = {
            "ok": True,
            "replacementId": rep_id,
            "kind": "patch_parts",
            "scope": "instance_only",
            "targetObjectId": oid,
            "targetPath": resolved_path,
            "studioId": sid,
            "pivotPreserved": True,
            "readbackVerified": True,
            "diff": stage_diff,
            "previous": prev_snap,
            "after": after_snap,
        }
        with self._lock:
            self._state.setdefault("replacements", []).append(record)
            if idem_k:
                receipts = self._state.setdefault("idempotencyReceipts", {})
                receipts[idem_k] = copy.deepcopy(receipt)
                if len(receipts) > 100:
                    for old_k in list(receipts.keys())[: len(receipts) - 100]:
                        receipts.pop(old_k, None)
            self._save()
        return {**receipt, "alreadyExecuted": False}

    async def rollback_replacement(
        self,
        bridge: Any,
        *,
        replacement_id: Optional[str] = None,
        target_object_id: Optional[str] = None,
        target_path: Optional[str] = None,
    ) -> Dict[str, Any]:
        records = self._state.get("replacements") or []
        req_oid = str(target_object_id or "").strip()
        req_path = str(target_path or "").strip()

        def _matches_target(rec: Dict[str, Any]) -> bool:
            if req_oid:
                rec_oids = set(rec.get("targetObjectIds") or [])
                if rec.get("targetObjectId"):
                    rec_oids.add(str(rec.get("targetObjectId")))
                return req_oid in rec_oids
            if req_path:
                return str(rec.get("targetPath") or "") == req_path
            return True

        target_rec = None
        if replacement_id:
            for r in reversed(records):
                if r.get("replacementId") == replacement_id:
                    if (req_oid or req_path) and not _matches_target(r):
                        return {"ok": False, "error": "rollback_target_mismatch", "replacementId": replacement_id}
                    target_rec = r
                    break
        elif req_oid or req_path:
            for r in reversed(records):
                if not r.get("rolledBack") and _matches_target(r):
                    target_rec = r
                    break
        else:
            for r in reversed(records):
                if not r.get("rolledBack"):
                    target_rec = r
                    break
        if not target_rec:
            return {
                "ok": False,
                "error": "no_rollback_target",
                "message": "没有找到可撤回的实例修改记录；可使用资产版本历史恢复。",
                "recovery": _make_recovery(
                    stage="locate_undo_record",
                    preserved="当前实例与人工修改均未变动",
                    next_actions=["前往草稿版本历史执行版本恢复 (versions/restore)", "或先重新同步当前实机状态"],
                ),
            }
        if target_rec.get("rolledBack"):
            return {"ok": False, "error": "already_rolled_back", "replacementId": target_rec["replacementId"]}
        sid, live_place_file = await _single_studio_info(bridge)
        rec_sid = str(target_rec.get("studioId") or "")
        rec_place = str(target_rec.get("placeFile") or "")
        same_place, same_place_err = (
            _compare_place_identity(rec_place, live_place_file)
            if (rec_place and live_place_file)
            else (False, "place_identity_unverified")
        )
        if target_rec.get("kind") == "stage_parts":
            previous = target_rec.get("previous")
            expected = target_rec.get("after")
            if not sid or sid != rec_sid or not isinstance(previous, dict) or not isinstance(expected, dict):
                return {
                    "ok": False,
                    "error": "无法核对原 Studio 或替换记录不完整，已保留现场。",
                    "rebindRequired": bool(sid and rec_sid and sid != rec_sid),
                    "recordedStudioId": rec_sid,
                    "liveStudioId": sid,
                    "recordedPlaceFile": rec_place,
                    "livePlaceFile": live_place_file,
                    "samePlaceFile": same_place,
                    "placeIdentityError": same_place_err,
                    "recovery": _make_recovery(
                        stage="validate_undo_studio",
                        preserved="目标实例与所有人工修改已保留",
                        next_actions=(
                            ["确认同一工程文件后执行显式 rebind_studio_session 再撤回", "或使用草稿版本历史恢复"]
                            if same_place
                            else ["切回原 Studio 工程后再撤回", "或使用草稿版本历史恢复"]
                        ),
                    ),
                }
            diff = target_rec.get("diff") or _compute_stage_parts_diff(previous, expected)
            touched_transform = bool(diff.get("addedParts") or diff.get("removedParts")) or any(
                ("pos" in (mp.get("fields") or []) or "rot" in (mp.get("fields") or []))
                for mp in (diff.get("modifiedParts") or [])
            )
            cmd_spec: Dict[str, Any] = {
                "objectId": target_rec.get("targetObjectId") or "",
                "path": target_rec.get("targetPath") or "",
                "pivot": previous.get("pivot"),
                "parts": previous.get("parts") or [],
                "sockets": previous.get("sockets") or [],
                "expected": expected,
                "restoreDiff": diff,
                "restore": True,
                "scope": target_rec.get("scope") or "instance_only",
            }
            if touched_transform:
                cmd_spec["expectedPivot"] = expected.get("pivot")
            else:
                cmd_spec["preservePivot"] = True
            raw = await bridge.execute_luau(_stage_parts_command(cmd_spec), studio_id=sid)
            parsed = _extract_bridge_json(raw) or {}
            if not parsed.get("ok") or not parsed.get("pivotPreserved"):
                return {
                    "ok": False,
                    "error": parsed.get("error") or "rollback_readback_failed",
                    "conflictPart": parsed.get("conflictPart"),
                    "conflictField": parsed.get("conflictField"),
                    "message": "目标已变化或恢复结果未确认，请核对人工修改。",
                    "recovery": _make_recovery(
                        stage="rollback_conflict",
                        preserved="检测到人工修改冲突，已保留当前实机内容",
                        next_actions=["人工核对冲突部件", "或使用草稿版本历史恢复"],
                    ),
                }
            target_rec["rolledBack"] = True
            target_rec["rolledBackAt"] = _now_iso()
            self._save()
            return {
                "ok": True,
                "replacementId": target_rec["replacementId"],
                "restored": [parsed.get("after")],
                "pivotPreserved": True,
                "readbackVerified": True,
                "revertedDiff": diff,
            }
        previous = {v["objectId"]: v for v in target_rec.get("previousVersions", [])}
        expected = target_rec.get("after") or {}
        if not sid or sid != rec_sid or not previous or previous.keys() != expected.keys():
            return {
                "ok": False,
                "error": "无法核对原 Studio 或替换记录不完整，已保留现场。",
                "rebindRequired": bool(sid and rec_sid and sid != rec_sid),
                "recordedStudioId": rec_sid,
                "liveStudioId": sid,
                "recordedPlaceFile": rec_place,
                "livePlaceFile": live_place_file,
                "samePlaceFile": same_place,
            }
        raw = await bridge.execute_luau(_asset_command({
            "ids": list(previous), "restore": previous, "expected": expected,
        }), studio_id=sid)
        parsed = _extract_bridge_json(raw) or {}
        restored = parsed.get("replaced") or []
        if not parsed.get("ok") or {r["objectId"] for r in restored} != set(previous):
            return {"ok": False, "error": parsed.get("error") or "rollback_readback_failed",
                    "message": "目标已变化或恢复结果未确认，请核对人工修改。"}
        target_rec["rolledBack"] = True
        target_rec["rolledBackAt"] = _now_iso()
        self._save()
        return {"ok": True, "replacementId": target_rec["replacementId"], "restored": restored}

    def _plan_rebind_replacements(
        self,
        *,
        live_sid: str,
        live_place: str,
        project_id: str = "",
        old_studio_id: str = "",
        target_object_ids: Optional[List[str]] = None,
        allow_unverified_basename: bool = False,
    ) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """Stage immutable rebind changes for replacement records without mutating state."""
        exp_pid = str(project_id or "").strip()
        filter_old = str(old_studio_id or "").strip()
        target_set = {str(x).strip() for x in (target_object_ids or []) if str(x).strip()}
        plan: List[Dict[str, Any]] = []
        skipped: List[Dict[str, Any]] = []
        for idx, rec in enumerate(self._state.get("replacements") or []):
            if not isinstance(rec, dict) or rec.get("rolledBack"):
                continue
            if target_set:
                rec_oids = {str(x).strip() for x in (rec.get("targetObjectIds") or []) if str(x).strip()}
                if rec.get("targetObjectId"):
                    rec_oids.add(str(rec.get("targetObjectId")).strip())
                if not (rec_oids & target_set):
                    continue
            rec_sid = str(rec.get("studioId") or "").strip()
            if filter_old and rec_sid != filter_old:
                continue
            if rec_sid == live_sid:
                continue
            rec_pid = str(rec.get("projectId") or "").strip()
            if exp_pid and rec_pid and rec_pid != exp_pid:
                skipped.append({
                    "replacementId": rec.get("replacementId"),
                    "reason": "project_mismatch",
                    "recordedProjectId": rec_pid,
                })
                continue
            rec_place = str(rec.get("placeFile") or "").strip()
            if rec_place:
                ok_place, place_err = _compare_place_identity(
                    rec_place,
                    live_place,
                    allow_unverified_basename=allow_unverified_basename,
                )
                if not ok_place:
                    skipped.append({
                        "replacementId": rec.get("replacementId"),
                        "reason": place_err,
                        "recordedPlaceFile": rec_place,
                        "livePlaceFile": live_place,
                    })
                    continue
            plan.append({
                "index": idx,
                "replacementId": str(rec.get("replacementId") or ""),
                "oldStudioId": rec_sid,
                "newStudioId": live_sid,
                "newPlaceFile": live_place,
            })
        return plan, skipped

    async def rebind_studio_session(
        self,
        bridge: Any,
        *,
        confirm_rebind: Any = False,
        expected_place_file: str = "",
        project_id: str = "",
        old_studio_id: str = "",
        target_object_ids: Optional[List[str]] = None,
        allow_unverified_basename: bool = False,
    ) -> Dict[str, Any]:
        """Explicitly rebind un-rolled-back replacement records to a reopened Studio session.

        NEVER runs automatically. Requires strict JSON boolean confirm_rebind is True,
        single connected Edit Studio, and full-path place match (never collapses distinct dirs to basename).
        """
        if not isinstance(confirm_rebind, bool):
            return {
                "ok": False,
                "error": "invalid_confirm_rebind_type",
                "message": "confirmRebind 必须是 JSON 布尔值 true（拒绝字符串或数字）。",
            }
        if confirm_rebind is not True:
            return {
                "ok": False,
                "error": "rebind_confirmation_required",
                "message": "重绑需要显式传入 confirmRebind=True 确认是同一工程文件。",
            }
        if bridge is None:
            return {"ok": False, "error": "studio_unavailable", "message": "Studio 未连接。"}
        studios = await bridge.list_studios(poll_attempts=1, poll_delay=0.06)
        usable = [s for s in (studios or []) if isinstance(s, dict) and s.get("id") and s.get("mode") != "Unavailable"]
        if len(usable) != 1:
            return {"ok": False, "error": "studio_unavailable", "message": "请先连接唯一的 Studio。"}
        st = usable[0]
        mode = str(st.get("mode") or "")
        if mode and mode != "Edit":
            return {"ok": False, "error": "studio_not_edit_mode", "message": f"需要 Edit 模式（当前 {mode}）。"}
        live_sid = str(st["id"])
        live_place = str(st.get("file") or st.get("placeName") or st.get("name") or "").strip()
        exp_place = str(expected_place_file or "").strip()
        if exp_place:
            ok_exp, exp_err = _compare_place_identity(
                exp_place,
                live_place,
                allow_unverified_basename=allow_unverified_basename,
            )
            if not ok_exp:
                return {
                    "ok": False,
                    "error": exp_err,
                    "message": f"工程文件身份校验失败（{exp_err}：期望 {exp_place}，当前 {live_place}），已拒绝重绑。",
                    "expectedPlaceFile": exp_place,
                    "livePlaceFile": live_place,
                    "liveStudioId": live_sid,
                }
        plan, skipped = self._plan_rebind_replacements(
            live_sid=live_sid,
            live_place=live_place,
            project_id=project_id,
            old_studio_id=old_studio_id,
            target_object_ids=target_object_ids,
            allow_unverified_basename=allow_unverified_basename,
        )
        rebound_ids: List[str] = []
        now_s = _now_iso()
        if plan:
            with self._lock:
                backup = copy.deepcopy(self._state)
                try:
                    reps = self._state.get("replacements") or []
                    for item in plan:
                        rec = reps[item["index"]]
                        old_s = item["oldStudioId"]
                        if old_s:
                            prev_list = rec.setdefault("previousStudioIds", [])
                            if old_s not in prev_list:
                                prev_list.append(old_s)
                        rec["studioId"] = item["newStudioId"]
                        if item["newPlaceFile"]:
                            rec["placeFile"] = item["newPlaceFile"]
                        rec["reboundAt"] = now_s
                        rebound_ids.append(item["replacementId"])
                    self._save()
                except Exception:
                    self._state = backup
                    raise
        return {
            "ok": True,
            "liveStudioId": live_sid,
            "livePlaceFile": live_place,
            "reboundReplacementIds": rebound_ids,
            "reboundCount": len(rebound_ids),
            "skippedMismatched": skipped,
        }



    def get_catalog(self) -> Dict[str, Any]:
        return {
            "ok": True,
            "subcategories": copy.deepcopy(MODELING_SUBCATEGORY_CATALOG),
            "totalSubcategories": len(MODELING_SUBCATEGORY_CATALOG),
        }

    def _snapshot_draft_state(self, draft: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "name": draft.get("name"),
            "category": draft.get("category"),
            "dimensions": copy.deepcopy(draft.get("dimensions")),
            "colorHex": draft.get("colorHex"),
            "scaleXYZ": copy.deepcopy(draft.get("scaleXYZ")),
            "parts": copy.deepcopy(draft.get("parts") or []),
            "baseParts": copy.deepcopy(draft.get("baseParts") or draft.get("parts") or []),
            "manualOverlay": copy.deepcopy(draft.get("manualOverlay") or self._empty_manual_overlay()),
            "materials": copy.deepcopy(draft.get("materials") or {}),
            "rig": copy.deepcopy(draft.get("rig") or {}),
            "vfxSockets": copy.deepcopy(draft.get("vfxSockets") or []),
            "damageStates": copy.deepcopy(draft.get("damageStates") or []),
            "toonProfile": copy.deepcopy(draft.get("toonProfile")) if isinstance(draft.get("toonProfile"), dict) else None,
            "meshSource": copy.deepcopy(draft.get("meshSource")) if isinstance(draft.get("meshSource"), dict) else None,
            "proceduralType": draft.get("proceduralType"),
            "treeRecipe": copy.deepcopy(draft.get("treeRecipe")),
            "lodSummary": copy.deepcopy(draft.get("lodSummary") or []),
            "activeLod": copy.deepcopy(draft.get("activeLod")),
            "tags": copy.deepcopy(draft.get("tags") or []),
        }

    def _ensure_draft_meta(self, draft: Dict[str, Any]) -> None:
        draft.setdefault("revision", 1)
        draft.setdefault("versions", [])
        draft.setdefault("versionLocked", False)
        draft.setdefault("versionLockReason", "")
        draft.setdefault("materials", {})
        draft.setdefault("rig", {"rigType": "None", "bones": [], "sockets": copy.deepcopy(draft.get("vfxSockets") or [])})
        draft.setdefault("damageStates", [])
        draft.setdefault("manualEditHistory", [])
        draft.setdefault("localSaved", draft.get("status") == "ready" and bool(draft.get("parts")))
        draft.setdefault("previewRendered", False)
        draft.setdefault("studioApplied", False)
        if not isinstance(draft.get("baseParts"), list):
            draft["baseParts"] = copy.deepcopy(draft.get("parts") or [])

    def _ensure_baseline_version_locked(self, draft: Dict[str, Any], *, label: str = "initial") -> None:
        """Preserve the pre-mutation active versionId as an immutable snapshot if not already recorded."""
        cur_vid = str(draft.get("versionId") or "").strip()
        if not cur_vid:
            return
        if any(v.get("versionId") == cur_vid for v in draft["versions"]):
            return
        ver_num = len(draft["versions"]) + 1
        draft["versions"].append({
            "versionId": cur_vid,
            "versionNumber": ver_num,
            "label": label,
            "note": "自动保留变更前基线快照",
            "author": "auto_backup",
            "savedAt": _now_iso(),
            "state": self._snapshot_draft_state(draft),
        })

    def save_version(
        self,
        draft_id: str,
        *,
        label: str = "",
        note: str = "",
        author: str = "user",
        parts: Optional[List[Dict[str, Any]]] = None,
        scale_xyz: Optional[List[float]] = None,
        tint_hex: str = "",
        vfx_sockets: Optional[List[Dict[str, Any]]] = None,
        expected_version_id: str = "",
    ) -> Dict[str, Any]:
        draft = self._state.get("drafts", {}).get(draft_id)
        if not draft:
            return {"ok": False, "error": f"draft not found: {draft_id}"}
        self._ensure_draft_meta(draft)
        cur_vid = str(draft.get("versionId") or "").strip()
        exp_vid = str(expected_version_id or "").strip()
        if exp_vid and cur_vid and exp_vid != cur_vid:
            return {
                "ok": False,
                "error": "stale_draft_version",
                "message": f"草稿版本已变化（期望 {exp_vid}，当前 {cur_vid}），请刷新后再保存。",
                "draftId": draft_id,
                "expectedVersionId": exp_vid,
                "currentVersionId": cur_vid,
                "currentRevision": max(1, int(draft.get("revision") or 1)),
            }
        has_mutation = (
            parts is not None
            or scale_xyz is not None
            or bool(str(tint_hex or "").strip())
            or vfx_sockets is not None
        )
        if has_mutation and draft.get("versionLocked"):
            return {
                "ok": False,
                "error": "version_locked",
                "message": draft.get("versionLockReason") or "草稿版本已锁定，无法保存修改。",
            }
        has_pending_ov = self._has_overlay_entries(draft.get("manualOverlay"))
        if has_mutation and not draft["versions"] and not has_pending_ov:
            self._ensure_baseline_version_locked(draft, label="initial")
        if parts is not None:
            if not isinstance(parts, list):
                return {"ok": False, "error": "parts must be a list"}
            draft["parts"] = copy.deepcopy(parts)
        if scale_xyz is not None:
            if not isinstance(scale_xyz, list) or len(scale_xyz) != 3:
                return {"ok": False, "error": "scaleXYZ must be a 3-number list"}
            try:
                sx, sy, sz = [float(v) for v in scale_xyz]
            except (TypeError, ValueError):
                return {"ok": False, "error": "scaleXYZ values must be numeric"}
            if not all(math.isfinite(v) and v > 0 for v in (sx, sy, sz)):
                return {"ok": False, "error": "scaleXYZ values must be finite positive numbers"}
            draft["scaleXYZ"] = [sx, sy, sz]
        if str(tint_hex or "").strip():
            draft["colorHex"] = str(tint_hex).strip()
        if vfx_sockets is not None:
            if not isinstance(vfx_sockets, list):
                return {"ok": False, "error": "vfxSockets must be a list"}
            draft["vfxSockets"] = copy.deepcopy(vfx_sockets)
            draft.setdefault("rig", {"rigType": "None", "bones": [], "sockets": []})["sockets"] = copy.deepcopy(vfx_sockets)
        ver_num = len(draft["versions"]) + 1
        vid = f"v{ver_num}_{uuid.uuid4().hex[:6]}"
        # If draft has a pending manualOverlay, ensure parts reflect it unless explicit parts already passed
        if parts is None and has_pending_ov:
            draft["parts"] = self._apply_manual_overlay_to_parts(draft.get("parts") or [], draft["manualOverlay"])
        # Clear pending manualOverlay once explicitly persisted into an immutable draft version
        if has_mutation or parts is not None or has_pending_ov:
            draft["manualOverlay"] = {"added": [], "overrides": {}, "removed": []}
            draft["baseParts"] = copy.deepcopy(draft.get("parts") or [])
            draft["previewRendered"] = False
            draft["studioApplied"] = False
        draft["previousVersionId"] = cur_vid
        draft["revision"] = max(1, int(draft.get("revision") or 1)) + 1
        draft["localSaved"] = True
        snapshot = {
            "versionId": vid,
            "versionNumber": ver_num,
            "revision": draft["revision"],
            "label": str(label or f"v{ver_num}"),
            "note": str(note or ""),
            "author": str(author or "user"),
            "savedAt": _now_iso(),
            "state": self._snapshot_draft_state(draft),
        }
        draft["versions"].append(snapshot)
        draft["versionId"] = vid
        draft["studioPlacementPreflight"] = compute_studio_placement_preflight(draft.get("parts") or [])
        draft["updatedAt"] = _now_iso()
        self._save()
        draft_view = _draft_with_preflight(draft)
        return {
            "ok": True,
            "draftId": draft_id,
            "versionId": vid,
            "previousVersionId": cur_vid,
            "revision": draft_view["revision"],
            "version": copy.deepcopy(snapshot),
            "totalVersions": len(draft["versions"]),
            "studioPlacementPreflight": draft_view["studioPlacementPreflight"],
            "draft": draft_view,
        }

    def list_versions(self, draft_id: str) -> Dict[str, Any]:
        draft = self._state.get("drafts", {}).get(draft_id)
        if not draft:
            return {"ok": False, "error": f"draft not found: {draft_id}"}
        self._ensure_draft_meta(draft)
        items = [
            {
                "versionId": v["versionId"],
                "versionNumber": v["versionNumber"],
                "revision": v.get("revision"),
                "label": v["label"],
                "note": v["note"],
                "author": v["author"],
                "savedAt": v["savedAt"],
                "partCount": len((v.get("state") or {}).get("parts") or []),
                "materialCount": len((v.get("state") or {}).get("materials") or {}),
                "studioPlacementPreflight": compute_studio_placement_preflight((v.get("state") or {}).get("parts") or []),
            }
            for v in draft["versions"]
        ]
        return {
            "ok": True,
            "draftId": draft_id,
            "currentVersionId": draft.get("versionId"),
            "currentRevision": max(1, int(draft.get("revision") or 1)),
            "hasManualChanges": self._has_overlay_entries(draft.get("manualOverlay")),
            "manualEditHistory": copy.deepcopy(draft.get("manualEditHistory") or []),
            "versionLocked": bool(draft.get("versionLocked")),
            "versionLockReason": str(draft.get("versionLockReason") or ""),
            "versions": items,
        }

    def set_version_lock(self, draft_id: str, locked: bool, reason: str = "") -> Dict[str, Any]:
        draft = self._state.get("drafts", {}).get(draft_id)
        if not draft:
            return {"ok": False, "error": f"draft not found: {draft_id}"}
        self._ensure_draft_meta(draft)
        draft["versionLocked"] = bool(locked)
        draft["versionLockReason"] = str(reason or "") if locked else ""
        draft["updatedAt"] = _now_iso()
        self._save()
        return {
            "ok": True,
            "draftId": draft_id,
            "versionLocked": draft["versionLocked"],
            "versionLockReason": draft["versionLockReason"],
        }

    def restore_version(self, draft_id: str, version_id: str, *, force: bool = False) -> Dict[str, Any]:
        draft = self._state.get("drafts", {}).get(draft_id)
        if not draft:
            return {"ok": False, "error": f"draft not found: {draft_id}"}
        self._ensure_draft_meta(draft)
        if draft.get("versionLocked") and not force:
            return {
                "ok": False,
                "error": "version_locked",
                "message": f"资产已开启版本保护锁定（{draft.get('versionLockReason') or '已锁定'}），请先解锁或传入 force=True。",
            }
        if self._has_overlay_entries(draft.get("manualOverlay")) and not force:
            return {
                "ok": False,
                "error": "unsaved_manual_changes",
                "message": "草稿存在未保存的人工修改，请先保存版本或传入 force=True 再恢复旧版本。",
                "draftId": draft_id,
                "currentVersionId": draft.get("versionId"),
                "currentRevision": max(1, int(draft.get("revision") or 1)),
            }
        target = next((v for v in draft["versions"] if v["versionId"] == version_id), None)
        if not target:
            return {"ok": False, "error": f"version not found: {version_id}"}
        prev_vid = str(draft.get("versionId") or "")
        st = copy.deepcopy(target["state"])
        for k, val in st.items():
            draft[k] = val
        draft["previousVersionId"] = prev_vid
        draft["restoredFromVersionId"] = prev_vid
        draft["versionId"] = version_id
        draft["revision"] = max(1, int(draft.get("revision") or 1)) + 1
        draft["baseParts"] = copy.deepcopy(draft.get("parts") or [])
        draft["manualOverlay"] = self._empty_manual_overlay()
        draft["localSaved"] = True
        draft["previewRendered"] = False
        draft["studioApplied"] = False
        draft["studioPlacementPreflight"] = compute_studio_placement_preflight(draft.get("parts") or [])
        draft["restoredAt"] = _now_iso()
        draft["updatedAt"] = _now_iso()
        self._save()
        draft_view = _draft_with_preflight(draft)
        return {
            "ok": True,
            "draftId": draft_id,
            "restoredVersionId": version_id,
            "previousVersionId": prev_vid,
            "revision": draft_view["revision"],
            "studioPlacementPreflight": draft_view["studioPlacementPreflight"],
            "draft": draft_view,
        }

    def diff_versions(self, draft_id: str, from_version_id: str, to_version_id: str) -> Dict[str, Any]:
        draft = self._state.get("drafts", {}).get(draft_id)
        if not draft:
            return {"ok": False, "error": f"draft not found: {draft_id}"}
        self._ensure_draft_meta(draft)
        v1 = next((v for v in draft["versions"] if v["versionId"] == from_version_id), None)
        v2 = next((v for v in draft["versions"] if v["versionId"] == to_version_id), None)
        if not v1 or not v2:
            return {"ok": False, "error": "version_not_found"}
        s1, s2 = v1["state"], v2["state"]
        changes: List[Dict[str, Any]] = []
        for field in ("name", "category", "dimensions", "colorHex", "scaleXYZ"):
            if s1.get(field) != s2.get(field):
                changes.append({"field": field, "from": s1.get(field), "to": s2.get(field)})
        if len(s1.get("parts") or []) != len(s2.get("parts") or []) or s1.get("parts") != s2.get("parts"):
            changes.append({"field": "parts", "fromCount": len(s1.get("parts") or []), "toCount": len(s2.get("parts") or [])})
        if s1.get("materials") != s2.get("materials"):
            changes.append({"field": "materials", "fromKeys": sorted((s1.get("materials") or {}).keys()), "toKeys": sorted((s2.get("materials") or {}).keys())})
        if s1.get("rig") != s2.get("rig"):
            changes.append({"field": "rig", "fromType": (s1.get("rig") or {}).get("rigType"), "toType": (s2.get("rig") or {}).get("rigType")})
        if s1.get("damageStates") != s2.get("damageStates"):
            changes.append({"field": "damageStates", "fromCount": len(s1.get("damageStates") or []), "toCount": len(s2.get("damageStates") or [])})
        return {"ok": True, "draftId": draft_id, "fromVersionId": from_version_id, "toVersionId": to_version_id, "changedFields": [c["field"] for c in changes], "changes": changes}

    def update_material_profile(
        self,
        draft_id: str,
        *,
        material_id: str = "primary",
        base_color: str = "",
        metallic: Optional[float] = None,
        roughness: Optional[float] = None,
        normal_strength: Optional[float] = None,
        emissive_color: str = "",
        emissive_strength: Optional[float] = None,
        roblox_material: str = "",
        shading: str = "",
        bands: Optional[int] = None,
        shadow_threshold: Optional[float] = None,
        shadow_softness: Optional[float] = None,
        shadow_tint: str = "",
        rim_color: str = "",
        rim_strength: Optional[float] = None,
        specular_step: Optional[float] = None,
        outline: Optional[Dict[str, Any]] = None,
        light_direction: Optional[List[float]] = None,
        toon_profile: Optional[Dict[str, Any]] = None,
        target_part: str = "",
        expected_version_id: Optional[str] = None,
        project_id: Optional[str] = None,
        commit_boundary: Optional[Callable[[], Optional[Dict[str, Any]]]] = None,
        sync_parts_toon: bool = True,
        studio: Any = None,
        object_id: str = "",
    ) -> Dict[str, Any]:
        with _cross_instance_lock(self.path):
            self.reload_state()
            draft = self._state.get("drafts", {}).get(draft_id)
            if not draft:
                return {"ok": False, "error": f"draft not found: {draft_id}", "code": "NOT_FOUND"}
            if project_id is not None:
                _, access_err = self.check_draft_project_access(draft_id, project_id, allow_shared_read=False)
                if access_err is not None:
                    return access_err
            if commit_boundary is not None:
                boundary_res = commit_boundary()
                if isinstance(boundary_res, dict) and boundary_res.get("ok") is False:
                    rejected = copy.deepcopy(boundary_res)
                    rejected["ok"] = False
                    rejected.setdefault("draftId", draft_id)
                    return rejected
            self._ensure_draft_meta(draft)
            if draft.get("versionLocked"):
                return {"ok": False, "error": "version_locked", "message": "资产处于版本锁定状态，请先解锁再修改材质。"}
            cur_vid = str(draft.get("versionId") or "").strip()
            exp_vid = str(expected_version_id).strip() if expected_version_id is not None else ""
            if exp_vid and exp_vid != cur_vid:
                return {
                    "ok": False,
                    "error": "version_conflict",
                    "code": "VERSION_CONFLICT",
                    "conflict": True,
                    "draftId": draft_id,
                    "expectedVersionId": exp_vid,
                    "currentVersionId": cur_vid,
                    "currentRevision": max(1, int(draft.get("revision") or 1)),
                    "message": f"草稿版本冲突（期望 {exp_vid}，当前 {cur_vid}），已拒绝覆盖。",
                }
            cur = copy.deepcopy(draft["materials"].get(material_id) or {
                "materialId": material_id,
                "baseColor": draft.get("colorHex") or "#c8a97e",
                "metallic": 0.0,
                "roughness": 0.5,
                "normalStrength": 0.3,
                "emissiveColor": "#000000",
                "emissiveStrength": 0.0,
                "robloxMaterial": "SmoothPlastic",
            })
            try:
                if base_color:
                    bc = str(base_color).strip()
                    if not _HEX_COLOR_RE.match(bc):
                        return {"ok": False, "error": f"invalid base_color hex: {bc}"}
                    cur["baseColor"] = bc
                if metallic is not None:
                    m_val = float(metallic)
                    if not math.isfinite(m_val):
                        return {"ok": False, "error": "invalid numeric field in material profile"}
                    cur["metallic"] = max(0.0, min(1.0, m_val))
                if roughness is not None:
                    r_val = float(roughness)
                    if not math.isfinite(r_val):
                        return {"ok": False, "error": "invalid numeric field in material profile"}
                    cur["roughness"] = max(0.0, min(1.0, r_val))
                if normal_strength is not None:
                    n_val = float(normal_strength)
                    if not math.isfinite(n_val):
                        return {"ok": False, "error": "invalid numeric field in material profile"}
                    cur["normalStrength"] = max(0.0, min(2.0, n_val))
                if emissive_color:
                    ec = str(emissive_color).strip()
                    if not _HEX_COLOR_RE.match(ec):
                        return {"ok": False, "error": f"invalid emissive_color hex: {ec}"}
                    cur["emissiveColor"] = ec
                if emissive_strength is not None:
                    e_val = float(emissive_strength)
                    if not math.isfinite(e_val):
                        return {"ok": False, "error": "invalid numeric field in material profile"}
                    cur["emissiveStrength"] = max(0.0, min(10.0, e_val))
                if roblox_material:
                    cur["robloxMaterial"] = str(roblox_material)
                # Stylized toon / cel-shading & outline parameters (NPR/3渲2)
                if isinstance(toon_profile, dict):
                    if shading == "" and toon_profile.get("shading"):
                        shading = str(toon_profile["shading"])
                    if bands is None and toon_profile.get("bands") is not None:
                        bands = int(toon_profile["bands"])
                    if shadow_threshold is None and toon_profile.get("shadowThreshold") is not None:
                        shadow_threshold = float(toon_profile["shadowThreshold"])
                    if shadow_softness is None and toon_profile.get("shadowSoftness") is not None:
                        shadow_softness = float(toon_profile["shadowSoftness"])
                    if not shadow_tint and toon_profile.get("shadowTint"):
                        shadow_tint = str(toon_profile["shadowTint"])
                    if not rim_color and toon_profile.get("rimColor"):
                        rim_color = str(toon_profile["rimColor"])
                    if rim_strength is None and toon_profile.get("rimStrength") is not None:
                        rim_strength = float(toon_profile["rimStrength"])
                    if specular_step is None and toon_profile.get("specularStep") is not None:
                        specular_step = float(toon_profile["specularStep"])
                    if outline is None and isinstance(toon_profile.get("outline"), dict):
                        outline = toon_profile["outline"]
                    if light_direction is None and isinstance(toon_profile.get("lightDirection"), (list, tuple)):
                        light_direction = list(toon_profile["lightDirection"])
                if shading:
                    sh = str(shading).strip().lower()
                    if sh not in ("pbr", "toon", "cel", "stylized"):
                        return {"ok": False, "error": f"invalid shading mode: {shading}"}
                    cur["shading"] = sh
                if bands is not None:
                    cur["bands"] = max(2, min(8, int(bands)))
                if shadow_threshold is not None:
                    st_val = float(shadow_threshold)
                    if not math.isfinite(st_val):
                        return {"ok": False, "error": "invalid numeric field in material profile"}
                    cur["shadowThreshold"] = max(0.0, min(1.0, st_val))
                if shadow_softness is not None:
                    ss_val = float(shadow_softness)
                    if not math.isfinite(ss_val):
                        return {"ok": False, "error": "invalid numeric field in material profile"}
                    cur["shadowSoftness"] = max(0.0, min(1.0, ss_val))
                if shadow_tint:
                    st_hex = str(shadow_tint).strip()
                    if not _HEX_COLOR_RE.match(st_hex):
                        return {"ok": False, "error": f"invalid shadow_tint hex: {st_hex}"}
                    cur["shadowTint"] = st_hex
                if rim_color:
                    rc_hex = str(rim_color).strip()
                    if not _HEX_COLOR_RE.match(rc_hex):
                        return {"ok": False, "error": f"invalid rim_color hex: {rc_hex}"}
                    cur["rimColor"] = rc_hex
                if rim_strength is not None:
                    rs_val = float(rim_strength)
                    if not math.isfinite(rs_val):
                        return {"ok": False, "error": "invalid numeric field in material profile"}
                    cur["rimStrength"] = max(0.0, min(2.0, rs_val))
                if specular_step is not None:
                    sp_val = float(specular_step)
                    if not math.isfinite(sp_val):
                        return {"ok": False, "error": "invalid numeric field in material profile"}
                    cur["specularStep"] = max(0.0, min(1.0, sp_val))
                if isinstance(outline, dict):
                    out_norm: Dict[str, Any] = copy.deepcopy(cur.get("outline") or {})
                    if "enabled" in outline:
                        out_norm["enabled"] = bool(outline["enabled"])
                    if outline.get("width") is not None:
                        w_val = float(outline["width"])
                        if not math.isfinite(w_val):
                            return {"ok": False, "error": "invalid numeric field in outline.width"}
                        out_norm["width"] = max(0.0, min(0.25, w_val))
                    if outline.get("color"):
                        oc_hex = str(outline["color"]).strip()
                        if not _HEX_COLOR_RE.match(oc_hex):
                            return {"ok": False, "error": f"invalid outline.color hex: {oc_hex}"}
                        out_norm["color"] = oc_hex
                    cur["outline"] = out_norm
                if isinstance(light_direction, (list, tuple)) and len(light_direction) == 3:
                    ld_vals = [float(x) for x in light_direction]
                    if not all(math.isfinite(x) for x in ld_vals):
                        return {"ok": False, "error": "invalid numeric field in lightDirection"}
                    cur["lightDirection"] = ld_vals
            except (TypeError, ValueError):
                return {"ok": False, "error": "invalid numeric field in material profile"}
            cur["updatedAt"] = _now_iso()
            self._ensure_baseline_version_locked(draft, label="pre_material_edit")
            prev_vid = cur_vid
            next_rev = max(1, int(draft.get("revision") or 1)) + 1
            new_vid = f"mat_{next_rev}_{uuid.uuid4().hex[:6]}"
            draft["materials"][material_id] = cur
            if material_id == "primary" and base_color:
                draft["colorHex"] = str(base_color).strip()
            toon_keys = (
                "shading",
                "bands",
                "shadowThreshold",
                "shadowSoftness",
                "shadowTint",
                "rimColor",
                "rimStrength",
                "specularStep",
                "outline",
                "lightDirection",
            )
            toon_snapshot: Optional[Dict[str, Any]] = None
            if cur.get("shading") in ("toon", "cel", "stylized"):
                merged_toon = copy.deepcopy(draft["toonProfile"]) if isinstance(draft.get("toonProfile"), dict) else {}
                for k in toon_keys:
                    if k in cur:
                        merged_toon[k] = copy.deepcopy(cur[k])
                draft["toonProfile"] = merged_toon
                toon_snapshot = merged_toon
            elif cur.get("shading") == "pbr":
                toon_snapshot = {"shading": "pbr"}
                if isinstance(draft.get("toonProfile"), dict) and (
                    material_id == "primary" or len(draft.get("materials") or {}) <= 1
                ):
                    draft["toonProfile"] = copy.deepcopy(toon_snapshot)
            if sync_parts_toon and toon_snapshot is not None:
                mat_count = len(draft.get("materials") or {})
                target_p = str(target_part or "").strip()
                for part in draft.get("parts") or []:
                    if not isinstance(part, dict):
                        continue
                    p_name = str(part.get("name") or "").strip()
                    if target_p and p_name != target_p:
                        continue
                    p_mat = str(part.get("materialId") or part.get("material") or "").strip()
                    if (
                        p_mat == material_id
                        or (not p_mat and material_id == "primary")
                        or (mat_count <= 1 and not target_p)
                        or (target_p and p_name == target_p)
                    ):
                        part["toonProfile"] = copy.deepcopy(toon_snapshot)
            draft["previousVersionId"] = prev_vid
            draft["versionId"] = new_vid
            draft["revision"] = next_rev
            draft["previewRendered"] = False
            draft["studioApplied"] = False
            draft["updatedAt"] = _now_iso()
            self._save()
        luau = build_apply_material_luau(object_id or draft_id, cur, target_part=target_part)
        live_applied = False
        live_sync_error = ""
        if studio is not None and object_id:
            exec_fn = getattr(studio, "execute_luau", None)
            if not callable(exec_fn):
                live_sync_error = "studio_bridge_missing_execute_luau"
            else:
                try:
                    res = exec_fn(luau)
                    if asyncio.iscoroutine(res):
                        try:
                            asyncio.get_running_loop()
                        except RuntimeError:
                            res = asyncio.run(res)
                        else:
                            res.close()
                            live_sync_error = "async_bridge_requires_await_update_material_profile_async"
                            res = None
                    if res is not None:
                        parsed = _extract_bridge_json(res)
                        if isinstance(parsed, dict) and parsed.get("ok") is True:
                            live_applied = True
                        else:
                            live_sync_error = str((parsed or {}).get("error") or "material_live_sync_failed")
                except Exception as exc:
                    live_applied = False
                    live_sync_error = str(exc) or "material_live_sync_exception"
        out: Dict[str, Any] = {
            "ok": True,
            "draftId": draft_id,
            "versionId": new_vid,
            "previousVersionId": prev_vid,
            "revision": next_rev,
            "materialId": material_id,
            "material": copy.deepcopy(cur),
            "luau": luau,
            "liveApplied": live_applied,
        }
        if toon_snapshot is not None:
            out["toonProfile"] = copy.deepcopy(toon_snapshot)
        if live_sync_error:
            out["liveSyncError"] = live_sync_error
        return out

    def archive_or_delete_draft(
        self,
        draft_id: str,
        *,
        expected_version_id: str,
        project_id: str,
    ) -> Dict[str, Any]:
        """Atomically archive (remove from active drafts) only when project and version match."""
        with _cross_instance_lock(self.path):
            self.reload_state()
            draft = self._state.get("drafts", {}).get(draft_id)
            if not draft:
                return {"ok": False, "error": f"draft not found: {draft_id}", "code": "NOT_FOUND"}
            _, access_err = self.check_draft_project_access(draft_id, project_id, allow_shared_read=False)
            if access_err is not None:
                return access_err
            self._ensure_draft_meta(draft)
            if draft.get("versionLocked"):
                return {"ok": False, "error": "version_locked", "code": "VERSION_LOCKED"}
            cur_vid = str(draft.get("versionId") or "").strip()
            exp_vid = str(expected_version_id or "").strip()
            if not exp_vid or exp_vid != cur_vid:
                return {
                    "ok": False,
                    "error": "version_conflict",
                    "code": "VERSION_CONFLICT",
                    "conflict": True,
                    "draftId": draft_id,
                    "expectedVersionId": exp_vid,
                    "currentVersionId": cur_vid,
                }
            removed = self._state.get("drafts", {}).pop(draft_id)
            removed["archivedAt"] = _now_iso()
            self._state.setdefault("archivedDrafts", {})[draft_id] = removed
            self._save()
            return {
                "ok": True,
                "draftId": draft_id,
                "archived": True,
                "archivedVersionId": cur_vid,
            }

    def rollback_material_version(
        self,
        draft_id: str,
        *,
        target_version_id: str,
        expected_current_version_id: str,
        project_id: str,
    ) -> Dict[str, Any]:
        """Atomically roll back materials/toonProfile to target_version_id as a new version."""
        with _cross_instance_lock(self.path):
            self.reload_state()
            draft = self._state.get("drafts", {}).get(draft_id)
            if not draft:
                return {"ok": False, "error": f"draft not found: {draft_id}", "code": "NOT_FOUND"}
            _, access_err = self.check_draft_project_access(draft_id, project_id, allow_shared_read=False)
            if access_err is not None:
                return access_err
            self._ensure_draft_meta(draft)
            if draft.get("versionLocked"):
                return {"ok": False, "error": "version_locked", "code": "VERSION_LOCKED"}
            cur_vid = str(draft.get("versionId") or "").strip()
            exp_vid = str(expected_current_version_id or "").strip()
            if not exp_vid or exp_vid != cur_vid:
                return {
                    "ok": False,
                    "error": "version_conflict",
                    "code": "VERSION_CONFLICT",
                    "conflict": True,
                    "draftId": draft_id,
                    "expectedVersionId": exp_vid,
                    "currentVersionId": cur_vid,
                }
            target_vid = str(target_version_id or "").strip()
            target = next((v for v in (draft.get("versions") or []) if v.get("versionId") == target_vid), None)
            if target is None:
                return {
                    "ok": False,
                    "error": "version_not_found",
                    "code": "VERSION_NOT_FOUND",
                    "draftId": draft_id,
                    "targetVersionId": target_vid,
                }
            target_state = copy.deepcopy(target.get("state") or {})
            self._ensure_baseline_version_locked(draft, label="pre_material_rollback")
            draft["materials"] = copy.deepcopy(target_state.get("materials") or {})
            if "colorHex" in target_state and target_state.get("colorHex"):
                draft["colorHex"] = target_state["colorHex"]
            if isinstance(target_state.get("toonProfile"), dict):
                draft["toonProfile"] = copy.deepcopy(target_state["toonProfile"])
            else:
                draft.pop("toonProfile", None)
            target_parts_by_name = {
                str(p.get("name") or ""): p
                for p in (target_state.get("parts") or [])
                if isinstance(p, dict) and p.get("name")
            }
            for part in draft.get("parts") or []:
                if not isinstance(part, dict):
                    continue
                tp = target_parts_by_name.get(str(part.get("name") or ""))
                if tp is None:
                    continue
                if isinstance(tp.get("toonProfile"), dict):
                    part["toonProfile"] = copy.deepcopy(tp["toonProfile"])
                else:
                    part.pop("toonProfile", None)
            next_rev = max(1, int(draft.get("revision") or 1)) + 1
            new_vid = f"matrb_{next_rev}_{uuid.uuid4().hex[:6]}"
            draft["previousVersionId"] = cur_vid
            draft["restoredFromVersionId"] = target_vid
            draft["versionId"] = new_vid
            draft["revision"] = next_rev
            draft["previewRendered"] = False
            draft["studioApplied"] = False
            draft["updatedAt"] = _now_iso()
            self._save()
            return {
                "ok": True,
                "draftId": draft_id,
                "versionId": new_vid,
                "previousVersionId": cur_vid,
                "restoredFromVersionId": target_vid,
                "revision": next_rev,
                "materials": copy.deepcopy(draft["materials"]),
                "toonProfile": copy.deepcopy(draft.get("toonProfile")),
            }

    def update_draft_mesh_version(
        self,
        draft_id: str,
        *,
        expected_version_id: str,
        project_id: str,
        name: str,
        category: str,
        dimensions: List[float],
        color_hex: str,
        parts: List[Dict[str, Any]],
        tags: List[str],
        mesh_source: Dict[str, Any],
        materials: Dict[str, Dict[str, Any]],
        toon_profile: Optional[Dict[str, Any]] = None,
        commit_boundary: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        """Atomically publish a new parametric mesh version on an existing draft while preserving manualOverlay."""
        with _cross_instance_lock(self.path):
            self.reload_state()
            if callable(commit_boundary):
                cb = commit_boundary()
                if isinstance(cb, dict) and cb.get("ok") is False:
                    return cb
            draft = self._state.get("drafts", {}).get(draft_id)
            if not draft:
                return {"ok": False, "error": f"draft not found: {draft_id}", "code": "DRAFT_NOT_FOUND"}
            _, access_err = self.check_draft_project_access(draft_id, project_id, allow_shared_read=False)
            if access_err is not None:
                return access_err
            self._ensure_draft_meta(draft)
            if draft.get("versionLocked"):
                return {
                    "ok": False,
                    "error": "version_locked",
                    "code": "VERSION_LOCKED",
                    "message": draft.get("versionLockReason") or "草稿已锁定版本，无法继续迭代。",
                }
            cur_vid = str(draft.get("versionId") or "").strip()
            exp_vid = str(expected_version_id or "").strip()
            if not exp_vid or exp_vid != cur_vid:
                return {
                    "ok": False,
                    "error": "version_conflict",
                    "code": "VERSION_CONFLICT",
                    "conflict": True,
                    "message": f"草稿版本已变化（传入 baseVersion={exp_vid}，当前 versionId={cur_vid}），请重新读取后再迭代。",
                    "draftId": draft_id,
                    "expectedVersionId": exp_vid,
                    "currentVersionId": cur_vid,
                }
            self._ensure_baseline_version_locked(draft, label="pre_mesh_iteration")
            preserved_ov = self._normalize_manual_overlay(draft.get("manualOverlay"))
            has_manual = self._has_overlay_entries(preserved_ov)
            new_base_parts = copy.deepcopy(parts)
            # Keep part-level toonProfile synced with material slots / draft toonProfile
            for part in new_base_parts:
                if not isinstance(part, dict):
                    continue
                mat_id = str(part.get("material") or part.get("materialId") or "").strip()
                slot = materials.get(mat_id) if mat_id else None
                if isinstance(slot, dict) and slot.get("shading") is not None:
                    part["toonProfile"] = copy.deepcopy(
                        {
                            k: slot[k]
                            for k in (
                                "shading",
                                "bands",
                                "shadowThreshold",
                                "shadowSoftness",
                                "shadowTint",
                                "rimColor",
                                "rimStrength",
                                "specularStep",
                                "outline",
                                "lightDirection",
                                "lightAzimuth",
                                "lightElevation",
                            )
                            if k in slot and slot[k] is not None
                        }
                    )
                elif toon_profile is not None:
                    part["toonProfile"] = copy.deepcopy(toon_profile)
            merged_parts = (
                self._apply_manual_overlay_to_parts(new_base_parts, preserved_ov)
                if has_manual
                else copy.deepcopy(new_base_parts)
            )
            next_rev = max(1, int(draft.get("revision") or 1)) + 1
            ver_num = len(draft["versions"]) + 1
            new_vid = f"meshv_{next_rev}_{uuid.uuid4().hex[:6]}"
            draft["name"] = str(name or draft.get("name") or "")
            draft["category"] = str(category or draft.get("category") or "props")
            draft["dimensions"] = copy.deepcopy(dimensions)
            draft["colorHex"] = str(color_hex or draft.get("colorHex") or "#c8a97e")
            draft["tags"] = copy.deepcopy(tags)
            draft["baseParts"] = copy.deepcopy(new_base_parts)
            draft["manualOverlay"] = copy.deepcopy(preserved_ov)
            draft["parts"] = merged_parts
            draft["materials"] = copy.deepcopy(materials)
            if toon_profile is not None:
                draft["toonProfile"] = copy.deepcopy(toon_profile)
            else:
                draft.pop("toonProfile", None)
            draft["meshSource"] = copy.deepcopy(mesh_source)
            draft["previousVersionId"] = cur_vid
            draft["versionId"] = new_vid
            draft["revision"] = next_rev
            draft["localSaved"] = True
            draft["previewRendered"] = False
            draft["studioApplied"] = False
            draft["studioPlacementPreflight"] = compute_studio_placement_preflight(merged_parts)
            draft["updatedAt"] = _now_iso()
            draft["versions"].append(
                {
                    "versionId": new_vid,
                    "versionNumber": ver_num,
                    "revision": next_rev,
                    "label": f"mesh_v{ver_num}",
                    "note": "同草稿参数化网格迭代",
                    "author": "agent_mesh",
                    "savedAt": _now_iso(),
                    "state": self._snapshot_draft_state(draft),
                }
            )
            self._save()
            draft_view = _draft_with_preflight(draft)
            return {
                "ok": True,
                "draftId": draft_id,
                "versionId": new_vid,
                "previousVersionId": cur_vid,
                "revision": next_rev,
                "preservedManualChanges": has_manual,
                "draft": draft_view,
            }

    def rollback_mesh_version(
        self,
        draft_id: str,
        *,
        target_version_id: str,
        expected_current_version_id: str,
        project_id: str,
    ) -> Dict[str, Any]:
        """Atomically restore a draft's full mesh state (parts, manualOverlay, meshSource, materials) to target_version_id."""
        with _cross_instance_lock(self.path):
            self.reload_state()
            draft = self._state.get("drafts", {}).get(draft_id)
            if not draft:
                return {"ok": False, "error": f"draft not found: {draft_id}", "code": "DRAFT_NOT_FOUND"}
            _, access_err = self.check_draft_project_access(draft_id, project_id, allow_shared_read=False)
            if access_err is not None:
                return access_err
            self._ensure_draft_meta(draft)
            if draft.get("versionLocked"):
                return {"ok": False, "error": "version_locked", "code": "VERSION_LOCKED"}
            cur_vid = str(draft.get("versionId") or "").strip()
            exp_vid = str(expected_current_version_id or "").strip()
            if not exp_vid or exp_vid != cur_vid:
                return {
                    "ok": False,
                    "error": "version_conflict",
                    "code": "VERSION_CONFLICT",
                    "conflict": True,
                    "message": f"草稿 {draft_id} 已被后续修改（当前 {cur_vid}，期望 {exp_vid}），已保留现场。",
                    "draftId": draft_id,
                    "expectedVersionId": exp_vid,
                    "currentVersionId": cur_vid,
                }
            target_vid = str(target_version_id or "").strip()
            target = next((v for v in (draft.get("versions") or []) if v.get("versionId") == target_vid), None)
            if target is None:
                return {
                    "ok": False,
                    "error": "version_not_found",
                    "code": "VERSION_NOT_FOUND",
                    "draftId": draft_id,
                    "targetVersionId": target_vid,
                }
            st = copy.deepcopy(target.get("state") or {})
            self._ensure_baseline_version_locked(draft, label="pre_mesh_rollback")
            if st.get("name") is not None:
                draft["name"] = st["name"]
            if st.get("category") is not None:
                draft["category"] = st["category"]
            if st.get("dimensions") is not None:
                draft["dimensions"] = copy.deepcopy(st["dimensions"])
            if st.get("colorHex") is not None:
                draft["colorHex"] = st["colorHex"]
            if st.get("scaleXYZ") is not None:
                draft["scaleXYZ"] = copy.deepcopy(st["scaleXYZ"])
            if isinstance(st.get("parts"), list):
                draft["parts"] = copy.deepcopy(st["parts"])
            if isinstance(st.get("baseParts"), list):
                draft["baseParts"] = copy.deepcopy(st["baseParts"])
            else:
                draft["baseParts"] = copy.deepcopy(draft.get("parts") or [])
            if isinstance(st.get("manualOverlay"), dict):
                draft["manualOverlay"] = self._normalize_manual_overlay(st["manualOverlay"])
            else:
                draft["manualOverlay"] = self._empty_manual_overlay()
            draft["materials"] = copy.deepcopy(st.get("materials") or {})
            if isinstance(st.get("toonProfile"), dict):
                draft["toonProfile"] = copy.deepcopy(st["toonProfile"])
            else:
                draft.pop("toonProfile", None)
            if isinstance(st.get("meshSource"), dict):
                draft["meshSource"] = copy.deepcopy(st["meshSource"])
            else:
                draft.pop("meshSource", None)
            if isinstance(st.get("tags"), list):
                draft["tags"] = copy.deepcopy(st["tags"])
            next_rev = max(1, int(draft.get("revision") or 1)) + 1
            ver_num = len(draft["versions"]) + 1
            new_vid = f"meshrb_{next_rev}_{uuid.uuid4().hex[:6]}"
            draft["previousVersionId"] = cur_vid
            draft["restoredFromVersionId"] = target_vid
            draft["versionId"] = new_vid
            draft["revision"] = next_rev
            draft["localSaved"] = True
            draft["previewRendered"] = False
            draft["studioApplied"] = False
            draft["studioPlacementPreflight"] = compute_studio_placement_preflight(draft.get("parts") or [])
            draft["updatedAt"] = _now_iso()
            draft["versions"].append(
                {
                    "versionId": new_vid,
                    "versionNumber": ver_num,
                    "revision": next_rev,
                    "label": f"undo_mesh_to_{target_vid}",
                    "note": f"撤回同草稿网格迭代并恢复至 {target_vid}",
                    "author": "undo",
                    "savedAt": _now_iso(),
                    "state": self._snapshot_draft_state(draft),
                }
            )
            self._save()
            return {
                "ok": True,
                "draftId": draft_id,
                "versionId": new_vid,
                "previousVersionId": cur_vid,
                "restoredFromVersionId": target_vid,
                "revision": next_rev,
                "draft": _draft_with_preflight(draft),
            }

    async def update_material_profile_async(
        self,
        draft_id: str,
        *,
        studio: Any = None,
        object_id: str = "",
        target_part: str = "",
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """Async variant that awaits bridge.execute_luau for live PBR material sync."""
        res = self.update_material_profile(
            draft_id,
            target_part=target_part,
            studio=None,
            object_id=object_id,
            **kwargs,
        )
        if not res.get("ok") or studio is None or not object_id:
            return res
        exec_fn = getattr(studio, "execute_luau", None)
        if not callable(exec_fn):
            res["liveApplied"] = False
            res["liveSyncError"] = "studio_bridge_missing_execute_luau"
            return res
        try:
            sid = await _single_studio(studio) if hasattr(studio, "list_studios") else ""
            raw = (
                await exec_fn(res["luau"], studio_id=sid)
                if sid
                else await exec_fn(res["luau"])
            )
            parsed = _extract_bridge_json(raw)
            if isinstance(parsed, dict) and parsed.get("ok") is True:
                res["liveApplied"] = True
                res["updatedParts"] = parsed.get("updatedParts")
            else:
                res["liveApplied"] = False
                res["liveSyncError"] = str((parsed or {}).get("error") or "material_live_sync_failed")
        except Exception as exc:
            res["liveApplied"] = False
            res["liveSyncError"] = str(exc) or "material_live_sync_exception"
        return res

    def configure_rig_and_sockets(
        self,
        draft_id: str,
        *,
        rig_type: str = "",
        bones: Optional[List[Dict[str, Any]]] = None,
        sockets: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        draft = self._state.get("drafts", {}).get(draft_id)
        if not draft:
            return {"ok": False, "error": f"draft not found: {draft_id}"}
        self._ensure_draft_meta(draft)
        if draft.get("versionLocked"):
            return {"ok": False, "error": "version_locked", "message": "资产已锁定，请先解锁再编辑骨骼与挂点。"}
        rig = draft["rig"]
        if bones is not None and (not isinstance(bones, list) or any(not isinstance(b, dict) for b in bones)):
            return {"ok": False, "error": "bones must be a list of bone objects"}
        if sockets is not None and (not isinstance(sockets, list) or any(not isinstance(s, dict) for s in sockets)):
            return {"ok": False, "error": "sockets must be a list of socket objects"}
        if rig_type:
            rig["rigType"] = str(rig_type)
        if bones is not None:
            rig["bones"] = copy.deepcopy(bones)
        if sockets is not None:
            rig["sockets"] = copy.deepcopy(sockets)
            draft["vfxSockets"] = copy.deepcopy(sockets)
        rig["updatedAt"] = _now_iso()
        with self._lock:
            self._ensure_baseline_version_locked(draft, label="pre_rig_edit")
            prev_vid = str(draft.get("versionId") or "")
            next_rev = max(1, int(draft.get("revision") or 1)) + 1
            new_vid = f"rig_{next_rev}_{uuid.uuid4().hex[:6]}"
            draft["previousVersionId"] = prev_vid
            draft["versionId"] = new_vid
            draft["revision"] = next_rev
            draft["previewRendered"] = False
            draft["studioApplied"] = False
            draft["updatedAt"] = _now_iso()
            self._save()
        validation = self.validate_rig_integrity(draft_id)
        return {
            "ok": True,
            "draftId": draft_id,
            "versionId": new_vid,
            "previousVersionId": prev_vid,
            "revision": next_rev,
            "rig": copy.deepcopy(rig),
            "validation": validation,
        }

    def validate_rig_integrity(self, draft_id: str) -> Dict[str, Any]:
        draft = self._state.get("drafts", {}).get(draft_id)
        if not draft:
            return {"ok": False, "error": f"draft not found: {draft_id}"}
        self._ensure_draft_meta(draft)
        rig = draft["rig"]
        raw_bones = rig.get("bones") or []
        raw_sockets = rig.get("sockets") or draft.get("vfxSockets") or []
        errors: List[str] = []
        warnings: List[str] = []
        if not isinstance(raw_bones, list):
            errors.append("invalid_bones_type")
            bones: List[Dict[str, Any]] = []
        else:
            bones = []
            for b in raw_bones:
                if not isinstance(b, dict):
                    errors.append("invalid_bone_entry")
                else:
                    bones.append(b)
        if not isinstance(raw_sockets, list):
            errors.append("invalid_sockets_type")
            sockets: List[Dict[str, Any]] = []
        else:
            sockets = []
            for s in raw_sockets:
                if not isinstance(s, dict):
                    errors.append("invalid_socket_entry")
                else:
                    sockets.append(s)
        bone_names = set()
        parent_map: Dict[str, str] = {}
        for b in bones:
            bname = str(b.get("name") or "").strip()
            if not bname:
                errors.append("bone_missing_name")
            elif bname in bone_names:
                errors.append(f"duplicate_bone:{bname}")
            else:
                bone_names.add(bname)
                parent_map[bname] = str(b.get("parent") or "").strip()
        for b in bones:
            bname = str(b.get("name") or "").strip()
            parent = str(b.get("parent") or "").strip()
            if parent and parent not in bone_names:
                errors.append(f"missing_parent_bone:{bname}->{parent}")
        # 3-color DFS cycle detection (self-loops, 2-node A->B->A, and multi-node cycles)
        color: Dict[str, int] = {}
        reported_cycles: set[str] = set()
        for start in sorted(bone_names):
            if color.get(start, 0) != 0:
                continue
            path: List[str] = []
            path_idx: Dict[str, int] = {}
            cur = start
            while cur and cur in bone_names:
                st = color.get(cur, 0)
                if st == 2:
                    break
                if st == 1:
                    cyc_nodes = path[path_idx[cur]:] + [cur]
                    cyc_key = "->".join(sorted(set(cyc_nodes)))
                    if cyc_key not in reported_cycles:
                        reported_cycles.add(cyc_key)
                        if len(cyc_nodes) == 2 and cyc_nodes[0] == cyc_nodes[1]:
                            errors.append(f"self_parent_cycle:{cur}")
                        else:
                            errors.append(f"bone_hierarchy_cycle:{'->'.join(cyc_nodes)}")
                    break
                color[cur] = 1
                path_idx[cur] = len(path)
                path.append(cur)
                cur = parent_map.get(cur, "")
            for node in path:
                color[node] = 2
        if rig.get("rigType") in ("R15", "CustomSkinned", "VehicleRig", "MechanicalRig") and not bones:
            warnings.append(f"rigType {rig.get('rigType')} has no explicit bone hierarchy yet")
        seen_sock = set()
        for s in sockets:
            sname = str(s.get("name") or "").strip()
            if not sname:
                errors.append("socket_missing_name")
            elif sname in seen_sock:
                errors.append(f"duplicate_socket:{sname}")
            seen_sock.add(sname)
            attach_bone = str(s.get("bone") or "").strip()
            if attach_bone and bone_names and attach_bone not in bone_names:
                warnings.append(f"socket_bone_not_found:{sname}->{attach_bone}")
        return {
            "ok": len(errors) == 0,
            "draftId": draft_id,
            "rigType": rig.get("rigType") or "None",
            "boneCount": len(bones),
            "socketCount": len(sockets),
            "errors": errors,
            "warnings": warnings,
        }

    def configure_damage_states(self, draft_id: str, states: List[Dict[str, Any]]) -> Dict[str, Any]:
        draft = self._state.get("drafts", {}).get(draft_id)
        if not draft:
            return {"ok": False, "error": f"draft not found: {draft_id}"}
        self._ensure_draft_meta(draft)
        if draft.get("versionLocked"):
            return {"ok": False, "error": "version_locked", "message": "资产已锁定，请先解锁再配置破损状态。"}
        normalized: List[Dict[str, Any]] = []
        for idx, st in enumerate(states or []):
            normalized.append({
                "stateId": str(st.get("stateId") or f"dmg_{idx + 1}"),
                "label": str(st.get("label") or f"阶段 {idx + 1}"),
                "hpThreshold": max(0.0, min(1.0, float(st.get("hpThreshold", 0.5)))),
                "vfxId": str(st.get("vfxId") or ""),
                "materialOverride": str(st.get("materialOverride") or ""),
                "detachParts": list(st.get("detachParts") or []),
            })
        normalized.sort(key=lambda x: x["hpThreshold"], reverse=True)
        draft["damageStates"] = normalized
        self._save()
        return {"ok": True, "draftId": draft_id, "damageStates": copy.deepcopy(normalized)}

    def export_roundtrip_package(self, draft_id: str, *, fmt: str = "json_bundle", include_versions: bool = True) -> Dict[str, Any]:
        draft = self._state.get("drafts", {}).get(draft_id)
        if not draft:
            return {"ok": False, "error": f"draft not found: {draft_id}"}
        self._ensure_draft_meta(draft)
        payload = copy.deepcopy(draft)
        if not include_versions:
            payload["versions"] = []
        checksum = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
        return {
            "ok": True,
            "schemaVersion": "gamecraft.asset_roundtrip.v1",
            "format": str(fmt or "json_bundle"),
            "exportedAt": _now_iso(),
            "checksum": checksum,
            "draft": payload,
        }

    def import_roundtrip_package(
        self,
        package: Dict[str, Any],
        *,
        overwrite_draft_id: str = "",
        overwrite: bool = False,
        expected_version_id: str = "",
        project_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not isinstance(package, dict) or not isinstance(package.get("draft"), dict):
            return {"ok": False, "error": "invalid_roundtrip_package"}
        schema_ver = str(package.get("schemaVersion") or "").strip()
        if schema_ver and schema_ver != "gamecraft.asset_roundtrip.v1":
            return {
                "ok": False,
                "error": "unsupported_schema_version",
                "message": f"不支持的资产包 schemaVersion：{schema_ver}",
            }
        raw_incoming = copy.deepcopy(package["draft"])
        checksum_expected = str(package.get("checksum") or "").strip()
        checksum_actual = hashlib.sha256(
            json.dumps(raw_incoming, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()[:16]
        checksum_valid = (not checksum_expected) or (checksum_expected == checksum_actual)
        # Never execute or persist embedded scripts from third-party roundtrip packages.
        incoming, stripped_pkg = _strip_embedded_scripts(
            {k: v for k, v in package.items() if k != "draft"},
            path="$.package",
        )
        del incoming
        cleaned_draft, stripped_draft = _strip_embedded_scripts(raw_incoming, path="$.draft")
        stripped_scripts = stripped_pkg + stripped_draft
        if not isinstance(cleaned_draft, dict):
            return {"ok": False, "error": "invalid_roundtrip_package"}
        source_draft_id = str(cleaned_draft.get("draftId") or "").strip()
        # Strip untrusted ownership/binding metadata from incoming packages.
        for untrusted_key in ("owner", "loadedTarget", "bindingId", "studioId", "placeFile"):
            cleaned_draft.pop(untrusted_key, None)

        req_target_id = str(overwrite_draft_id or "").strip()
        if overwrite:
            target_id = req_target_id or source_draft_id
            existing = self._state.get("drafts", {}).get(target_id)
            if not existing:
                return {"ok": False, "error": "draft_not_found", "code": "NOT_FOUND", "message": f"目标草稿不存在：{target_id}"}
            if project_id is not None:
                _, access_err = self.check_draft_project_access(target_id, project_id)
                if access_err is not None:
                    return access_err
            if existing.get("versionLocked"):
                return {"ok": False, "error": "version_locked", "code": "VERSION_LOCKED", "message": f"目标草稿 {target_id} 已锁定，拒绝覆盖导入。"}
            if self._has_overlay_entries(existing.get("manualOverlay")):
                return {
                    "ok": False,
                    "error": "unsaved_manual_changes",
                    "code": "STAGING_CONFLICT",
                    "message": f"目标草稿 {target_id} 存在未保存人工修改，拒绝覆盖导入。",
                }
            cur_vid = str(existing.get("versionId") or "").strip()
            exp_vid = str(expected_version_id or "").strip()
            if not exp_vid or exp_vid != cur_vid:
                return {
                    "ok": False,
                    "error": "stale_draft_version",
                    "code": "STALE_REVISION",
                    "message": f"覆盖导入须匹配当前版本 {cur_vid}。",
                    "expectedVersionId": exp_vid,
                    "currentVersionId": cur_vid,
                }
            with self._lock:
                self._ensure_draft_meta(existing)
                self._ensure_baseline_version_locked(existing, label="pre_import_overwrite")
                next_rev = max(1, int(existing.get("revision") or 1)) + 1
                ver_num = len(existing["versions"]) + 1
                new_vid = f"imp_{ver_num}_{uuid.uuid4().hex[:6]}"
                existing["name"] = cleaned_draft.get("name") or existing.get("name")
                existing["parts"] = copy.deepcopy(cleaned_draft.get("parts") or [])
                existing["baseParts"] = copy.deepcopy(existing["parts"])
                if isinstance(cleaned_draft.get("materials"), dict):
                    existing["materials"] = copy.deepcopy(cleaned_draft["materials"])
                if isinstance(cleaned_draft.get("rig"), dict):
                    existing["rig"] = copy.deepcopy(cleaned_draft["rig"])
                if isinstance(cleaned_draft.get("vfxSockets"), list):
                    existing["vfxSockets"] = copy.deepcopy(cleaned_draft["vfxSockets"])
                if isinstance(cleaned_draft.get("damageStates"), list):
                    existing["damageStates"] = copy.deepcopy(cleaned_draft["damageStates"])
                existing["previousVersionId"] = cur_vid
                existing["versionId"] = new_vid
                existing["revision"] = next_rev
                existing["source"] = "local_import"
                existing["importedAt"] = _now_iso()
                existing["localSaved"] = True
                existing["previewRendered"] = False
                existing["studioApplied"] = False
                existing["scriptsExecuted"] = False
                if stripped_scripts:
                    existing["strippedScripts"] = stripped_scripts
                existing["versions"].append({
                    "versionId": new_vid,
                    "versionNumber": ver_num,
                    "revision": next_rev,
                    "label": f"import_v{ver_num}",
                    "note": f"从包导入新版本（来源 {source_draft_id or 'unknown'}）",
                    "author": "local_import",
                    "savedAt": _now_iso(),
                    "state": self._snapshot_draft_state(existing),
                })
                existing["studioPlacementPreflight"] = compute_studio_placement_preflight(existing.get("parts") or [])
                existing["updatedAt"] = _now_iso()
                self._save()
                draft_view = _draft_with_preflight(existing)
            return {
                "ok": True,
                "draftId": target_id,
                "versionId": new_vid,
                "importedAsCopy": False,
                "checksum": checksum_expected,
                "checksumActual": checksum_actual,
                "checksumValid": checksum_valid,
                "scriptsExecuted": False,
                "strippedScripts": stripped_scripts,
                "studioPlacementPreflight": draft_view["studioPlacementPreflight"],
                "draft": draft_view,
            }

        # Default safe behavior (G23): ALWAYS create a copy; never overwrite an existing draft or history!
        if req_target_id:
            existing_named = self._state.get("drafts", {}).get(req_target_id)
            if existing_named is not None:
                if existing_named.get("versionLocked"):
                    return {"ok": False, "error": "version_locked", "code": "VERSION_LOCKED", "message": f"目标草稿 {req_target_id} 已锁定，拒绝覆盖导入。"}
                if self._has_overlay_entries(existing_named.get("manualOverlay")):
                    return {
                        "ok": False,
                        "error": "unsaved_manual_changes",
                        "code": "STAGING_CONFLICT",
                        "message": f"目标草稿 {req_target_id} 存在未保存人工修改，拒绝覆盖导入。",
                    }
                return {
                    "ok": False,
                    "error": "draft_id_conflict",
                    "code": "STAGING_CONFLICT",
                    "message": f"目标草稿 ID '{req_target_id}' 已存在，未指定 overwrite=True 拒绝覆盖。",
                }
            new_draft_id = req_target_id
        else:
            new_draft_id = f"draft_{uuid.uuid4().hex[:8]}"
            while new_draft_id in (self._state.get("drafts") or {}):
                new_draft_id = f"draft_{uuid.uuid4().hex[:8]}"
        new_ver_id = f"ver_{uuid.uuid4().hex[:8]}"
        cleaned_draft["draftId"] = new_draft_id
        cleaned_draft["versionId"] = new_ver_id
        if source_draft_id:
            cleaned_draft["importedFromDraftId"] = source_draft_id
        if project_id:
            cleaned_draft["projectId"] = str(project_id).strip()
        elif not cleaned_draft.get("projectId"):
            cleaned_draft.pop("projectId", None)
        cleaned_draft["source"] = "local_import"
        cleaned_draft["importedAt"] = _now_iso()
        cleaned_draft["localSaved"] = True
        cleaned_draft["previewRendered"] = False
        cleaned_draft["studioApplied"] = False
        cleaned_draft["scriptsExecuted"] = False
        cleaned_draft["revision"] = 1
        cleaned_draft["versions"] = []
        cleaned_draft["manualOverlay"] = self._empty_manual_overlay()
        cleaned_draft["baseParts"] = copy.deepcopy(cleaned_draft.get("parts") or [])
        if stripped_scripts:
            cleaned_draft["strippedScripts"] = stripped_scripts
        self._ensure_draft_meta(cleaned_draft)
        cleaned_draft["studioPlacementPreflight"] = compute_studio_placement_preflight(cleaned_draft.get("parts") or [])
        with self._lock:
            self._state.setdefault("drafts", {})[new_draft_id] = cleaned_draft
            self._save()
        draft_view = _draft_with_preflight(cleaned_draft)
        return {
            "ok": True,
            "draftId": new_draft_id,
            "versionId": new_ver_id,
            "importedFromDraftId": source_draft_id,
            "importedAsCopy": True,
            "checksum": checksum_expected,
            "checksumActual": checksum_actual,
            "checksumValid": checksum_valid,
            "scriptsExecuted": False,
            "strippedScripts": stripped_scripts,
            "studioPlacementPreflight": draft_view["studioPlacementPreflight"],
            "draft": draft_view,
        }

    @staticmethod
    def probe_modeling_capabilities(
        *,
        allow_cloud: bool = False,
        has_studio_bridge: bool = False,
    ) -> Dict[str, Any]:
        """Read-only capability probe isolating local draft/import, cloud assets, and external tools."""
        blender_available = False
        blender_path = ""
        blender_reason = ""
        try:
            from .blender_runner import find_blender_exe

            blender_path = str(find_blender_exe())
            blender_available = True
        except Exception as exc:
            blender_reason = str(exc) or "Blender 未安装或不可用"

        cloud_available = bool(allow_cloud and has_studio_bridge)
        if not allow_cloud:
            cloud_reason = "未授权云端资产访问，已保留本地草稿能力。"
        elif not has_studio_bridge:
            cloud_reason = "未连接 Studio 桥接，云端资产暂不可用，已保留本地草稿能力。"
        else:
            cloud_reason = ""

        return {
            "ok": True,
            "localDraft": {
                "available": True,
                "maxDraftParts": 256,
                "studioPlacementMaxParts": STUDIO_PLACEMENT_MAX_PARTS,
                "supportedStudioShapes": sorted(STUDIO_PLACEMENT_SUPPORTED_SHAPES),
                "reason": "",
            },
            "localImport": {
                "available": True,
                "allowedFormats": ["gamecraft.asset_roundtrip.v1", "glb"],
                "executeEmbeddedScripts": False,
                "reason": "",
            },
            "cloudAssets": {
                "available": cloud_available,
                "permissionGranted": bool(allow_cloud),
                "studioConnected": bool(has_studio_bridge),
                "localDraftPreserved": True,
                "reason": cloud_reason,
            },
            "externalTools": {
                "blender": {
                    "available": blender_available,
                    "path": blender_path,
                    "localDraftPreserved": True,
                    "reason": blender_reason,
                }
            },
        }

    def audit_asset_quality(self, draft_id: str) -> Dict[str, Any]:
        draft = self._state.get("drafts", {}).get(draft_id)
        if not draft:
            return {"ok": False, "error": f"draft not found: {draft_id}"}
        self._ensure_draft_meta(draft)
        preflight = self.preflight_asset(
            dimensions=draft.get("dimensions") or [1, 1, 1],
            origin_anchor=draft.get("originAnchor") or "bottom_center",
            collision_mode=draft.get("collisionMode") or "box",
            uv_verified=bool(draft.get("uvVerified", True)),
            vfx_sockets=draft.get("vfxSockets") or [],
        )
        studio_preflight = compute_studio_placement_preflight(draft.get("parts") or [])
        rig_check = self.validate_rig_integrity(draft_id)
        issues: List[Dict[str, Any]] = []
        for e in preflight.get("errors") or []:
            issues.append({"severity": "error", "code": "preflight", "message": e})
        for w in preflight.get("warnings") or []:
            issues.append({"severity": "warning", "code": "preflight", "message": w})
        if not studio_preflight["compatible"] and studio_preflight["partCount"] > 0:
            issues.append({"severity": "warning", "code": "studio_placement", "message": studio_preflight["reason"]})
        elif any(w.startswith("workbench_writeback_limit:") for w in studio_preflight["warnings"]):
            issues.append({
                "severity": "warning",
                "code": "workbench_writeback",
                "message": f"部件数 {studio_preflight['partCount']} 超过工作台按名写回建议上限 {STUDIO_WORKBENCH_WRITEBACK_WARN_PARTS}。",
            })
        for e in rig_check.get("errors") or []:
            issues.append({"severity": "error", "code": "rig", "message": e})
        for w in rig_check.get("warnings") or []:
            issues.append({"severity": "warning", "code": "rig", "message": w})
        if not draft.get("materials"):
            issues.append({"severity": "info", "code": "material", "message": "尚未配置 PBR 材质参数，将使用基础颜色。"})
        if not draft.get("versions"):
            issues.append({"severity": "info", "code": "versioning", "message": "尚未保存版本快照，建议修改前保存基线版本。"})
        err_cnt = sum(1 for i in issues if i["severity"] == "error")
        warn_cnt = sum(1 for i in issues if i["severity"] == "warning")
        score = max(0, 100 - err_cnt * 25 - warn_cnt * 8)
        return {
            "ok": err_cnt == 0,
            "draftId": draft_id,
            "score": score,
            "errorCount": err_cnt,
            "warningCount": warn_cnt,
            "issues": issues,
            "preflight": preflight,
            "studioPlacementPreflight": studio_preflight,
            "rigValidation": rig_check,
        }

    @staticmethod
    def _empty_manual_overlay() -> Dict[str, Any]:
        return {"added": [], "overrides": {}, "removed": []}

    @staticmethod
    def _has_overlay_entries(overlay: Any) -> bool:
        if not isinstance(overlay, dict):
            return False
        return bool(overlay.get("added") or overlay.get("overrides") or overlay.get("removed"))

    @staticmethod
    def _normalize_manual_overlay(raw: Any) -> Dict[str, Any]:
        src = raw.get("overlay") if (isinstance(raw, dict) and isinstance(raw.get("overlay"), dict)) else raw
        if not isinstance(src, dict):
            return {"added": [], "overrides": {}, "removed": []}
        added = [copy.deepcopy(p) for p in (src.get("added") or []) if isinstance(p, dict) and str(p.get("name") or "").strip()]
        overrides: Dict[str, Dict[str, Any]] = {}
        raw_ov = src.get("overrides")
        if isinstance(raw_ov, dict):
            for k, v in raw_ov.items():
                name = str(k or "").strip()
                if name and isinstance(v, dict):
                    overrides[name] = copy.deepcopy(v)
        removed = list(dict.fromkeys(str(x).strip() for x in (src.get("removed") or []) if str(x).strip()))
        return {"added": added, "overrides": overrides, "removed": removed}

    @staticmethod
    def _apply_manual_overlay_to_parts(base_parts: List[Dict[str, Any]], overlay: Any) -> List[Dict[str, Any]]:
        if not isinstance(overlay, dict):
            return copy.deepcopy(base_parts or [])
        removed = {str(x).strip() for x in (overlay.get("removed") or []) if str(x).strip()}
        overrides = overlay.get("overrides") if isinstance(overlay.get("overrides"), dict) else {}
        added = overlay.get("added") if isinstance(overlay.get("added"), list) else []
        out: List[Dict[str, Any]] = []
        seen: set[str] = set()
        for pt in base_parts or []:
            if not isinstance(pt, dict):
                continue
            pname = str(pt.get("name") or "").strip()
            if pname and pname in removed:
                continue
            merged = copy.deepcopy(pt)
            if pname and isinstance(overrides.get(pname), dict):
                merged.update(copy.deepcopy(overrides[pname]))
            if pname:
                seen.add(pname)
            out.append(merged)
        for ap in added:
            if not isinstance(ap, dict):
                continue
            aname = str(ap.get("name") or "").strip()
            if not aname or aname in removed:
                continue
            if aname in seen:
                for idx, cur in enumerate(out):
                    if str(cur.get("name") or "").strip() == aname:
                        out[idx] = copy.deepcopy(ap)
                        break
            else:
                out.append(copy.deepcopy(ap))
                seen.add(aname)
        return out

    def get_manual_overlay(self, draft_id: str) -> Dict[str, Any]:
        self.reload_state()
        draft = self._state.get("drafts", {}).get(draft_id)
        if not draft:
            return {"ok": False, "error": f"draft not found: {draft_id}"}
        self._ensure_draft_meta(draft)
        ov = self._normalize_manual_overlay(draft.get("manualOverlay"))
        return {
            "ok": True,
            "draftId": draft_id,
            "versionId": draft.get("versionId"),
            "revision": max(1, int(draft.get("revision") or 1)),
            "overlay": ov,
            "hasChanges": self._has_overlay_entries(ov),
            "manualEditHistory": copy.deepcopy(draft.get("manualEditHistory") or []),
        }

    def set_manual_overlay(self, draft_id: str, overlay: Any, *, merge: bool = False) -> Dict[str, Any]:
        self.reload_state()
        draft = self._state.get("drafts", {}).get(draft_id)
        if not draft:
            return {"ok": False, "error": f"draft not found: {draft_id}"}
        self._ensure_draft_meta(draft)
        if draft.get("versionLocked"):
            return {"ok": False, "error": "version_locked", "message": draft.get("versionLockReason") or "草稿版本已锁定，无法修改手工叠加层。"}
        prev_ov = self._normalize_manual_overlay(draft.get("manualOverlay"))
        prev_parts = copy.deepcopy(draft.get("parts") or [])
        incoming = self._normalize_manual_overlay(overlay)
        if merge:
            cur_added = {str(p["name"]): p for p in prev_ov["added"]}
            for p in incoming["added"]:
                cur_added[str(p["name"])] = p
            cur_ov = dict(prev_ov["overrides"])
            for k, v in incoming["overrides"].items():
                base_k = dict(cur_ov.get(k) or {})
                base_k.update(v)
                cur_ov[k] = base_k
            cur_rem = list(dict.fromkeys([*prev_ov["removed"], *incoming["removed"]]))
            # If a removed part is re-added or overridden, un-remove it
            active_names = set(cur_added.keys()) | set(incoming["overrides"].keys())
            cur_rem = [r for r in cur_rem if r not in active_names]
            final_ov = {"added": list(cur_added.values()), "overrides": cur_ov, "removed": cur_rem}
        else:
            final_ov = incoming
        with self._lock:
            # Preserve pre-manual-edit baseline snapshot so original version stays inspectable/restorable.
            if not self._has_overlay_entries(prev_ov):
                draft["baseParts"] = copy.deepcopy(prev_parts)
                if self._has_overlay_entries(final_ov):
                    self._ensure_baseline_version_locked(draft, label="pre_manual_edit")
            base_src = draft["baseParts"] if isinstance(draft.get("baseParts"), list) else prev_parts
            merged_parts = self._apply_manual_overlay_to_parts(base_src, final_ov)
            changed = (final_ov != prev_ov) or (merged_parts != prev_parts)
            prev_vid = str(draft.get("versionId") or "")
            draft["manualOverlay"] = copy.deepcopy(final_ov)
            draft["parts"] = merged_parts
            if changed:
                next_rev = max(1, int(draft.get("revision") or 1)) + 1
                next_vid = f"man_{next_rev}_{uuid.uuid4().hex[:6]}"
                draft["revision"] = next_rev
                draft["previousVersionId"] = prev_vid
                draft["versionId"] = next_vid
                draft["localSaved"] = True
                draft["previewRendered"] = False
                draft["studioApplied"] = False
                hist = list(draft.get("manualEditHistory") or [])
                hist.append({
                    "revision": next_rev,
                    "fromVersionId": prev_vid,
                    "versionId": next_vid,
                    "at": _now_iso(),
                    "author": "user",
                    "addedCount": len(final_ov["added"]),
                    "overrideCount": len(final_ov["overrides"]),
                    "removedCount": len(final_ov["removed"]),
                })
                draft["manualEditHistory"] = hist[-50:]
            draft["studioPlacementPreflight"] = compute_studio_placement_preflight(merged_parts)
            draft["updatedAt"] = _now_iso()
            self._save()
        draft_view = _draft_with_preflight(draft)
        return {
            "ok": True,
            "draftId": draft_id,
            "versionId": draft_view["versionId"],
            "previousVersionId": prev_vid,
            "revision": draft_view["revision"],
            "overlay": copy.deepcopy(final_ov),
            "hasChanges": self._has_overlay_entries(final_ov),
            "parts": copy.deepcopy(merged_parts),
            "studioPlacementPreflight": draft_view["studioPlacementPreflight"],
            "draft": draft_view,
        }

    def clear_manual_overlay(self, draft_id: str) -> Dict[str, Any]:
        self.reload_state()
        draft = self._state.get("drafts", {}).get(draft_id)
        if not draft:
            return {"ok": False, "error": f"draft not found: {draft_id}"}
        self._ensure_draft_meta(draft)
        had_pending = self._has_overlay_entries(draft.get("manualOverlay"))
        empty = self._empty_manual_overlay()
        prev_vid = str(draft.get("versionId") or "")
        with self._lock:
            draft["manualOverlay"] = empty
            if had_pending:
                restored_parts = copy.deepcopy(draft.get("baseParts") or draft.get("parts") or [])
                draft["parts"] = restored_parts
                next_rev = max(1, int(draft.get("revision") or 1)) + 1
                next_vid = f"man_{next_rev}_{uuid.uuid4().hex[:6]}"
                draft["revision"] = next_rev
                draft["previousVersionId"] = prev_vid
                draft["versionId"] = next_vid
                draft["localSaved"] = True
                draft["previewRendered"] = False
                draft["studioApplied"] = False
                hist = list(draft.get("manualEditHistory") or [])
                hist.append({
                    "revision": next_rev,
                    "fromVersionId": prev_vid,
                    "versionId": next_vid,
                    "at": _now_iso(),
                    "author": "user",
                    "cleared": True,
                })
                draft["manualEditHistory"] = hist[-50:]
            draft["studioPlacementPreflight"] = compute_studio_placement_preflight(draft.get("parts") or [])
            draft["updatedAt"] = _now_iso()
            self._save()
        draft_view = _draft_with_preflight(draft)
        return {
            "ok": True,
            "draftId": draft_id,
            "versionId": draft_view["versionId"],
            "revision": draft_view["revision"],
            "overlay": empty,
            "hasChanges": False,
            "studioPlacementPreflight": draft_view["studioPlacementPreflight"],
            "draft": draft_view,
        }


DEFAULT_WIND_LANTERN_VFX: Dict[str, Any] = {
    "vfxId": "wind_lantern_flame",
    "name": "随风晃动的灯笼火光",
    "description": "雨夜营地灯笼分层特效：暖光、火星与轻烟三层独立可控",
    "shared": True,
    "revision": 1,
    "versionId": "vfx_builtin_v1",
    "layers": [
        {
            "layerId": "layer_light",
            "name": "随风火光",
            "type": "light",
            "enabled": True,
            "delaySec": 0.0,
            "loop": True,
            "trigger": "always",
            "windSensitive": True,
            "params": {"color": "#ffb347", "brightness": 2.2, "range": 16.0},
            "keyframes": [{"t": 0.0, "brightness": 2.0}, {"t": 0.5, "brightness": 2.4}],
            "revision": 1,
        },
        {
            "layerId": "layer_sparks",
            "name": "火星层",
            "type": "particle",
            "enabled": True,
            "delaySec": 0.1,
            "loop": True,
            "trigger": "always",
            "windSensitive": True,
            "params": {"rate": 12.0, "speed": 3.5, "lifetime": 0.9, "size": 0.18},
            "keyframes": [],
            "revision": 1,
        },
        {
            "layerId": "layer_smoke",
            "name": "烟雾层",
            "type": "particle",
            "enabled": True,
            "delaySec": 0.2,
            "loop": True,
            "trigger": "always",
            "windSensitive": True,
            "params": {"rate": 8.0, "speed": 1.6, "lifetime": 1.8, "opacity": 0.45, "size": 0.55},
            "keyframes": [],
            "revision": 1,
        },
    ],
    "createdAt": "2026-01-01T00:00:00Z",
}


class VfxWorkbenchManager:
    """Layered VFX editor: isolated layer edits, socket attach, explicit preview fidelity."""

    def __init__(self, data_dir: Path) -> None:
        self.path = Path(data_dir) / "vfx_workbench.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = _get_path_lock(self.path)
        with _cross_instance_lock(self.path):
            self._state = self._load()
            presets = self._state.setdefault("presets", {})
            if "wind_lantern_flame" not in presets:
                presets["wind_lantern_flame"] = copy.deepcopy(DEFAULT_WIND_LANTERN_VFX)
                self._save()
            elif isinstance(presets.get("wind_lantern_flame"), dict) and not presets["wind_lantern_flame"].get("projectId"):
                presets["wind_lantern_flame"].setdefault("shared", True)

    def _load(self) -> Dict[str, Any]:
        with self._lock:
            return _load_json_or_backup(self.path, {"presets": {}, "mounts": []})

    def _save(self) -> None:
        with self._lock:
            _atomic_write_json(self.path, self._state)

    @staticmethod
    def _ensure_vfx_version_meta(preset: Dict[str, Any]) -> None:
        rev = max(1, int(preset.get("revision") or 1))
        preset["revision"] = rev
        if not str(preset.get("versionId") or "").strip():
            preset["versionId"] = f"vfx_v{rev}"

    def _bump_vfx_version(self, preset: Dict[str, Any], prefix: str = "vfx") -> tuple[str, str, int]:
        self._ensure_vfx_version_meta(preset)
        prev_vid = str(preset.get("versionId") or "")
        next_rev = max(1, int(preset.get("revision") or 1)) + 1
        new_vid = f"{prefix}_r{next_rev}_{uuid.uuid4().hex[:6]}"
        preset["previousVersionId"] = prev_vid
        preset["versionId"] = new_vid
        preset["revision"] = next_rev
        preset["updatedAt"] = _now_iso()
        return prev_vid, new_vid, next_rev

    def check_preset_project_access(
        self,
        preset_or_id: Union[str, Dict[str, Any]],
        project_id: Optional[str],
        *,
        for_write: bool = False,
        allow_shared_read: Optional[bool] = None,
    ) -> tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """Verify VFX preset ownership against active project (fail-closed when project_id is provided).

        Returns (preset, err_dict), matching AssetWorkbenchManager.check_draft_project_access:
        - (None, None) when preset does not exist
        - (preset, None) when access is allowed
        - (None, err_dict) when access is denied (WRONG_PROJECT/UNOWNED_PRESET/SHARED_READONLY/MISSING_ACTIVE_PROJECT)
        """
        if isinstance(preset_or_id, dict):
            preset = preset_or_id
            vid = str(preset.get("vfxId") or "")
        else:
            vid = str(preset_or_id or "").strip()
            preset = self._state.get("presets", {}).get(vid)
        if not isinstance(preset, dict):
            return None, None
        # Omitted project_id (None) keeps legacy unit-test compatibility.
        if project_id is None:
            return preset, None
        req_pid = str(project_id).strip()
        item_pid = str(preset.get("projectId") or "").strip()
        is_shared = bool(preset.get("shared") or preset.get("isShared") or item_pid == "shared")
        can_read_shared = (not for_write) if allow_shared_read is None else (bool(allow_shared_read) and not for_write)
        if is_shared:
            if not can_read_shared:
                return None, {
                    "ok": False,
                    "error": "shared_preset_readonly",
                    "code": "SHARED_READONLY",
                    "vfxId": vid,
                    "activeProjectId": req_pid,
                    "detail": "内置共享特效预设只读，请先克隆到当前工程后再修改。",
                }
            return preset, None
        if not req_pid:
            return None, {
                "ok": False,
                "error": "missing_active_project",
                "code": "MISSING_ACTIVE_PROJECT",
                "vfxId": vid,
                "presetProjectId": item_pid,
                "activeProjectId": "",
                "detail": "当前未激活工程，禁止访问或修改私有特效预设。",
            }
        if not item_pid:
            return None, {
                "ok": False,
                "error": "unowned_preset",
                "code": "UNOWNED_PRESET",
                "vfxId": vid,
                "presetProjectId": "",
                "activeProjectId": req_pid,
                "detail": "历史无归属特效预设不可自动授权给当前工程。",
            }
        if item_pid != req_pid:
            return None, {
                "ok": False,
                "error": "wrong_project",
                "code": "WRONG_PROJECT",
                "vfxId": vid,
                "presetProjectId": item_pid,
                "activeProjectId": req_pid,
                "detail": "特效预设不属于当前工程，已拒绝跨工程访问或修改。",
            }
        return preset, None

    @staticmethod
    def _check_expected_version(
        preset: Dict[str, Any],
        expected_version_id: Optional[str],
    ) -> Optional[Dict[str, Any]]:
        VfxWorkbenchManager._ensure_vfx_version_meta(preset)
        exp_vid = str(expected_version_id).strip() if expected_version_id is not None else ""
        if not exp_vid:
            return None
        cur_vid = str(preset.get("versionId") or "").strip()
        if exp_vid != cur_vid:
            return {
                "ok": False,
                "error": "version_conflict",
                "code": "VERSION_CONFLICT",
                "conflict": True,
                "vfxId": str(preset.get("vfxId") or ""),
                "expectedVersionId": exp_vid,
                "currentVersionId": cur_vid,
                "currentRevision": max(1, int(preset.get("revision") or 1)),
            }
        return None

    def canvas_entries(self, project_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            return [
                {"kind": "vfx", "id": d["vfxId"], "version": d["versionId"],
                 "name": d.get("name") or "特效", "count": len(d.get("layers") or []),
                 "date": d.get("updatedAt") or d.get("createdAt")}
                for d in self._state.get("presets", {}).values()
                if project_id and d.get("projectId") == project_id and d.get("vfxId")
                and d.get("versionId") and not (d.get("isShared") or d.get("shared"))
            ]

    def list_presets(
        self,
        *,
        project_id: Optional[str] = None,
        include_shared: bool = True,
    ) -> List[Dict[str, Any]]:
        with _cross_instance_lock(self.path):
            self.reload_state()
            all_presets = list(self._state.get("presets", {}).values())
            if project_id is None:
                return [copy.deepcopy(p) for p in all_presets]
            req_pid = str(project_id).strip()
            out: List[Dict[str, Any]] = []
            for p in all_presets:
                item_pid = str(p.get("projectId") or "").strip()
                is_shared = bool(p.get("shared") or p.get("isShared") or item_pid == "shared")
                if not req_pid:
                    if include_shared and is_shared:
                        out.append(copy.deepcopy(p))
                    continue
                if item_pid == req_pid or (include_shared and is_shared):
                    out.append(copy.deepcopy(p))
            return out

    def get_preset(
        self,
        vfx_id: str,
        *,
        project_id: Optional[str] = None,
        include_shared: bool = True,
    ) -> Optional[Dict[str, Any]]:
        with _cross_instance_lock(self.path):
            self.reload_state()
            p, err = self.check_preset_project_access(vfx_id, project_id, for_write=False)
            if err is not None or p is None:
                return None
            if project_id is not None and not include_shared:
                item_pid = str(p.get("projectId") or "").strip()
                if bool(p.get("shared") or p.get("isShared") or item_pid == "shared"):
                    return None
            return copy.deepcopy(p)

    @staticmethod
    def _default_timeline() -> Dict[str, Any]:
        return {
            "durationSec": 2.0,
            "loop": True,
            "fps": 30,
            "phases": [
                {"name": "anticipation", "startSec": 0.0, "endSec": 0.4},
                {"name": "impact", "startSec": 0.4, "endSec": 1.1},
                {"name": "afterglow", "startSec": 1.1, "endSec": 2.0},
            ],
            "cues": [],
        }

    @staticmethod
    def _err_invalid(message: str, **extra: Any) -> Dict[str, Any]:
        out: Dict[str, Any] = {"ok": False, "error": message, "code": "INVALID_ARGUMENT"}
        out.update(extra)
        return out

    @classmethod
    def _normalize_cue_item(cls, raw: Any, *, duration_sec: float, phases: List[Dict[str, Any]]) -> tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        if not isinstance(raw, dict):
            return None, cls._err_invalid("cue 必须是对象")
        action_type = str(raw.get("actionType") or raw.get("action_type") or "").strip()
        if action_type not in VALID_TIMELINE_CUE_TYPES:
            return None, cls._err_invalid(
                f"invalid cue action_type: {action_type}",
                valid=sorted(VALID_TIMELINE_CUE_TYPES),
            )
        params = raw.get("params")
        if params is not None and not isinstance(params, dict):
            return None, cls._err_invalid("cue params must be an object")
        if isinstance(params, dict):
            p_err = _validate_finite_vfx_value(params, "cue.params")
            if p_err:
                return None, cls._err_invalid(p_err)
        raw_t = raw.get("timeSec", raw.get("time_sec"))
        if raw_t is None or isinstance(raw_t, bool):
            return None, cls._err_invalid("invalid time_sec value")
        try:
            t_raw = float(raw_t)
        except (TypeError, ValueError):
            return None, cls._err_invalid("invalid time_sec value")
        if not math.isfinite(t_raw):
            return None, cls._err_invalid("non_finite_numeric_value:timeSec")
        if t_raw < 0.0:
            return None, cls._err_invalid("timeSec 必须 >= 0")
        t = max(0.0, min(float(duration_sec), t_raw))
        resolved_phase = str(raw.get("phase") or "").strip()
        if not resolved_phase:
            for ph in phases or []:
                if float(ph.get("startSec", 0.0)) <= t <= float(ph.get("endSec", duration_sec)):
                    resolved_phase = str(ph.get("name") or "")
                    break
        cue = {
            "cueId": str(raw.get("cueId") or f"cue_{uuid.uuid4().hex[:6]}"),
            "timeSec": round(t, 3),
            "actionType": action_type,
            "layerId": str(raw.get("layerId") or raw.get("layer_id") or ""),
            "phase": resolved_phase or "impact",
            "label": str(raw.get("label") or f"{action_type}@{t:.2f}s"),
            "params": copy.deepcopy(params or {}),
        }
        return cue, None

    @classmethod
    def _normalize_event_binding_item(cls, raw: Any, *, vfx_id: str) -> tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        if not isinstance(raw, dict):
            return None, cls._err_invalid("eventBinding 必须是对象")
        event_type = str(raw.get("eventType") or raw.get("event_type") or "").strip()
        if event_type not in VALID_VFX_EVENT_TYPES:
            return None, cls._err_invalid(
                f"invalid event_type: {event_type}",
                valid=sorted(VALID_VFX_EVENT_TYPES),
            )
        conditions = raw.get("conditions")
        if conditions is not None and not isinstance(conditions, dict):
            return None, cls._err_invalid("conditions must be an object")
        if isinstance(conditions, dict):
            c_err = _validate_finite_vfx_value(conditions, "eventBinding.conditions")
            if c_err:
                return None, cls._err_invalid(c_err)
        raw_cd = raw.get("cooldownSec", raw.get("cooldown_sec", 0.0))
        raw_pool = raw.get("poolSize", raw.get("pool_size", 8))
        raw_clean = raw.get("autoCleanupSec", raw.get("auto_cleanup_sec", 3.0))
        if isinstance(raw_cd, bool) or isinstance(raw_pool, bool) or isinstance(raw_clean, bool):
            return None, cls._err_invalid("invalid numeric field in event binding")
        try:
            cd_raw = float(raw_cd)
            clean_raw = float(raw_clean)
            if not (math.isfinite(cd_raw) and math.isfinite(clean_raw)):
                return None, cls._err_invalid("non_finite_numeric_value:eventBinding")
            cd_val = max(0.0, cd_raw)
            pool_val = max(1, int(raw_pool))
            clean_val = max(0.2, clean_raw)
        except (TypeError, ValueError):
            return None, cls._err_invalid("invalid numeric field in event binding")
        binding = {
            "bindingId": str(raw.get("bindingId") or f"bind_{uuid.uuid4().hex[:6]}"),
            "vfxId": vfx_id,
            "eventType": event_type,
            "sourceTag": str(raw.get("sourceTag") or raw.get("source_tag") or ""),
            "socketName": str(raw.get("socketName") or raw.get("socket_name") or "Socket_VFX"),
            "cooldownSec": cd_val,
            "poolSize": pool_val,
            "autoCleanupSec": clean_val,
            "conditions": copy.deepcopy(conditions or {}),
            "createdAt": str(raw.get("createdAt") or _now_iso()),
        }
        return binding, None

    @classmethod
    def _build_timeline_candidate(
        cls,
        base_tl: Dict[str, Any],
        *,
        duration_sec: Any = None,
        loop: Any = None,
        fps: Any = None,
        phases: Optional[List[Dict[str, Any]]] = None,
        cues: Optional[List[Dict[str, Any]]] = None,
        replace_cues: Any = None,
        strict_types: bool = False,
    ) -> tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        if replace_cues is not None and not isinstance(replace_cues, bool):
            return None, cls._err_invalid("replaceCues 必须为布尔值")
        if loop is not None and not isinstance(loop, bool):
            return None, cls._err_invalid("loop 必须为布尔值")
        tl = copy.deepcopy(base_tl or cls._default_timeline())
        if duration_sec is not None:
            if isinstance(duration_sec, bool):
                return None, cls._err_invalid("invalid numeric field in timeline config")
            try:
                dur_raw = float(duration_sec)
            except (TypeError, ValueError):
                return None, cls._err_invalid("invalid numeric field in timeline config")
            if not math.isfinite(dur_raw):
                return None, cls._err_invalid("non_finite_numeric_value:durationSec")
            if strict_types and dur_raw <= 0.0:
                return None, cls._err_invalid("durationSec 必须大于 0")
            dur = max(0.1, dur_raw)
        else:
            dur = max(0.1, float(tl.get("durationSec", 2.0)))
        if fps is not None:
            if isinstance(fps, bool):
                return None, cls._err_invalid("invalid numeric field in timeline config")
            try:
                fps_val = max(10, min(120, int(fps)))
            except (TypeError, ValueError):
                return None, cls._err_invalid("invalid numeric field in timeline config")
        else:
            fps_val = max(10, min(120, int(tl.get("fps", 30))))
        if phases is not None:
            if not isinstance(phases, list) or any(not isinstance(ph, dict) for ph in phases):
                return None, cls._err_invalid("phases must be a list of objects")
            for ph in phases:
                p_err = _validate_finite_vfx_value(ph, "phases")
                if p_err:
                    return None, cls._err_invalid(p_err)
            final_phases = copy.deepcopy(phases)
        elif duration_sec is not None:
            final_phases = [
                {"name": "anticipation", "startSec": 0.0, "endSec": round(dur * 0.2, 3)},
                {"name": "impact", "startSec": round(dur * 0.2, 3), "endSec": round(dur * 0.55, 3)},
                {"name": "afterglow", "startSec": round(dur * 0.55, 3), "endSec": round(dur, 3)},
            ]
        else:
            final_phases = copy.deepcopy(tl.get("phases") or cls._default_timeline()["phases"])
        tl["durationSec"] = dur
        tl["loop"] = bool(loop) if loop is not None else bool(tl.get("loop", True))
        tl["fps"] = fps_val
        tl["phases"] = final_phases

        if cues is not None:
            if not isinstance(cues, list):
                return None, cls._err_invalid("cues 必须为列表")
            norm_cues: List[Dict[str, Any]] = []
            for raw_cue in cues:
                c_obj, c_err = cls._normalize_cue_item(raw_cue, duration_sec=dur, phases=final_phases)
                if c_err is not None or c_obj is None:
                    return None, c_err
                norm_cues.append(c_obj)
            merged_cues = norm_cues if replace_cues is True else (list(tl.get("cues") or []) + norm_cues)
            merged_cues.sort(key=lambda c: float(c.get("timeSec", 0.0)))
            tl["cues"] = merged_cues
        elif replace_cues is True:
            tl["cues"] = []
        else:
            tl.setdefault("cues", [])
        tl["updatedAt"] = _now_iso()
        return tl, None

    def create_vfx_preset(
        self,
        *,
        name: str,
        layers: List[Dict[str, Any]],
        description: str = "",
        vfx_id: Optional[str] = None,
        project_id: Optional[str] = None,
        timeline: Optional[Dict[str, Any]] = None,
        cues: Optional[List[Dict[str, Any]]] = None,
        event_bindings: Optional[List[Dict[str, Any]]] = None,
        commit_boundary: Optional[Callable[[], Optional[Dict[str, Any]]]] = None,
    ) -> Dict[str, Any]:
        """Validate the entire preset (layers, timeline, cues, bindings) in memory before a single locked save."""
        req_vid = str(vfx_id).strip() if vfx_id else ""
        if not isinstance(layers, list):
            raise ValueError("INVALID_ARGUMENT: layers must be a list")
        normalized: List[Dict[str, Any]] = []
        for idx, raw in enumerate(layers):
            if not isinstance(raw, dict):
                raise ValueError(f"INVALID_ARGUMENT: layers[{idx}] must be an object")
            ltype = str(raw.get("type") or "particle")
            if ltype not in VALID_VFX_LAYER_TYPES:
                raise ValueError(f"invalid vfx layer type: {ltype}")
            raw_delay = raw.get("delaySec", 0.0)
            if isinstance(raw_delay, bool):
                raise ValueError(f"INVALID_ARGUMENT: non_numeric_delaySec:{ltype}")
            delay_val = float(raw_delay)
            if not math.isfinite(delay_val):
                raise ValueError(f"non_finite_delaySec:{ltype}")
            params_copy = copy.deepcopy(raw.get("params") or {})
            if not isinstance(params_copy, dict):
                raise ValueError(f"INVALID_ARGUMENT: layers[{idx}].params must be an object")
            p_err = _validate_finite_vfx_value(params_copy, f"layers[{idx}].params")
            if p_err:
                raise ValueError(p_err)
            raw_enabled = raw.get("enabled", True)
            raw_loop = raw.get("loop", True)
            raw_wind = raw.get("windSensitive", False)
            if not isinstance(raw_enabled, bool) or not isinstance(raw_loop, bool) or not isinstance(raw_wind, bool):
                raise ValueError(f"INVALID_ARGUMENT: layers[{idx}] boolean flags must be bool")
            normalized.append({
                "layerId": str(raw.get("layerId") or f"layer_{idx + 1}"),
                "name": str(raw.get("name") or f"Layer {idx + 1}"),
                "type": ltype,
                "enabled": raw_enabled,
                "delaySec": delay_val,
                "loop": raw_loop,
                "trigger": str(raw.get("trigger") or "always"),
                "windSensitive": raw_wind,
                "params": params_copy,
                "keyframes": copy.deepcopy(raw.get("keyframes") or []),
                "revision": 1,
            })

        # Validate timeline/cues/event_bindings BEFORE acquiring lock or touching _state.
        if timeline is not None and not isinstance(timeline, dict):
            raise ValueError("INVALID_ARGUMENT: timeline must be an object")
        tl_src = timeline or {}
        tl_cues_combined: Optional[List[Dict[str, Any]]] = None
        if isinstance(tl_src.get("cues"), list) or cues is not None:
            if tl_src.get("cues") is not None and not isinstance(tl_src.get("cues"), list):
                raise ValueError("INVALID_ARGUMENT: timeline.cues must be a list")
            if cues is not None and not isinstance(cues, list):
                raise ValueError("INVALID_ARGUMENT: cues must be a list")
            tl_cues_combined = list(tl_src.get("cues") or []) + list(cues or [])
        tl_candidate, tl_err = self._build_timeline_candidate(
            self._default_timeline(),
            duration_sec=tl_src.get("durationSec") if "durationSec" in tl_src else None,
            loop=tl_src.get("loop") if "loop" in tl_src else None,
            fps=tl_src.get("fps") if "fps" in tl_src else None,
            phases=tl_src.get("phases") if "phases" in tl_src else None,
            cues=tl_cues_combined,
            replace_cues=True if tl_cues_combined is not None else None,
        )
        if tl_err is not None or tl_candidate is None:
            raise ValueError(f"INVALID_ARGUMENT: {(tl_err or {}).get('error') or 'invalid timeline'}")

        provisional_vid = req_vid or f"vfx_{uuid.uuid4().hex[:8]}"
        norm_bindings: List[Dict[str, Any]] = []
        if event_bindings is not None:
            if not isinstance(event_bindings, list):
                raise ValueError("INVALID_ARGUMENT: eventBindings must be a list")
            for raw_b in event_bindings:
                b_obj, b_err = self._normalize_event_binding_item(raw_b, vfx_id=provisional_vid)
                if b_err is not None or b_obj is None:
                    raise ValueError(f"INVALID_ARGUMENT: {(b_err or {}).get('error') or 'invalid eventBinding'}")
                norm_bindings.append(b_obj)

        with _cross_instance_lock(self.path):
            self.reload_state()
            if req_vid and req_vid in (self._state.get("presets") or {}):
                raise ValueError(f"VFX_ID_CONFLICT: preset '{req_vid}' already exists")
            if commit_boundary is not None:
                boundary_res = commit_boundary()
                if isinstance(boundary_res, dict) and boundary_res.get("ok") is False:
                    code = str(boundary_res.get("code") or "SCOPE_CHANGED")
                    msg = str(boundary_res.get("message") or boundary_res.get("error") or code)
                    raise ValueError(f"{code}: {msg}")
            vid = req_vid or provisional_vid
            if not req_vid:
                while vid in (self._state.get("presets") or {}):
                    vid = f"vfx_{uuid.uuid4().hex[:8]}"
                for b_obj in norm_bindings:
                    b_obj["vfxId"] = vid
            preset: Dict[str, Any] = {
                "vfxId": vid,
                "name": name,
                "description": description,
                "revision": 1,
                "versionId": f"vfx_r1_{uuid.uuid4().hex[:6]}",
                "layers": normalized,
                "createdAt": _now_iso(),
                **({"projectId": str(project_id).strip()} if project_id and str(project_id).strip() else {}),
            }
            if timeline is not None or cues is not None:
                preset["timeline"] = tl_candidate
            if event_bindings is not None:
                preset["eventBindings"] = norm_bindings
            self._state.setdefault("presets", {})[vid] = preset
            self._save()
            return copy.deepcopy(preset)

    def preview_offline(self, vfx_id: str, *, project_id: Optional[str] = None) -> Dict[str, Any]:
        with _cross_instance_lock(self.path):
            self.reload_state()
            preset, err = self.check_preset_project_access(vfx_id, project_id, for_write=False)
            if err is not None or preset is None:
                return err or {"ok": False, "error": f"vfx preset not found: {vfx_id}", "code": "NOT_FOUND"}
            preset = copy.deepcopy(preset)
        active_layers = [ly for ly in preset["layers"] if ly.get("enabled", True)]
        return {
            "ok": True,
            "vfxId": vfx_id,
            "name": preset["name"],
            "versionId": preset.get("versionId"),
            "previewFidelity": "approximate_preview",
            "fidelityNote": "Offline preview is approximate; attach in live engine for verified render.",
            "activeLayerCount": len(active_layers),
            "layers": active_layers,
        }

    def update_vfx_layer(
        self,
        vfx_id: str,
        layer_id: str,
        patch: Dict[str, Any],
        *,
        project_id: Optional[str] = None,
        expected_version_id: Optional[str] = None,
        commit_boundary: Optional[Callable[[], Optional[Dict[str, Any]]]] = None,
    ) -> Dict[str, Any]:
        with _cross_instance_lock(self.path):
            self.reload_state()
            preset, err = self.check_preset_project_access(vfx_id, project_id, for_write=True)
            if err is not None or preset is None:
                return err or {"ok": False, "error": f"vfx preset not found: {vfx_id}", "code": "NOT_FOUND"}
            if commit_boundary is not None:
                boundary_res = commit_boundary()
                if isinstance(boundary_res, dict) and boundary_res.get("ok") is False:
                    rejected = copy.deepcopy(boundary_res)
                    rejected["ok"] = False
                    rejected.setdefault("vfxId", vfx_id)
                    return rejected
            ver_err = self._check_expected_version(preset, expected_version_id)
            if ver_err is not None:
                return ver_err
            target = None
            for ly in preset.get("layers", []):
                if ly.get("layerId") == layer_id or ly.get("name") == layer_id:
                    target = ly
                    break
            if target is None:
                return {"ok": False, "error": f"layer not found: {layer_id}", "code": "LAYER_NOT_FOUND"}
            if "delaySec" in patch:
                try:
                    if not math.isfinite(float(patch["delaySec"])):
                        return {"ok": False, "error": "non_finite_numeric_value:delaySec"}
                except (TypeError, ValueError):
                    return {"ok": False, "error": "invalid_numeric_value:delaySec"}
            if isinstance(patch.get("params"), dict):
                p_err = _validate_finite_vfx_value(patch["params"], "params")
                if p_err:
                    return {"ok": False, "error": p_err}
            if "keyframes" in patch:
                kf_err = _validate_finite_vfx_value(patch["keyframes"], "keyframes")
                if kf_err:
                    return {"ok": False, "error": kf_err}
            previous_preset = copy.deepcopy(preset)
            for key in ("enabled", "delaySec", "loop", "trigger", "windSensitive", "keyframes", "name"):
                if key in patch:
                    target[key] = copy.deepcopy(patch[key])
            if isinstance(patch.get("params"), dict):
                target.setdefault("params", {}).update(copy.deepcopy(patch["params"]))
            target["revision"] = int(target.get("revision") or 1) + 1
            prev_vid, new_vid, new_rev = self._bump_vfx_version(preset)
            self._save()
            return {
                "ok": True,
                "vfxId": vfx_id,
                "versionId": new_vid,
                "previousVersionId": prev_vid,
                "revision": new_rev,
                "updatedLayer": copy.deepcopy(target),
                "previousPreset": previous_preset,
                "preset": copy.deepcopy(preset),
            }

    def restore_preset_snapshot(
        self,
        vfx_id: str,
        *,
        snapshot: Dict[str, Any],
        expected_current_version_id: str,
        project_id: Optional[str] = None,
        commit_boundary: Optional[Callable[[], Optional[Dict[str, Any]]]] = None,
    ) -> Dict[str, Any]:
        """Atomically restore a preset snapshot inside the lock only when project and current version match."""
        if not isinstance(snapshot, dict):
            return self._err_invalid("snapshot 必须是对象")
        exp_vid = str(expected_current_version_id or "").strip()
        if not exp_vid:
            return self._err_invalid("expected_current_version_id 不能为空")
        with _cross_instance_lock(self.path):
            self.reload_state()
            preset, err = self.check_preset_project_access(vfx_id, project_id, for_write=True)
            if err is not None or preset is None:
                return err or {"ok": False, "error": f"vfx preset not found: {vfx_id}", "code": "NOT_FOUND"}
            if commit_boundary is not None:
                boundary_res = commit_boundary()
                if isinstance(boundary_res, dict) and boundary_res.get("ok") is False:
                    rejected = copy.deepcopy(boundary_res)
                    rejected["ok"] = False
                    rejected.setdefault("vfxId", vfx_id)
                    return rejected
            ver_err = self._check_expected_version(preset, exp_vid)
            if ver_err is not None:
                return ver_err
            previous_preset = copy.deepcopy(preset)
            restored = copy.deepcopy(snapshot)
            restored["vfxId"] = vfx_id
            owner_pid = str(preset.get("projectId") or "").strip()
            if owner_pid:
                restored["projectId"] = owner_pid
            restored.pop("shared", None)
            restored.pop("isShared", None)
            # Always advance revision/versionId monotonically so restored state never collides with stale refs.
            prev_vid = str(preset.get("versionId") or "")
            next_rev = max(1, int(preset.get("revision") or 1)) + 1
            new_vid = f"vfx_rb{next_rev}_{uuid.uuid4().hex[:6]}"
            restored["revision"] = next_rev
            restored["versionId"] = new_vid
            restored["previousVersionId"] = prev_vid
            restored["restoredFromVersionId"] = str(snapshot.get("versionId") or "")
            restored["updatedAt"] = _now_iso()
            self._state.setdefault("presets", {})[vfx_id] = restored
            self._save()
            return {
                "ok": True,
                "vfxId": vfx_id,
                "versionId": new_vid,
                "previousVersionId": prev_vid,
                "revision": next_rev,
                "previousPreset": previous_preset,
                "preset": copy.deepcopy(restored),
            }

    def delete_vfx_preset(
        self,
        vfx_id: str,
        *,
        project_id: Optional[str] = None,
        expected_version_id: Optional[str] = None,
        commit_boundary: Optional[Callable[[], Optional[Dict[str, Any]]]] = None,
    ) -> Dict[str, Any]:
        with _cross_instance_lock(self.path):
            self.reload_state()
            preset, err = self.check_preset_project_access(vfx_id, project_id, for_write=True)
            if err is not None or preset is None:
                return err or {"ok": False, "error": f"vfx preset not found: {vfx_id}", "code": "NOT_FOUND"}
            if commit_boundary is not None:
                boundary_res = commit_boundary()
                if isinstance(boundary_res, dict) and boundary_res.get("ok") is False:
                    rejected = copy.deepcopy(boundary_res)
                    rejected["ok"] = False
                    rejected.setdefault("vfxId", vfx_id)
                    return rejected
            ver_err = self._check_expected_version(preset, expected_version_id)
            if ver_err is not None:
                return ver_err
            deleted_preset = copy.deepcopy(self._state.get("presets", {}).pop(vfx_id))
            self._save()
            return {
                "ok": True,
                "vfxId": vfx_id,
                "deleted": True,
                "deletedVersionId": str(deleted_preset.get("versionId") or ""),
                "deletedPreset": deleted_preset,
            }

    async def attach_vfx_to_socket(
        self,
        bridge: Any,
        *,
        vfx_id: str,
        target_object_id: str,
        socket_name: str = "lantern_flame",
        register_to_library: bool = False,
        asset_name: Optional[str] = None,
        library: Any = None,
        layers: Any = None,
        expected_studio_id: str = "",
        expected_project_id: str = "",
        instance_refs: Optional[Dict[str, Any]] = None,
        attach_part_name: str = "",
        local_offset: Optional[List[float]] = None,
    ) -> Dict[str, Any]:
        if expected_project_id:
            with _cross_instance_lock(self.path):
                self.reload_state()
                preset, access_err = self.check_preset_project_access(vfx_id, expected_project_id, for_write=False)
                if access_err is not None:
                    # Legacy caller compatibility: allow attach_vfx_sync when a preset created without projectId
                    # is immediately attached in the same flow, while still blocking WRONG_PROJECT.
                    if access_err.get("code") == "UNOWNED_PRESET":
                        preset = self._state.get("presets", {}).get(vfx_id)
                        if not isinstance(preset, dict):
                            return {"ok": False, "error": f"vfx preset not found: {vfx_id}", "code": "NOT_FOUND"}
                    else:
                        return access_err
                if preset is None:
                    return {"ok": False, "error": f"vfx preset not found: {vfx_id}", "code": "NOT_FOUND"}
                preset = copy.deepcopy(preset)
        else:
            preset = self.get_preset(vfx_id)
            if not preset:
                return {"ok": False, "error": f"vfx preset not found: {vfx_id}"}
        effective_layers = _normalize_vfx_layers_input(layers) if layers is not None else list(preset["layers"])
        if not effective_layers:
            effective_layers = list(preset["layers"])
        for idx, ly in enumerate(effective_layers):
            val_err = _validate_finite_vfx_value(ly, f"layers[{idx}]")
            if val_err:
                return {"ok": False, "error": val_err}
        guard = await validate_studio_target_refs(
            [target_object_id],
            bridge=bridge,
            instance_refs=instance_refs,
            expected_studio_id=expected_studio_id,
            expected_project_id=expected_project_id,
        )
        if not guard.get("ok"):
            return guard
        sid = str(guard["liveStudioId"])
        luau = build_attach_vfx_luau(
            target_object_id=target_object_id,
            socket_name=socket_name,
            vfx_id=vfx_id,
            vfx_name=preset["name"],
            layers=effective_layers,
            attach_part_name=attach_part_name,
            local_offset=local_offset,
        )
        raw = await bridge.execute_luau(luau, studio_id=sid)
        parsed = _extract_bridge_json(raw) or {}
        if not parsed.get("ok"):
            return {"ok": False, "error": parsed.get("error") or "attach_vfx_failed", "raw": parsed}
        enabled_layers = [ly for ly in effective_layers if ly.get("enabled", True)]
        mounted_layers = list(parsed.get("mountedLayers") or [])
        mismatch_detail = ""
        if (parsed.get("targetObjectId") != target_object_id or parsed.get("socketName") != socket_name
                or parsed.get("vfxId") != vfx_id or
                [m.get("layerId") for m in mounted_layers] !=
                [ly["layerId"] for ly in enabled_layers]):
            mismatch_detail = "mount_target_or_layer_mismatch"
        else:
            for req_ly, mnt in zip(enabled_layers, mounted_layers):
                pr = req_ly.get("params") or {}
                if req_ly.get("type") == "light":
                    req_b = pr.get("brightness", pr.get("intensity"))
                    if req_b is not None:
                        if mnt.get("brightness") is None or abs(float(mnt["brightness"]) - float(req_b)) > 0.1:
                            mismatch_detail = f"{req_ly['layerId']}.brightness"
                            break
                    if pr.get("range") is not None:
                        if mnt.get("range") is None or abs(float(mnt["range"]) - float(pr["range"])) > 0.2:
                            mismatch_detail = f"{req_ly['layerId']}.range"
                            break
                elif req_ly.get("type", "particle") == "particle":
                    if pr.get("rate") is not None:
                        if mnt.get("rate") is None or abs(float(mnt["rate"]) - float(pr["rate"])) > 0.5:
                            mismatch_detail = f"{req_ly['layerId']}.rate"
                            break
                    if pr.get("opacity") is not None:
                        if mnt.get("opacity") is None or abs(float(mnt["opacity"]) - float(pr["opacity"])) > 0.05:
                            mismatch_detail = f"{req_ly['layerId']}.opacity"
                            break
                    if pr.get("intensity") is not None:
                        if mnt.get("intensity") is None or abs(float(mnt["intensity"]) - float(pr["intensity"])) > 0.1:
                            mismatch_detail = f"{req_ly['layerId']}.intensity"
                            break
                if pr.get("color"):
                    if not mnt.get("color") or str(mnt["color"]).lower() != str(pr["color"]).lower():
                        mismatch_detail = f"{req_ly['layerId']}.color"
                        break
        if mismatch_detail:
            # Clean up the mismatched VFX instance in Studio and report rollback status honestly
            rolled_back = False
            rb_err = ""
            rb_socket = str(parsed.get("socketName") or socket_name)
            rb_target = str(parsed.get("targetObjectId") or target_object_id)
            rb_luau = build_remove_vfx_luau(
                target_object_id=rb_target,
                socket_name=rb_socket,
                vfx_id=vfx_id,
            )
            try:
                rb_raw = await bridge.execute_luau(rb_luau, studio_id=sid)
                rb_parsed = _extract_bridge_json(rb_raw) or {}
                if rb_parsed.get("ok") is True:
                    rolled_back = True
                else:
                    rb_err = str(rb_parsed.get("error") or "vfx_rollback_rejected")
            except Exception as exc:
                rb_err = str(exc) or "vfx_rollback_exception"
            fail_res: Dict[str, Any] = {
                "ok": False,
                "error": "mount_readback_mismatch",
                "rolledBack": rolled_back,
                "rollbackStatus": "removed" if rolled_back else "rollback_failed",
                "rollbackError": rb_err,
            }
            if mismatch_detail != "mount_target_or_layer_mismatch":
                fail_res["detail"] = mismatch_detail
            return fail_res
        preview_only_fields = (
            [k for k in ("backdrop", "playbackSpeed", "playing", "onProp") if k in layers]
            if isinstance(layers, dict)
            else []
        )
        mount = {
            "mountId": f"mnt_{uuid.uuid4().hex[:8]}",
            "vfxId": vfx_id,
            "targetObjectId": target_object_id,
            "socketName": socket_name,
            "socketPath": parsed.get("socketPath") or "",
            "studioId": sid,
            "placeFile": str(guard.get("livePlaceFile") or ""),
            "projectId": str(expected_project_id or ""),
            "enabled": True,
            "playbackState": "playing",
            "mountedLayers": mounted_layers,
            "previewFidelity": "live_engine_verified",
            "verifiedScope": "mounted_layers", "renderVerified": False,
            "previewStatus": "approximate_preview",
            "mountStatus": "mounted",
            "readbackStatus": "verified",
            "previewOnlyFields": preview_only_fields,
            "createdAt": _now_iso(),
        }
        if layers is not None:
            stored = self._state.get("presets", {}).get(vfx_id)
            if isinstance(stored, dict):
                stored["layers"] = copy.deepcopy(effective_layers)
        self._state.setdefault("mounts", []).append(mount)
        self._save()
        lib_entry = None
        if register_to_library and library is not None:
            combo_name = asset_name or f"{preset['name']} @ {socket_name}"
            safe_socket = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in str(socket_name))
            lib_entry = library.register_asset({
                "assetId": f"vfx_combo_{vfx_id}_{safe_socket}",
                "name": combo_name,
                "category": "vfx_prop",
                "tags": ["vfx", "verified_combo", vfx_id, socket_name],
                "source": "workbench_vfx",
                "metadata": {"vfxId": vfx_id, "socketName": socket_name, "layers": effective_layers},
            })
        return {
            "ok": True,
            "mount": mount,
            "previewFidelity": "live_engine_verified",
            "verifiedScope": "mounted_layers", "renderVerified": False,
            "previewStatus": "approximate_preview",
            "mountStatus": "mounted",
            "readbackStatus": "verified",
            "previewOnlyFields": preview_only_fields,
            "libraryEntry": lib_entry,
        }

    def reload_state(self) -> None:
        with self._lock:
            self._state = self._load()
            presets = self._state.setdefault("presets", {})
            if "wind_lantern_flame" not in presets:
                presets["wind_lantern_flame"] = copy.deepcopy(DEFAULT_WIND_LANTERN_VFX)
            elif isinstance(presets.get("wind_lantern_flame"), dict) and not presets["wind_lantern_flame"].get("projectId"):
                presets["wind_lantern_flame"].setdefault("shared", True)

    def list_mounts(
        self,
        *,
        target_object_id: str = "",
        vfx_id: str = "",
        active_only: bool = True,
    ) -> List[Dict[str, Any]]:
        oid = str(target_object_id or "").strip()
        vid = str(vfx_id or "").strip()
        out: List[Dict[str, Any]] = []
        for m in self._state.get("mounts") or []:
            if not isinstance(m, dict):
                continue
            if active_only and m.get("mountStatus") == "detached":
                continue
            if oid and str(m.get("targetObjectId") or "") != oid:
                continue
            if vid and str(m.get("vfxId") or "") != vid:
                continue
            entry = copy.deepcopy(m)
            if not entry.get("playbackState"):
                if entry.get("mountStatus") == "detached":
                    entry["playbackState"] = "detached"
                elif entry.get("enabled", True):
                    entry["playbackState"] = "playing"
                else:
                    entry["playbackState"] = "stopped"
            out.append(entry)
        return out

    async def set_vfx_enabled(
        self,
        bridge: Any,
        *,
        vfx_id: str,
        target_object_id: str,
        socket_name: str = "Socket_VFX",
        enabled: bool = True,
        expected_studio_id: str = "",
        expected_project_id: str = "",
        instance_refs: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Play/stop a mounted VFX on a single Studio instance with target guard & readback."""
        guard = await validate_studio_target_refs(
            [target_object_id],
            bridge=bridge,
            instance_refs=instance_refs,
            expected_studio_id=expected_studio_id,
            expected_project_id=expected_project_id,
        )
        if not guard.get("ok"):
            return {
                **guard,
                "recovery": _make_recovery(
                    stage="validate_target",
                    preserved="实机特效状态未改动",
                    not_done=[target_object_id],
                    next_actions=["切回原 Studio 工程后再切换特效开关"],
                ),
            }
        sid = str(guard["liveStudioId"])
        raw = await bridge.execute_luau(
            build_set_vfx_enabled_luau(
                target_object_id=target_object_id,
                socket_name=socket_name,
                vfx_id=vfx_id,
                enabled=bool(enabled),
            ),
            studio_id=sid,
        )
        parsed = _extract_bridge_json(raw) or {}
        if not parsed.get("ok"):
            return {
                "ok": False,
                "error": parsed.get("error") or "set_vfx_enabled_failed",
                "targetObjectId": target_object_id,
                "socketName": socket_name,
                "vfxId": vfx_id,
                "raw": parsed,
            }
        for m in reversed(self._state.get("mounts") or []):
            if (
                isinstance(m, dict)
                and m.get("mountStatus") != "detached"
                and str(m.get("targetObjectId") or "") == target_object_id
                and str(m.get("vfxId") or "") == vfx_id
                and str(m.get("socketName") or "") == socket_name
            ):
                m["enabled"] = bool(enabled)
                m["playbackState"] = "playing" if enabled else "stopped"
                m["updatedAt"] = _now_iso()
                break
        self._save()
        return {
            "ok": True,
            "vfxId": vfx_id,
            "targetObjectId": target_object_id,
            "socketName": socket_name,
            "enabled": bool(enabled),
            "playbackState": "playing" if enabled else "stopped",
            "readbackVerified": True,
            "states": list(parsed.get("states") or []),
            "studioId": sid,
        }

    async def detach_vfx_from_socket(
        self,
        bridge: Any,
        *,
        vfx_id: str,
        target_object_id: str,
        socket_name: str = "Socket_VFX",
        expected_studio_id: str = "",
        expected_project_id: str = "",
        instance_refs: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Remove a mounted VFX from a single Studio instance with target guard & readback."""
        guard = await validate_studio_target_refs(
            [target_object_id],
            bridge=bridge,
            instance_refs=instance_refs,
            expected_studio_id=expected_studio_id,
            expected_project_id=expected_project_id,
        )
        if not guard.get("ok"):
            return {
                **guard,
                "recovery": _make_recovery(
                    stage="validate_target",
                    preserved="原工程特效绑定未改动",
                    not_done=[target_object_id],
                    next_actions=["切回原 Studio 工程后再卸载特效"],
                ),
            }
        sid = str(guard["liveStudioId"])
        raw = await bridge.execute_luau(
            build_remove_vfx_luau(
                target_object_id=target_object_id,
                socket_name=socket_name,
                vfx_id=vfx_id,
            ),
            studio_id=sid,
        )
        parsed = _extract_bridge_json(raw) or {}
        if not parsed.get("ok"):
            return {
                "ok": False,
                "error": parsed.get("error") or "detach_vfx_failed",
                "targetObjectId": target_object_id,
                "socketName": socket_name,
                "vfxId": vfx_id,
                "raw": parsed,
            }
        for m in self._state.get("mounts") or []:
            if (
                isinstance(m, dict)
                and m.get("mountStatus") != "detached"
                and str(m.get("targetObjectId") or "") == target_object_id
                and str(m.get("vfxId") or "") == vfx_id
                and str(m.get("socketName") or "") == socket_name
            ):
                m["mountStatus"] = "detached"
                m["enabled"] = False
                m["playbackState"] = "detached"
                m["detachedAt"] = _now_iso()
        self._save()
        return {
            "ok": True,
            "vfxId": vfx_id,
            "targetObjectId": target_object_id,
            "socketName": socket_name,
            "removed": int(parsed.get("removed") or 0),
            "mountStatus": "detached",
            "readbackVerified": True,
            "studioId": sid,
        }



    def get_catalog(self) -> Dict[str, Any]:
        return {
            "ok": True,
            "subcategories": copy.deepcopy(VFX_SUBCATEGORY_CATALOG),
            "validCueTypes": sorted(VALID_TIMELINE_CUE_TYPES),
            "validEventTypes": sorted(VALID_VFX_EVENT_TYPES),
            "totalSubcategories": len(VFX_SUBCATEGORY_CATALOG),
        }

    def _ensure_preset_meta(self, preset: Dict[str, Any]) -> None:
        preset.setdefault("timeline", {
            "durationSec": 2.0,
            "loop": True,
            "fps": 30,
            "phases": [
                {"name": "anticipation", "startSec": 0.0, "endSec": 0.4},
                {"name": "impact", "startSec": 0.4, "endSec": 1.1},
                {"name": "afterglow", "startSec": 1.1, "endSec": 2.0},
            ],
            "cues": [],
        })
        preset.setdefault("eventBindings", [])

    def configure_timeline(
        self,
        vfx_id: str,
        *,
        duration_sec: Any = None,
        loop: Any = None,
        fps: Any = None,
        phases: Optional[List[Dict[str, Any]]] = None,
        cues: Optional[List[Dict[str, Any]]] = None,
        replace_cues: Any = None,
        event_bindings: Optional[List[Dict[str, Any]]] = None,
        project_id: Optional[str] = None,
        expected_version_id: Optional[str] = None,
        commit_boundary: Optional[Callable[[], Optional[Dict[str, Any]]]] = None,
    ) -> Dict[str, Any]:
        """Atomically validate and commit timeline, cues, and event bindings inside a single locked write."""
        if replace_cues is not None and not isinstance(replace_cues, bool):
            return self._err_invalid("replaceCues 必须为布尔值")
        if loop is not None and not isinstance(loop, bool):
            return self._err_invalid("loop 必须为布尔值")
        # Validate event bindings in memory before taking lock or mutating state.
        candidate_bindings: Optional[List[Dict[str, Any]]] = None
        if event_bindings is not None:
            if not isinstance(event_bindings, list):
                return self._err_invalid("eventBindings 必须为列表")
            candidate_bindings = []
            for raw_b in event_bindings:
                b_obj, b_err = self._normalize_event_binding_item(raw_b, vfx_id=vfx_id)
                if b_err is not None or b_obj is None:
                    return b_err or self._err_invalid("invalid eventBinding")
                candidate_bindings.append(b_obj)

        with _cross_instance_lock(self.path):
            self.reload_state()
            preset, err = self.check_preset_project_access(vfx_id, project_id, for_write=True)
            if err is not None or preset is None:
                return err or {"ok": False, "error": f"vfx preset not found: {vfx_id}", "code": "NOT_FOUND"}
            if commit_boundary is not None:
                boundary_res = commit_boundary()
                if isinstance(boundary_res, dict) and boundary_res.get("ok") is False:
                    rejected = copy.deepcopy(boundary_res)
                    rejected["ok"] = False
                    rejected.setdefault("vfxId", vfx_id)
                    return rejected
            ver_err = self._check_expected_version(preset, expected_version_id)
            if ver_err is not None:
                return ver_err
            self._ensure_preset_meta(preset)
            tl_candidate, tl_err = self._build_timeline_candidate(
                preset["timeline"],
                duration_sec=duration_sec,
                loop=loop,
                fps=fps,
                phases=phases,
                cues=cues,
                replace_cues=replace_cues,
            )
            if tl_err is not None or tl_candidate is None:
                return tl_err or self._err_invalid("invalid timeline")
            previous_preset = copy.deepcopy(preset)
            preset["timeline"] = tl_candidate
            if candidate_bindings is not None:
                preset["eventBindings"] = candidate_bindings
            prev_vid, new_vid, new_rev = self._bump_vfx_version(preset)
            self._save()
            return {
                "ok": True,
                "vfxId": vfx_id,
                "versionId": new_vid,
                "previousVersionId": prev_vid,
                "revision": new_rev,
                "timeline": copy.deepcopy(preset["timeline"]),
                "eventBindings": copy.deepcopy(preset.get("eventBindings") or []),
                "previousPreset": previous_preset,
                "preset": copy.deepcopy(preset),
            }

    def add_timeline_cue(
        self,
        vfx_id: str,
        *,
        time_sec: float,
        action_type: str,
        layer_id: str = "",
        params: Optional[Dict[str, Any]] = None,
        phase: str = "",
        label: str = "",
        project_id: Optional[str] = None,
        expected_version_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        with _cross_instance_lock(self.path):
            self.reload_state()
            preset, err = self.check_preset_project_access(vfx_id, project_id, for_write=True)
            if err is not None or preset is None:
                return err or {"ok": False, "error": f"vfx preset not found: {vfx_id}", "code": "NOT_FOUND"}
            ver_err = self._check_expected_version(preset, expected_version_id)
            if ver_err is not None:
                return ver_err
            if action_type not in VALID_TIMELINE_CUE_TYPES:
                return {"ok": False, "error": f"invalid cue action_type: {action_type}", "valid": sorted(VALID_TIMELINE_CUE_TYPES)}
            self._ensure_preset_meta(preset)
            if params is not None and not isinstance(params, dict):
                return {"ok": False, "error": "cue params must be an object"}
            tl = preset["timeline"]
            try:
                t_raw = float(time_sec)
                if not math.isfinite(t_raw):
                    return {"ok": False, "error": "non_finite_numeric_value:timeSec"}
                t = max(0.0, min(float(tl["durationSec"]), t_raw))
            except (TypeError, ValueError):
                return {"ok": False, "error": "invalid time_sec value"}
            resolved_phase = phase
            if not resolved_phase:
                for ph in tl.get("phases") or []:
                    if float(ph.get("startSec", 0.0)) <= t <= float(ph.get("endSec", tl["durationSec"])):
                        resolved_phase = str(ph.get("name") or "")
                        break
            cue = {
                "cueId": f"cue_{uuid.uuid4().hex[:6]}",
                "timeSec": round(t, 3),
                "actionType": action_type,
                "layerId": str(layer_id or ""),
                "phase": resolved_phase or "impact",
                "label": str(label or f"{action_type}@{t:.2f}s"),
                "params": copy.deepcopy(params or {}),
            }
            tl.setdefault("cues", []).append(cue)
            tl["cues"].sort(key=lambda c: c["timeSec"])
            prev_vid, new_vid, new_rev = self._bump_vfx_version(preset)
            self._save()
            return {
                "ok": True,
                "vfxId": vfx_id,
                "versionId": new_vid,
                "previousVersionId": prev_vid,
                "revision": new_rev,
                "cue": copy.deepcopy(cue),
                "cueCount": len(tl["cues"]),
            }

    def preview_timeline_frames(
        self,
        vfx_id: str,
        *,
        sample_count: int = 8,
        project_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        with _cross_instance_lock(self.path):
            self.reload_state()
            preset, err = self.check_preset_project_access(vfx_id, project_id, for_write=False)
            if err is not None or preset is None:
                return err or {"ok": False, "error": f"vfx preset not found: {vfx_id}", "code": "NOT_FOUND"}
            self._ensure_preset_meta(preset)
            preset = copy.deepcopy(preset)
        tl = preset["timeline"]
        dur = max(0.1, float(tl.get("durationSec", 2.0)))
        n = max(2, min(60, int(sample_count)))
        cues = tl.get("cues") or []
        layers = [ly for ly in preset.get("layers") or [] if ly.get("enabled", True)]
        frames: List[Dict[str, Any]] = []
        step = dur / (n - 1)
        for i in range(n):
            t = round(i * step, 3)
            active_layers = [ly["layerId"] for ly in layers if float(ly.get("delaySec", 0.0)) <= t]
            phase_name = "afterglow"
            for ph in tl.get("phases") or []:
                if float(ph.get("startSec", 0.0)) <= t <= float(ph.get("endSec", dur)):
                    phase_name = str(ph.get("name") or phase_name)
                    break
            triggered_cues = [c["cueId"] for c in cues if abs(float(c["timeSec"]) - t) <= step * 0.55]
            frames.append({
                "frameIndex": i,
                "timeSec": t,
                "phase": phase_name,
                "activeLayers": active_layers,
                "triggeredCues": triggered_cues,
            })
        return {
            "ok": True,
            "vfxId": vfx_id,
            "versionId": preset.get("versionId"),
            "durationSec": dur,
            "fps": tl.get("fps", 30),
            "sampleCount": n,
            "frames": frames,
        }

    def bind_event_trigger(
        self,
        vfx_id: str,
        *,
        event_type: str,
        source_tag: str = "",
        socket_name: str = "Socket_VFX",
        cooldown_sec: float = 0.0,
        pool_size: int = 8,
        auto_cleanup_sec: float = 3.0,
        conditions: Optional[Dict[str, Any]] = None,
        project_id: Optional[str] = None,
        expected_version_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        with _cross_instance_lock(self.path):
            self.reload_state()
            preset, err = self.check_preset_project_access(vfx_id, project_id, for_write=True)
            if err is not None or preset is None:
                return err or {"ok": False, "error": f"vfx preset not found: {vfx_id}", "code": "NOT_FOUND"}
            ver_err = self._check_expected_version(preset, expected_version_id)
            if ver_err is not None:
                return ver_err
            if event_type not in VALID_VFX_EVENT_TYPES:
                return {"ok": False, "error": f"invalid event_type: {event_type}", "valid": sorted(VALID_VFX_EVENT_TYPES)}
            self._ensure_preset_meta(preset)
            if conditions is not None and not isinstance(conditions, dict):
                return {"ok": False, "error": "conditions must be an object"}
            try:
                cd_raw = float(cooldown_sec)
                clean_raw = float(auto_cleanup_sec)
                if not (math.isfinite(cd_raw) and math.isfinite(clean_raw)):
                    return {"ok": False, "error": "non_finite_numeric_value:eventBinding"}
                cd_val = max(0.0, cd_raw)
                pool_val = max(1, int(pool_size))
                clean_val = max(0.2, clean_raw)
            except (TypeError, ValueError):
                return {"ok": False, "error": "invalid numeric field in event binding"}
            binding = {
                "bindingId": f"bind_{uuid.uuid4().hex[:6]}",
                "vfxId": vfx_id,
                "eventType": event_type,
                "sourceTag": str(source_tag or ""),
                "socketName": str(socket_name or "Socket_VFX"),
                "cooldownSec": cd_val,
                "poolSize": pool_val,
                "autoCleanupSec": clean_val,
                "conditions": copy.deepcopy(conditions or {}),
                "createdAt": _now_iso(),
            }
            preset["eventBindings"].append(binding)
            prev_vid, new_vid, new_rev = self._bump_vfx_version(preset)
            self._save()
            luau = build_vfx_event_binding_luau(preset, binding)
            return {
                "ok": True,
                "vfxId": vfx_id,
                "versionId": new_vid,
                "previousVersionId": prev_vid,
                "revision": new_rev,
                "binding": copy.deepcopy(binding),
                "luau": luau,
            }

    def list_event_bindings(
        self,
        vfx_id: str = "",
        *,
        project_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        with _cross_instance_lock(self.path):
            self.reload_state()
            if vfx_id:
                preset, err = self.check_preset_project_access(vfx_id, project_id, for_write=False)
                if err is not None or preset is None:
                    return err or {"ok": False, "error": f"vfx preset not found: {vfx_id}", "code": "NOT_FOUND"}
                self._ensure_preset_meta(preset)
                return {"ok": True, "vfxId": vfx_id, "bindings": copy.deepcopy(preset["eventBindings"])}
            all_bindings: List[Dict[str, Any]] = []
            req_pid = str(project_id).strip() if project_id is not None else None
            for p in self._state.get("presets", {}).values():
                if req_pid is not None:
                    item_pid = str(p.get("projectId") or "").strip()
                    is_shared = bool(p.get("shared") or p.get("isShared") or item_pid == "shared")
                    if not (is_shared or (req_pid and item_pid == req_pid)):
                        continue
                for b in p.get("eventBindings") or []:
                    all_bindings.append(copy.deepcopy(b))
            return {"ok": True, "bindings": all_bindings}

    def build_event_binding_luau(
        self,
        vfx_id: str,
        binding_id: str = "",
        *,
        project_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        with _cross_instance_lock(self.path):
            self.reload_state()
            preset, err = self.check_preset_project_access(vfx_id, project_id, for_write=False)
            if err is not None or preset is None:
                return err or {"ok": False, "error": f"vfx preset not found: {vfx_id}", "code": "NOT_FOUND"}
            self._ensure_preset_meta(preset)
            preset = copy.deepcopy(preset)
        bindings = preset["eventBindings"]
        if not bindings:
            return {"ok": False, "error": "no_event_bindings"}
        target = next((b for b in bindings if b["bindingId"] == binding_id), bindings[-1]) if binding_id else bindings[-1]
        return {"ok": True, "vfxId": vfx_id, "bindingId": target["bindingId"], "luau": build_vfx_event_binding_luau(preset, target)}

    def export_vfx_bundle(
        self,
        vfx_id: str,
        *,
        include_bindings: bool = True,
        project_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        with _cross_instance_lock(self.path):
            self.reload_state()
            preset, err = self.check_preset_project_access(vfx_id, project_id, for_write=False)
            if err is not None or preset is None:
                return err or {"ok": False, "error": f"vfx preset not found: {vfx_id}", "code": "NOT_FOUND"}
            self._ensure_preset_meta(preset)
            payload = copy.deepcopy(preset)
        if not include_bindings:
            payload["eventBindings"] = []
        checksum = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
        return {
            "ok": True,
            "schemaVersion": "gamecraft.vfx_bundle.v1",
            "exportedAt": _now_iso(),
            "checksum": checksum,
            "preset": payload,
        }

    def import_vfx_bundle(
        self,
        bundle: Dict[str, Any],
        *,
        new_vfx_id: str = "",
        new_name: str = "",
        project_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not isinstance(bundle, dict) or not isinstance(bundle.get("preset"), dict):
            return {"ok": False, "error": "invalid_vfx_bundle"}
        if project_id is not None and not str(project_id).strip():
            return {
                "ok": False,
                "error": "missing_active_project",
                "code": "MISSING_ACTIVE_PROJECT",
                "detail": "当前未激活工程，禁止导入特效包。",
            }
        incoming = copy.deepcopy(bundle["preset"])
        source_vid = str(incoming.get("vfxId") or "").strip()
        req_vid = str(new_vfx_id or "").strip()
        with _cross_instance_lock(self.path):
            self.reload_state()
            if req_vid:
                if req_vid in (self._state.get("presets") or {}):
                    return {
                        "ok": False,
                        "error": "VFX_ID_CONFLICT",
                        "code": "VFX_ID_CONFLICT",
                        "message": f"目标特效 ID '{req_vid}' 已存在，拒绝覆盖。",
                    }
                vid = req_vid
            else:
                # Default safe behavior (G24): NEVER overwrite existing preset on import!
                vid = f"vfx_{uuid.uuid4().hex[:8]}"
                while vid in (self._state.get("presets") or {}):
                    vid = f"vfx_{uuid.uuid4().hex[:8]}"
            incoming["vfxId"] = vid
            incoming.pop("shared", None)
            incoming.pop("isShared", None)
            if source_vid:
                incoming["importedFromVfxId"] = source_vid
            if project_id is not None:
                incoming["projectId"] = str(project_id).strip()
            if new_name:
                incoming["name"] = str(new_name)
            incoming["revision"] = 1
            incoming["versionId"] = f"vfx_r1_{uuid.uuid4().hex[:6]}"
            incoming["importedAt"] = _now_iso()
            self._ensure_preset_meta(incoming)
            self._state.setdefault("presets", {})[vid] = incoming
            self._save()
            return {
                "ok": True,
                "vfxId": vid,
                "versionId": incoming["versionId"],
                "importedFromVfxId": source_vid,
                "importedAsCopy": not bool(req_vid),
                "preset": copy.deepcopy(incoming),
            }

    def clone_vfx_preset(
        self,
        vfx_id: str,
        *,
        new_name: str = "",
        target_scene: str = "",
        project_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        with _cross_instance_lock(self.path):
            self.reload_state()
            preset, err = self.check_preset_project_access(vfx_id, project_id, for_write=False)
            if err is not None or preset is None:
                return err or {"ok": False, "error": f"vfx preset not found: {vfx_id}", "code": "NOT_FOUND"}
            cloned = copy.deepcopy(preset)
            cloned.pop("shared", None)
            cloned.pop("isShared", None)
            new_id = f"vfx_{uuid.uuid4().hex[:8]}"
            cloned["vfxId"] = new_id
            cloned["name"] = str(new_name or f"{preset['name']} (副本)")
            cloned["clonedFrom"] = vfx_id
            cloned["revision"] = 1
            cloned["versionId"] = f"vfx_r1_{uuid.uuid4().hex[:6]}"
            if project_id is not None and str(project_id).strip():
                cloned["projectId"] = str(project_id).strip()
            if target_scene:
                cloned["targetScene"] = str(target_scene)
            cloned["createdAt"] = _now_iso()
            self._state.setdefault("presets", {})[new_id] = cloned
            self._save()
            return {
                "ok": True,
                "sourceVfxId": vfx_id,
                "vfxId": new_id,
                "versionId": cloned["versionId"],
                "preset": copy.deepcopy(cloned),
            }

    async def batch_attach_vfx(
        self,
        vfx_id: str,
        targets: List[Dict[str, Any]],
        *,
        studio: Any = None,
        library: Any = None,
        expected_studio_id: str = "",
        expected_project_id: str = "",
        instance_refs: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        if expected_project_id:
            with _cross_instance_lock(self.path):
                self.reload_state()
                preset, access_err = self.check_preset_project_access(vfx_id, expected_project_id, for_write=False)
                if access_err is not None:
                    # Legacy caller compatibility: allow attach_vfx_sync when a preset created without projectId
                    # is immediately attached in the same flow, while still blocking WRONG_PROJECT.
                    if access_err.get("code") == "UNOWNED_PRESET":
                        preset = self._state.get("presets", {}).get(vfx_id)
                        if not isinstance(preset, dict):
                            return {"ok": False, "error": f"vfx preset not found: {vfx_id}", "code": "NOT_FOUND"}
                    else:
                        return access_err
                if preset is None:
                    return {"ok": False, "error": f"vfx preset not found: {vfx_id}", "code": "NOT_FOUND"}
                preset = copy.deepcopy(preset)
        else:
            preset = self.get_preset(vfx_id)
            if not preset:
                return {"ok": False, "error": f"vfx preset not found: {vfx_id}"}
        target_list = list(targets or [])
        locked_sid = str(expected_studio_id or "").strip()
        if studio is not None and target_list:
            live_oids = [str(t.get("objectId") or "").strip() for t in target_list if str(t.get("objectId") or "").strip()]
            guard = await validate_studio_target_refs(
                live_oids,
                bridge=studio,
                instance_refs=instance_refs,
                expected_studio_id=locked_sid,
                expected_project_id=expected_project_id,
            )
            if not guard.get("ok"):
                return {
                    "ok": False,
                    "studioApplied": False,
                    "status": "blocked_cross_project",
                    "error": guard.get("message") or guard.get("error"),
                    "errorCode": guard.get("error"),
                    "expectedStudioId": guard.get("expectedStudioId"),
                    "liveStudioId": guard.get("liveStudioId"),
                    "vfxId": vfx_id,
                    "totalTargets": len(target_list),
                    "succeeded": 0,
                    "appliedCount": 0,
                    "completedObjectIds": [],
                    "remainingObjectIds": live_oids,
                    "results": [],
                }
            locked_sid = str(guard["expectedStudioId"])
        halt_codes = {"studio_unavailable", "studio_mismatch", "cross_project_target_mismatch", "project_mismatch"}
        results: List[Dict[str, Any]] = []
        completed_oids: List[str] = []
        remaining_oids: List[str] = []
        halted = False
        halt_error = ""
        halt_code = ""
        for idx, t in enumerate(target_list):
            oid = str(t.get("objectId") or "")
            sock = str(t.get("socketName") or "Socket_VFX")
            if studio is not None and oid:
                res = await self.attach_vfx_to_socket(
                    studio,
                    vfx_id=vfx_id,
                    target_object_id=oid,
                    socket_name=sock,
                    library=library,
                    expected_studio_id=locked_sid,
                    expected_project_id=expected_project_id,
                    instance_refs=instance_refs,
                )
                applied = bool(res.get("ok"))
                if applied:
                    completed_oids.append(oid)
                results.append({
                    "objectId": oid,
                    "socketName": sock,
                    "ok": applied,
                    "studioApplied": applied,
                    "status": "committed" if applied else "failed",
                    "mount": res.get("mount"),
                    "error": res.get("error"),
                    "message": res.get("message"),
                })
                if not applied and str(res.get("error") or "") in halt_codes:
                    halted = True
                    halt_code = str(res.get("error") or "")
                    halt_error = str(res.get("message") or res.get("error") or "")
                    remaining_oids = [
                        str(rem.get("objectId") or "")
                        for rem in target_list[idx:]
                        if str(rem.get("objectId") or "")
                    ]
                    break
            else:
                luau = build_attach_vfx_luau(target_object_id=oid or "target", socket_name=sock, vfx_id=vfx_id, vfx_name=preset["name"], layers=preset["layers"])
                results.append({
                    "objectId": oid,
                    "socketName": sock,
                    "ok": True,
                    "studioApplied": False,
                    "status": "planned_offline",
                    "mode": "offline_plan",
                    "luauLength": len(luau),
                })
        ok_cnt = sum(1 for r in results if r.get("ok"))
        applied_cnt = sum(1 for r in results if r.get("studioApplied"))
        status = (
            "halted_studio_mismatch"
            if halted
            else (
                "committed"
                if (studio is not None and results and applied_cnt == len(target_list))
                else ("planned_offline" if studio is None else "partial_or_failed")
            )
        )
        out: Dict[str, Any] = {
            "ok": (not halted) and (ok_cnt == len(target_list)),
            "studioApplied": bool(studio is not None and applied_cnt > 0),
            "status": status,
            "vfxId": vfx_id,
            "totalTargets": len(target_list),
            "succeeded": ok_cnt,
            "appliedCount": applied_cnt,
            "completedObjectIds": completed_oids,
            "remainingObjectIds": remaining_oids,
            "halted": halted,
            "results": results,
        }
        if halt_error:
            out["error"] = halt_error
            out["errorCode"] = halt_code
        return out

    def audit_vfx_budget(
        self,
        vfx_id: str,
        *,
        target_platform: str = "mobile",
        project_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        # Do not clobber in-memory preset state when legacy callers mutate _state directly
        # without an explicit project_id boundary check.
        if project_id is not None:
            with _cross_instance_lock(self.path):
                self.reload_state()
                preset, err = self.check_preset_project_access(vfx_id, project_id, for_write=False)
                if err is not None or preset is None:
                    return err or {"ok": False, "error": f"vfx preset not found: {vfx_id}", "code": "NOT_FOUND"}
                preset = copy.deepcopy(preset)
        else:
            preset = self._state.get("presets", {}).get(vfx_id)
            if not isinstance(preset, dict):
                return {"ok": False, "error": f"vfx preset not found: {vfx_id}", "code": "NOT_FOUND"}
        layers = [ly for ly in preset.get("layers") or [] if ly.get("enabled", True)]
        est_particles = 0.0
        light_count = 0
        for ly in layers:
            p = ly.get("params") or {}
            if not isinstance(p, dict):
                p = {}
            if ly.get("type") == "particle":
                try:
                    raw_rate = float(p.get("rate", 10.0))
                except (TypeError, ValueError):
                    raw_rate = 0.0
                if not math.isfinite(raw_rate):
                    return {"ok": False, "vfxId": vfx_id, "error": f"non_finite_vfx_param:{ly.get('layerId')}.rate"}
                rate = max(0.0, raw_rate)
                try:
                    raw_life = float(p.get("lifetime", 1.0))
                except (TypeError, ValueError):
                    raw_life = 0.0
                if not math.isfinite(raw_life):
                    return {"ok": False, "vfxId": vfx_id, "error": f"non_finite_vfx_param:{ly.get('layerId')}.lifetime"}
                lifetime = max(0.0, raw_life)
                est_particles += rate * lifetime
            elif ly.get("type") == "light":
                light_count += 1
        plat = str(target_platform or "mobile").lower()
        max_particles = 40.0 if plat == "mobile" else (120.0 if plat == "desktop" else 80.0)
        max_lights = 1 if plat == "mobile" else 3
        warnings: List[str] = []
        downgrade_plan: List[Dict[str, Any]] = []
        if est_particles > max_particles:
            ratio = round(max_particles / max(est_particles, 1.0), 2)
            warnings.append(f"估算同屏粒子数 {est_particles:.1f} 超出 {plat} 预算上限 {max_particles:.0f}")
            downgrade_plan.append({"action": "scale_particle_rate", "factor": ratio, "reason": "降低发射率以防止移动端掉帧"})
        if light_count > max_lights:
            warnings.append(f"动态光源层数 {light_count} 超出 {plat} 建议上限 {max_lights}")
            downgrade_plan.append({"action": "disable_secondary_lights", "keepMax": max_lights, "reason": "减少实时阴影与光照开销"})
        score = max(0, 100 - len(warnings) * 25)
        return {
            "ok": len(warnings) == 0,
            "vfxId": vfx_id,
            "targetPlatform": plat,
            "activeLayerCount": len(layers),
            "estimatedActiveParticles": round(est_particles, 1),
            "particleBudget": max_particles,
            "dynamicLightCount": light_count,
            "lightBudget": max_lights,
            "score": score,
            "warnings": warnings,
            "downgradePlan": downgrade_plan,
        }


def _stage_parts_command(spec: dict[str, Any]) -> str:
    """Single non-yielding Luau call to apply or surgically rollback per-part modeling edits in-place while preserving exact world pivot and Y-up cylinder parity."""
    return (
        'local HttpService = game:GetService("HttpService")\n'
        + "local edit = HttpService:JSONDecode(" + _lua_str(json.dumps(spec, ensure_ascii=False, allow_nan=False)) + ")\n"
        + """
local function result(t)
    return "@@GAS_JSON@@" .. HttpService:JSONEncode(t) .. "@@END_GAS_JSON@@"
end
local function approx(a, b, eps)
    return math.abs((tonumber(a) or 0) - (tonumber(b) or 0)) <= (eps or 0.005)
end
local function vecEq(a, b, eps)
    if type(a) ~= "table" or type(b) ~= "table" or #a ~= #b then return false end
    for i = 1, #a do if not approx(a[i], b[i], eps) then return false end end
    return true
end
local function hexOf(c)
    return string.format("#%02x%02x%02x", math.floor(c.R*255+0.5), math.floor(c.G*255+0.5), math.floor(c.B*255+0.5))
end
local function shapeOf(inst)
    if inst:IsA("Part") then
        if inst.Shape == Enum.PartType.Ball then return "ball" end
        if inst.Shape == Enum.PartType.Cylinder then return "cylinder" end
        if inst.Shape == Enum.PartType.Wedge then return "wedge" end
    elseif inst:IsA("WedgePart") then return "wedge" end
    return "block"
end
local function writePartTransform(inst, origPivot, shape, sz, ps, rt)
    if inst:IsA("Part") and shape then
        if shape == "ball" then inst.Shape = Enum.PartType.Ball
        elseif shape == "cylinder" then inst.Shape = Enum.PartType.Cylinder
        elseif shape == "wedge" then inst.Shape = Enum.PartType.Wedge
        else inst.Shape = Enum.PartType.Block end
    end
    if shape == "cylinder" then
        -- Stage uses Y-up CylinderGeometry [D, H, D]; Roblox Cylinder is X-axis [H, D, D] rotated +90deg around Z.
        inst.Size = Vector3.new(sz[2], sz[1], sz[3])
        local relCf = CFrame.new(ps[1], ps[2], ps[3]) * CFrame.Angles(rt[1], rt[2], rt[3]) * CFrame.Angles(0, 0, math.rad(90))
        inst.CFrame = origPivot * relCf
    else
        inst.Size = Vector3.new(sz[1], sz[2], sz[3])
        local relCf = CFrame.new(ps[1], ps[2], ps[3]) * CFrame.Angles(rt[1], rt[2], rt[3])
        inst.CFrame = origPivot * relCf
    end
end
local function resolveTarget()
    local reqOid = tostring(edit.objectId or "")
    local reqPath = tostring(edit.path or "")
    if reqOid ~= "" then
        local found = nil
        for _, d in ipairs(workspace:GetDescendants()) do
            if d:GetAttribute("GameCraftObjectId") == reqOid then
                if found then return nil, "duplicate_id" end
                found = d
            end
        end
        if found then return found, nil end
        return nil, "object_id_not_found"
    end
    if reqPath ~= "" then
        local cur = game
        for seg in string.gmatch(reqPath, "[^%.]+") do
            if seg ~= "game" and cur then cur = cur:FindFirstChild(seg) end
        end
        if cur and cur:IsDescendantOf(workspace) then return cur, nil end
    end
    return nil, "target_not_found"
end
local target, rerr = resolveTarget()
if not target then return result({ok=false, error=rerr or "target_not_found"}) end
if target:GetAttribute("GameCraftLocked") then return result({ok=false, error="locked"}) end
local origPivot = target:IsA("Model") and target:GetPivot() or (target:IsA("BasePart") and target.CFrame or CFrame.new())
local origPivotComps = {origPivot:GetComponents()}
local function capture(t, piv)
    local inv = piv:Inverse()
    local parts, sockets = {}, {}
    local list = t:IsA("BasePart") and {t} or t:GetDescendants()
    for _, inst in ipairs(list) do
        if inst:IsA("BasePart") then
            local sh = shapeOf(inst)
            local rel = inv * inst.CFrame
            local stageRel = (sh == "cylinder") and (rel * CFrame.Angles(0, 0, math.rad(-90))) or rel
            local rx, ry, rz = stageRel:ToEulerAnglesXYZ()
            local stageSize = (sh == "cylinder") and {inst.Size.Y, inst.Size.X, inst.Size.Z} or {inst.Size.X, inst.Size.Y, inst.Size.Z}
            table.insert(parts, {
                name=inst.Name, className=inst.ClassName, shape=sh,
                pos={rel.Position.X, rel.Position.Y, rel.Position.Z},
                rot={rx, ry, rz},
                size=stageSize,
                color=hexOf(inst.Color), transparency=inst.Transparency,
            })
        elseif inst:IsA("Attachment") then
            local rel = inv * inst.WorldCFrame
            table.insert(sockets, {name=inst.Name, offset={rel.Position.X, rel.Position.Y, rel.Position.Z}})
        end
    end
    return {
        objectId=tostring(t:GetAttribute("GameCraftObjectId") or ""),
        name=t.Name, path=t:GetFullName(), className=t.ClassName,
        pivot={piv:GetComponents()}, parts=parts, sockets=sockets,
    }
end
local prev = capture(target, origPivot)
local existingParts = {}
local totalExistingParts = 0
local list = target:IsA("BasePart") and {target} or target:GetDescendants()
for _, inst in ipairs(list) do
    if inst:IsA("BasePart") then
        totalExistingParts = totalExistingParts + 1
        if inst:GetAttribute("GameCraftLocked") then return result({ok=false, error="locked"}) end
        if existingParts[inst.Name] then return result({ok=false, error="duplicate_part_names_unsupported"}) end
        existingParts[inst.Name] = inst
    end
end
if (not edit.restore) and totalExistingParts > 64 then
    return result({ok=false, error="part_count_exceeds_limit", totalPartCount=totalExistingParts})
end
local anchorPart = target:IsA("BasePart") and target or (target:IsA("Model") and (target.PrimaryPart or target:FindFirstChildWhichIsA("BasePart", true)))
local function fieldMatches(field, curVal, expVal)
    if field == "size" or field == "pos" or field == "rot" then return vecEq(curVal, expVal, 0.02) end
    if field == "color" then return string.lower(tostring(curVal or "")) == string.lower(tostring(expVal or "")) end
    if field == "transparency" then return approx(curVal, expVal, 0.01) end
    if field == "shape" then return tostring(curVal or "block") == tostring(expVal or "block") end
    return true
end
if edit.restoreDiff then
    local diff = edit.restoreDiff
    if (not edit.preservePivot) and edit.expectedPivot and not vecEq(prev.pivot, edit.expectedPivot, 0.02) then
        return result({ok=false, error="conflict", conflictField="pivot"})
    end
    local curByName = {}
    for _, p in ipairs(prev.parts) do curByName[p.name] = p end
    for _, ap in ipairs(diff.addedParts or {}) do
        local cp = curByName[ap.name]
        if not cp then return result({ok=false, error="conflict", conflictPart=ap.name, conflictField="missing"}) end
        for _, f in ipairs({"size", "pos", "rot", "color", "transparency", "shape"}) do
            if not fieldMatches(f, cp[f], ap[f]) then
                return result({ok=false, error="conflict", conflictPart=ap.name, conflictField=f})
            end
        end
    end
    for _, mp in ipairs(diff.modifiedParts or {}) do
        local cp = curByName[mp.name]
        if not cp then return result({ok=false, error="conflict", conflictPart=mp.name, conflictField="missing"}) end
        for _, f in ipairs(mp.fields or {}) do
            if not fieldMatches(f, cp[f], (mp.after or {})[f]) then
                return result({ok=false, error="conflict", conflictPart=mp.name, conflictField=f})
            end
        end
    end
    -- Surgical restore: ONLY revert added/removed parts and fields modified by this task.
    for _, ap in ipairs(diff.addedParts or {}) do
        local inst = existingParts[ap.name]
        if inst and (not target:IsA("Model") or inst ~= target.PrimaryPart) then inst:Destroy() end
    end
    for _, rp in ipairs(diff.removedParts or {}) do
        if target:IsA("Model") then
            local inst = Instance.new("Part")
            inst.Name = rp.name
            inst.Anchored = true
            inst.Parent = target
            writePartTransform(inst, origPivot, rp.shape or "block", rp.size or {1,1,1}, rp.pos or {0,0,0}, rp.rot or {0,0,0})
            if rp.color then inst.Color = Color3.fromHex(rp.color) end
            if rp.transparency ~= nil then inst.Transparency = tonumber(rp.transparency) or 0 end
        end
    end
    for _, mp in ipairs(diff.modifiedParts or {}) do
        local inst = existingParts[mp.name]
        local cp = curByName[mp.name]
        if inst and cp then
            local fset = {}
            for _, f in ipairs(mp.fields or {}) do fset[f] = true end
            local pv = mp.prev or {}
            if fset.shape or fset.size or fset.pos or fset.rot then
                local effShape = fset.shape and pv.shape or cp.shape
                local effSize = fset.size and pv.size or cp.size
                local effPos = fset.pos and pv.pos or cp.pos
                local effRot = fset.rot and pv.rot or cp.rot
                writePartTransform(inst, origPivot, effShape, effSize, effPos, effRot)
            end
            if fset.color and pv.color then inst.Color = Color3.fromHex(pv.color) end
            if fset.transparency and pv.transparency ~= nil then inst.Transparency = tonumber(pv.transparency) or 0 end
        end
    end
    if anchorPart then
        for _, sname in ipairs(diff.addedSockets or {}) do
            local att = anchorPart:FindFirstChild(sname)
            if att and att:IsA("Attachment") then att:Destroy() end
        end
        for _, ms in ipairs(diff.modifiedSockets or {}) do
            local att = anchorPart:FindFirstChild(ms.name)
            if att and att:IsA("Attachment") and type(ms.prev) == "table" then
                att.WorldCFrame = origPivot * CFrame.new(ms.prev[1], ms.prev[2], ms.prev[3])
            end
        end
    end
    if target:IsA("Model") then pcall(function() target:PivotTo(origPivot) end) end
    local afterPivot = target:IsA("Model") and target:GetPivot() or (target:IsA("BasePart") and target.CFrame or CFrame.new())
    local pivotPreserved = vecEq({afterPivot:GetComponents()}, origPivotComps, 0.02)
    local after = capture(target, afterPivot)
    return result({ok=true, previous=prev, after=after, pivotPreserved=pivotPreserved})
end
if type(edit.patchDiff) == "table" and #edit.patchDiff > 0 then
    -- Surgical field-level patch: ONLY touches specified fields of specified parts.
    -- Unlisted parts (e.g. manual roof), VFX Attachments, and current live Studio pivot are preserved.
    for _, sp in ipairs(edit.patchDiff) do
        local pname = tostring(sp.name or "")
        local flds = type(sp.fields) == "table" and sp.fields or {}
        local inst = existingParts[pname]
        if not inst then return result({ok=false, error="patch_part_not_found", conflictPart=pname}) end
        if flds.shape or flds.size or flds.pos or flds.rot then
            local curSh = shapeOf(inst)
            local rel = origPivot:Inverse() * inst.CFrame
            local stageRel = (curSh == "cylinder") and (rel * CFrame.Angles(0, 0, math.rad(-90))) or rel
            local rx, ry, rz = stageRel:ToEulerAnglesXYZ()
            local curSz = (curSh == "cylinder") and {inst.Size.Y, inst.Size.X, inst.Size.Z} or {inst.Size.X, inst.Size.Y, inst.Size.Z}
            local effSh = flds.shape or curSh
            local effSz = flds.size or curSz
            local effPs = flds.pos or {rel.Position.X, rel.Position.Y, rel.Position.Z}
            local effRt = flds.rot or {rx, ry, rz}
            writePartTransform(inst, origPivot, effSh, effSz, effPs, effRt)
        end
        if flds.color then inst.Color = Color3.fromHex(tostring(flds.color)) end
        if flds.transparency ~= nil then inst.Transparency = tonumber(flds.transparency) or 0 end
        if flds.material then pcall(function() inst.Material = Enum.Material[tostring(flds.material)] end) end
    end
    if target:IsA("Model") then pcall(function() target:PivotTo(origPivot) end) end
    if edit.versionId then target:SetAttribute("GameCraftAssetVersionId", tostring(edit.versionId)) end
    if edit.scope then target:SetAttribute("GameCraftReplaceScope", tostring(edit.scope)) end
    local afterPivot = target:IsA("Model") and target:GetPivot() or (target:IsA("BasePart") and target.CFrame or CFrame.new())
    local pivotPreserved = vecEq({afterPivot:GetComponents()}, origPivotComps, 0.02)
    local after = capture(target, afterPivot)
    return result({ok=true, previous=prev, after=after, pivotPreserved=pivotPreserved})
end
if edit.expected then
    local exp = edit.expected
    if not vecEq(prev.pivot, exp.pivot, 0.02) then return result({ok=false, error="conflict"}) end
    if #(prev.parts or {}) ~= #(exp.parts or {}) then return result({ok=false, error="conflict"}) end
    local byName = {}
    for _, p in ipairs(prev.parts) do byName[p.name] = p end
    for _, ep in ipairs(exp.parts) do
        local cp = byName[ep.name]
        if not cp or not vecEq(cp.size, ep.size, 0.02) or not vecEq(cp.pos, ep.pos, 0.02) or not vecEq(cp.rot, ep.rot, 0.02) or string.lower(cp.color) ~= string.lower(ep.color) or not approx(cp.transparency, ep.transparency, 0.01) or tostring(cp.shape or "block") ~= tostring(ep.shape or "block") then
            return result({ok=false, error="conflict"})
        end
    end
end
local isSingleMesh = target:IsA("MeshPart") or (target:IsA("Model") and #prev.parts == 1 and prev.parts[1].className == "MeshPart")
if isSingleMesh and #(edit.parts or {}) > 1 then
    return result({ok=false, error="single_mesh_split_unsupported"})
end
local wantedNames = {}
for _, spec in ipairs(edit.parts or {}) do
    wantedNames[spec.name] = true
    local inst = existingParts[spec.name]
    if not inst and target:IsA("BasePart") and #(edit.parts or {}) == 1 then
        inst = target
    end
    if not inst and target:IsA("Model") then
        inst = Instance.new("Part")
        inst.Name = spec.name
        inst.Anchored = true
        inst.Parent = target
    end
    if inst then
        local sz = spec.size or {1,1,1}
        local ps = spec.pos or {0,0,0}
        local rt = spec.rot or {0,0,0}
        writePartTransform(inst, origPivot, spec.shape or "block", sz, ps, rt)
        if spec.color then inst.Color = Color3.fromHex(spec.color) end
        if spec.transparency ~= nil then inst.Transparency = tonumber(spec.transparency) or 0 end
    end
end
if target:IsA("Model") then
    for name, inst in pairs(existingParts) do
        if not wantedNames[name] and inst ~= target.PrimaryPart then inst:Destroy() end
    end
    pcall(function() target:PivotTo(origPivot) end)
end
if anchorPart and type(edit.sockets) == "table" then
    for _, sk in ipairs(edit.sockets) do
        local att = anchorPart:FindFirstChild(sk.name)
        if not (att and att:IsA("Attachment")) then
            att = Instance.new("Attachment")
            att.Name = sk.name
            att.Parent = anchorPart
        end
        local off = sk.offset or {0,0,0}
        att.WorldCFrame = origPivot * CFrame.new(off[1], off[2], off[3])
    end
end
if edit.versionId then target:SetAttribute("GameCraftAssetVersionId", tostring(edit.versionId)) end
if edit.scope then target:SetAttribute("GameCraftReplaceScope", tostring(edit.scope)) end
local afterPivot = target:IsA("Model") and target:GetPivot() or (target:IsA("BasePart") and target.CFrame or CFrame.new())
local pivotPreserved = vecEq({afterPivot:GetComponents()}, origPivotComps, 0.02)
local after = capture(target, afterPivot)
return result({ok=true, previous=prev, after=after, pivotPreserved=pivotPreserved})
"""
    )


def build_studio_mesh_snapshot_luau(path: str = "", object_id: str = "", assign_id: bool = False) -> str:
    """Luau script to snapshot up to 64 BaseParts + Attachments + exact world pivot for 3D Render Stage preview (Y-up cylinder parity)."""
    return f"""
local HttpService = game:GetService("HttpService")
local Selection = game:GetService("Selection")
local function result(t) return "@@GAS_JSON@@" .. HttpService:JSONEncode(t) .. "@@END_GAS_JSON@@" end
local target = nil
local reqPath, reqOid, assignId = {json.dumps(path)}, {json.dumps(object_id)}, {'true' if assign_id else 'false'}
if reqOid ~= "" then
  local found = nil
  for _, d in ipairs(workspace:GetDescendants()) do
    if d:GetAttribute("GameCraftObjectId") == reqOid then
      if found then return result({{ok=false, error="duplicate_id"}}) end
      found = d
    end
  end
  if not found then return result({{ok=false, error="object_id_not_found"}}) end
  target = found
elseif reqPath ~= "" then
  local cur = game
  for seg in string.gmatch(reqPath, "[^%.]+") do
    if seg ~= "game" and cur then cur = cur:FindFirstChild(seg) end
  end
  if not cur then return result({{ok=false, error="path_not_found"}}) end
  target = cur
else
  target = Selection:Get()[1]
end
if not target then return result({{ok=false, error="未选中任何 Studio 对象"}}) end
local oid = tostring(target:GetAttribute("GameCraftObjectId") or "")
if oid == "" and assignId then
  oid = "gc_obj_" .. string.sub(string.gsub(HttpService:GenerateGUID(false), "-", ""), 1, 8)
  target:SetAttribute("GameCraftObjectId", oid)
end
local pivot = target:IsA("Model") and target:GetPivot() or (target:IsA("BasePart") and target.CFrame or CFrame.new())
local inv = pivot:Inverse()
local parts, sockets, meshPartNames = {{}}, {{}}, {{}}
local totalPartCount = 0
local seenNames = {{}}
local hasDuplicateNames = false
local list = target:IsA("BasePart") and {{target}} or target:GetDescendants()
for _, inst in ipairs(list) do
  if inst:IsA("BasePart") then
    totalPartCount = totalPartCount + 1
    if seenNames[inst.Name] then hasDuplicateNames = true else seenNames[inst.Name] = true end
    if #parts < 64 then
      local sh = "block"
      if inst:IsA("Part") then
        if inst.Shape == Enum.PartType.Ball then sh = "ball"
        elseif inst.Shape == Enum.PartType.Cylinder then sh = "cylinder"
        elseif inst.Shape == Enum.PartType.Wedge then sh = "wedge" end
      elseif inst:IsA("WedgePart") then sh = "wedge" end
      local rel = inv * inst.CFrame
      local stageRel = (sh == "cylinder") and (rel * CFrame.Angles(0, 0, math.rad(-90))) or rel
      local rx, ry, rz = stageRel:ToEulerAnglesXYZ()
      local stageSize = (sh == "cylinder") and {{inst.Size.Y, inst.Size.X, inst.Size.Z}} or {{inst.Size.X, inst.Size.Y, inst.Size.Z}}
      if inst:IsA("MeshPart") then table.insert(meshPartNames, inst.Name) end
      local c = inst.Color
      local hex = string.format("#%02x%02x%02x", math.floor(c.R*255+0.5), math.floor(c.G*255+0.5), math.floor(c.B*255+0.5))
      table.insert(parts, {{name=inst.Name, className=inst.ClassName, shape=sh, pos={{rel.Position.X, rel.Position.Y, rel.Position.Z}}, rot={{rx, ry, rz}}, size=stageSize, color=hex, transparency=inst.Transparency, material=tostring(inst.Material.Name)}})
    end
  elseif inst:IsA("Attachment") and #sockets < 16 then
    local rel = inv * inst.WorldCFrame
    table.insert(sockets, {{name=inst.Name, offset={{rel.Position.X, rel.Position.Y, rel.Position.Z}}}})
  end
end
local truncated = totalPartCount > 64
local isSingleMesh = target:IsA("MeshPart") or (totalPartCount == 1 and #parts == 1 and parts[1].className == "MeshPart")
local editableCapability = truncated and "truncated_readonly" or (hasDuplicateNames and "duplicate_names_readonly" or (isSingleMesh and "single_mesh" or "multi_part"))
return result({{ok=true, name=target.Name, path=target:GetFullName(), className=target.ClassName, objectId=oid, hasObjectId=(oid ~= ""), pivot={{pivot:GetComponents()}}, partCount=#parts, totalPartCount=totalPartCount, truncated=truncated, hasDuplicateNames=hasDuplicateNames, isSingleMesh=isSingleMesh, meshPartNames=meshPartNames, editableCapability=editableCapability, parts=parts, sockets=sockets}})
"""
