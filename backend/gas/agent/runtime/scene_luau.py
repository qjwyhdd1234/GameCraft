"""Fixed Edit-only program. The caller supplies a JSON-decoded local named q."""

SCRIPT = r"""
local http = game:GetService("HttpService")
local function reply(value)
    value.request = q.request
    return "@@GAS_JSON@@" .. http:JSONEncode(value) .. "@@END_GAS_JSON@@"
end
local function fail(message)
    return reply({ok=false, error=message})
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
local function same(a,b)
    if type(a) ~= type(b) then return false end
    if type(a) == "number" then return math.abs(a-b) < 0.0000001 end
    if type(a) ~= "table" then return a == b end
    for k,v in pairs(a) do if not same(v,b[k]) then return false end end
    for k in pairs(b) do if a[k] == nil then return false end end
    return true
end
if not game:GetService("RunService"):IsEdit() then return fail("Studio is not in Edit mode") end
local identity = {workspace=debugId(workspace),place=tostring(game.PlaceId),
    universe=tostring(game.GameId),version=tostring(game.PlaceVersion)}
local selected = game:GetService("Selection"):Get()
local selection = {}
for _,o in ipairs(selected) do
    table.insert(selection, http:JSONEncode({o:GetFullName(),oid(o),debugId(o)}))
end
table.sort(selection)
if q.op == "bind" then return reply({ok=true,identity=identity,selection=selection}) end
if not same(q.identity,identity) then return fail("Studio identity changed") end
if q.selection and not same(q.selection,selection) then return fail("Studio selection changed") end

local function vec(v) return {v.X,v.Y,v.Z} end
local function rgb(v) return {v.R,v.G,v.B} end

local function resolvePath(path)
    if type(path) ~= "string" or path == "" or path == "Workspace" then return workspace end
    local rest = path
    if string.sub(rest, 1, 5) == "game." then
        rest = string.sub(rest, 6)
    end
    local segs = {}
    for seg in string.gmatch(rest, "[^%.]+") do
        table.insert(segs, seg)
    end
    if #segs == 0 then return workspace end
    local first = segs[1]
    local cur = nil
    local startIdx = 1
    if first == "Workspace" or first == "workspace" then
        cur = workspace
        startIdx = 2
    else
        local okSvc, svc = pcall(function() return game:GetService(first) end)
        if okSvc and svc then
            cur = svc
            startIdx = 2
        else
            local topChild = game:FindFirstChild(first)
            if topChild then
                cur = topChild
                startIdx = 2
            else
                cur = workspace
                startIdx = 1
            end
        end
    end
    for i = startIdx, #segs do
        cur = cur:FindFirstChild(segs[i])
        if not cur then return nil end
    end
    return cur
end

if q.op == "overview" then
    local rootObj = resolvePath(q.root or "Workspace")
    if not rootObj then return fail("Overview root not found") end
    local maxDepth = math.max(1, math.min(6, tonumber(q.maxDepth) or 3))
    local maxItems = math.max(1, math.min(300, tonumber(q.maxItems) or 120))
    local items = {}
    local classCounts = {}
    local total = 0
    local truncated = false
    local depthTruncated = false
    local minX, minY, minZ = math.huge, math.huge, math.huge
    local maxX, maxY, maxZ = -math.huge, -math.huge, -math.huge
    local hasBounds = false
    local hasTerrain = false

    local function expandBounds(pos, sz)
        local hx, hy, hz = sz.X * 0.5, sz.Y * 0.5, sz.Z * 0.5
        if pos.X - hx < minX then minX = pos.X - hx end
        if pos.Y - hy < minY then minY = pos.Y - hy end
        if pos.Z - hz < minZ then minZ = pos.Z - hz end
        if pos.X + hx > maxX then maxX = pos.X + hx end
        if pos.Y + hy > maxY then maxY = pos.Y + hy end
        if pos.Z + hz > maxZ then maxZ = pos.Z + hz end
        hasBounds = true
    end

    local function walk(obj, depth)
        for _, child in ipairs(obj:GetChildren()) do
            if child:IsA("Terrain") then
                hasTerrain = true
            elseif not child:IsA("Camera") then
                total = total + 1
                classCounts[child.ClassName] = (classCounts[child.ClassName] or 0) + 1
                local pos, sz = nil, nil
                if child:IsA("BasePart") then
                    pos, sz = child.Position, child.Size
                    expandBounds(pos, sz)
                elseif child:IsA("Model") then
                    local okB, cf, msz = pcall(function() return child:GetBoundingBox() end)
                    if okB and cf and msz then
                        pos, sz = cf.Position, msz
                        expandBounds(pos, sz)
                    end
                end
                if #items < maxItems then
                    local entry = {
                        name = child.Name,
                        className = child.ClassName,
                        path = child:GetFullName(),
                        id = oid(child),
                        depth = depth,
                        childCount = #child:GetChildren(),
                    }
                    if pos then entry.position = vec(pos) end
                    if sz then entry.size = vec(sz) end
                    table.insert(items, entry)
                else
                    truncated = true
                end
                if depth < maxDepth then
                    walk(child, depth + 1)
                elseif #child:GetChildren() > 0 then
                    depthTruncated = true
                end
            end
        end
    end
    walk(rootObj, 1)

    local bounds = nil
    if hasBounds then
        bounds = {
            min = {minX, minY, minZ},
            max = {maxX, maxY, maxZ},
            center = {(minX + maxX) * 0.5, (minY + maxY) * 0.5, (minZ + maxZ) * 0.5},
            size = {maxX - minX, maxY - minY, maxZ - minZ},
        }
    end
    local lightingSvc = game:GetService("Lighting")
    local lighting = {
        clockTime = lightingSvc.ClockTime,
        brightness = lightingSvc.Brightness,
        exposureCompensation = lightingSvc.ExposureCompensation,
        ambient = rgb(lightingSvc.Ambient),
        outdoorAmbient = rgb(lightingSvc.OutdoorAmbient),
    }
    local coverageComplete = (not truncated) and (not depthTruncated)
    local coverageReason = ""
    if truncated and depthTruncated then
        coverageReason = "max_items_and_depth_reached"
    elseif truncated then
        coverageReason = "max_items_reached"
    elseif depthTruncated then
        coverageReason = "max_depth_reached"
    end
    return reply({
        ok = true,
        root = rootObj:GetFullName(),
        totalInstances = total,
        classCounts = classCounts,
        hasTerrain = hasTerrain,
        bounds = bounds,
        lighting = lighting,
        items = items,
        truncated = truncated,
        depthTruncated = depthTruncated,
        coverageComplete = coverageComplete,
        coverageReason = coverageReason,
    })
end

if q.op == "probe" then
    local kind = q.kind or "ground"
    local orig = Vector3.new(q.origin[1], q.origin[2], q.origin[3])
    local ignoreList = {}
    if type(q.ignorePaths) == "table" then
        for _, pth in ipairs(q.ignorePaths) do
            local inst = resolvePath(pth)
            if inst then table.insert(ignoreList, inst) end
        end
    end
    if kind == "ground" or kind == "raycast" then
        local dirVec
        if kind == "ground" then
            dirVec = Vector3.new(0, -1, 0)
        else
            dirVec = Vector3.new(q.direction[1], q.direction[2], q.direction[3])
            if dirVec.Magnitude < 0.0001 then return fail("Zero raycast direction") end
            dirVec = dirVec.Unit
        end
        local dist = tonumber(q.distance) or (kind == "ground" and 512 or 256)
        local rp = RaycastParams.new()
        rp.FilterType = Enum.RaycastFilterType.Exclude
        rp.FilterDescendantsInstances = ignoreList
        local res = workspace:Raycast(orig, dirVec * dist, rp)
        if not res then
            return reply({ok = true, kind = kind, origin = vec(orig), hit = false})
        end
        local hitInst = res.Instance
        local hitTrans = hitInst:IsA("BasePart") and hitInst.Transparency or 0
        local hitCollide = hitInst:IsA("BasePart") and hitInst.CanCollide or true
        local isGlassLike = (res.Material == Enum.Material.Glass) or (hitTrans >= 0.5)
        local floorAttr = hitInst:GetAttribute("GameCraftFloor")
        local intentSusp = (hitInst:GetAttribute("GameCraftIntentionalSuspension") == true) or (hitInst:GetAttribute("GameCraftSuspended") == true)
        return reply({
            ok = true,
            kind = kind,
            origin = vec(orig),
            hit = true,
            position = vec(res.Position),
            normal = vec(res.Normal),
            distance = res.Distance,
            material = res.Material.Name,
            transparency = hitTrans,
            canCollide = hitCollide,
            isGlassLike = isGlassLike,
            floorAttribute = floorAttr,
            intentionalSuspension = intentSusp,
            instance = {
                name = hitInst.Name,
                className = hitInst.ClassName,
                path = hitInst:GetFullName(),
                id = oid(hitInst),
            },
        })
    elseif kind == "overlap" then
        local op = OverlapParams.new()
        op.FilterType = Enum.RaycastFilterType.Exclude
        op.FilterDescendantsInstances = ignoreList
        op.MaxParts = math.max(1, math.min(64, tonumber(q.maxHits) or 32))
        local parts
        if type(q.size) == "table" then
            parts = workspace:GetPartBoundsInBox(CFrame.new(orig), Vector3.new(q.size[1], q.size[2], q.size[3]), op)
        else
            local r = tonumber(q.radius) or 8
            parts = workspace:GetPartBoundsInRadius(orig, r, op)
        end
        local hits = {}
        for _, part in ipairs(parts) do
            table.insert(hits, {
                name = part.Name,
                className = part.ClassName,
                path = part:GetFullName(),
                id = oid(part),
                position = vec(part.Position),
                size = vec(part.Size),
                material = part.Material.Name,
                transparency = part.Transparency,
                canCollide = part.CanCollide,
                isGlassLike = (part.Material == Enum.Material.Glass) or (part.Transparency >= 0.5),
                floorAttribute = part:GetAttribute("GameCraftFloor"),
            })
        end
        return reply({
            ok = true,
            kind = "overlap",
            origin = vec(orig),
            hit = #hits > 0,
            count = #hits,
            hits = hits,
        })
    else
        return fail("Unsupported probe kind")
    end
end

if q.op == "resolve" then
    local cam = workspace.CurrentCamera
    if not cam then return fail("No active CurrentCamera") end
    local vp = cam.ViewportSize
    local vw, vh = math.max(1, vp.X), math.max(1, vp.Y)
    local rp = RaycastParams.new()
    rp.FilterType = Enum.RaycastFilterType.Exclude
    rp.FilterDescendantsInstances = {}

    local function nearestAndOuter(inst)
        local nearM, outerM = nil, nil
        local chain = {}
        local cur = inst
        while cur and cur ~= workspace and cur ~= game do
            table.insert(chain, {name = cur.Name, className = cur.ClassName, path = cur:GetFullName(), id = oid(cur), instanceHandle = instanceHandle(cur)})
            if cur:IsA("Model") then
                if not nearM then nearM = cur end
                outerM = cur
            end
            cur = cur.Parent
        end
        return nearM, outerM, chain
    end

    local function projectBox2d(target)
        local cf, sz
        if target:IsA("Model") then
            local okB, bcf, bsz = pcall(function() return target:GetBoundingBox() end)
            if okB then cf, sz = bcf, bsz end
        elseif target:IsA("BasePart") then
            cf, sz = target.CFrame, target.Size
        end
        if not cf or not sz then return nil end
        local hx, hy, hz = sz.X * 0.5, sz.Y * 0.5, sz.Z * 0.5
        local minU, minV, maxU, maxV = 1, 1, 0, 0
        local anyVis = false
        for _, sx in ipairs({-hx, hx}) do
            for _, sy in ipairs({-hy, hy}) do
                for _, szz in ipairs({-hz, hz}) do
                    local wp = cf:PointToWorldSpace(Vector3.new(sx, sy, szz))
                    local sp, onScreen = cam:WorldToViewportPoint(wp)
                    if sp.Z > 0 then
                        local u = math.clamp(sp.X / vw, 0, 1)
                        local v = math.clamp(sp.Y / vh, 0, 1)
                        if u < minU then minU = u end
                        if v < minV then minV = v end
                        if u > maxU then maxU = u end
                        if v > maxV then maxV = v end
                        if onScreen then anyVis = true end
                    end
                end
            end
        end
        if not anyVis or maxU <= minU or maxV <= minV then return nil end
        return {minU, minV, maxU, maxV}
    end

    local seen = {}
    local candidates = {}
    local level = q.level or "outer"
    local function samplePoint(u, v)
        local ray = cam:ViewportPointToRay(u * vw, v * vh)
        local hit = workspace:Raycast(ray.Origin, ray.Direction * 2400, rp)
        if not hit or not hit.Instance then return end
        local part = hit.Instance
        local nearM, outerM, chain = nearestAndOuter(part)
        local root
        if level == "part" then
            root = part
        elseif level == "nearest" then
            root = nearM or part
        else
            root = outerM or nearM or part
        end
        if seen[root] then return end
        seen[root] = true
        table.insert(candidates, {
            candidateId = string.format("%02d", #candidates + 1),
            id = oid(root),
            instanceHandle = instanceHandle(root),
            level = level,
            name = root.Name,
            className = root.ClassName,
            fullName = root:GetFullName(),
            hitPart = {name = part.Name, className = part.ClassName, path = part:GetFullName(), id = oid(part), instanceHandle = instanceHandle(part)},
            nearestModel = nearM and {name = nearM.Name, className = nearM.ClassName, path = nearM:GetFullName(), id = oid(nearM), instanceHandle = instanceHandle(nearM)} or nil,
            outerModel = outerM and {name = outerM.Name, className = outerM.ClassName, path = outerM:GetFullName(), id = oid(outerM), instanceHandle = instanceHandle(outerM)} or nil,
            ancestors = chain,
            box2d = projectBox2d(root),
            hitPosition = vec(hit.Position),
            distance = hit.Distance,
        })
    end

    if type(q.uv) == "table" and #q.uv == 2 then
        samplePoint(tonumber(q.uv[1]) or 0.5, tonumber(q.uv[2]) or 0.5)
    elseif type(q.box) == "table" and #q.box == 4 then
        local u1, v1, u2, v2 = tonumber(q.box[1]) or 0, tonumber(q.box[2]) or 0, tonumber(q.box[3]) or 1, tonumber(q.box[4]) or 1
        for iy = 0, 2 do
            for ix = 0, 2 do
                local u = u1 + (u2 - u1) * ((ix + 0.5) / 3)
                local v = v1 + (v2 - v1) * ((iy + 0.5) / 3)
                samplePoint(u, v)
            end
        end
    else
        return fail("scene.resolve requires uv or box in Studio")
    end

    return reply({
        ok = true,
        candidates = candidates,
        count = #candidates,
        viewportSize = {vw, vh},
        camera = {
            position = vec(cam.CFrame.Position),
            lookVector = vec(cam.CFrame.LookVector),
            fov = cam.FieldOfView,
            viewportSize = {vw, vh},
        },
    })
end
local function metadata(o)
    local a = {o.ClassName,o.Name,debugId(o),tostring(o.Archivable)}
    for k,v in pairs(o:GetAttributes()) do
        if k ~= "GameCraftSceneRevision" then
            table.insert(a,http:JSONEncode({k,typeof(v),tostring(v)}))
        end
    end
    for _,tag in ipairs(o:GetTags()) do table.insert(a,"tag:"..tag) end
    table.sort(a)
    return a
end
local function locked(o)
    while o do
        if o:GetAttribute("GameCraftLocked") or (o:IsA("BasePart") and o.Locked) then return true end
        if o == workspace then return false end
        o = o.Parent
    end
    return true
end
local function isSurfaceJoint(cls)
    return cls == "Snap" or cls == "Glue"
end
local function attachmentPart(att)
    if typeof(att) ~= "Instance" then return nil end
    local parent = att.Parent
    if parent and parent:IsA("BasePart") then return parent end
    return att:FindFirstAncestorWhichIsA("BasePart")
end
local function isRelevantConstraintClass(j)
    if not j then return false end
    return j:IsA("JointInstance") or j:IsA("WeldConstraint") or j:IsA("Constraint")
end
local function getJointsSafe(p)
    local out = {}
    local seenJ = {}
    local function addJ(j)
        if j and not seenJ[j] then
            seenJ[j] = true
            table.insert(out, j)
        end
    end
    local ok, list = pcall(function() return p:GetJoints() end)
    if ok and type(list) == "table" then
        for _, j in ipairs(list) do addJ(j) end
    end
    for _, d in ipairs(p:GetDescendants()) do
        if isRelevantConstraintClass(d) then addJ(d) end
    end
    return out
end
local function collectWorkspaceConstraintsFor(memberSet)
    local extra = {}
    if type(memberSet) ~= "table" or not next(memberSet) then return extra end
    for _, d in ipairs(workspace:GetDescendants()) do
        if isRelevantConstraintClass(d) then
            local p0, p1 = nil, nil
            local okP, rp0, rp1 = pcall(function() return d.Part0, d.Part1 end)
            if okP then
                p0, p1 = rp0, rp1
            else
                local okA, a0, a1 = pcall(function() return d.Attachment0, d.Attachment1 end)
                if okA then
                    p0 = a0 and attachmentPart(a0) or nil
                    p1 = a1 and attachmentPart(a1) or nil
                end
            end
            if (p0 and memberSet[p0]) or (p1 and memberSet[p1]) then
                if p0 and memberSet[p0] then
                    extra[p0] = extra[p0] or {}
                    table.insert(extra[p0], d)
                end
                if p1 and memberSet[p1] and p1 ~= p0 then
                    extra[p1] = extra[p1] or {}
                    table.insert(extra[p1], d)
                end
            end
        end
    end
    return extra
end
local function getJointsWithExtra(p, extraMap)
    local base = getJointsSafe(p)
    local ext = type(extraMap) == "table" and extraMap[p] or nil
    if not ext then return base end
    local seenJ = {}
    for _, j in ipairs(base) do seenJ[j] = true end
    for _, j in ipairs(ext) do
        if j and not seenJ[j] then
            seenJ[j] = true
            table.insert(base, j)
        end
    end
    return base
end
local extraConstraints = {}
local function resolveJointEndpoints(j)
    local okP, p0, p1 = pcall(function() return j.Part0, j.Part1 end)
    if okP then
        if p0 and p1 and p0:IsDescendantOf(workspace) and p1:IsDescendantOf(workspace) then
            return p0, p1, "parts"
        end
        return p0, p1, "unresolved"
    end
    local okA, a0, a1 = pcall(function() return j.Attachment0, j.Attachment1 end)
    if okA then
        local ap0 = a0 and attachmentPart(a0) or nil
        local ap1 = a1 and attachmentPart(a1) or nil
        if ap0 and ap1 and ap0:IsDescendantOf(workspace) and ap1:IsDescendantOf(workspace) then
            return ap0, ap1, "attachments"
        end
        return ap0, ap1, "unresolved"
    end
    return nil, nil, "unresolved"
end
local function resolveJointPartner(j, p)
    local p0, p1, kind = resolveJointEndpoints(j)
    if kind == "unresolved" or not p0 or not p1 then
        return nil, "unresolved"
    end
    if p0 == p and p1 == p then
        return p, "self"
    end
    if p0 == p then
        return p1, "ok"
    end
    if p1 == p then
        return p0, "ok"
    end
    return nil, "unresolved"
end
local function ownerModel(part)
    if not part then return nil end
    return part:FindFirstAncestorOfClass("Model")
end
local function describe(p, memberSet)
    local x,y,z = p.CFrame:ToEulerAnglesXYZ()
    local isLocked = locked(p)
    local joints = getJointsWithExtra(p, extraConstraints)
    local connections = {}
    local jointTypeSet = {}
    local surfaceSnapOnly = #joints > 0
    local internalConnectionCount = 0
    local externalConnectionCount = 0
    local unresolvedConnectionCount = 0
    for _,j in ipairs(joints) do
        local cls = j.ClassName
        jointTypeSet[cls] = true
        if not isSurfaceJoint(cls) then surfaceSnapOnly = false end
        local other, status = resolveJointPartner(j, p)
        local scope = "unresolved"
        if status == "unresolved" then
            scope = "unresolved"
            unresolvedConnectionCount = unresolvedConnectionCount + 1
        elseif status == "self" then
            scope = "internal"
            internalConnectionCount = internalConnectionCount + 1
        elseif type(memberSet) == "table" and memberSet[other] then
            scope = "internal"
            internalConnectionCount = internalConnectionCount + 1
        else
            scope = "external"
            externalConnectionCount = externalConnectionCount + 1
        end
        local targetModel = (status == "ok" or status == "self") and ownerModel(other) or nil
        table.insert(connections, {
            type = cls,
            name = j.Name,
            scope = scope,
            target = other and other.Name or "",
            targetId = other and oid(other) or "",
            targetPath = other and other:GetFullName() or "",
            targetModelId = targetModel and oid(targetModel) or "",
            targetModelPath = targetModel and targetModel:GetFullName() or "",
        })
    end
    table.sort(connections, function(a,b)
        if a.type ~= b.type then return a.type < b.type end
        if a.targetPath ~= b.targetPath then return a.targetPath < b.targetPath end
        return a.name < b.name
    end)
    local jointTypes = {}
    for k in pairs(jointTypeSet) do table.insert(jointTypes, k) end
    table.sort(jointTypes)
    local editableFields = {}
    if not isLocked then
        if #connections == 0 then
            editableFields = {"position","rotation","size","color","material","transparency","canCollide"}
        else
            editableFields = {"color","material","transparency","canCollide"}
        end
    end
    local row = {id=oid(p),instanceHandle=instanceHandle(p),path=p:GetFullName(),name=p.Name,className=p.ClassName,
        parent=oid(p.Parent),meta=metadata(p),locked=isLocked,position=vec(p.Position),
        frame={p.CFrame:GetComponents()},rotation={math.deg(x),math.deg(y),math.deg(z)},
        size=vec(p.Size),shape=p:IsA("Part") and p.Shape.Name or p.ClassName,
        color="#"..p.Color:ToHex(),rgb=rgb(p.Color),material=p.Material.Name,
        variant=p.MaterialVariant,transparency=p.Transparency,reflectance=p.Reflectance,
        anchored=p.Anchored,canCollide=p.CanCollide,canTouch=p.CanTouch,canQuery=p.CanQuery,
        castShadow=p.CastShadow,collisionGroup=p.CollisionGroup,massless=p.Massless,
        pivot={p.PivotOffset:GetComponents()},physics=tostring(p.CustomPhysicalProperties),
        revision=p:GetAttribute("GameCraftSceneRevision") or "",children={},
        connections=connections,connectionCount=#connections,editableFields=editableFields,
        transformConstraints={
            connected=#connections > 0,
            connectionCount=#connections,
            jointTypes=jointTypes,
            surfaceSnapOnly=surfaceSnapOnly,
            canDetachSurfaceSnaps=(not isLocked) and surfaceSnapOnly,
            internalConnectionCount=internalConnectionCount,
            externalConnectionCount=externalConnectionCount,
            unresolvedConnectionCount=unresolvedConnectionCount,
            hasExternalConnections=externalConnectionCount > 0,
            hasUnresolvedConnections=unresolvedConnectionCount > 0,
            selfClosed=(externalConnectionCount == 0 and unresolvedConnectionCount == 0),
        }}
    for _,child in ipairs(p:GetChildren()) do
        local item = metadata(child)
        if child:IsA("PointLight") then
            local light = {color="#"..child.Color:ToHex(),brightness=child.Brightness,range=child.Range,
                shadows=child.Shadows,enabled=child.Enabled}
            row.light=light
            table.insert(item,http:JSONEncode({light.color,light.brightness,light.range,light.shadows,light.enabled}))
        end
        table.insert(row.children,http:JSONEncode(item))
    end
    table.sort(row.children)
    return row
end

-- Index only requested keys. Never resolve a duplicate by traversal order.
local s = q.scope
local roots, wanted, paths, seen = {}, {}, {}, {}
if s.modelId then wanted[s.modelId]=true end
for _,id in ipairs(s.ids or {}) do wanted[id]=true end
for _,pick in ipairs(s.picks or {}) do paths[pick.path]=true end
if next(wanted) or next(paths) then
    for _,o in ipairs(workspace:GetDescendants()) do
        if next(paths) then
            local path=o:GetFullName()
            if paths[path] then
                if paths[path] ~= true then return fail("Ambiguous pick path") end
                paths[path]=o
            end
        end
        if next(wanted) then
            local id=o:GetAttribute("GameCraftObjectId") or o:GetAttribute("gc_id")
            if s.debug or (id and wanted[id]) then
                id=oid(o)
                if wanted[id] then
                    if seen[id] then return fail("Duplicate object id") end
                    seen[id]=o
                end
            end
        end
    end
end
local model = s.modelId and seen[s.modelId]
local state = {parts={},roots={}}
if s.modelId then
    if model then
        if not model:IsA("Model") or model.Parent ~= workspace or
            model:GetAttribute("GameCraftSceneBatch") ~= s.modelId then return fail("Model identity conflict") end
        roots={model}
        state.model={id=s.modelId,name=model.Name,meta=metadata(model),locked=locked(model),
            count=#model:GetDescendants(),primary=model.PrimaryPart and oid(model.PrimaryPart) or "",
            scale=model:GetScale(),streaming=model.ModelStreamingMode.Name}
    end
elseif s.ids then
    local expHandles = type(s.expectedHandles) == "table" and s.expectedHandles or nil
    for _,id in ipairs(s.ids) do
        if not seen[id] then return fail("Missing target") end
        if expHandles and type(expHandles[id]) == "string" and expHandles[id] ~= "" then
            local actualHandle = instanceHandle(seen[id])
            if actualHandle == "" then
                return fail("Target instance handle unavailable")
            end
            if actualHandle ~= expHandles[id] then
                return fail("Instance handle changed")
            end
        end
        table.insert(roots,seen[id])
    end
elseif s.picks then
    for _,pick in ipairs(s.picks) do
        local o=paths[pick.path]
        if o == true or (pick.className and pick.className ~= o.ClassName)
            or (pick.id and pick.id ~= oid(o)) then return fail("Pick changed") end
        table.insert(roots,o)
    end
else
    roots=selected
end
if q.op == "read" and q.view == "children" then
    local children = {}
    for _,root in ipairs(roots) do
        if not root:IsDescendantOf(workspace) then return fail("Select Workspace objects") end
        table.insert(state.roots,http:JSONEncode({root:GetFullName(),oid(root),debugId(root)}))
        for _,ch in ipairs(root:GetChildren()) do
            local pCount = 0
            if ch:IsA("BasePart") and not ch:IsA("Terrain") then
                pCount = 1
            else
                for _,d in ipairs(ch:GetDescendants()) do
                    if d:IsA("BasePart") and not d:IsA("Terrain") then pCount = pCount + 1 end
                end
            end
            table.insert(children, {
                id = oid(ch),
                instanceHandle = instanceHandle(ch),
                name = ch.Name,
                className = ch.ClassName,
                path = ch:GetFullName(),
                childCount = #ch:GetChildren(),
                partCount = pCount,
            })
        end
    end
    table.sort(state.roots)
    table.sort(children, function(a,b) return a.id < b.id end)
    state.children = children
    local cam=workspace.CurrentCamera
    return reply({ok=true,state=state,focus=cam and vec(cam.Focus.Position)})
end
local objects = {}
local objectList = {}
local memberSet = {}
local readTruncated = false
local readOverflowCount = 0
local scanLimit = q.limit
if q.readLimit and tonumber(q.readLimit) then
    scanLimit = math.max(q.limit or 96, math.min(512, tonumber(q.readLimit)))
elseif q.op == "read" then
    scanLimit = math.max(q.limit or 96, 512)
end
local maxOverflowCount = 5000
for _,root in ipairs(roots) do
    if not root:IsDescendantOf(workspace) then return fail("Select Workspace objects") end
    table.insert(state.roots,http:JSONEncode({root:GetFullName(),oid(root),debugId(root)}))
    local items = root:IsA("BasePart") and {root} or root:GetDescendants()
    for _,p in ipairs(items) do
        if p:IsA("BasePart") and not p:IsA("Terrain") then
            local id=oid(p)
            if id == "" then return fail("No stable part id available") end
            if objects[id] and objects[id] ~= p then return fail("Ambiguous part id") end
            if not objects[id] then
                if #objectList >= scanLimit then
                    if q.op == "read" then
                        readTruncated = true
                        if readOverflowCount < maxOverflowCount then
                            readOverflowCount = readOverflowCount + 1
                        end
                    else
                        return fail("Select fewer parts")
                    end
                else
                    objects[id]=p
                    memberSet[p]=true
                    table.insert(objectList,p)
                end
            end
        end
    end
end
extraConstraints = collectWorkspaceConstraintsFor(memberSet)
for _,p in ipairs(objectList) do
    table.insert(state.parts,describe(p, memberSet))
end
table.sort(state.roots)
table.sort(state.parts,function(a,b) return a.id < b.id end)
if #roots == 1 and roots[1]:IsA("Model") then
    local okPiv, piv = pcall(function() return roots[1]:GetPivot() end)
    if okPiv and piv then
        state.modelPivot = {piv:GetComponents()}
        state.modelRootId = oid(roots[1])
    end
end
if q.op == "read" then
    local cam=workspace.CurrentCamera
    return reply({
        ok=true,
        state=state,
        focus=cam and vec(cam.Focus.Position),
        coverageComplete=not readTruncated,
        truncated=readTruncated,
        scanLimit=scanLimit,
        scannedCount=#objectList,
        totalDetected=#objectList + readOverflowCount,
        overflowCount=readOverflowCount,
        coverageReason=readTruncated and "read_limit_exceeded" or "",
    })
end

local function rotation(v)
    return CFrame.Angles(math.rad(v[1]),math.rad(v[2]),math.rad(v[3]))
end
local function matches(p,v)
    if v.position and (p.Position-Vector3.new(unpack(v.position))).Magnitude > 0.00001 then return false end
    if v.rotation then
        local a,b=p.CFrame,rotation(v.rotation)
        if (a.RightVector-b.RightVector).Magnitude > 0.00001 or
            (a.UpVector-b.UpVector).Magnitude > 0.00001 then return false end
    end
    if v.size and (p.Size-Vector3.new(unpack(v.size))).Magnitude > 0.00001 then return false end
    if v.color and p.Color:ToHex():lower() ~= v.color:sub(2):lower() then return false end
    if v.material and p.Material.Name ~= v.material then return false end
    if v.transparency and math.abs(p.Transparency-v.transparency) > 0.000001 then return false end
    return v.canCollide == nil or p.CanCollide == v.canCollide
end
local function apply(p,v,restore)
    if v.size then p.Size=Vector3.new(unpack(restore and restore.size or v.size)) end
    if v.position or v.rotation then
        if restore then p.CFrame=CFrame.new(unpack(restore.frame))
        else
            local pos=v.position and Vector3.new(unpack(v.position)) or p.Position
            local rot=v.rotation and rotation(v.rotation) or p.CFrame.Rotation
            p.CFrame=CFrame.new(pos)*rot
        end
    end
    if v.color then p.Color=restore and Color3.new(unpack(restore.rgb)) or Color3.fromHex(v.color) end
    if v.material then p.Material=Enum.Material[restore and restore.material or v.material] end
    if v.transparency then p.Transparency=restore and restore.transparency or v.transparency end
    if v.canCollide ~= nil then
        if restore then p.CanCollide=restore.canCollide else p.CanCollide=v.canCollide end
    end
end
local function created()
    if not model or state.model.name ~= q.name or #state.parts ~= #q.parts or state.model.locked then return false end
    local count=0
    for i,v in ipairs(q.parts) do
        local p=objects[s.modelId.."_"..i]
        if not p or p.Parent ~= model or p.ClassName ~= "Part" or p.Name ~= v.name
            or not p.Anchored or locked(p) or p.Shape.Name ~= (v.shape or "Block")
            or not matches(p,v) or #p:GetChildren() ~= (v.light and 1 or 0) then return false end
        count=count+1
        if v.light then
            local l=p:FindFirstChildOfClass("PointLight")
            if not l or not l.Enabled or l.Color:ToHex():lower() ~= v.light.color:sub(2):lower()
                or math.abs(l.Brightness-v.light.brightness)>0.00001 or math.abs(l.Range-v.light.range)>0.00001 then
                return false
            end
            count=count+1
        end
    end
    return state.model.count == count
end
local function pivotMatches(actual, expected)
    if type(actual) ~= "table" or type(expected) ~= "table" or #actual ~= 12 or #expected ~= 12 then return false end
    for i = 1, 12 do
        if math.abs(actual[i] - expected[i]) > 0.001 then return false end
    end
    return true
end
local function findByOid(targetId)
    if type(targetId) ~= "string" or targetId == "" then return nil end
    if objects[targetId] then return objects[targetId] end
    for _,o in ipairs(workspace:GetDescendants()) do
        if oid(o) == targetId then return o end
    end
    return nil
end
local function restoreJointSnapshots(snaps)
    for _,js in ipairs(snaps or {}) do
        local p0 = findByOid(js.part0Id)
        local p1 = findByOid(js.part1Id)
        local parentObj = findByOid(js.parentId) or p0
        if p0 and p1 and parentObj and isSurfaceJoint(js.className) then
            local j = Instance.new(js.className)
            j.Name = js.name or js.className
            j.Part0 = p0
            j.Part1 = p1
            if type(js.c0) == "table" and #js.c0 == 12 then j.C0 = CFrame.new(unpack(js.c0)) end
            if type(js.c1) == "table" and #js.c1 == 12 then j.C1 = CFrame.new(unpack(js.c1)) end
            j.Parent = parentObj
        end
    end
end
if q.op == "verify" then
    local valid=true
    if q.action == "create" then valid=created()
    elseif q.action == "remove" then valid=not model
    elseif q.action == "model_transform" or q.action == "model_transform_restore" then
        local targetModel = (#roots == 1 and roots[1]:IsA("Model")) and roots[1] or nil
        if not targetModel or not state.modelPivot then
            valid = false
        elseif q.expectedPivot and not pivotMatches(state.modelPivot, q.expectedPivot) then
            valid = false
        elseif q.action == "model_transform" then
            for _,p in pairs(objects) do
                if p:GetAttribute("GameCraftSceneRevision") ~= q.token then valid = false end
            end
        end
    else
        for _,c in ipairs(q.changes) do
            local p=objects[c.id]
            if not p or (q.action=="patch" and
                (p:GetAttribute("GameCraftSceneRevision") ~= q.token or not matches(p,c.set))) then valid=false end
        end
    end
    return reply({ok=true,state=state,matched=valid})
end
if q.op ~= "write" or not same(state,q.before) then return fail("Scene changed before write") end
local detachedJointsOut = nil
if q.action == "create" then
    if model or locked(workspace) then return fail("Creation conflict") end
    model=Instance.new("Model")
    model.Name=q.name
    model:SetAttribute("GameCraftObjectId",s.modelId)
    model:SetAttribute("GameCraftSceneBatch",s.modelId)
    local ok=pcall(function()
        for i,v in ipairs(q.parts) do
            local p=Instance.new("Part")
            p.Name=v.name
            p.Anchored=true
            p.Shape=Enum.PartType[v.shape or "Block"]
            p:SetAttribute("GameCraftObjectId",s.modelId.."_"..i)
            apply(p,v)
            if v.light then
                local l=Instance.new("PointLight")
                l.Color=Color3.fromHex(v.light.color)
                l.Brightness=v.light.brightness
                l.Range=v.light.range
                l.Parent=p
            end
            assert(matches(p,v))
            p.Parent=model
        end
    end)
    if not ok then model:Destroy() return fail("Invalid part properties or material") end
    model.Parent=workspace
elseif q.action == "remove" then
    if not model or locked(model) then return fail("Model locked or missing") end
    for _,p in pairs(objects) do
        if locked(p) or #getJointsSafe(p)>0 then return fail("Locked or connected part") end
    end
    model:Destroy()
elseif q.action == "model_transform" or q.action == "model_transform_restore" then
    local targetModel = (#roots == 1 and roots[1]:IsA("Model")) and roots[1] or nil
    if not targetModel or locked(targetModel) then return fail("modelTransform requires a single unlocked Model target") end
    for _,p in pairs(objects) do
        if locked(p) then return fail("Model contains locked part") end
    end
    for _,p in pairs(objects) do
        for _,j in ipairs(getJointsWithExtra(p, extraConstraints)) do
            local other, status = resolveJointPartner(j, p)
            if status == "unresolved" then
                return fail("Model has unresolved constraint endpoint (" .. j.ClassName .. "); refusing PivotTo")
            end
            if other and not memberSet[other] then
                return fail("Model has external constraint (" .. j.ClassName .. " -> " .. other:GetFullName() .. ") outside model; refusing PivotTo")
            end
        end
    end
    local beforePivot = targetModel:GetPivot()
    local origRevs = {}
    for id,p in pairs(objects) do origRevs[id] = p:GetAttribute("GameCraftSceneRevision") end
    local ok = pcall(function()
        if q.action == "model_transform_restore" then
            targetModel:PivotTo(CFrame.new(unpack(q.restorePivot)))
            local revMap = q.restoreRevisions or {}
            for id,p in pairs(objects) do
                local prevRev = revMap[id]
                p:SetAttribute("GameCraftSceneRevision", (prevRev and prevRev ~= "") and prevRev or nil)
            end
        else
            local dp = q.modelTransform.deltaPosition or {0,0,0}
            local dr = q.modelTransform.deltaRotation
            local deltaRot = dr and rotation(dr) or CFrame.new()
            local newPivot = CFrame.new(beforePivot.Position + Vector3.new(unpack(dp))) * beforePivot.Rotation * deltaRot
            targetModel:PivotTo(newPivot)
            for _,p in pairs(objects) do
                p:SetAttribute("GameCraftSceneRevision", q.token)
            end
        end
    end)
    if not ok then
        local rolled = pcall(function()
            targetModel:PivotTo(beforePivot)
            for id,p in pairs(objects) do p:SetAttribute("GameCraftSceneRevision", origRevs[id]) end
        end)
        if rolled then return fail("Model PivotTo rejected and rolled back") end
        return reply({ok=true,uncertain=true})
    end
elseif q.action == "patch" or q.action == "restore" then
    local originals={}
    local toDetach={}
    for _,c in ipairs(q.changes) do
        local p=objects[c.id]
        if not p or locked(p) then return fail("Missing or locked part") end
        local needsTransform = (c.set.position ~= nil or c.set.rotation ~= nil or c.set.size ~= nil)
        local joints = getJointsWithExtra(p, extraConstraints)
        if #joints > 0 and needsTransform then
            if q.action == "patch" then
                if not c.detachSurfaceSnaps then
                    local types = {}
                    local seenT = {}
                    for _,j in ipairs(joints) do
                        if not seenT[j.ClassName] then seenT[j.ClassName]=true table.insert(types, j.ClassName) end
                    end
                    table.sort(types)
                    return fail("Connected part cannot transform without detachSurfaceSnaps (joints: " .. table.concat(types, ",") .. "); appearance fields remain editable")
                end
                local snaps = {}
                for _,j in ipairs(joints) do
                    if not isSurfaceJoint(j.ClassName) then
                        return fail("Cannot detach mechanical joint (" .. j.ClassName .. "); only surface Snap/Glue can be detached")
                    end
                    table.insert(snaps, {
                        joint = j,
                        snapshot = {
                            className = j.ClassName,
                            name = j.Name,
                            parentId = j.Parent and oid(j.Parent) or "",
                            part0Id = j.Part0 and oid(j.Part0) or "",
                            part1Id = j.Part1 and oid(j.Part1) or "",
                            c0 = {j.C0:GetComponents()},
                            c1 = {j.C1:GetComponents()},
                        },
                    })
                end
                toDetach[c.id] = snaps
            elseif not c.restoreJoints then
                return fail("Missing, locked or connected part")
            end
        end
        if c.set.material and p.MaterialVariant ~= "" then return fail("Custom material variant") end
        if q.action=="patch" and matches(p,c.set) then return fail("Omit unchanged parts") end
        originals[c.id]=describe(p, memberSet)
    end
    local function change(c,old)
        local p=objects[c.id]
        apply(p,c.set,old)
        if old then
            p:SetAttribute("GameCraftSceneRevision",old.revision ~= "" and old.revision or nil)
        else
            assert(matches(p,c.set))
            p:SetAttribute("GameCraftSceneRevision",q.token)
        end
    end
    local detachedSnaps = {}
    local ok=pcall(function()
        for id, list in pairs(toDetach) do
            detachedSnaps[id] = {}
            for _,entry in ipairs(list) do
                table.insert(detachedSnaps[id], entry.snapshot)
                entry.joint:Destroy()
            end
        end
        for _,c in ipairs(q.changes) do change(c,c.restore) end
        if q.action == "restore" then
            for _,c in ipairs(q.changes) do
                if type(c.restoreJoints) == "table" and #c.restoreJoints > 0 then
                    restoreJointSnapshots(c.restoreJoints)
                end
            end
        end
    end)
    if not ok then
        local restored=pcall(function()
            for _,c in ipairs(q.changes) do change(c,originals[c.id]) end
            for _,snaps in pairs(detachedSnaps) do restoreJointSnapshots(snaps) end
            for _,c in ipairs(q.changes) do assert(same(describe(objects[c.id], memberSet),originals[c.id])) end
        end)
        if restored then return fail("Patch rejected and rolled back") end
        return reply({ok=true,uncertain=true})
    end
    if next(detachedSnaps) then detachedJointsOut = detachedSnaps end
else return fail("Unknown operation") end
local resOut = {ok=true,sent=true}
if detachedJointsOut then resOut.detachedJoints = detachedJointsOut end
return reply(resOut)
"""
