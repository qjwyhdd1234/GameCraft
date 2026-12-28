"""Selected Studio instance inspector. Only explicit, verified field deltas are writable."""
import asyncio
import json
import math
import uuid
from collections import OrderedDict

from .studio_bridge import _luau_long_quote

# All field names and value types originate in this script. No client expressions.
_SCRIPT = r'''
local http = game:GetService("HttpService")
local sel = game:GetService("Selection")
local function finish(t) return http:JSONEncode(t) end
local function fail(e) return finish({ok=false, error=e}) end
local function parseLockedFields(o)
    local locked = {}
    local raw = o:GetAttribute("GameCraftLockedFields")
    if type(raw) == "string" and raw ~= "" then
        local ok, arr = pcall(function() return http:JSONDecode(raw) end)
        if ok and type(arr) == "table" then
            for k, v in pairs(arr) do
                if type(v) == "string" and v ~= "" then locked[v] = true
                elseif v == true and type(k) == "string" then locked[k] = true end
            end
        else
            for item in string.gmatch(raw, "[^,%s]+") do locked[item] = true end
        end
    end
    for k, v in pairs(o:GetAttributes()) do
        local fname = string.match(k, "^GameCraftLock_(.+)$")
        if fname and v == true then locked[fname] = true end
    end
    return locked
end
local function describe(o)
    local gc = o:GetAttribute("GameCraftObjectId")
    local ok, debugId = pcall(function() return o:GetDebugId(32) end)
    local identity = ok and debugId or gc
    local handle = (ok and debugId and debugId ~= "") and ("debug:" .. debugId) or ""
    return {path=o:GetFullName(), name=o.Name, className=o.ClassName,
        objectId=gc or "", id=identity or "", handle=handle,
        locked=(o:GetAttribute("GameCraftLocked") == true),
        character=o:FindFirstChildOfClass("Humanoid") ~= nil}
end
local function supported(o)
    return o:IsA("Model") or o:IsA("BasePart") or o:IsA("Light")
end
local function selected()
    local targets = sel:Get()
    if #targets ~= 1 then return nil end
    local o = targets[1]
    if o:IsA("Humanoid") then o=o.Parent end
    if o and o:IsDescendantOf(workspace) and supported(o) then return o end
end
if request.op == "list" or request.op == "select" then
    local result, match = {}, nil
    local query = string.lower(request.query or "")
    for _,o in ipairs(workspace:GetDescendants()) do
        if not supported(o) then continue end
        if request.op == "list" then
            if string.find(string.lower(o:GetFullName()), query, 1, true) then
                table.insert(result,describe(o))
                if #result==100 then break end
            end
        elseif o:GetFullName()==request.path and describe(o).id==request.id then
            if match then return fail("找到同名对象，请在实机画面直接点选") end
            match=o
        end
    end
    if request.op=="list" then return finish({ok=true, items=result}) end
    if not match then return fail("对象已变化，请刷新列表") end
    sel:Set({match})
end
-- Only explicit select changes Studio Selection. The desktop inspector uses
-- selection as a guard. The Agent can address objects without taking focus.
local o
local byId = type(request.id) == "string" and request.id ~= ""
local byPath = type(request.path) == "string" and request.path ~= ""
if request.op == "inspect" and (byId or (request.byIdentity and byPath))
    or (request.op == "write" and request.byIdentity) then
    if request.op == "write" and not (byId and byPath) then
        return fail("写入需要完整路径与实例标识")
    end
    for _, candidate in ipairs(workspace:GetDescendants()) do
        if not supported(candidate) then continue end
        if byPath and candidate:GetFullName() ~= request.path then continue end
        if byId and describe(candidate).id ~= request.id then continue end
        if o then return fail("目标不唯一，请从实体列表中指定准确的路径与实例标识") end
        o = candidate
    end
    if not o then return fail("指定对象已变化或不存在，请刷新列表") end
else
    o=selected()
end
if not o then return fail("请在实机画面或 Studio 中单选一个角色、模型、灯光或部件") end
local info=describe(o)
if o:IsA("BasePart") or o:IsA("Light") then
    info.color = "#" .. o.Color:ToHex()
end
if request.path and info.path ~= request.path then return fail("当前选择已变化，请重新点选") end
if request.op=="bind" then
    if info.id~=request.id or info.className~=request.className or info.objectId~="" then
        return fail("对象已变化或已有标识，请重新读取")
    end
    o:SetAttribute("GameCraftObjectId",http:GenerateGUID(false))
    info=describe(o)
end
local hum=o:FindFirstChildOfClass("Humanoid")
local lockedFields = parseLockedFields(o)
if hum then
    for k, v in pairs(parseLockedFields(hum)) do
        if v then lockedFields[k] = true end
    end
end
local fields, owners = {}, {}
local function field(inst,k,label,lo,hi)
    local v=inst[k]
    fields[k]={label=label, value=v, min=lo, max=hi, locked=(info.locked == true or lockedFields[k] == true)}
    owners[k]=inst
end
if hum then
    field(hum,"WalkSpeed","移动速度",0,500)
    field(hum,"MaxHealth","生命上限",1,1000000)
    field(hum,"Health","当前生命",0.01,1000000)
    if hum.UseJumpPower then field(hum,"JumpPower","跳跃力度",0,500)
    else field(hum,"JumpHeight","跳跃高度",0,500) end
    field(hum,"AutoRotate","自动朝向")
    info.component=describe(hum).id
elseif o:IsA("BasePart") then
    field(o,"Transparency","透明度",0,1)
    field(o,"Anchored","固定位置")
    field(o,"CanCollide","参与碰撞")
elseif o:IsA("Light") then
    field(o,"Brightness","亮度",0,100)
    field(o,"Range","范围",0,60)
    field(o,"Enabled","启用灯光")
    field(o,"Shadows","投射阴影")
end
for k,v in pairs(o:GetAttributes()) do
    local kind=typeof(v)
    if string.match(k,"^_") or string.match(k,"^GameCraft") or string.match(k,"^GC_")
        or string.match(string.lower(k),"id$") then continue end
    if kind=="boolean" or (kind=="string" and #v<=256) or (kind=="number" and math.abs(v)<=1e9) then
        local fk = "attr:"..k
        fields[fk]={label=k, value=v, min=-1e9, max=1e9, custom=true, locked=(info.locked == true or lockedFields[fk] == true or lockedFields[k] == true)}
    end
end
if request.op=="write" then
    if info.id=="" or info.id~=request.id or info.className~=request.className
        or info.component~=request.component or info.objectId~=request.objectId then
        return fail("实体或角色组件已更换，操作已停止")
    end
    if info.locked == true then
        return fail("对象已锁定，禁止修改属性")
    end
    local reqLocked = {}
    if type(request.lockedFields) == "table" then
        for _, lk in ipairs(request.lockedFields) do reqLocked[lk] = true end
    end
    local changes=request.changes
    for k,old in pairs(request.before) do
        local f = fields[k]
        if not f then return fail("数值已变化，请重新读取后再编辑") end
        if type(old) == "number" and type(f.value) == "number" then
            if math.abs(f.value - old) > 1e-5 then return fail("数值已变化，请重新读取后再编辑") end
        elseif f.value ~= old then
            return fail("数值已变化，请重新读取后再编辑")
        end
    end
    for k,v in pairs(changes) do
        local f=fields[k]
        if not f or request.before[k]==nil or typeof(f.value)~=typeof(v) then return fail("字段类型已改变") end
        if f.locked == true or reqLocked[k] == true then return fail("字段「"..tostring(f.label or k).."」已锁定，禁止修改") end
    end
    if hum and (changes.Health or changes.MaxHealth) then
        if hum.Health<=0 or (changes.Health or hum.Health)>(changes.MaxHealth or hum.MaxHealth) then
            return fail("生命值需大于零，且不能超过生命上限")
        end
    end
    local function set(k,v)
        if fields[k].custom then o:SetAttribute(string.sub(k,6),v) else owners[k][k]=v end
    end
    -- Treat the health pair as one change to avoid an implicit clamp.
    if changes.MaxHealth and changes.MaxHealth>=hum.MaxHealth then set("MaxHealth",changes.MaxHealth) end
    for k,v in pairs(changes) do if k~="MaxHealth" then set(k,v) end end
    if changes.MaxHealth and changes.MaxHealth<hum.MaxHealth then set("MaxHealth",changes.MaxHealth) end
    return finish({ok=true, written=true})
end
info.fields=fields
return finish({ok=true, entity=info})
'''


def build_inspector_luau(request):
    data = json.dumps(request, ensure_ascii=False, allow_nan=False)
    return 'local request=game:GetService("HttpService"):JSONDecode(' + _luau_long_quote(data) + ')\n' + _SCRIPT


def _validate(fields, changes, locked_fields=None):
    if not isinstance(changes, dict) or not changes or len(changes) > 64:
        raise ValueError("请选择 1 到 64 项修改")
    ext_locked = {str(k).strip() for k in (locked_fields or ()) if str(k).strip()}
    for key, value in changes.items():
        field = fields.get(key)
        if not field:
            raise ValueError("不能编辑未知字段")
        if field.get("locked") is True or key in ext_locked:
            raise ValueError(f"字段「{field['label']}」已锁定，禁止修改")
        old = field["value"]
        if type(old) is bool:
            valid = type(value) is bool
        elif type(old) is str:
            valid = isinstance(value, str) and len(value.encode()) <= 256
        else:
            valid = (type(value) in (int, float) and math.isfinite(value)
                     and field["min"] <= value <= field["max"])
        if not valid:
            raise ValueError(f"{field['label']} 的类型或取值超出范围")


class EntityInspector:
    def __init__(self, bridge, context, viewport):
        self.bridge, self.context, self.viewport = bridge, context, viewport
        self.snapshots = OrderedDict()
        self.lock = asyncio.Lock()

    async def handle(self, req):
        async with self.lock:
            try:
                return await self._run(req)
            except Exception as exc:
                prefix = "未确认写入，请刷新实机核对。 " if req.get("op") in ("apply", "undo", "bind") else ""
                return {"ok": False, "error": prefix + str(exc)[:200]}

    async def _run(self, req):
        op = req.get("op", "inspect")
        if op not in ("list", "select", "inspect", "apply", "undo", "bind"):
            raise ValueError("未知操作")
        scope = self.context()
        if not scope or not scope[0]:
            raise ValueError("请先打开 GameCraft 项目")
        studios = [s for s in await self.bridge.list_studios(poll_attempts=1)
                   if s.get("id") and s.get("mode") != "Unavailable"]
        if len(studios) != 1:
            raise ValueError("请连接并仅打开一个可用的 Roblox Studio 工程")
        sid = studios[0]["id"]
        scope = (scope, sid, studios[0].get("placeId"), studios[0].get("mode"))

        async def call(**payload):
            if self.context() != scope[0]:
                raise ValueError("项目或会话已改变")
            raw = await self.bridge.execute_luau(build_inspector_luau(payload), studio_id=sid, timeout=10)
            if not isinstance(raw, dict) or raw.get("ok") is not True:
                raise ValueError(raw.get("error", "Studio 没有确认") if isinstance(raw, dict) else "请检查 Studio 的编辑连接")
            return raw

        if op == "list":
            data = await call(op="list", query=str(req.get("query", ""))[:100])
            return {"ok": True, "studioId": sid, "items": data.get("items") or []}

        undo = None
        if op in ("select", "inspect"):
            if op == "select" and sid != req.get("studioId"):
                raise ValueError("工程已变化，请重新搜索")
            args = {"op": op}
            if req.get("path"):
                args["path"] = str(req["path"])
            if op == "select":
                args["id"] = req.get("id", "")
            current = (await call(**args))["entity"]
        else:
            token = req.get("token")
            cached = self.snapshots.get(token)
            if not cached or cached[0] != scope:
                raise ValueError("选择已过期或工程已变化，请刷新")
            _, original, previous = cached
            if op == "bind":
                if original.get("objectId"):
                    raise ValueError("当前对象已绑定")
                current = (await call(op="bind", path=original["path"], id=original["id"],
                                      className=original["className"]))["entity"]
                if not current.get("objectId") or (original["id"] and current["id"] != original["id"]):
                    raise ValueError("对象标识回读不匹配")
            else:
                changes = previous if op == "undo" else req.get("changes")
                fields = original["fields"]
                if original.get("locked") is True:
                    raise ValueError("对象已锁定，禁止修改属性")
                req_locked = req.get("lockedFields") or ()
                _validate(fields, changes, locked_fields=req_locked)
                if not original.get("id"):
                    raise ValueError("请先标记此对象")
                keys = set(changes)
                if keys & {"Health", "MaxHealth"}:
                    keys.update(("Health", "MaxHealth"))
                old = {k: fields[k]["value"] for k in keys}
                write_kwargs = {
                    "op": "write",
                    "id": original["id"],
                    "path": original["path"],
                    "className": original["className"],
                    "objectId": original.get("objectId", ""),
                    "before": old,
                    "changes": changes,
                }
                if "component" in original:
                    write_kwargs["component"] = original["component"]
                if req_locked:
                    write_kwargs["lockedFields"] = sorted({str(k).strip() for k in req_locked if str(k).strip()})
                result = await call(**write_kwargs)
                if result.get("written") is not True:
                    raise ValueError("实机没有确认写入")
                self.snapshots.pop(token, None)
                current = (await call(op="inspect", path=original["path"], id=original["id"]))["entity"]
                if any(current.get(key) != original.get(key) for key in ("id", "objectId", "component", "path", "className")):
                    raise ValueError("回读目标不匹配")
                for k, v in changes.items():
                    actual = current["fields"][k]["value"]
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        if type(actual) not in (int, float) or not math.isclose(actual, v, abs_tol=1e-5, rel_tol=1e-6):
                            raise ValueError("实机回读数值不匹配")
                    elif actual != v or type(actual) != type(v):
                        raise ValueError("实机回读结果不匹配")
                if op == "apply":
                    undo = {k: old[k] for k in changes}
            self.snapshots.pop(token, None)
        if not current.get("fields"):
            current["fields"] = {}
        if self.context() != scope[0]:
            raise ValueError("项目或会话已改变，请重新读取")
        token = uuid.uuid4().hex
        self.snapshots[token] = (scope, current, undo)
        if len(self.snapshots) > 64:
            self.snapshots.popitem(last=False)
        self.viewport.follow_workbench_selection(current)
        return {
            "ok": True,
            "entity": current,
            "token": token,
            "canUndo": bool(undo),
            "studioId": sid,
            "scopeBoundary": "property_only",
            "behaviorVerified": False,
        }
