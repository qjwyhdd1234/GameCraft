# Skill: 多人联机同步、服务端权威与防外挂校验（Multiplayer Networking, Server Authority & Anti-Cheat）

> **适用场景**：开发任何联机交互、`RemoteEvent` / `RemoteFunction` / `UnreliableRemoteEvent` 通信、载具/物理网络归属权（Network Ownership）、客户端预测回滚与防外挂安全校验时使用。

## 1. 全流程步骤（Full Workflow）

1. **确立“永不信任客户端”边界（Server Authority）**：外挂可反编译任意下发至客户端的 `LocalScript`/`ModuleScript`、篡改本地 `DataModel`、接管自身角色及附近未锚定件物理权，并高频伪造任意 Remote 参数（唯首参 `Player` 由服务端注入不可伪造）。客户端只上报**操作意图**，所有核心数据与校验脚本只放 `ServerScriptService` / `ServerStorage`。
2. **给每个 Remote 入口建立 5 层纵深防线**：
   - ① **频控限流（Rate Limit / Cooldown）**：按玩家记录上次调用时间戳（`os.clock()`）。
   - ② **严格类型与有限性检查**：`typeof(x) == "number"` 且 **`math.isfinite(x)`**（阻断 `NaN` 与 `±math.huge`）；`Vector3` 逐分量防 `NaN`；整数与白名单校验。
   - ③ **字符串 UTF-8 与表深度/长度封顶**：`#s <= maxLen` 且 **`utf8.len(s) ~= nil`**，防非法字节毁坏 DataStore。
   - ④ **上下文与权限校验**：检查存活状态、是否持有/装备该道具、与交互目标真实距离、服务端权威价格。
   - ⑤ **安全返回**：`RemoteFunction.OnServerInvoke` 非法请求立即返回 `false/nil`，不抛未捕获异常。
3. **区分 `RemoteEvent` 与 `UnreliableRemoteEvent` 并严禁滥用 `InvokeClient`**：状态关键事件（交易、伤害、背包）必走有序可靠的 `RemoteEvent`；高频可丢弃表现同步（粒子/准星/位置插值）可选 `UnreliableRemoteEvent`（载荷严格 **`≤ 1,000 bytes`**）。服务端**禁止**无保护调用 `RemoteFunction:InvokeClient()`。
4. **收管关键物理体网络归属权（Network Ownership）**：玩法关键的未锚定件（掉落宝物、关键弹体、机关块）调用 **`BasePart:SetNetworkOwner(nil)`** 强制归属服务端防穿墙/飞天/伪造 `.Touched`；载具座椅在有人驾驶时移交 `SetNetworkOwner(driver)`，无人时恢复 `SetNetworkOwnershipAuto()`。
5. **配置预测/插值/延迟补偿与弱网实测**：高响应操作采用客户端预测 + 序列号对账回放（Server Reconciliation）；远端实体采用快照插值（Entity Interpolation，约 `100 ms` 延迟缓冲，公式 `max(cl_interp, cl_interp_ratio / cl_updaterate)`）；射击/近战按需在服务端保留历史缓冲做回溯检验；在 Studio 开启 **`50–150 ms` 入站/出站延迟模拟**完成联机实测。

## 2. 常青品质与审美标准（S4/S5-Ready）

- **单点权威真源（Single Source of Truth）**：扣血、扣钱、掉落、冷却与状态机流转永远由服务端结算；客户端只做视觉预判与平滑纠偏。
- **防御不牺牲正常玩家手感**：合理的客户端预测与 `100 ms` 级快照插值让正常高延迟玩家体验流畅，同时用严苛的服务端频控和物理合理性校验挡住外挂。
- **协议精简低带宽**：同步高频状态只传差量与紧凑载荷，大地图（超过 `~100 m / 357 studs`）配合 `Workspace.StreamingEnabled` 降低客户端内存与流量。

## 3. 量化参数与反模式（Quantitative Specs & Anti-Patterns）

| 参数 / 机制 | 官方硬限制 / 行业参考值 | 说明 |
| :--- | :--- | :--- |
| `RemoteEvent` 客户端→服务端限流 | 约 **`500 次/秒/客户端`**（全局共享） | 超限事件会排队延迟（有序不丢） |
| `UnreliableRemoteEvent` 限流 | 约 **`500 次/秒/客户端`**（全局共享） | 超限**直接丢弃** |
| `UnreliableRemoteEvent` 单包上限 | **`1,000 bytes`** | 超限静默丢弃（Studio 输出警告） |
| Studio 网络延迟模拟建议 | 入站/出站至少 **`50 – 150 ms`** | 避免本地 0 ms 掩盖同步 Bug |
| 实体插值缓冲参考（Gambetta） | **`100 ms`**（`10 Hz` 服务端步进示例） | 远端实体在“过去 ~100 ms”平滑插值 |
| Valve Source 延迟补偿历史窗 | **`1 秒`** 玩家位置快照 | `ServerTime - Latency - ViewInterp` |
| 大地图 `StreamingEnabled` 建议阈值 | 可视跨度 **`> 100 m`（`~357 studs`）** | 降低客户端首屏加载与同步压力 |
| Studio 网络归属权调试边框色 | 绿=本机客户端 · 红=缓冲区 · 白/灰=服务端/他端 | 在 3D 视口 Visualization Options 开启 |

**反模式（Anti-Patterns）**：
- **漏防 `NaN` 与 `±Inf`**：`typeof(0/0) == "number"` 且 `NaN < 0` 与 `NaN > 1000000` 均为 `false`，直接绕过 `if x > 0 and x <= max` 校验，注入后可瞬间污染全服经济并搞崩 DataStore JSON 序列化。
- **信任客户端上报的伤害/价格/奖励/坐标**：外挂可传负数价格倒赚金币、或无视距离秒杀全图玩家。
- **信任客户端归属件的 `.Touched` 碰撞**：外挂拥有武器/弹体网络权时可隔空伪造 `Touched` 命中。
- **服务端调用 `RemoteFunction:InvokeClient()`**：官方文档明确三大致命风险——客户端报错连累服务端报错、客户端断线抛错、**恶意客户端永不返回导致服务端协程永久挂起（DoS/内存泄漏）**。
- **非法 UTF-8 字符串直通存档**：如 `"\x80"` 导致后续 DataStore 序列化失败，在交易服可能诱发回档刷物品。

## 4. 当前阶段（S1–S3）避坑要点

- **Remote 传输数据丢失特性**：函数经 Remote 传递会变成 `nil`；表的 **metatable 会被剥离**；非字符串表键会被强转成字符串；`ServerStorage` 里的实例传给客户端会变成 `nil`。
- **关键件与普通装饰分离归属**：滥用 `SetNetworkOwner(nil)` 会让普通玩家搬运物理件感到明显卡顿，仅对核心掉落/竞技球体/关键机关设为服务端所有。
- **清理断开玩家缓存**：`Players.PlayerRemoving` 时务必清除 `playerCooldowns[player]` 等状态表引用防内存泄漏。

**黄金 Luau 实操片段（Roblox 5 层防外挂 `RemoteEvent` 入口校验模板）**：
```luau
local Players = game:GetService("Players")
local COOLDOWN_SEC = 0.25
local playerCooldowns: { [Player]: number } = {}

Players.PlayerRemoving:Connect(function(player)
	playerCooldowns[player] = nil
end)

local function isFiniteVector3(v: any): boolean
	if typeof(v) ~= "Vector3" then return false end
	return math.isfinite(v.X) and math.isfinite(v.Y) and math.isfinite(v.Z)
end

remoteEvent.OnServerEvent:Connect(function(player: Player, amount: any, targetPos: any, itemId: any)
	-- 1) 频控限流
	local now = os.clock()
	if now - (playerCooldowns[player] or 0) < COOLDOWN_SEC then return end
	playerCooldowns[player] = now

	-- 2) 数值类型 + NaN/Inf + 整数范围
	if typeof(amount) ~= "number" or not math.isfinite(amount) then return end
	if math.floor(amount) ~= amount or amount < 1 or amount > 1000 then return end

	-- 3) 向量与 UTF-8 字符串校验
	if not isFiniteVector3(targetPos) then return end
	if typeof(itemId) ~= "string" or #itemId > 64 or utf8.len(itemId) == nil then return end

	-- 4) 上下文/距离/存活校验（价格与伤害永远只从服务端 Config 查表）
	local char = player.Character
	local hum = char and char:FindFirstChildOfClass("Humanoid")
	local root = char and char:FindFirstChild("HumanoidRootPart") :: BasePart?
	if not hum or hum.Health <= 0 or not root then return end
	if (root.Position - targetPos).Magnitude > 30 then return end

	-- 5) 通过全部防线后再执行服务端权威变更...
end)
```

## 5. 专属实机验收红线（QA & Studio Verification）

1. **恶意包压测零击穿**：运行 `qa_check_security`（注入 `nil`/`NaN`/`math.huge`/负数/超长非法 UTF-8 字符串/高频并发包/超距坐标），服务端 **0 报错、0 异常增减金币或伤害、0 挂起协程**。
2. **零 `InvokeClient` 风险**：全项目静态扫描确认服务端未无保护调用 `RemoteFunction:InvokeClient()`。
3. **关键物理体归属正确**：重要未锚定机关/掉落物已显式 `SetNetworkOwner(nil)`，玩家隔空篡改无法触发非法 `.Touched` 或瞬移。
4. **弱网联机验证通过**：在 Studio 模拟 `50–150 ms` 延迟双人/多人 Playtest 中交互无死锁、无严重回弹瞬移、控制台 0 Error。

## 6. 人类开发者教学与实战来源

- **Gabriel Gambetta — *Client-Side Prediction and Server Reconciliation***：https://www.gabrielgambetta.com/client-side-prediction-server-reconciliation.html
  - 蒸馏要点：序列号、客户端即时预测、待确认输入缓冲与服务端回放对账流程。
- **Gabriel Gambetta — *Entity Interpolation***：https://www.gabrielgambetta.com/entity-interpolation.html
  - 蒸馏要点：10 Hz 步进示例、航位推算局限与 100 ms 远端实体快照插值。
- **Gabriel Gambetta — *Client-Side Prediction Live Demo***：https://www.gabrielgambetta.com/client-side-prediction-live-demo.html
  - 蒸馏要点：250 ms 延迟与 3/10/60 Hz 服务端更新率对平滑度的实测对比。
- **Valve *Source Multiplayer Networking* (mirror)**：https://gist.github.com/CoolOppo/fe0586836de3fb2f90f9
  - 蒸馏要点：66 Hz tickrate、`cl_interp_ratio / cl_updaterate` 插值公式与 1 秒延迟补偿回溯窗。
- **Valve Developer Community — *NPC Lag Compensation***：https://developer.valvesoftware.com/wiki/NPC_Lag_Compensation
  - 蒸馏要点：历史位置记录与临时回溯射线判定机制。
- **Roblox Creator Hub Documentation — *Client-Server Runtime***：https://create.roblox.com/docs/projects/client-server
  - 蒸馏要点：官方双端运行时模型与 50–150 ms 延迟模拟实测规范。
- **Roblox Creator Hub Documentation — *Remote Events and Callbacks (zh-cn)***：https://create.roblox.com/docs/zh-cn/scripting/events/remote
  - 蒸馏要点：可靠排队 vs 不可靠丢弃、metatable 剥离与未复制实例 `nil` 转换坑。
- **Roblox Creator Hub Documentation — *UnreliableRemoteEvent***：https://create.roblox.com/docs/reference/engine/classes/UnreliableRemoteEvent
  - 蒸馏要点：约 500 req/s/客户端共享限流与 1,000 bytes 单包硬上限。
- **Roblox Creator Hub Documentation — *RemoteFunction:InvokeClient***：https://create.roblox.com/docs/reference/engine/classes/RemoteFunction/InvokeClient
  - 蒸馏要点：服务端调用 `InvokeClient` 的三大崩溃/永久挂起风险。
- **Roblox Creator Hub Documentation — *Network Ownership***：https://create.roblox.com/docs/physics/network-ownership
  - 蒸馏要点：分布式物理归属权、`.Touched` 伪造风险、载具移交模式与调试色框。
- **Roblox Creator Hub Documentation — *BasePart:SetNetworkOwner***：https://create.roblox.com/docs/reference/engine/classes/BasePart/SetNetworkOwner
  - 蒸馏要点：`SetNetworkOwner(nil)` 强制服务端物理所有权 API。
- **Roblox Creator Docs (GitHub) — *Security Tactics***：https://github.com/Roblox/creator-docs/blob/main/content/en-us/scripting/security/security-tactics.md
  - 蒸馏要点：“永不信任客户端”、威胁建模与权威服务端架构总则。
- **Roblox Creator Docs (GitHub) — *Client-Server Boundary Validation***：https://github.com/Roblox/creator-docs/blob/main/content/en-us/scripting/security/client-server-boundary.md
  - 蒸馏要点：`math.isfinite` 防 `NaN/Inf`、`utf8.len` 防非法字节与表深度/长度限制规范。
