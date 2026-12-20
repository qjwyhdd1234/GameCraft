# Skill: 敌人 AI 状态机、行为树、感知与寻路协同（Enemy AI, Attack Tokens & Pathfinding）

> **适用场景**：开发普通小怪、精英怪、多人围攻 AI、Boss 阶段机制、巡逻/追击/脱战回位逻辑，以及基于 Roblox `PathfindingService` 的动态寻路与 `PathfindingModifier`/`PathfindingLink` 协作时使用。

## 1. 全流程步骤（Full Workflow）

1. **选型决策架构（FSM / HFSM / BT / Utility AI）**：
   - 极简小怪（`≤ 4` 个状态，如巡逻→追击→攻击→回位）用轻量 **FSM**；多行为组合（超过 6 个行为）改用 **Behavior Tree（行为树）**（`SUCCESS`/`FAILURE`/`RUNNING` 三态，用 `Selector`/`Sequence` 线性扩展，避免 FSM 边数 $n(n-1)$ 爆炸）。
   - 复杂战术选择（出哪招、打哪个目标、何时拉扯）采用 **生产混合架构（BT + Utility AI）**：BT 控阶段与生命周期，叶子节点用归一化 `0..1` **效用评分（Utility Evaluator）** + **滞后偏置（Hysteresis）** 防平局抖动，数据统一经每单位独立的 **Blackboard（黑板）** 读写。
2. **接入“攻击令牌 + 交战槽位”防群殴导演（Attack Tokens & Engagement Slots）**：
   - 按目标和攻击类型建令牌池：`Pools[Target][Category]`，默认预算 **`Melee = 1`、`Ranged = 2`、`Heavy = 1`**（随难度用单一侵略系数缩放）。
   - **两条硬不变量**：① **先抢令牌再进攻击状态**（切忌前摇半途抢令牌）；② **未抢到令牌的敌人不是原地发呆**，而是侧移绕圈、找掩体或退到外圈警戒环持续施压。
   - **防泄漏回收**：攻击完成、打断/硬直、死亡、丢目标/脱战及定时巡检扫除时**必须归还令牌**。
3. **设计单形状清晰的预警前摇（Telegraph Shape Language）**：每次敌方攻击只绑定**一种主危险形状**（直线/扇形/圆环/延迟爆点/移动轨迹），预警高潮与判定触发严格绑在同一事件标记（KeyframeMarker），且通过**静音公平性测试**（关声音也能靠画面躲开）。
4. **实现“直视直走 + 遮挡寻路 + 节流重算”混合移动循环**：
   - 确认 `humanoid.FloorMaterial ~= Enum.Material.Air` 后才调用 `ComputeAsync()`；若 `Raycast` 无遮挡直视目标，直接 `MoveTo()` 省去寻路开销；遇障碍再调 `PathfindingService`。
   - 每 **`0.5–1.0 s`** 节流重算路径；监听 `path.Blocked` 时**必须校验 `blockedWaypointIndex >= nextWaypointIndex`**，严禁为“已经走过背后的障碍”频繁重算。
5. **集中式管理与脱战回位**：用 `CollectionService` 标签 + 单一服务端控制器 `ModuleScript` 批量管理全部怪物（禁止每只怪里塞一份脚本）；明确警戒半径（Aggro）、最大追击/栓绳距离（Leash）与脱战自动回血归位逻辑。

## 2. 常青品质与审美标准（S4/S5-Ready）

- **公平压迫感高于堆怪数值**：玩家被围攻时，屏幕里只有 1 个近战主动出刀（+ 外圈敌人伺机走位压迫），配合清晰前摇，玩家能靠观察和操作以一敌多，绝不出现“背身秒死无解围殴”。
- **环境地形为 AI 服务**：危险区（岩浆、尖刺、毒池）用 `PathfindingModifier` 配高代价（如 `20–1000` 或 `math.huge`）引导 AI 绕路，门洞/断桥/传送点用 `PathfindingLink` 打通拓扑。
- **不卡死、不无限追、不鬼畜**：寻路失败有退避重试与超时脱困，离开领地超距立即脱战回位。

## 3. 量化参数与反模式（Quantitative Specs & Anti-Patterns）

| 参数 / 维度 | 推荐值 / 公式 / 硬上限 | 说明与出处要点 |
| :--- | :--- | :--- |
| FSM 最坏转移边数 vs BT 扁平 Selector | FSM **`n×(n−1)`**（8 状态=56 边）vs BT **`n` 边**（9 节点） | 超过 6 个行为优先 BT/混合架构 |
| 默认攻击令牌池（每玩家目标） | **`Melee: 1` · `Ranged: 2` · `Heavy: 1`** | 解决群殴乱撞与屏外偷袭 |
| 人类单刺激反应底线 | **`215–265 ms`**（约 `16 帧 @ 60fps`） | 任何可闪避攻击最低前摇底线 `≥ 16–20 帧` |
| 轻惩罚攻击前摇预警（Telegraph） | **`450 – 650 ms`** | 普攻/小怪轻击 |
| 中惩罚攻击前摇预警 | **`650 – 900 ms`** | 精英怪重击/范围技 |
| 高惩罚攻击前摇预警 | **`≥ 900 ms`** | Boss 必杀/秒杀技 |
| Roblox `AgentRadius` / `AgentHeight` 默认 | `2` studs / `5` studs（整数） | 大体型怪物必须按实际碰撞尺寸上调 |
| Roblox `AgentCanJump` / `AgentCanClimb` 默认 | `true` / `false` | 可爬 `TrussPart` 标签为 `"Climb"` |
| Roblox `WaypointSpacing` 默认 | `4` studs（`math.huge` = 仅拐点） | 长直道可适当放宽降低点数量 |
| Roblox 寻路引擎硬上限 | 直线距离 **`≤ 3,000 studs`** · 节点预算 **`20,000`** · Y 范围 **`±65,536`** | 超限直接失败 |
| Roblox 典型重算间隔 | **`0.5 – 1.0 s`** + 节流 `Blocked` | 严禁每帧 `ComputeAsync()` |

**反模式（Anti-Patterns）**：
- **攻击令牌泄漏导致全场敌人哑火**：敌人被打断、死亡或目标切换时忘记释放令牌，令牌池归零后无任何报错但全场怪物再也不攻击。
- **寻路风暴（Compute Storm）**：每个 NPC 每帧调 `ComputeAsync()`、漏做 `pcall` 或 `path.Status` 检查、或 `path.Blocked` 不判断 `blockedWaypointIndex >= nextWaypointIndex`，瞬间打满 CPU 触发 20,000 节点预算超限。
- **Utility 评分未归一化 & 缺失滞后偏置**：混用 `0..100` 与 `0..1` 曲线导致单一因子垄断；没有 Hysteresis 导致 AI 在两个动作间高频来回抽搐。
- **多只怪物重合排成“贪吃蛇（Conga Line）”**：有令牌但没有外圈交战槽位角度分配，导致全部近战 AI 寻路到玩家同一坐标重叠穿模。
- **每只怪物内克隆独立脚本**：上百只怪时极难维护和热更，务必改用 `CollectionService` + 单一 `ModuleScript` 集中驱动。

## 4. 当前阶段（S1–S3）避坑要点

- **悬空时调 `ComputeAsync` 直接报错/寻路异常**：起跳或被击飞在空中时必先等 `FloorMaterial ~= Enum.Material.Air` 再请求寻路。
- **`StreamingEnabled` 下客户端寻路失效**：目的地非持久化且尚未流式加载时寻路必败；AI 寻路应一律放服务端运行。
- **BT 冷却被 `Reset()` 清空**：高频切换分支时不要在退出节点时重置冷却，应记录**绝对就绪时间戳（`nextReadyTime = os.clock() + cd`）**。
- **`PathfindingModifier` 记得 `Anchored = true` 且 `CanCollide = false`**：用于标注水/岩浆/危险区代价，或设 `PassThrough = true` 让怪物能规划穿过未上锁的门。

**黄金 Luau 实操片段（Roblox 节流安全寻路 + 防泄漏攻击令牌池骨架）**：
```luau
-- 1) 防泄漏 Attack Token 池（按目标与类别分池，死亡/打断/脱战统一 Release）
local AttackTokens = {}
AttackTokens.__index = AttackTokens

function AttackTokens.new()
	return setmetatable({ pools = {} }, AttackTokens)
end

function AttackTokens:claim(target: Model, category: string, owner: Model, maxCount: number): boolean
	local tPool = self.pools[target]
	if not tPool then tPool = {}; self.pools[target] = tPool end
	local cat = tPool[category]
	if not cat then cat = {}; tPool[category] = cat end
	if cat[owner] then return true end
	local count = 0
	for m in pairs(cat) do
		if m.Parent then count += 1 else cat[m] = nil end -- 自动清理已销毁实体防泄漏
	end
	if count >= maxCount then return false end
	cat[owner] = true
	return true
end

function AttackTokens:release(target: Model?, category: string?, owner: Model)
	if not target or not self.pools[target] then return end
	if category and self.pools[target][category] then
		self.pools[target][category][owner] = nil
	else
		for _, cat in pairs(self.pools[target]) do cat[owner] = nil end
	end
end

-- 2) 节流 + pcall + Blocked 索引守卫的 Roblox 寻路封装
local PathfindingService = game:GetService("PathfindingService")
local function computeSafePath(root: BasePart, humanoid: Humanoid, dest: Vector3, agentParams: { [string]: any }?)
	if humanoid.FloorMaterial == Enum.Material.Air then return nil end
	local path = PathfindingService:CreatePath(agentParams or {
		AgentRadius = 2,
		AgentHeight = 5,
		AgentCanJump = true,
		WaypointSpacing = 4,
		Costs = { Water = 20, DangerZone = math.huge },
	})
	local ok, err = pcall(function()
		path:ComputeAsync(root.Position, dest)
	end)
	if not ok or path.Status ~= Enum.PathStatus.Success then
		warn("[AIPath] ComputeAsync failed:", err or path.Status)
		return nil
	end
	return path
end
```

## 5. 专属实机验收红线（QA & Studio Verification）

1. **围攻令牌生效且零泄漏**：同屏 5+ 只近战怪围攻玩家时，同时挥刀攻击数 `≤ 配置令牌上限`（默认 `1`），其余怪主动侧移绕圈；连续击杀/打断/脱战 20 轮后，令牌池计数仍可正常归零复用，无“全场哑火”。
2. **前摇公平性与静音可读**：所有中/高惩罚攻击前摇时长达标（`≥ 650 ms` / `≥ 900 ms`），危险形状唯一且关声音仅凭视觉即可稳定规避。
3. **寻路零风暴与受阻恢复**：10+ 怪物同场追击时服务端帧耗时平稳（无每帧 `ComputeAsync` 尖峰）；动态封堵路径后 `path.Blocked` 正确触发绕路或超时脱困，不发生原地鬼畜摩擦。
4. **脱战回位与资源清理**：引怪超过最大追击距（Leash）后准确放弃追击并回位；销毁怪物或玩家离场时断开所有连接并清理黑板/令牌引用，无内存泄漏。

## 6. 人类开发者教学与实战来源

- **Roblox Creator Hub Documentation — *Character Pathfinding***：https://create.roblox.com/docs/characters/pathfinding
  - 蒸馏要点：`CreatePath` 默认参数、`Costs` 代价表、`Blocked` 守卫、流式加载限制与 3,000 studs / 20,000 节点 / ±65,536 Y 硬上限。
- **Roblox Creator Hub Documentation — *PathfindingService***：https://create.roblox.com/docs/reference/engine/classes/PathfindingService
  - 蒸馏要点：`PathfindingService` 官方 API 与标准调用示例。
- **Roblox Creator Hub Documentation — *PathfindingService:CreatePath***：https://create.roblox.com/docs/reference/engine/classes/PathfindingService/CreatePath
  - 蒸馏要点：`agentParameters` 参数表规范。
- **Roblox Creator Hub Documentation — *PathfindingModifier***：https://create.roblox.com/docs/reference/engine/classes/PathfindingModifier
  - 蒸馏要点：`.Label` 与 `.PassThrough` 区域通行代价修饰。
- **Roblox Creator Hub Documentation — *PathfindingLink***：https://create.roblox.com/docs/reference/engine/classes/PathfindingLink
  - 蒸馏要点：跨断层导航链接 `.Attachment0/.Attachment1/.IsBidirectional/.Label`。
- **Roblox DevForum — *Full Release: Introducing Pathfinding Links for NPCs***：https://devforum.roblox.com/t/full-release-introducing-the-pathfinding-links-for-npcs/1771534
  - 蒸馏要点：`Enum.PathWaypointAction.Custom` 与寻路网格投影调试说明。
- **StraySpark Studio — *Attack Token System for Fair Group Combat***：https://www.strayspark.studio/blog/attack-token-system-ue5-group-combat-that-feels-fair
  - 蒸馏要点：`Pools[Target][Category]`（`Melee=1, Ranged=2, Heavy=1`）、交战槽位、先抢后攻与防泄漏回收。
- **Mighty Professional Gaming — *Behavior Trees from Scratch***：https://mightyprofessionalgaming.com/tutorials/behavior-trees-from-scratch.html
  - 蒸馏要点：FSM $n(n-1)$ 复杂度爆炸对比 BT 线性扩展与三态/组合节点语义。
- **GamineAI — *Enemy Telegraph Shape Language & Audit***：https://gamineai.com/blog/enemy-telegraph-shape-language-top-down-boss-fights-fast-visual-consistency-audit-2026
  - 蒸馏要点：五种危险形状约定与轻/中/高惩罚预警时长阶梯（450–650 / 650–900 / ≥900 ms）。
- **SkillsDirectory — *AI Behavior Trees & Utility AI***：https://www.skillsdirectory.com/skills/huytran1120-ai-behavior-trees-utility-ai
  - 蒸馏要点：BT+Utility 混合架构、归一化 `0..1` 响应曲线、滞后偏置与冷却重置坑。
- **Vi3W — *Roblox NPC Pathfinding Guide***：https://vi3w.in/guides/roblox-npc-pathfinding
  - 蒸馏要点：直视直走 + 遮挡寻路 + `0.5–1.0 s` 节流重算实战循环。
