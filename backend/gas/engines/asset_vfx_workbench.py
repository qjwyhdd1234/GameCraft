"""Batch 4: Modeling Workbench & Layered VFX Editor."""
from __future__ import annotations

import copy
import json
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

def _extract_bridge_json(raw: Any) -> Optional[Dict[str, Any]]:
    if isinstance(raw, dict):
        if "ok" in raw and (
            "replaced" in raw
            or "mountedLayers" in raw
            or "error" in raw
            or "parts" in raw
            or "after" in raw
            or "pivotPreserved" in raw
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
for _,job in ipairs(jobs) do
    local d,p,obj = job.data,job.p,job.obj
    local cf = p.CFrame
    p.Size=Vector3.new(table.unpack(d.dimensions))
    p.CFrame=cf
    p.Color=Color3.fromHex(d.colorHex)
    p.CanCollide=d.canCollide
    for key,attr in pairs(keys) do obj:SetAttribute(attr,d[key]) end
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
        pos=after.pos,layer=after.layer,previous=job.prev,after=after})
end
return result({ok=true,replaced=replaced,blocked=blocked,missing=missing})
"""


def build_replace_in_place_luau(
    *, target_object_ids: List[str], asset_name: str, asset_version_id: str, dimensions: List[float],
    color_hex: str = "#c8a97e", origin_anchor: str = "bottom_center", collision_mode: str = "box",
    vfx_sockets: Optional[List[Dict[str, Any]]] = None, scope: str = "instance_only",
) -> str:
    return _asset_command({"ids": list(dict.fromkeys(target_object_ids)), "draft": {
        "assetName": asset_name, "versionId": asset_version_id, "dimensions": dimensions,
        "colorHex": color_hex, "originAnchor": origin_anchor, "collisionMode": collision_mode,
        "canCollide": collision_mode != "none", "scope": scope,
        "sockets": {s["name"]: {"offset": s.get("offset", [0, 0, 0])} for s in vfx_sockets or []},
    }})


async def _single_studio(bridge):
    studios = await bridge.list_studios(poll_attempts=1, poll_delay=0.06)
    return str(studios[0]["id"]) if len(studios) == 1 else ""


def _vec_close(a: Any, b: Any, eps: float = 0.005) -> bool:
    if not isinstance(a, (list, tuple)) or not isinstance(b, (list, tuple)) or len(a) != len(b):
        return False
    return all(abs(float(a[i]) - float(b[i])) <= eps for i in range(len(a)))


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


def _normalize_vfx_layers_input(raw_layers: Any) -> List[Dict[str, Any]]:
    """Accept either canonical layer list or frontend stage dict ({core, sparks, smoke, light})."""
    if isinstance(raw_layers, list):
        return [copy.deepcopy(x) for x in raw_layers if isinstance(x, dict)]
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
                if val.get("brightness") is not None or val.get("intensity") is not None:
                    params["brightness"] = float(val.get("brightness") if val.get("brightness") is not None else val.get("intensity"))
                if val.get("range") is not None:
                    params["range"] = float(val["range"])
            else:
                for pk in ("rate", "speed", "lifetime", "size", "opacity"):
                    if val.get(pk) is not None:
                        params[pk] = float(val[pk])
                if val.get("color"):
                    params["color"] = str(val["color"])
            out.append({
                "layerId": lid,
                "name": str(val.get("name") or label),
                "type": ltype,
                "enabled": bool(val.get("enabled", True)),
                "delaySec": float(val.get("delaySec", 0.0) or 0.0),
                "loop": bool(val.get("loop", True)),
                "trigger": str(val.get("trigger") or "always"),
                "windSensitive": bool(val.get("windSensitive", True)),
                "params": params,
            })
        return out
    return []


def build_attach_vfx_luau(
    *,
    target_object_id: str,
    socket_name: str,
    vfx_id: str,
    vfx_name: str,
    layers: List[Dict[str, Any]],
) -> str:
    layers_j = _lua_str(json.dumps(layers, ensure_ascii=False))
    oid_s, sk_s = _lua_str(target_object_id), _lua_str(socket_name)
    vid_s, vn_s = _lua_str(vfx_id), _lua_str(vfx_name)
    return "\n".join([
        'local HttpService = game:GetService("HttpService")',
        f"local layers = HttpService:JSONDecode({layers_j})",
        'local function fp(i) if i:IsA("BasePart") then return i end if i:IsA("Model") then return i.PrimaryPart or i:FindFirstChildWhichIsA("BasePart", true) end end',
        'local function hexOf(c) return string.format("#%02x%02x%02x", math.floor(c.R*255+0.5), math.floor(c.G*255+0.5), math.floor(c.B*255+0.5)) end',
        'local function result(v) return "@@GAS_JSON@@" .. HttpService:JSONEncode(v) .. "@@END_GAS_JSON@@" end',
        "local target = nil",
        f'for _, inst in ipairs(workspace:GetDescendants()) do if inst:GetAttribute("GameCraftObjectId") == {oid_s} then if target then return result({{ok=false,error="duplicate_id"}}) end; target = inst end end',
        'if not target then return result({ok=false, error="target_not_found"}) end',
        "local part = fp(target)",
        'if not part then return result({ok=false, error="no_basepart"}) end',
        'if target:GetAttribute("GameCraftLocked") or part:GetAttribute("GameCraftLocked") then return result({ok=false,error="locked"}) end',
        f'local att = part:FindFirstChild({sk_s})',
        f'if not (att and att:IsA("Attachment")) then att = Instance.new("Attachment"); att.Name = {sk_s}; att.Parent = part end',
        f'for _, c in ipairs(att:GetChildren()) do if c:GetAttribute("GameCraftVfxId") == {vid_s} then c:Destroy() end end',
        "local mounted = {}",
        "for _, ly in ipairs(layers) do",
        "  if ly.enabled ~= false then",
        '    local lt = tostring(ly.type or "particle")',
        '    local pr = ly.params or {}',
        "    local node = nil",
        '    if lt == "light" then node = Instance.new("PointLight"); node.Enabled = true; node.Brightness = tonumber(pr.brightness or pr.intensity) or 2; node.Range = tonumber(pr.range) or 14; if pr.color and tostring(pr.color) ~= "" then node.Color = Color3.fromHex(tostring(pr.color)) end',
        '    elseif lt == "trail" then node = Instance.new("Trail"); node.Enabled = true; if pr.color and tostring(pr.color) ~= "" then node.Color = ColorSequence.new(Color3.fromHex(tostring(pr.color))) end',
        '    else node = Instance.new("ParticleEmitter"); node.Enabled = true; node.Rate = tonumber(pr.rate) or 10; node.Lifetime = NumberRange.new(tonumber(pr.lifetime) or 1); node.Speed = NumberRange.new(tonumber(pr.speed) or 1); node.Size = NumberSequence.new(tonumber(pr.size) or 0.3); node.Transparency = NumberSequence.new(1 - math.clamp(tonumber(pr.opacity) or 1, 0, 1)); if pr.color and tostring(pr.color) ~= "" then node.Color = ColorSequence.new(Color3.fromHex(tostring(pr.color))) end; node.WindAffectsDrag = ly.windSensitive == true; node.Drag = ly.windSensitive and 1 or 0 end',
        '    node.Name = tostring(ly.name or ly.layerId or "layer")',
        f'    node:SetAttribute("GameCraftVfxId", {vid_s}); node:SetAttribute("GameCraftVfxName", {vn_s})',
        '    node:SetAttribute("GameCraftVfxLayerId", tostring(ly.layerId or ""))',
        '    node:SetAttribute("GameCraftDelaySec", tonumber(ly.delaySec) or 0)',
        '    node:SetAttribute("GameCraftLoop", ly.loop ~= false)',
        '    node:SetAttribute("GameCraftTrigger", tostring(ly.trigger or "always"))',
        '    node:SetAttribute("GameCraftWindSensitive", ly.windSensitive == true)',
        "    node.Parent = att",
        '    local rec = {layerId=ly.layerId, name=node.Name, type=lt, className=node.ClassName, enabled=node.Enabled, socketName=att.Name, socketPath=att:GetFullName()}',
        '    if node:IsA("ParticleEmitter") then rec.rate = node.Rate; rec.color = hexOf(node.Color.Keypoints[1].Value); rec.opacity = math.floor((1 - node.Transparency.Keypoints[1].Value)*1000+0.5)/1000',
        '    elseif node:IsA("PointLight") then rec.brightness = node.Brightness; rec.range = node.Range; rec.color = hexOf(node.Color) end',
        "    table.insert(mounted, rec)",
        "  end",
        "end",
        f'return result({{ok=true, targetObjectId={oid_s}, socketName={sk_s}, socketPath=att:GetFullName(), vfxId={vid_s}, mountedLayers=mounted, previewFidelity="live_engine_verified"}})',
    ])


class AssetWorkbenchManager:
    """Modeling workbench: preflight validation, scoped in-place replacement & rollback."""

    def __init__(self, data_dir: Path) -> None:
        self.path = Path(data_dir) / "asset_workbench.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._state = self._load()

    def _load(self) -> Dict[str, Any]:
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
        return {"drafts": {}, "replacements": []}

    def _save(self) -> None:
        self.path.write_text(json.dumps(self._state, ensure_ascii=False, indent=2), encoding="utf-8")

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
        draft = {
            "draftId": draft_id,
            "versionId": version_id,
            "name": name,
            "category": category,
            "dimensions": [float(x) for x in dimensions] if len(dimensions) == 3 else dimensions,
            "colorHex": color_hex,
            "originAnchor": origin_anchor,
            "collisionMode": collision_mode,
            "uvVerified": bool(uv_verified),
            "vfxSockets": copy.deepcopy(vfx_sockets or []),
            "parts": copy.deepcopy(parts) if isinstance(parts, list) else [],
            "scaleXYZ": [float(x) for x in scale_xyz] if isinstance(scale_xyz, (list, tuple)) and len(scale_xyz) == 3 else [1.0, 1.0, 1.0],
            "tintHex": str(tint_hex or ""),
            "loadedTarget": copy.deepcopy(loaded_target) if isinstance(loaded_target, dict) else None,
            "tags": list(tags or [category]),
            "preflight": preflight,
            "status": "ready" if preflight["ok"] else "needs_fix",
            "createdAt": _now_iso(),
        }
        self._state.setdefault("drafts", {})[draft_id] = draft
        self._save()
        return copy.deepcopy(draft)

    def list_drafts(self) -> List[Dict[str, Any]]:
        return [copy.deepcopy(d) for d in self._state.get("drafts", {}).values()]

    def get_draft(self, draft_id: str) -> Optional[Dict[str, Any]]:
        d = self._state.get("drafts", {}).get(draft_id)
        return copy.deepcopy(d) if d else None

    async def replace_in_place(
        self,
        bridge: Any,
        *,
        target_object_ids: List[str],
        draft_id: str,
        scope: str = "instance_only",
        register_to_library: bool = False,
        library: Any = None,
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
        )
        sid = await _single_studio(bridge)
        if not sid:
            return {"ok": False, "error": "请先连接唯一的 Studio。"}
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
    ) -> Dict[str, Any]:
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
            sx, sy, sz = (float(scale_xyz[0]), float(scale_xyz[1]), float(scale_xyz[2]))
            if min(sx, sy, sz) <= 0.05 or max(sx, sy, sz) > 20.0:
                return {"ok": False, "error": "缩放比例超出允许范围 (0.05..20)。"}
        tint = str(tint_hex or "").strip().lower()
        if tint and (not tint.startswith("#") or len(tint) != 7):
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
            sz_baked = [
                round(float(raw_size[0]) * sx, 4),
                round(float(raw_size[1]) * sy, 4),
                round(float(raw_size[2]) * sz, 4),
            ]
            if any(v <= 0.02 or v > 500.0 for v in sz_baked):
                return {"ok": False, "error": f"部件 {pname} 尺寸超出允许范围 (0.02..500)。"}
            pos_baked = [
                round(float(raw_pos[0]) * sx, 4),
                round(float(raw_pos[1]) * sy, 4),
                round(float(raw_pos[2]) * sz, 4),
            ]
            rot_baked = [round(float(raw_rot[0]), 5), round(float(raw_rot[1]), 5), round(float(raw_rot[2]), 5)]
            col = str(pt.get("color") or "#c8a97e").strip().lower()
            if tint and (not sel or sel == pname):
                col = tint
            if not col.startswith("#") or len(col) != 7:
                col = "#c8a97e"
            baked_parts.append({
                "name": pname,
                "size": sz_baked,
                "pos": pos_baked,
                "rot": rot_baked,
                "color": col,
                "transparency": max(0.0, min(1.0, float(pt.get("transparency", 0.0) or 0.0))),
                "shape": str(pt.get("shape") or "block"),
            })
        baked_sockets: List[Dict[str, Any]] = []
        for sk in (sockets or []):
            if not isinstance(sk, dict):
                continue
            sname = str(sk.get("name") or "").strip()
            off = sk.get("offset") or [0.0, 0.0, 0.0]
            if sname and isinstance(off, (list, tuple)) and len(off) == 3:
                baked_sockets.append({
                    "name": sname,
                    "offset": [round(float(off[0]) * sx, 4), round(float(off[1]) * sy, 4), round(float(off[2]) * sz, 4)],
                })
        sid = await _single_studio(bridge)
        if not sid:
            return {"ok": False, "error": "请先连接唯一的 Studio。"}
        version_id = f"ver_{uuid.uuid4().hex[:8]}"
        luau = _stage_parts_command({
            "objectId": oid,
            "path": tpath,
            "parts": baked_parts,
            "sockets": baked_sockets,
            "versionId": version_id,
            "scope": scope,
            "restore": False,
        })
        raw = await bridge.execute_luau(luau, studio_id=sid)
        parsed = _extract_bridge_json(raw) or {}
        if not parsed.get("ok"):
            err = parsed.get("error") or "studio_stage_parts_apply_failed"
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
        if oid and after_snap.get("objectId") and str(after_snap.get("objectId")) != oid:
            return {"ok": False, "error": "回读校验失败：写回目标物件 ID 与请求不一致。", "raw": parsed}
        if not oid and tpath and after_snap.get("path") and str(after_snap.get("path")) != tpath:
            return {"ok": False, "error": "回读校验失败：写回目标路径与请求不一致。", "raw": parsed}
        after_by_name = {str(p.get("name")): p for p in (after_snap.get("parts") or []) if isinstance(p, dict)}
        for bp in baked_parts:
            ap = after_by_name.get(bp["name"])
            if not ap:
                return {"ok": False, "error": f"回读校验失败：缺少部件 {bp['name']}。", "raw": parsed}
            asize = ap.get("size") or []
            if len(asize) != 3 or any(abs(float(asize[i]) - bp["size"][i]) > 0.02 for i in range(3)):
                return {"ok": False, "error": f"回读校验失败：部件 {bp['name']} 尺寸未对齐。", "raw": parsed}
            apos = ap.get("pos")
            if isinstance(apos, (list, tuple)) and len(apos) == 3:
                if any(abs(float(apos[i]) - bp["pos"][i]) > 0.05 for i in range(3)):
                    return {"ok": False, "error": f"回读校验失败：部件 {bp['name']} 位置未对齐。", "raw": parsed}
            if str(ap.get("color") or "").lower() != bp["color"].lower():
                return {"ok": False, "error": f"回读校验失败：部件 {bp['name']} 颜色未对齐。", "raw": parsed}
            if "transparency" in ap and abs(float(ap.get("transparency") or 0.0) - float(bp["transparency"])) > 0.02:
                return {"ok": False, "error": f"回读校验失败：部件 {bp['name']} 透明度未对齐。", "raw": parsed}
            if bp["shape"] in ("block", "ball", "cylinder", "wedge") and ap.get("shape"):
                if str(ap.get("shape") or "block") != bp["shape"]:
                    return {"ok": False, "error": f"回读校验失败：部件 {bp['name']} 形状未对齐。", "raw": parsed}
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
        self._state.setdefault("replacements", []).append(record)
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
            "pivotPreserved": True,
            "previous": prev_snap,
            "after": after_snap,
            "diff": stage_diff,
            "libraryEntry": lib_entry,
        }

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
            return {"ok": False, "error": "no_rollback_target"}
        if target_rec.get("rolledBack"):
            return {"ok": False, "error": "already_rolled_back", "replacementId": target_rec["replacementId"]}
        sid = await _single_studio(bridge)
        if target_rec.get("kind") == "stage_parts":
            previous = target_rec.get("previous")
            expected = target_rec.get("after")
            if not sid or sid != target_rec.get("studioId") or not isinstance(previous, dict) or not isinstance(expected, dict):
                return {"ok": False, "error": "无法核对原 Studio 或替换记录不完整，已保留现场。"}
            diff = target_rec.get("diff") or _compute_stage_parts_diff(previous, expected)
            raw = await bridge.execute_luau(_stage_parts_command({
                "objectId": target_rec.get("targetObjectId") or "",
                "path": target_rec.get("targetPath") or "",
                "pivot": previous.get("pivot"),
                "expectedPivot": expected.get("pivot"),
                "parts": previous.get("parts") or [],
                "sockets": previous.get("sockets") or [],
                "expected": expected,
                "restoreDiff": diff,
                "restore": True,
                "scope": target_rec.get("scope") or "instance_only",
            }), studio_id=sid)
            parsed = _extract_bridge_json(raw) or {}
            if not parsed.get("ok") or not parsed.get("pivotPreserved"):
                return {"ok": False, "error": parsed.get("error") or "rollback_readback_failed",
                        "conflictPart": parsed.get("conflictPart"),
                        "conflictField": parsed.get("conflictField"),
                        "message": "目标已变化或恢复结果未确认，请核对人工修改。"}
            target_rec["rolledBack"] = True
            target_rec["rolledBackAt"] = _now_iso()
            self._save()
            return {"ok": True, "replacementId": target_rec["replacementId"], "restored": [parsed.get("after")], "pivotPreserved": True}
        previous = {v["objectId"]: v for v in target_rec.get("previousVersions", [])}
        expected = target_rec.get("after") or {}
        if not sid or sid != target_rec.get("studioId") or not previous or previous.keys() != expected.keys():
            return {"ok": False, "error": "无法核对原 Studio 或替换记录不完整，已保留现场。"}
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


DEFAULT_WIND_LANTERN_VFX: Dict[str, Any] = {
    "vfxId": "wind_lantern_flame",
    "name": "随风晃动的灯笼火光",
    "description": "雨夜营地灯笼分层特效：暖光、火星与轻烟三层独立可控",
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
        self._state = self._load()
        if "wind_lantern_flame" not in self._state.setdefault("presets", {}):
            self._state["presets"]["wind_lantern_flame"] = copy.deepcopy(DEFAULT_WIND_LANTERN_VFX)
            self._save()

    def _load(self) -> Dict[str, Any]:
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
        return {"presets": {}, "mounts": []}

    def _save(self) -> None:
        self.path.write_text(json.dumps(self._state, ensure_ascii=False, indent=2), encoding="utf-8")

    def list_presets(self) -> List[Dict[str, Any]]:
        return [copy.deepcopy(p) for p in self._state.get("presets", {}).values()]

    def get_preset(self, vfx_id: str) -> Optional[Dict[str, Any]]:
        p = self._state.get("presets", {}).get(vfx_id)
        return copy.deepcopy(p) if p else None

    def create_vfx_preset(
        self,
        *,
        name: str,
        layers: List[Dict[str, Any]],
        description: str = "",
        vfx_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        vid = vfx_id or f"vfx_{uuid.uuid4().hex[:8]}"
        normalized: List[Dict[str, Any]] = []
        for idx, raw in enumerate(layers or []):
            ltype = str(raw.get("type") or "particle")
            if ltype not in VALID_VFX_LAYER_TYPES:
                raise ValueError(f"invalid vfx layer type: {ltype}")
            normalized.append({
                "layerId": str(raw.get("layerId") or f"layer_{idx + 1}"),
                "name": str(raw.get("name") or f"Layer {idx + 1}"),
                "type": ltype,
                "enabled": bool(raw.get("enabled", True)),
                "delaySec": float(raw.get("delaySec", 0.0)),
                "loop": bool(raw.get("loop", True)),
                "trigger": str(raw.get("trigger") or "always"),
                "windSensitive": bool(raw.get("windSensitive", False)),
                "params": copy.deepcopy(raw.get("params") or {}),
                "keyframes": copy.deepcopy(raw.get("keyframes") or []),
                "revision": 1,
            })
        preset = {
            "vfxId": vid,
            "name": name,
            "description": description,
            "layers": normalized,
            "createdAt": _now_iso(),
        }
        self._state.setdefault("presets", {})[vid] = preset
        self._save()
        return copy.deepcopy(preset)

    def preview_offline(self, vfx_id: str) -> Dict[str, Any]:
        preset = self.get_preset(vfx_id)
        if not preset:
            return {"ok": False, "error": f"vfx preset not found: {vfx_id}"}
        active_layers = [ly for ly in preset["layers"] if ly.get("enabled", True)]
        return {
            "ok": True,
            "vfxId": vfx_id,
            "name": preset["name"],
            "previewFidelity": "approximate_preview",
            "fidelityNote": "Offline preview is approximate; attach in live engine for verified render.",
            "activeLayerCount": len(active_layers),
            "layers": active_layers,
        }

    def update_vfx_layer(self, vfx_id: str, layer_id: str, patch: Dict[str, Any]) -> Dict[str, Any]:
        preset = self._state.get("presets", {}).get(vfx_id)
        if not preset:
            return {"ok": False, "error": f"vfx preset not found: {vfx_id}"}
        target = None
        for ly in preset.get("layers", []):
            if ly.get("layerId") == layer_id or ly.get("name") == layer_id:
                target = ly
                break
        if target is None:
            return {"ok": False, "error": f"layer not found: {layer_id}"}
        for key in ("enabled", "delaySec", "loop", "trigger", "windSensitive", "keyframes", "name"):
            if key in patch:
                target[key] = copy.deepcopy(patch[key])
        if isinstance(patch.get("params"), dict):
            target.setdefault("params", {}).update(copy.deepcopy(patch["params"]))
        target["revision"] = int(target.get("revision") or 1) + 1
        self._save()
        return {
            "ok": True,
            "vfxId": vfx_id,
            "updatedLayer": copy.deepcopy(target),
            "preset": copy.deepcopy(preset),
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
    ) -> Dict[str, Any]:
        preset = self.get_preset(vfx_id)
        if not preset:
            return {"ok": False, "error": f"vfx preset not found: {vfx_id}"}
        effective_layers = _normalize_vfx_layers_input(layers) if layers is not None else list(preset["layers"])
        if not effective_layers:
            effective_layers = list(preset["layers"])
        else:
            stored = self._state.get("presets", {}).get(vfx_id)
            if isinstance(stored, dict) and layers is not None:
                stored["layers"] = copy.deepcopy(effective_layers)
                self._save()
        luau = build_attach_vfx_luau(
            target_object_id=target_object_id,
            socket_name=socket_name,
            vfx_id=vfx_id,
            vfx_name=preset["name"],
            layers=effective_layers,
        )
        sid = await _single_studio(bridge)
        if not sid:
            return {"ok": False, "error": "请先连接唯一的 Studio。"}
        raw = await bridge.execute_luau(luau, studio_id=sid)
        parsed = _extract_bridge_json(raw) or {}
        if not parsed.get("ok"):
            return {"ok": False, "error": parsed.get("error") or "attach_vfx_failed", "raw": parsed}
        enabled_layers = [ly for ly in effective_layers if ly.get("enabled", True)]
        mounted_layers = list(parsed.get("mountedLayers") or [])
        if (parsed.get("targetObjectId") != target_object_id or parsed.get("socketName") != socket_name
                or parsed.get("vfxId") != vfx_id or
                [m.get("layerId") for m in mounted_layers] !=
                [ly["layerId"] for ly in enabled_layers]):
            return {"ok": False, "error": "mount_readback_mismatch"}
        for req_ly, mnt in zip(enabled_layers, mounted_layers):
            pr = req_ly.get("params") or {}
            if req_ly.get("type") == "light":
                req_b = pr.get("brightness", pr.get("intensity"))
                if req_b is not None and mnt.get("brightness") is not None and abs(float(mnt["brightness"]) - float(req_b)) > 0.1:
                    return {"ok": False, "error": "mount_readback_mismatch", "detail": f"{req_ly['layerId']}.brightness"}
                if pr.get("range") is not None and mnt.get("range") is not None and abs(float(mnt["range"]) - float(pr["range"])) > 0.2:
                    return {"ok": False, "error": "mount_readback_mismatch", "detail": f"{req_ly['layerId']}.range"}
            elif req_ly.get("type", "particle") == "particle":
                if pr.get("rate") is not None and mnt.get("rate") is not None and abs(float(mnt["rate"]) - float(pr["rate"])) > 0.5:
                    return {"ok": False, "error": "mount_readback_mismatch", "detail": f"{req_ly['layerId']}.rate"}
            if pr.get("color") and mnt.get("color") and str(mnt["color"]).lower() != str(pr["color"]).lower():
                return {"ok": False, "error": "mount_readback_mismatch", "detail": f"{req_ly['layerId']}.color"}
        mount = {
            "mountId": f"mnt_{uuid.uuid4().hex[:8]}",
            "vfxId": vfx_id,
            "targetObjectId": target_object_id,
            "socketName": socket_name,
            "socketPath": parsed.get("socketPath") or "",
            "mountedLayers": mounted_layers,
            "previewFidelity": "live_engine_verified",
            "verifiedScope": "mounted_layers", "renderVerified": False,
            "createdAt": _now_iso(),
        }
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
            "libraryEntry": lib_entry,
        }


def _stage_parts_command(spec: dict[str, Any]) -> str:
    """Single non-yielding Luau call to apply or surgically rollback per-part modeling edits in-place while preserving exact world pivot and Y-up cylinder parity."""
    return (
        'local HttpService = game:GetService("HttpService")\n'
        + "local edit = HttpService:JSONDecode(" + _lua_str(json.dumps(spec, ensure_ascii=False)) + ")\n"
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
    if edit.expectedPivot and not vecEq(prev.pivot, edit.expectedPivot, 0.02) then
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
