# 战斗 HUD 信息架构、首屏可读性与视觉动线（Combat HUD IA, Readability & Visual Hierarchy）

本指南沉淀自游戏 UI 四象限理论（Fagerholt & Lorentzon）、Celia Hodent《The Gamer's Brain》认知负荷模型及 Roblox Studio `ScreenGui` / `BillboardGui` / `CoreGui` 官方架构规范，解决战斗界面杂乱、视觉过载与重生状态丢失问题。

## 1. 全流程步骤

1. **按“四象限分类法”决定每个信息的呈现形态（Hybrid 混合架构）**：
   - **非叙事 2D（Non-Diegetic，`ScreenGui`）**：血量/护盾精确数值、技能冷却、弹药、小地图——战斗中可读性最高。
   - **空间 3D（Spatial，`BillboardGui`）**：头顶血条、目标锁定框、伤害飘字——贴合世界空间不挤占屏幕边缘。
   - **元界面（Meta，全屏外缘层）**：低血量暗红晕影、方向性受击弧光——用周边视觉传达紧迫感，无需读数字。
   - **叙事内（Diegetic，模型自带）**：枪械弹匣数字、角色背甲能量条——增强沉浸感，但高强度战斗不要 100% 依赖纯叙事界面。
2. **用“5 问优先级法”裁剪 HUD 并按格式塔分组**：
   - 摆放任意组件前先问：玩家此刻在做什么？最需要关注什么？有哪些选项？什么信息支撑这些选项？使用频率多高？
   - 应用**格式塔邻近律（Proximity）与相似律（Similarity）**：弹药数紧贴武器图标，增益/减益各自归组同色系边框；非战斗元素在开战时淡出或折叠（渐进披露）。
3. **按层级与刷新频率拆分 `ScreenGui`（隔离 `LayerCollector` 缓存）**：
   - Roblox 的 `LayerCollector` 会缓存整个子树渲染结果，任一后代属性变化都会触发重绘缓存；因此把**静态常驻 HUD**、**高频跳动战斗数值/倒计时**、**模态弹窗**与**全屏过场**拆成独立的 `ScreenGui`，用 `DisplayOrder` 明确分层。
   - 统一设置 `ZIndexBehavior = Enum.ZIndexBehavior.Sibling` 与 `ResetOnSpawn = false`（且必须作为 `StarterGui` 的**直接子对象**）。
4. **替换默认 CoreGui 并收敛空间 `BillboardGui`**：
   - 在客户端用 `StarterGui:SetCoreGuiEnabled` 隐藏被自定义 HUD 替代的系统组件（如 `Health`、`Backpack`、`PlayerList`）。
   - 所有世界血条/交互提示显式设置 `BillboardGui.MaxDistance`（如 60–120 studs），关闭非必要 `AlwaysOnTop`，并将交互式 `BillboardGui` 挂在 `PlayerGui` 下通过 `Adornee` 指向 3D 部件。
5. **用多通道反馈对抗“变化盲视”与色盲**：
   - 关键状态变化（低血、技能就绪、受击方向）不能只靠静止数字，须叠加轻微动效、高对比度或音效提示；同时绝不单靠红/绿颜色区分敌我或危险（约 10% 玩家存在色觉障碍），必配形状、图标或纹理区分。

## 2. 常青品质与审美标准

- **首屏 3 秒可读性与低认知负荷**：遵循 `Game UX = Usability + Engage-ability` 及 7 条游戏可用性启发式原则（符号反馈、清晰度、形式服从功能、一致性、最小工作量、防错恢复、灵活无障碍）。
- **中心净空、周边聚焦**：屏幕中央视野留给战斗与地形，常规状态信息退居四角安全区；受击方向用清晰 2D 屏幕弧光，避免含糊 3D 指示器遮挡正前方敌人。
- **对比度合规**：常规文字与 HUD 元素对比度 **≥ 4.5:1**（WCAG AA），大字与关键图标 **≥ 3:1**，高对比模式 **≥ 7:1**。
- **零死亡重置穿帮**：角色重生时战斗 HUD、冷却计时、自定义状态与事件监听完整保留，不闪烁、不重复绑定。

## 3. 量化参数与反模式

**推荐 Roblox `ScreenGui.DisplayOrder` 分层与生命周期规范**：

| 层级 | 典型用途 | `DisplayOrder` | `ResetOnSpawn` | `ZIndexBehavior` | `ScreenInsets` |
| :--- | :--- | :---: | :---: | :---: | :--- |
| 0 — Meta 晕影层 | 低血红边、受击闪屏、速度线 | `0–5` | `false` | `Sibling` | `None` |
| 1 — 常驻战斗 HUD | 血条/护盾、体力、技能栏、罗盘 | `10` | `false` | `Sibling` | `CoreUISafeInsets` |
| 2 — 动态提示层 | 交互提示、命中准星、战斗飘字 | `20` | `false` | `Sibling` | `CoreUISafeInsets` |
| 3 — 功能弹窗层 | 背包、商店、任务日志、天赋树 | `30–40` | `false` | `Sibling` | `CoreUISafeInsets` |
| 4 — 轻量通知层 | Toast 提示、成就横幅、击杀播报 | `50` | `false` | `Sibling` | `CoreUISafeInsets` |
| 5 — 全屏转场层 | 黑屏淡入淡出、加载幕布 | `100` | `false` | `Sibling` | `None` |

**HUD 可读性与 `BillboardGui` 量化参数**：

| 参数 / 指标 | 量化标准 / 默认陷阱 | 说明 |
| :--- | :--- | :--- |
| 色盲人群基线 | **~10%** 玩家 | 严禁纯靠颜色区分敌我/状态，必须配图标或形状 |
| WCAG 对比度底线 | 常规 **≥ 4.5:1**；大字/图形 **≥ 3:1**；AAA **≥ 7:1** | 复杂背景需配深色半透明衬底或描边 |
| `BillboardGui.MaxDistance` | 默认 **`0`/`inf`（无限远！）** | 战斗血条必须显式封顶（推荐 **50–120 studs**） |
| `BillboardGui.LightInfluence` | `0`（不受环境光影响）– `1`（受光照） | 血条/名称建议设 `0` 防暗场景发黑；`Brightness` 在 `LightInfluence=1` 或 `AlwaysOnTop=true` 时无效 |

**常见反模式**：
- **把 `ScreenGui` 放进 `StarterGui` 下的 `Folder` 中**：即使设了 `ResetOnSpawn = false`，非直接子对象依然会在每次重生时被引擎强制重置销毁。
- **使用 `ZIndexBehavior.Global`**：子组件 `ZIndex` 低于父容器时会渲染到父背景**后面**直接隐身。
- **给所有敌人血条开 `AlwaysOnTop = true` 且不设 `MaxDistance`**：隔墙叠满几十条血条，彻底毁掉空间深度与画面清晰度。

## 4. 当前阶段（S1–S3）避坑要点

- **S1 — 忘记关 `ResetOnSpawn` 导致死后 HUD 失灵/重绑**：`ScreenGui.ResetOnSpawn` 默认值为 `true`，常驻 HUD 必须显式设 `false` 且直接挂在 `StarterGui` 下（或由 `StarterPlayerScripts` 脚本直接创建进 `PlayerGui`）。
- **S1 — 把可点击的 `BillboardGui` 留在 `Workspace` 下**：挂在 `Workspace` 中的 `BillboardGui` 内部按钮**完全无法接收点击事件**；必须挂到 `PlayerGui` 下并用 `Adornee` 绑定目标 `BasePart`/`Attachment`，同时对 `BillboardGui` 与按钮均设 `Active = true`。
- **S2 — 误以为 `BillboardGui.Size` 的 Scale 是屏幕百分比**：`BillboardGui.Size` 的 `Scale` 分量单位是 **3D Studs**（不是屏幕比例）；若希望文字随距离平滑缩放，须在内部 `TextLabel` 上启用 `TextScaled = true`。
- **S2 — 所有高频动画和静态 HUD 塞进同一个 `ScreenGui`**：每帧更新一个冷却倒计时都会迫使整个 `ScreenGui` 缓存失效重绘，应按刷新频次拆层。
- **S3 — 用 `SetCoreGuiEnabled` 隐藏顶部栏（Topbar）**：`SetCoreGuiEnabled` 无法关闭 Roblox 顶栏，需用 `StarterGui:SetCore("TopbarEnabled", false)`（注意该调用会一并隐藏所有 CoreGui 元素）。

**黄金代码片段（Luau — 分层常驻 HUD 初始化 + 合规空间血条）**：
```luau
local Players = game:GetService("Players")
local StarterGui = game:GetService("StarterGui")

local player = Players.LocalPlayer
local playerGui = player:WaitForChild("PlayerGui")

-- 1) 隐藏被自定义 HUD 替代的默认 CoreGui
StarterGui:SetCoreGuiEnabled(Enum.CoreGuiType.Health, false)
StarterGui:SetCoreGuiEnabled(Enum.CoreGuiType.Backpack, false)

-- 2) 构建常驻战斗 HUD 容器（ResetOnSpawn=false + Sibling + CoreUISafeInsets）
local combatHud = Instance.new("ScreenGui")
combatHud.Name = "CombatHUD"
combatHud.DisplayOrder = 10
combatHud.ResetOnSpawn = false
combatHud.ZIndexBehavior = Enum.ZIndexBehavior.Sibling
combatHud.ScreenInsets = Enum.ScreenInsets.CoreUISafeInsets
combatHud.Parent = playerGui

-- 3) 规范空间敌方血条（挂 PlayerGui + Adornee + MaxDistance 封顶）
local function createEnemyHealthBillboard(headPart: BasePart): BillboardGui
	local bb = Instance.new("BillboardGui")
	bb.Name = "EnemyHP_" .. headPart.Parent.Name
	bb.Adornee = headPart
	bb.Size = UDim2.new(4, 0, 0.5, 0) -- Scale 单位为 3D studs
	bb.StudsOffset = Vector3.new(0, 2.5, 0)
	bb.MaxDistance = 80
	bb.AlwaysOnTop = false
	bb.LightInfluence = 0
	bb.Active = false
	bb.Parent = playerGui
	return bb
end
```

## 5. 专属实机验收红线

1. **重生零丢失、零重复监听**：实机 Playtest 中让角色死亡重生 3 次，HUD 冷却/数值状态不断裂、按钮点击只触发 1 次且控制台 0 报错。
2. **远距与隔墙无血条污染**：拉远摄像机超过 `MaxDistance` 后敌方空间血条自动消失，墙后敌人血条不穿透遮挡前景战斗。
3. **中心视野通透**：常规战斗状态下屏幕中央 60% 视野无常驻弹窗或冗长文字块遮挡，低血/受击反馈在 0.3 秒内可凭周边视觉辨识。
4. **去色盲测仍可辨识**：切换灰度视图检查 HUD，敌我标识、关键状态与警告仍可通过图标形状与明暗对比一眼区分。

## 6. 人类开发者教学与实战来源

- https://www.gamedeveloper.com/design/game-ui-discoveries-what-players-want — Fagerholt & Lorentzon 四象限游戏 UI 分类法与《死亡空间》《孤岛惊魂 2》《TF2》混合架构复盘
- http://www.yorku.ca/mack/ec2018.html — 游戏 UI 叙事性 × 空间性二维模型与数字/进度条可读性实证研究
- https://celiahodent.com/video-game-ux-psychology/ — Celia Hodent（《The Gamer's Brain》）认知负荷、格式塔法则、变化盲视与 ~10% 色盲设计规范
- https://celiahodent.com/understanding-the-success-of-fortnite-ux/ — Celia Hodent《堡垒之夜》UX 拆解（`Usability + Engage-ability` 与 7 条游戏可用性原则）
- https://lethravian.com/why-game-interfaces-deserve-their-own-specialists/ — 游戏 UI 视觉层级、周边视觉阅读、情境淡出与受击反馈实践
- https://create.roblox.com/docs/production/game-design/ui-ux-design — Roblox 官方 UI/UX 设计指南（5 问优先级法、注意力通道与跨界面一致性）
- https://create.roblox.com/docs/reference/engine/classes/ScreenGui — Roblox 官方 `ScreenGui`（`DisplayOrder`、`ScreenInsets`、缓存机制）API
- https://create.roblox.com/docs/reference/engine/classes/LayerCollector — Roblox 官方 `LayerCollector`（`ZIndexBehavior.Sibling` vs `Global` 排序规则）API
- https://create.roblox.com/docs/reference/engine/classes/LayerCollector/ResetOnSpawn — Roblox 官方 `ResetOnSpawn` 及 `StarterGui` 直接子对象约束说明
- https://create.roblox.com/docs/reference/engine/classes/BillboardGui — Roblox 官方 `BillboardGui`（`MaxDistance`、`Size` 单位为 studs、`LightInfluence`、`PlayerGui` 交互规则）API
- https://create.roblox.com/docs/reference/engine/classes/StarterGui/SetCoreGuiEnabled — Roblox 官方 `SetCoreGuiEnabled` 与 Topbar 控制规则
- https://create.roblox.com/docs/ui/on-screen-containers — Roblox 官方屏幕 UI 容器组织规范
