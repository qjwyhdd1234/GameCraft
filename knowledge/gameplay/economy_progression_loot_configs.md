# Skill: 经济数值、掉落成长曲线、任务与可热调配置表（Economy, Progression Curves, Loot Pity & Live Configs）

> **适用场景**：设计游戏内货币与商店、经验升级曲线、加权掉落表与保底（Pity/PRD）、任务依赖图（Quest DAG），以及构建集中式只读 Config 表与 Roblox `ConfigService` 热更新调参架构时使用。

## 1. 全流程步骤（Full Workflow）

1. **搭建“产消闭环”（Faucets vs. Sinks）防通胀**：
   - 区分**主动产出**（打怪、副本、任务）与危险的**被动产出**（离线/利息，极易滚雪球）；区分**软回收**（转手/外观，不减货币总量）与**硬回收**（永久销毁：消耗品、强化烧毁、修理费、交易税）。
   - 用**比例型回收（如交易行 5%–15% 抽税、随装备价值缩放的强化/维修费）**替代固定金额回收；按不同玩家分群的**会话赚取时长（Sessions-to-Earn）**锚定物价，监控 `回收/产出比（Sink/Faucet Ratio）`。
2. **标定经验成长曲线与“每级耗时”（Time-to-Level Pacing）**：结合各阶段预期 `XP/小时` 选用线性（平滑入门）、多项式（$a \cdot L^b$，中后期稳步拉长）或指数（$a \cdot r^{L-1}$，适合长期长尾）公式，确保目标等级耗时精准可控（如 Lv1 约 5 分钟、满级约 90 分钟）。
3. **构建数据驱动加权掉落表 + 保底（PRD / Soft & Hard Pity）**：
   - 掉落表存为纯数据数组（物品/子表、权重、条件），采用**累计权重二分查找或 Alias 方法**（$O(1)$ 采样）；上线前跑 **1,000,000 次蒙特卡洛模拟**验证期望掉率与最长非酋连黑次数。
   - 对关键稀有掉落接入 **PRD 伪随机分布（`P(n) = C × n`）** 或 **软/硬保底**，保底计数**必须持久化保存在服务端存档中**，切勿因重登清零。
4. **建模任务状态依赖图（Quest DAG）**：独立任务用线性/小分支树；有前置依赖的任务网采用**有向无环图（DAG）**管理 `activate / deactivate` 边，仅在允许玩家反复重挑战的失败状态保留可控回路。
5. **集中式只读 Config 与 Roblox 热调双轨制**：
   - 单入口脚本 + `ReplicatedStorage` 共享只读 `Config` 模块（**深度递归 `table.freeze`** 防嵌套篡改），掉率/秘密数值仅放 `ServerStorage`/`ServerScriptService`。
   - 实机在线热调优先接入服务端专属 **`ConfigService`**（或项目画布 `LiveTuning` Attribute 覆写钩子），注意对局期间保持 `ConfigSnapshot` 稳定，仅在**回合结束/重生等安全边界**刷新新参数。

## 2. 常青品质与审美标准（S4/S5-Ready）

- **告别魔法数字散落**：所有伤害、价格、掉率、经验系数、任务奖励均集中在单一权威数据表中，带中文注释与合理边界区间。
- **通胀与流动性双平衡**：既避免后期“货币贬值商店买空”，也避免新手期或满级后“高消耗无产出导致交易停滞”。
- **概率诚实可验证**：PRD 必须反解对应常数 `C` 而非直接套用标称概率，确保长期平均掉率与宣传值一致。
- **实例级轻量配置**：场景道具/怪物挂载参数优先用 **Attributes + `CollectionService`** 替代旧式 `IntValue/StringValue` 对象（动态创建快 **~18×**、销毁快 **~240×**）。

## 3. 量化参数与反模式（Quantitative Specs & Anti-Patterns）

**升级曲线横向对比（`L → L+1`，起点 `a = 100 XP`）**：

| 曲线类型 | 公式 | 常见参数区间 | Lv1 | Lv5 | Lv10 | Lv20 | Lv49 | 升至 Lv50 总计 |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **线性** | `a × L` | `a = 100` | 100 | 500 | 1,000 | 2,000 | 4,900 | 122,500 |
| **多项式** | `a × L^b` | `1.5 ≤ b ≤ 2.5`（表用 `1.5`） | 100 | 1,118 | 3,162 | 8,944 | 34,300 | 689,513 |
| **指数** | `a × r^(L-1)` | `1.05 ≤ r ≤ 1.15`（表用 `1.1`） | 100 | 146 | 236 | 612 | 9,702 | 105,715 |

*(注：`r = 1.1` 时约每 7 级经验翻倍；若盲设 `r = 1.2`，Lv50 需求将暴涨至 Lv1 的 7,500 倍以上。)*

**经济、掉落与 Roblox `ConfigService` 关键限制**：

| 指标 / 参数 | 量化标准 / 硬限制 | 说明 |
| :--- | :--- | :--- |
| 交易行 / 拍卖行硬回收税率 | **`5% – 15%`** | 随经济规模自适应回收货币 |
| 健康产消比（Sink/Faucet Ratio） | `< 1.0` 为净增发预警 | 按新手/中核/高玩分群独立监控 |
| 纯随机 `25%` 掉率连黑 10 次概率 | **`5.6%`**（`0.75^10`） | 无保底时约每 18 人就有 1 人极度挫败 |
| `25%` 标称掉率的 PRD 常数 `C` | **`C ≈ 0.0847`**（第 12 次必中） | 严禁直接用 `0.25` 代入 `P(n)=C×n` |
| 掉落表自动化验证采样规模 | **`1,000,000` 次**模拟 | 核验实测掉率与最长连黑 |
| Roblox `ConfigService` 活跃配置上限 | **`1,000` 个** / 体验 | 单 String/JSON 最长 `100,000` 字符 |
| Roblox `ConfigService` 发布生效时长 | 即时约 **`15 s – 1 min`**；灰度 **`15 min`** | 单局最多 100 条定向条件、单键 20 条 |

**反模式（Anti-Patterns）**：
- **客户端可改配置或客户端掷骰掉落**：外挂可直接改掉率或刷无限宝箱；且 **`ConfigService` 仅限服务端调用**（客户端调用直接报错）。
- **只靠固定价格回收应对高通胀**：前期 100 金币的药水在后期玩家坐拥百万时毫无回收意义。
- **只调用浅层 `table.freeze(cfg)`**：`cfg.Boss.HP = 1` 依然能被静默篡改，必须递归深冻结。
- **对局中途盲刷 `UpdateAvailable`**：导致战斗中途武器伤害或 Boss 血量突变破坏公平体验。

## 4. 当前阶段（S1–S3）避坑要点

- **递归深冻结 Config 表**：所有共享 `Config` 模块 `return` 前务必跑一次递归 `deepFreeze()`。
- **独立 RNG 流与保底持久化**：不同系统（抽奖/暴击/掉落）使用各自独立的 `Random.new()` 实例，保底计数随玩家存档保存。
- **双轨热调**：开发期用 `ReplicatedStorage.LiveTuning` Attribute 方便画布滑块即时调参；上线前映射为服务端 `ConfigService` 发布，严禁客户端直接写权威配置。

**黄金 Luau 实操片段（递归深冻结 + 加权掉落采样 + PRD 保底计算器）**：
```luau
-- 1) 递归深冻结 Config 表（防嵌套表被意外篡改）
local function deepFreeze<T>(tbl: T): T
	if type(tbl) ~= "table" then return tbl end
	for _, v in pairs(tbl :: any) do
		if type(v) == "table" and not table.isfrozen(v) then
			deepFreeze(v)
		end
	end
	if not table.isfrozen(tbl :: any) then
		table.freeze(tbl :: any)
	end
	return tbl
end

-- 2) 服务端权威加权掉落 + 硬保底（pityState 须存入玩家 DataStore）
local function rollLootWithPity(
	entries: { { id: string, weight: number, isRare: boolean? } },
	rng: Random,
	pityCount: number,
	hardPity: number
): (string, number)
	if pityCount + 1 >= hardPity then
		for _, e in ipairs(entries) do
			if e.isRare then return e.id, 0 end
		end
	end
	local total = 0
	for _, e in ipairs(entries) do total += math.max(0, e.weight) end
	local pick = rng:NextNumber(0, total)
	local acc = 0
	for _, e in ipairs(entries) do
		acc += math.max(0, e.weight)
		if pick <= acc then
			return e.id, if e.isRare then 0 else pityCount + 1
		end
	end
	local last = entries[#entries]
	return last.id, if last.isRare then 0 else pityCount + 1
end
```

## 5. 专属实机验收红线（QA & Studio Verification）

1. **配置只读与无硬编码**：核心伤害/价格/掉率/经验参数均收敛于 `Config` 模块并经过递归 `deepFreeze()`；逻辑脚本中无散落魔法数字。
2. **掉率与保底闭环可复现**：离线测试 10,000–1,000,000 次采样后实测掉率误差 `≤ 0.5%`；模拟连黑达到 `hardPity` 必出稀有物品且重登不重置保底计数。
3. **产消比例与购买边界稳健**：Playtest 验证商店购买扣款准确、余额不足拒绝交易、无负数/溢价刷钱漏洞，所有权威数值仅在服务端计算与下发。
4. **热更新安全边界**：`ConfigService` 或 `LiveTuning` 更新后在下一回合/重生正确生效，不引发运行期报错或对局中途数值突变。

## 6. 人类开发者教学与实战来源

- **Medium — *Designing Game Economies: Inflation, Resource Management, and Balance***：https://medium.com/@msahinn21/designing-game-economies-inflation-resource-management-and-balance-fa1e6c894670
  - 蒸馏要点：主动/被动产出、软/硬回收、5%–15% 交易税与比例型回收防通胀原则。
- **Machinations — *Embracing the Big Picture: A Practical Guide to Systems Thinking***：https://machinations.io/articles/embracing-the-big-picture-a-practical-guide-to-machinations-and-system-thinking
  - 蒸馏要点：正负反馈回路（增强 vs 平衡）建模与经济系统全局流向分析。
- **Game Growth Advisor — *Game Economy Design: Virtual Currency Balancing (Sinks & Faucets)***：https://gamegrowthadvisor.com/blog/2026-07-14-game-economy-design-virtual-currency-balancing/
  - 蒸馏要点：按玩家分群监控 Sink/Faucet 比例与基于会话赚取时长的定价锚定。
- **ArchageStudios — *XP Curves Guide***：https://archagestudios.com/guides/xp-curves/
  - 蒸馏要点：线性/多项式/指数升级曲线对照表、`r=1.1` 翻倍节奏与每级耗时计算方法。
- **GameDev Superpowers — *Loot Tables and Pity Systems***：https://gamedevsuperpowers.com/lessons/loot-tables-and-pity/
  - 蒸馏要点：权重表采样、百万次 CI 模拟、PRD、软/硬保底及服务端持久化原则。
- **Jared Ellis — *Honest Lies: Pseudo-Random Distribution (PRD)***：https://jaredellis.net/honest-lies/
  - 蒸馏要点：PRD `P(n) = C × n` 与 `25%` 掉率对应常数 `C ≈ 0.0847` 反解原理。
- **runevision — *Procedural Game Progression Dependency Graphs***：https://blog.runevision.com/2024/10/procedural-game-progression-dependency.html
  - 蒸馏要点：任务与推进系统的有向无环图（DAG）前置依赖建模。
- **Roblox Creator Hub Documentation — *Experience Configs (`ConfigService`)***：https://create.roblox.com/docs/production/configs
  - 蒸馏要点：1,000 活跃配置上限、字符/定向条件上限、发布生效时长与安全边界刷新规范。
- **Roblox Creator Hub Documentation — *ConfigService API Reference***：https://create.roblox.com/docs/reference/engine/classes/ConfigService
  - 蒸馏要点：`ConfigService` 仅限服务端调用及快照读取 API。
- **Roblox Creator Hub Documentation — *`table.freeze`***：https://create.roblox.com/docs/reference/engine/libraries/table/freeze
  - 蒸馏要点：`table.freeze()` 为浅冻结特性（嵌套表需递归冻结）。
