# Skill: 多人 PvP 对战、非对称目标与波次防线地图（PvP Multiplayer, Asymmetric Objectives & Wave-Defense Arenas）

> **适用场景**：在搭建竞技多人 PvP 地图（对称三线、占点 KOTH / 支配 Domination、推车 Payload、爆破/非对称攻防、撤离点争夺）或合作 PvE 波次防守/尸潮生存/塔防竞技场（Wave Defense / Horde Mode / Tower Defense）时使用。目标是将人类关卡设计师的**路线拓扑、卡口到达秒数、视线暴露上限、防堵门重生与风筝回环（Kiting Loop）**转化为可实测、可脚本校验的空间规则。

## 1. 全流程步骤（Full Workflow）

1. **锁定模式拓扑与对称策略（Mode Topology & Symmetry）**：
   - **对称竞技（TDM / 夺旗 / 占点 KOTH / Domination）**：采用**双侧镜像或 180° 旋转对称（Bilateral / Rotational Symmetry）**，或在三线（Three-Lane）骨架上对左右边路做交战距离差异化（如上路中远距、中路高压近中距“血战区”、下路复合近战），严禁主路线超过 3 条导致迷宫化。
   - **非对称攻防（爆破 Defuse / 推车 Payload / 撤离）**：围绕单蛇形主推车线（One-Lane Payload，配半条侧翼暗巷）或 2–3 条主攻线构建；进攻路线必须先经过**卡口（Chokepoint）**再抵达目标点，且在卡口前预留**开顶集结区（Staging Area）**供进攻方投掷道具与重整编队。
   - **合作波次防守 / 尸潮 / 塔防（Wave / Horde / TD）**：区分**静态预设路径（Static Path，降低认知负担、专注布防与读图）**与**自由走位风筝场（Kiting Arena）**；后者必须以**闭环与嵌套回环（Loop & Nested Loop）**为基本空间母题，严禁在无警示处放置无出路的纯死胡同。
2. **先定出生点与目标点，再量“跑图秒数”（Spawn → Choke Timing Audit）**：
   - 灰盒期优先摆好双方 `SpawnLocation`、目标点与 3–4 个卡口；以**全速空手/持刀跑速**分别从进攻方与防守方出生点跑向每个卡口记录秒数（CS/竞技 FPS 标准做法）。
   - 调节出生点或卡口位置，确保**对称图双方同时抵达交火点**；非对称攻防图**防守方早到 2–5 秒**完成架枪落位，绝不允许进攻方在防守方尚未到场时直接冲穿卡口占点。
3. **布置连接线与侧翼绕后（Connectors & Anti-Camping Flanks）**：
   - 主路之间的连接通道（Connectors）必须建在**卡口之前或交火区之间**，绝不直接在卡口正中横穿破坏控图逻辑；非对称双点图需刻意拉开“中路转点”与“边路转点”的时间差，制造**是否回防/转点（Rotating）**的博弈张力。
   - 任何可架点的室内建筑、二楼高台或目标点，至少保留 **3 个可进入方向/绕后口**，确保不存在单人无死角锁死全场的“无解霸权位（Power Position）”。
4. **控制视线暴露数与掩体密度（Sightlines & Cover Budget）**：
   - PvP 地图**掩体宁可偏少勿过密**（避免无限苟点与拉锯），与 PvE 遭遇战（宁可掩体偏多提供多解）相反。
   - 逐一检查关键交火角与掩体位：**任一战斗站位同时暴露的敌方视线（Lines of Sight）不超过 3 条**；利用**直角/T 字盲角**帮助被追击者断视线脱战，利用**圆角/斜切角**制造更宽的持续暴露视线。
   - 避免从地图一端直接贯通到对方出生点门口的“通天狙击线（Unavoidable Cross-Map Sightline）”。
5. **配置防堵门重生区与波次刷怪动线（Anti-Spawn-Camp & Wave Flow）**：
   - 每个阵营出生区必须配 **≥ 2–3 个分散出口 + 出门掩体 + 立即映入眼帘的地标导向**，从空间结构上阻断敌方单点架死出生点；动态重生模式（TDM/FFA/KOTH）需按敌方实时距离与视线遮挡挑选安全复活点，必要时配合占点方更长复活波次时间（TF2 KOTH `RespawnWaveTime` 平衡法）。
   - 波次/尸潮地图把敌群视为**“建筑化敌人（Architectural Enemies）”**：大量敌群涌入会把原本开阔的广场动态挤压成狭窄通道，因此必须在每个街区/区块保留 **4 向交叉口（Standoff Hub）** 与 **可绕柱/绕车隔断敌群的微回环**，并确保刷怪出口与核心防守区有清晰视觉预警与单屏可读性。

## 2. 常青品质与审美标准（S4/S5-Ready）

- **“感知公平”高于纸面数学绝对对称**：竞技地图目标不是把所有点做成平庸的 0 风险 0 收益，而是让双方在换边或完整对局中拥有接近 **50% 胜率**，且让落败玩家归因于“自己走位/决策失误”而非“地图把我关进必死陷阱”。
- **效用–成本–信息三角平衡（Utility / Cost / Information）**：地图上不应存在“高收益 + 低到达成本 + 无风险死角”的绝对最优位；高收益狙击台/资源点必须伴随更高暴露成本或长转点代价，迫使玩家不断权衡。
- **单一眼可辨的地标与报点（Distinctive Callouts）**：三线、每个卡口与每个波次出怪口必须有独特建筑剪影或主题色（如坠毁直升机、红谷仓、钟楼、水塔），让多人队友在 1 秒内口头报点且从出生点一眼定位方向。
- **波次防线一屏可读（Glanceable State）**：塔防与波次防守图的路径分叉、出怪口、核心目标血量与当前威胁方向必须一眼读懂，避免玩家因反复大幅滚屏或盲区漏怪产生挫败感。

## 3. 量化参数与反模式（Quantitative Specs & Anti-Patterns）

| 设计维度 | 推荐量化标准 / 区间 | 适用模式 | 依据与校验要点 |
| :--- | :--- | :--- | :--- |
| 主路线数量（Main Lanes） | **1 条**（推车）或 **2–3 条**（三线竞技/爆破） | 全部 PvP | 超过 3 条主路会退化为迷宫，队友难以协同与预判 |
| 全图核心卡口数（Chokepoints） | **3–4 个**（每条主路 1 个核心卡口） | 5v5 / 团队 PvP | 绝不可从单一防守站位同时盯死全部卡口 |
| 单卡口通道入口数 | **1–2 个**（双入口须落入防守方同一视野） | 攻防 / 爆破 | 超过 2 个且不在同一视野的卡口无法有效控图 |
| 目标点 / 室内建筑绕后口 | **≥ 3 个**入口 | Domination / KOTH / 爆破 | 防止单人死守形成无解 Power Position |
| 单战斗点最大同时暴露视线 | **≤ 3 条**敌方有效视线 | 全部 PvP | 超过 3 条导致玩家“刚露头就被四面融化” |
| 进攻/防守到达卡口时间差 | 对称图 `|Δt| ≤ 0.5 s`；非对称图防守早到 **2–5 s** | 全部 PvP | 按全速跑动秒表或脚本距离÷移速实测 |
| 出生区出口与防堵门配置 | **≥ 2–3 个**分散出口 + 出门首掩体 + `0` 出生点直通敌方狙击线 | 全部 PvP | 配合至少 4–6 个分散 `SpawnLocation` 防重叠与堵门 |
| 尸潮 / 波次风筝回环宽度 | 通道净宽 **≥ 3–4×** 角色宽（Roblox `≥ 12–16 studs`）；中心路口 4 出口 | 波次生存 / 尸潮 | 确保敌群涌入形成“移动墙”时玩家仍可绕柱脱身 |
| 塔防 / 波次敌人路径规则 | 禁“完全无视路径 + 免疫非对空 + 专用对空塔无用”三重死结 | 塔防 / 波次防守 | 保持路径与兵种反制清晰，优先少而精的塔/防线分工 |

**反模式（Anti-Patterns）**：
- **三线比例严重失衡**：边路宽大空旷成纯狙击场、另侧过短，导致 90% 玩家涌向中路、边路沦为死区（如 *Call of Duty* 差评图 Red Card 的典型问题）。
- **出生点直通敌方长狙击线 / 单门出生房**：敌人只需架死单一出口就能无限刷人头（Spawn Trapping / Farming）。
- **单人可盯全图的霸权位（Power Position）**：一处高台或狙击窗同时压制 2 条以上主线且背后无绕后路径。
- **卡口之后才设连接路或目标放在卡口前**：进攻方无需交战就能偷点，防守完全失效。
- **尸潮/波次地图布满无预警死胡同**：玩家倒退射击时被自己看不见的死角卡死，将失败归咎于关卡设计而非自身判断。
- **多人 PvP 照搬 PvE 密掩体**：过多琐碎掩体让对枪变成躲猫猫，破坏竞技信息透明度与节奏。

## 4. 当前阶段（S1–S3）避坑要点

- **Roblox `SpawnLocation` 默认坑**：
  - `Neutral = false` 时仅 `Player.TeamColor == SpawnLocation.TeamColor` 的玩家会在该点出生；**切勿依赖 Studio 自动创建隐式 Team**，必须先在 `Teams` 服务中显式创建独立 `TeamColor` 的阵营，并把 `AllowTeamChangeOnTouch` 明确设为 `false`（除非刻意做接触换队/检查点）。
  - 同一阵营仅有 1 个 `SpawnLocation` 且多人同时复活时，Roblox 仍可能让角色**叠罗汉出生**；每个阵营至少铺设 **4–6 个间距 ≥ 6 studs 的分散出生点**，或在服务端重生脚本按“距最近敌方最远 + 敌方视线不可达”动态挑选落点。
- **非对称地图未做“攻防计时标定”**：S1–S3 常见错误是按美术直觉摆完两基地就直接进测试，结果进攻方 6 秒冲进点位时防守方还在半路；务必先跑下方脚本量化两队到每个目标/卡口的跑图秒数。
- **波次刷怪点直接刷在玩家视野内或无阻挡贴脸**：S1–S3 刷怪点应藏在转角/刷怪舱/烟雾门后，或与玩家当前位置保持最小安全半径（如 `≥ 45 studs`）且先做 `Raycast` 遮挡确认，避免“凭空闪现咬背”。
- **塔防/波次寻路 `PathfindingService` 卡死**：大波次敌人同时调用动态寻路极易掉帧并互相挤卡；静态路径波次应优先走预设 `Waypoints` 数组 + 局部横向偏移（Lane Offset），仅在可建墙（Mazing）玩法中按建筑改动事件重算流场/路径，并在放置前校验“绝不完全封死路径”。

**黄金 Luau 实操片段（Roblox PvP 出生点阵营规范、到达秒数差与防堵门视线直通体检，直接挂入 `studio_execute_luau` 运行）**：
```lua
-- 自动核验 Teams/SpawnLocation 配置、双队到达核心点秒数差与出生点是否被长视线直通架死
local Teams = game:GetService("Teams")
local StarterPlayer = game:GetService("StarterPlayer")
local walkSpeed = math.max(StarterPlayer.CharacterWalkSpeed, 1)

local spawnsByTeam: { [string]: { SpawnLocation } } = {}
local neutralSpawns = 0
for _, inst in ipairs(workspace:GetDescendants()) do
	if inst:IsA("SpawnLocation") and inst.Enabled then
		if inst.Neutral then
			neutralSpawns += 1
		else
			local key = inst.TeamColor.Name
			spawnsByTeam[key] = spawnsByTeam[key] or {}
			table.insert(spawnsByTeam[key], inst)
		end
		if inst.AllowTeamChangeOnTouch then
			warn(("[PvPAudit] SpawnLocation '%s' has AllowTeamChangeOnTouch=true (verify intentional)"):format(inst.Name))
		end
	end
end

-- 1) 检查每阵营出生点数量与防叠罗汉间距
local teamCenters: { [string]: Vector3 } = {}
for _, team in ipairs(Teams:GetTeams()) do
	local list = spawnsByTeam[team.TeamColor.Name] or {}
	if #list < 4 then
		warn(("[PvPAudit] Team '%s' (%s) only has %d spawns (recommend >= 4 spaced >= 6 studs)"):format(team.Name, team.TeamColor.Name, #list))
	end
	local sum = Vector3.zero
	for i, sp in ipairs(list) do
		sum += sp.Position
		for j = i + 1, #list do
			if (sp.Position - list[j].Position).Magnitude < 6 then
				warn(("[PvPAudit] Spawns '%s' and '%s' are < 6 studs apart (overlap risk)"):format(sp.Name, list[j].Name))
			end
		end
	end
	if #list > 0 then
		teamCenters[team.Name] = sum / #list
	end
end

-- 2) 估算双队到目标点/卡口标记（放在 workspace.Objectives 或含 Objective/Choke 命名的 BasePart）的跑图秒数与直通视线
local objectives: { BasePart } = {}
for _, inst in ipairs(workspace:GetDescendants()) do
	if inst:IsA("BasePart") and (inst.Name:match("Objective") or inst.Name:match("Choke") or inst.Name:match("CapturePoint")) then
		table.insert(objectives, inst)
	end
end

local rp = RaycastParams.new()
rp.FilterType = Enum.RaycastFilterType.Exclude
rp.FilterDescendantsInstances = objectives
for _, obj in ipairs(objectives) do
	local times = {}
	for tName, center in pairs(teamCenters) do
		local dist = (obj.Position - center).Magnitude
		table.insert(times, string.format("%s=%.1fs(%.0fst)", tName, dist / walkSpeed, dist))
		local origin = center + Vector3.new(0, 4.5, 0)
		local dir = (obj.Position + Vector3.new(0, 4.5, 0)) - origin
		if workspace:Raycast(origin, dir, rp) == nil then
			warn(("[PvPAudit] Direct unobstructed sightline from Team '%s' spawn center to '%s'!"):format(tName, obj.Name))
		end
	end
	print(("[PvPAudit] %s arrival estimate -> %s"):format(obj.Name, table.concat(times, " | ")))
end
print(("[PvPAudit] Audit done | NeutralSpawns=%d | ObjectivesChecked=%d"):format(neutralSpawns, #objectives))
```

## 5. 专属实机验收红线（QA & Studio Verification）

1. **到达时间与对称公平达标**：实机跑图或脚本校验显示，对称 PvP 地图双方抵达核心交火/占点时间差 `≤ 0.5 s`；非对称攻防地图防守方早到 `2–5 s` 且无进攻方开局无阻冲点漏洞。
2. **零出生点直通架死与叠罗汉**：每个阵营拥有 `≥ 4` 个间距 `≥ 6 studs` 的有效出生点、`≥ 2` 个不同方向出口与出门掩体；从任一敌方常规架枪位均无法直视出生点刷新面。
3. **视线暴露与绕后防霸权红线**：抽检全部主卡口、高台与目标点，单点同时暴露的敌方主视线 `≤ 3` 条，且任何高价值点位至少存在 `≥ 3` 个可进攻/绕后入口（或明确的道具破点集结区）。
4. **波次/尸潮零无预警死胡同与寻路通畅**：波次防守/尸潮地图在最大波次敌群密度下，玩家沿外圈与区块微回环风筝撤退 **0 卡死**；全部刷怪口到防守目标的 `Waypoints`/寻路通道连续无断链，且刷怪不贴脸闪现。
5. **阵营与模式状态一致性**：Playtest 中验证两队玩家（或模拟机器人）均准确落入各自 `TeamColor` 出生点、无误触换队、占点/推进/波次倒计时与地标清晰可读。

## 6. 人类开发者教学与实战来源

- **The Level Design Book (Robert Yang et al.) — *Map balance***：https://book.leveldesignbook.com/process/combat/balance
  - 蒸馏要点：感知公平优先于纸面数学对称、效用/成本/信息三角、双侧与辐射对称、每图 3–4 个卡口且单点不可全覆、PvP 掩体偏少 vs PvE 掩体偏多、直角盲角与圆角视线差异。
- **The Level Design Book (Robert Yang et al.) — *Circulation***：https://book.leveldesignbook.com/process/layout/flow/circulation
  - 蒸馏要点：正式动线（Formal Circulation）与叙事动线区分、单线推车图（*TF2* Badwater Basin）与三线竞技图（*LoL* Summoner's Rift / *CS:GO* Dust2）拓扑、路线非对称化与转点（Rotating）博弈。
- **World of Level Design (AlexG) — *6 Principles of Choke Point Level Design for Multiplayer Maps as Seen in CS:GO***：https://www.worldofleveldesign.com/categories/csgo-tutorials/csgo-principles-choke-point-level-design.php
  - 蒸馏要点：卡口必须置于进攻方抵达目标之前、持刀全速跑图秒表测时法、单卡口 1–2 入口且落入防守同视野、交战距离多样性与动态卡口原则。
- **World of Level Design (AlexG) — *How to Design Multiplayer Gameplay Map Layouts (Complete In-Depth Guide)***：https://www.worldofleveldesign.com/categories/csgo-tutorials/csgo-how-to-design-gameplay-map-layouts.php
  - 蒸馏要点：2–3 条主线封顶、先定攻守出生点与目标点再插卡口、连接路置于卡口之前且绝不横穿卡口正中的完整工作流。
- **Counter-Strike Level Design Community Guide — *The dos and don'ts of Counter-Strike level design***：https://steamcommunity.com/sharedfiles/filedetails/?id=1110438811
  - 蒸馏要点：5v5 三个交火前线（Battlefronts）甜点、卡口前开顶集结区（Staging Areas）用于投掷道具、目标点约 3 入口的数量与强度权衡。
- **Félix-Antoine Gosselin (Level Designer) — *Unreal - Watchtower (Call of Duty Domination 3-Lane Breakdown)***：https://felixantoinegosselin.com/portfolio/watchtower
  - 蒸馏要点：单点最大同时暴露视线 ≤ 3 条、建筑与目标点 ≥ 3 入口防霸权位蹲点、多出口出生点出门即见地标与三线差异化交战距离实战拆解。
- **Christopher Totten (Game Developer) — *Architectural enemies and making the player blame themselves: the level design of Dead Man's Trail***：https://www.gamedeveloper.com/design/architectural-enemies-and-making-the-player-blame-themselves-the-level-design-of-dead-man-s-trail
  - 蒸馏要点：尸潮/波次地图中“建筑化敌人”将开阔区压缩为通道、风筝回环（Loop）与嵌套回环（Nested Loop）、4 向交叉口对峙枢纽及前景/庇护空间原则。
- **Lars Doucet (Game Developer) — *Optimizing Tower Defense for FOCUS and THINKING - Defender's Quest***：https://www.gamedeveloper.com/design/optimizing-tower-defense-for-focus-and-thinking---defender-s-quest
  - 蒸馏要点：波次/塔防地图的一屏聚焦可读性（No Scrolling / Glanceable State）、静态路径与造迷宫（Mazing）的认知权衡、规避无视路径/全免疫飞行怪设计死结。
- **Valve Developer Community — *Team Fortress 2 Level Design: King of the Hill***：https://developer.valvesoftware.com/wiki/Team_Fortress_2/Docs/Level_Design/King_of_the_Hill
  - 蒸馏要点：KOTH 单点双计时器冻结机制与按占点归属动态调整复活波次时间（`RespawnWaveTime`）以防滚雪球。
- **Roblox Creator Hub Documentation — *SpawnLocation***：https://create.roblox.com/docs/reference/engine/classes/SpawnLocation
  - 蒸馏要点：`Neutral`、`TeamColor`、`Enabled`、`AllowTeamChangeOnTouch` 的精确重生规则、手动建 `Teams` 规范及多玩家同时复活重叠风险。
