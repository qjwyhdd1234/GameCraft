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
        if "ok" in raw and ("replaced" in raw or "mountedLayers" in raw or "error" in raw) and "output" not in raw:
            return raw
        text = str(raw.get("output") or raw.get("stdout") or "")
    else:
        text = str(raw or "")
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
        "    local node = nil",
        '    if lt == "light" then node = Instance.new("PointLight"); local pr = ly.params or {}; node.Brightness = tonumber(pr.brightness) or 2; node.Range = tonumber(pr.range) or 14; if pr.color then node.Color = Color3.fromHex(tostring(pr.color)) end',
        '    elseif lt == "trail" then node = Instance.new("Trail")',
        '    else node = Instance.new("ParticleEmitter"); local pr = ly.params or {}; node.Rate = tonumber(pr.rate) or 10; node.Lifetime = NumberRange.new(tonumber(pr.lifetime) or 1); node.Speed=NumberRange.new(tonumber(pr.speed) or 1); node.Size=NumberSequence.new(tonumber(pr.size) or 0.3); node.Transparency=NumberSequence.new(1-math.clamp(tonumber(pr.opacity) or 1,0,1)); node.WindAffectsDrag=ly.windSensitive==true; node.Drag=ly.windSensitive and 1 or 0 end',
        '    node.Name = tostring(ly.name or ly.layerId or "layer")',
        f'    node:SetAttribute("GameCraftVfxId", {vid_s}); node:SetAttribute("GameCraftVfxName", {vn_s})',
        '    node:SetAttribute("GameCraftVfxLayerId", tostring(ly.layerId or ""))',
        '    node:SetAttribute("GameCraftDelaySec", tonumber(ly.delaySec) or 0)',
        '    node:SetAttribute("GameCraftLoop", ly.loop ~= false)',
        '    node:SetAttribute("GameCraftTrigger", tostring(ly.trigger or "always"))',
        '    node:SetAttribute("GameCraftWindSensitive", ly.windSensitive == true)',
        "    node.Parent = att",
        "    table.insert(mounted, {layerId=ly.layerId, name=node.Name, type=lt, className=node.ClassName})",
        "  end",
        "end",
        f'return result({{ok=true, targetObjectId={oid_s}, socketName={sk_s}, vfxId={vid_s}, mountedLayers=mounted, previewFidelity="live_engine_verified"}})',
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

    async def rollback_replacement(
        self,
        bridge: Any,
        *,
        replacement_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        records = self._state.get("replacements") or []
        target_rec = None
        if replacement_id:
            for r in reversed(records):
                if r.get("replacementId") == replacement_id:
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
    ) -> Dict[str, Any]:
        preset = self.get_preset(vfx_id)
        if not preset:
            return {"ok": False, "error": f"vfx preset not found: {vfx_id}"}
        luau = build_attach_vfx_luau(
            target_object_id=target_object_id,
            socket_name=socket_name,
            vfx_id=vfx_id,
            vfx_name=preset["name"],
            layers=preset["layers"],
        )
        sid = await _single_studio(bridge)
        if not sid:
            return {"ok": False, "error": "请先连接唯一的 Studio。"}
        raw = await bridge.execute_luau(luau, studio_id=sid)
        parsed = _extract_bridge_json(raw) or {}
        if not parsed.get("ok"):
            return {"ok": False, "error": parsed.get("error") or "attach_vfx_failed", "raw": parsed}
        if (parsed.get("targetObjectId") != target_object_id or parsed.get("socketName") != socket_name
                or parsed.get("vfxId") != vfx_id or
                [m.get("layerId") for m in parsed.get("mountedLayers") or []] !=
                [ly["layerId"] for ly in preset["layers"] if ly.get("enabled", True)]):
            return {"ok": False, "error": "mount_readback_mismatch"}
        mount = {
            "mountId": f"mnt_{uuid.uuid4().hex[:8]}",
            "vfxId": vfx_id,
            "targetObjectId": target_object_id,
            "socketName": socket_name,
            "mountedLayers": parsed.get("mountedLayers") or [],
            "previewFidelity": "live_engine_verified",
            "verifiedScope": "mounted_layers", "renderVerified": False,
            "createdAt": _now_iso(),
        }
        self._state.setdefault("mounts", []).append(mount)
        self._save()
        lib_entry = None
        if register_to_library and library is not None:
            combo_name = asset_name or f"{preset['name']} @ {socket_name}"
            lib_entry = library.register_asset({
                "assetId": f"vfx_combo_{vfx_id}_{uuid.uuid4().hex[:6]}",
                "name": combo_name,
                "category": "vfx_prop",
                "tags": ["vfx", "verified_combo", vfx_id, socket_name],
                "source": "workbench_vfx",
                "metadata": {"vfxId": vfx_id, "socketName": socket_name, "layers": preset["layers"]},
            })
        return {
            "ok": True,
            "mount": mount,
            "previewFidelity": "live_engine_verified",
            "verifiedScope": "mounted_layers", "renderVerified": False,
            "libraryEntry": lib_entry,
        }
