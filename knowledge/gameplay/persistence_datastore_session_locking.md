# Skill: 存档系统、DataStore 会话锁、事务与热更新容错（DataStore Persistence, Session Locking & Migration）

> **适用场景**：开发玩家存档（金币/背包/等级/保底进度/设置）、跨服防复制物品会话锁（Session Locking）、DataStore 限流重试与 `BindToClose` 优雅关服、数据结构版本迁移，以及临时跨服状态与 `MemoryStoreService` 配合时使用。

## 1. 全流程步骤（Full Workflow）

1. **一律用 `UpdateAsync` 取代 `SetAsync` 处理核心存档**：`SetAsync` 盲覆盖极易引发跨服竞态丢档；`UpdateAsync(key, transformFn)` 原子读取最新数据与 `DataStoreKeyInfo`，遇并发冲突自动重试回调。**回调内严禁挂起（不可 `task.wait`）**，且必须原样返回 `GetUserIds()` 与 `GetMetadata()` 防止清空关联元数据。
2. **引入会话锁（Session Locking）阻断跨服刷物品**：玩家快速重登或跨服传送时，若旧服尚未保存完新服就读档，会出现“交易后仍保留物品”的复制漏洞。生产项目优先采用 **ProfileStore**（ProfileService 官方继任者）：通过 `StartSessionAsync(key, { Cancel = ... })` 加锁并结合 **`MessagingService`** 秒级通知旧服让锁，默认自动保存间隔得以拉长 **10×**（从 30 s 放宽至 **300 s**）同时冲突解锁更快。
3. **内置 `SchemaVersion` 与增量迁移链**：在存档内显式维护 `SchemaVersion` 与迁移函数链（`v1 → v2 → v3`）。`profile:Reconcile()` **仅补全缺失键，不会删除或重命名废弃键**，结构调整必须手写迁移函数。若从旧自定义 DataStore 迁往 ProfileStore，**必须启用全新 DataStore 名称**（勿直连旧裸键），并行写镜像备份以保障回滚不丢新进度，并同步更新 GDPR 删除逻辑清理双库。
4. **并发 `BindToClose` 优雅关服 + `pcall` 指数退避重试**：`game:BindToClose()` 仅提供 **30 秒** 并行关服窗口；务必使用线程计数并发保存所有在线玩家（严禁逐个串行保存撞超时），并通过 `RunService:IsStudio()` 区分本地调试（防关测试卡死）。全部 DataStore 请求必须包 `pcall` + 有限次指数退避重试。
5. **合理分流热数据与冷数据**：高频变动的临时跨服状态（匹配队列、实时拍卖、全球快榜、临时锁）放 **`MemoryStoreService`**；玩家永久资产放 `DataStoreService`（新项目推荐用 Key 前缀而非旧式 Scope），读取需确认刚写入状态时设 `DataStoreGetOptions.UseCache = false` 绕过 **4 秒**本地读缓存。

## 2. 常青品质与审美标准（S4/S5-Ready）

- **零丢档、零复制、零静默覆盖**：经济与背包存档以“宁可拒绝进服提示重试，也绝不拿空数据覆盖老玩家存档”为第一铁律。
- **限流友好且可观测**：不把 DataStore 当内存数据库每秒乱写；自动保存周期合理（ProfileStore 推荐 `300 s`），重要交易/氪金节点主动触发安全落盘。
- **向前兼容与可回滚**：所有表结构变更均附版本号与迁移单元测试，旧玩家无痛升级。

## 3. 量化参数与反模式（Quantitative Specs & Anti-Patterns）

| 限制 / 指标 | Roblox 官方精确值 / 标准 | 说明 |
| :--- | :--- | :--- |
| DataStore 名 / Key 名 / Scope 最大长度 | 各 **`50` 字符** | 超限直接报错 |
| 单 Key 序列化 JSON 上限 | **`4,194,304` 字符（4 MB）** | 经 `HttpService:JSONEncode()` 计量 |
| JSON 最大嵌套深度 | **`400` 层** | 超限报 `InvalidJson` |
| Metadata 上限 | 键 `50` / 值 `250` / 总计 **`300` 字符** | 超限写入失败 |
| 单 Key 吞吐上限（60 s 滚动窗） | 读 **`25 MB/min`** · 写 **`4 MB/min`** | 每次请求按 **1 KB 向上取整**计费 |
| 体验总最新数据存储上限 | **`500 MB + 1 MB × 累计用户数`** | 系统自动压缩（勿手动预压缩） |
| 本地 `GetAsync` 缓存时长 | **`4 秒`** | 写入重置计时；需强一致读时设 `UseCache = false` |
| 自动历史快照粒度 | 每 **UTC 小时**首笔写入 | 同小时后续写入覆盖该小时快照 |
| `game:BindToClose` 最大宽限时长 | **`30 秒`**（全回调并行） | 必须并发存盘防超限强杀 |
| ProfileStore 默认自动保存周期 | **`300 秒`**（vs ProfileService `30 s`） | 依靠 `MessagingService` 抢锁解锁 |
| 限流队列容量 | 每队列 **`30` 请求** | 超过直接抛错丢弃请求 |

**反模式（Anti-Patterns）**：
- **用 `SetAsync` 存玩家经济/背包**：并发写或重登竞态直接吞掉玩家刚充值的道具或进度。
- **漏写 `game:BindToClose` 或串行循环保存**：服务器重启/维护关服时最后几十秒进度全丢，或满员服串行保存超过 30 秒被腰斩。
- **在 `UpdateAsync` 回调里 `task.wait()` 或忘传 `UserIds/Metadata`**：直接抛错导致事务失败或悄无声息清空 GDPR 关联 `UserIds`。
- **把 DataStore 加载失败当“新玩家空档”直接开玩并覆盖**：Roblox 服务短暂抖动时会瞬间抹杀老玩家全部存档。
- **往存档塞非法 UTF-8 / `NaN` / `Instance` / 函数**：JSON 序列化报错触发静默回档。

## 4. 当前阶段（S1–S3）避坑要点

- **新老玩家区分红线**：只有 `GetAsync`/`UpdateAsync` **成功返回 `nil`** 才算新玩家初始化默认档；**`pcall` 返回 `false`（网络/限流失败）绝不能发默认空档覆写！**
- **Studio 测试隔离**：通过 `RunService:IsStudio()` 使用带 `_Studio` 后缀的测试库或内存 Mock Store，避免本地调试污染线上玩家数据。
- **勿滥用 Legacy Scopes**：新项目统一用 Key 前缀（如 `"player_123456"`）代替旧式 Scope，便于检索与维护。

**黄金 Luau 实操片段（Roblox `UpdateAsync` 原子重试 + 并发 `BindToClose` 安全关服骨架）**：
```luau
local DataStoreService = game:GetService("DataStoreService")
local Players = game:GetService("Players")
local RunService = game:GetService("RunService")

local storeName = if RunService:IsStudio() then "PlayerData_v1_Studio" else "PlayerData_v1"
local playerStore = DataStoreService:GetDataStore(storeName)

local function updateWithBackoff(key: string, transform: (old: any) -> any, maxRetries: number?): (boolean, any)
	local retries = maxRetries or 4
	local delaySec = 0.5
	for attempt = 1, retries do
		local ok, result = pcall(function()
			return playerStore:UpdateAsync(key, function(oldData, keyInfo)
				local newData = transform(oldData)
				if newData == nil then return nil end -- 取消写入
				local userIds = if keyInfo then keyInfo:GetUserIds() else {}
				local meta = if keyInfo then keyInfo:GetMetadata() else {}
				return newData, userIds, meta
			end)
		end)
		if ok then return true, result end
		warn(("[DataStore] Attempt %d/%d failed for %s: %s"):format(attempt, retries, key, tostring(result)))
		if attempt < retries then
			task.wait(delaySec)
			delaySec *= 2 -- 指数退避
		end
	end
	return false, nil
end

-- 并发保存所有在线玩家，严控在 BindToClose 30s 窗口内完成
local function bindShutdownSave(savePlayerFn: (player: Player) -> ())
	game:BindToClose(function()
		if RunService:IsStudio() then return end
		local list = Players:GetPlayers()
		local remaining = #list
		if remaining == 0 then return end
		local mainThread = coroutine.running()
		for _, player in ipairs(list) do
			task.spawn(function()
				pcall(savePlayerFn, player)
				remaining -= 1
				if remaining == 0 then
					task.spawn(mainThread)
				end
			end)
		end
		coroutine.yield()
	end)
end
```

## 5. 专属实机验收红线（QA & Studio Verification）

1. **原子更新与元数据保留**：全项目无盲用 `SetAsync` 覆写核心玩家资产；所有 `UpdateAsync` 回调无 `yield` 且原样保留 `UserIds` 与 `Metadata`。
2. **故障安全不覆写空档**：模拟 DataStore `pcall` 报错时，不会以默认空档覆盖旧数据（会指数退避重试或安全踢出提示稍后重进）。
3. **跨服会话锁与关服并发验证**：`PlayerRemoving` 与 `BindToClose` 双重挂接保存；满员并发保存不卡死超出 30 s；版本迁移（`SchemaVersion`）与 `Reconcile` 测试通过。
4. **非法数据隔离干净**：无 `NaN`/`±Inf`/非法 UTF-8/`Instance` 流入待保存表，序列化后远小于 `4 MB`。

## 6. 人类开发者教学与实战来源

- **Roblox Creator Hub Documentation — *GlobalDataStore:UpdateAsync***：https://create.roblox.com/docs/reference/engine/classes/GlobalDataStore/UpdateAsync
  - 蒸馏要点：原子读写冲突自动重试机制、禁止 `yield` 与原样返回 `UserIds`/`Metadata` 要求。
- **ProfileStore Official Documentation (loleris)**：https://madstudioroblox.github.io/ProfileStore/
  - 蒸馏要点：`StartSessionAsync` 会话锁、`MessagingService` 秒级解锁、300 s 默认自动保存周期、指数退避与 `MessageAsync`。
- **ProfileService API Documentation (loleris)**：https://madstudioroblox.github.io/ProfileService/api/
  - 蒸馏要点：经典会话锁模型与被 ProfileStore `MessageAsync` 取代的 `GlobalUpdates` 演变。
- **Simplified Media — *Migrating to ProfileStore Guide***：https://simplified.media/guides/profilestore-migration
  - 蒸馏要点：新建 DataStore 名称零停机迁移、镜像双写回滚策略与 GDPR 双库清理。
- **Roblox Creator Hub Documentation — *DataModel:BindToClose***：https://create.roblox.com/docs/reference/engine/classes/DataModel/BindToClose
  - 蒸馏要点：30 秒并行关服保存窗口、`Enum.CloseReason` 与 `RunService:IsStudio()` 处理。
- **Roblox Creator Hub Documentation — *Versioning, Listing, and Caching***：https://create.roblox.com/docs/cloud-services/data-stores/versioning-listing-and-caching
  - 蒸馏要点：4 秒读缓存、`UseCache = false`、UTC 每小时首写快照与 Key 前缀推荐。
- **Roblox Creator Hub Documentation — *DataStore Error Codes and Limits***：https://create.roblox.com/docs/cloud-services/data-stores/error-codes-and-limits
  - 蒸馏要点：50 字符键名、4 MB JSON、400 层嵌套、25 MB/4 MB 分钟吞吐与 30 请求队列硬限制。
- **Roblox Creator Hub Documentation — *DataStoreOptions***：https://create.roblox.com/docs/reference/engine/classes/DataStoreOptions
  - 蒸馏要点：`AllScopes` 配置与旧式 Scope 兼容性说明。
- **Roblox Creator Hub Documentation — *Memory Stores (`MemoryStoreService`)***：https://create.roblox.com/docs/cloud-services/memory-stores
  - 蒸馏要点：高频临时跨服状态（匹配/拍卖/快榜）与 DataStore 职责分流。
