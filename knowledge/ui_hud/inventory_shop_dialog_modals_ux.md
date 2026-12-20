# 背包网格、商店弹窗、对话系统与防穿透状态机（Inventory, Shop Modals & Dialogue UX）

本指南聚焦中重度功能界面的状态机与防穿透工程：单活跃模态栈、第一人称鼠标解锁（`Modal = true`）、高价值二次确认、避开 `AutomaticCanvasSize` 已知 Bug 的滚动网格，以及支持中文/Emoji 的字素安全打字机对话。

## 1. 全流程步骤

1. **构建集中式“单活跃模态栈（Modal Stack）”状态机**：
   - 用统一管理器维护 `activeModalStack`：打开一级面板（背包 / 商店 / 设置）时自动关闭其它同级一级面板；打开二级子确认框（如“确认花费 500 宝石购买”）时压栈并把暗色遮罩层置于最顶层下方。
   - 统一绑定 `Esc` / 手柄 `B` 键仅弹出栈顶一层；绝不允许背包和商店叠在一起抢焦点。
2. **双保险防点击穿透 + 第一人称强制解锁鼠标**：
   - 模态暗色遮罩与弹窗主框全部设 `Active = true`，使 `UserInputService.InputBegan` 的 `gameProcessedEvent` 返回 `true`，彻底拦截穿透到 3D 世界的攻击/视角拖拽。
   - **第一人称（`LockFirstPerson`）必配 `GuiButton.Modal = true`**：只要模态栈非空，就显示一个透明全屏或锚点 `TextButton`（`Modal = true`）释放鼠标光标，栈清空时立刻隐藏。
   - 交互按钮统一监听 **`GuiButton.Activated`**（而非 `MouseButton1Click`），同时兼容鼠标、触屏与手柄 `A` 键。
3. **背包网格与商店六态完整设计**：
   - 将物品网格（含分类筛选、稀有度边框、堆叠数量、装备角标）与右侧详情/对比面板分离，并预先补全 6 种界面状态：**默认、加载中、空状态、错误态、锁定权限态、成功态**。
   - 低价常规消耗品走即点即买 + Toast；**高价值/高级货币/不可逆销毁操作**强制走二次确认框，清晰列出品名、花费与购买后余额。
4. **绕过 `AutomaticCanvasSize` 已知缺陷的稳定 `ScrollingFrame` 网格**：
   - 将 `ScrollingFrame.VerticalScrollBarInset` 设为 `ScrollBar` 或 `Always`（默认 `None` 会让滚动条盖住最右列物品）。
   - 关闭 `AutomaticCanvasSize = Enum.AutomaticSize.None`，改由监听 `layout:GetPropertyChangedSignal("AbsoluteContentSize")` 手动写入 `CanvasSize = UDim2.fromOffset(0, math.ceil(absY / uiScale) + bottomPad)`，彻底根治与 `Scale` 子项/`UIScale`/`UIGridLayout` 混用时的底部裁切 Bug。
5. **字素安全打字机对话（`MaxVisibleGraphemes`）与统一 `ProximityPromptService`**：
   - 对话框一次性写入完整 `TextLabel.Text`（含 RichText 标签），将 `MaxVisibleGraphemes = 0`，按 `dt` 累加 `utf8.graphemes(text)` 推进显示（绝不用 `string.sub` 截断字节），排版零跳行且完美支持中文字与组合 Emoji；点击一次立刻设 `-1` 全显，再点一次进入下一句。
   - 所有 NPC/宝箱交互通过 `ProximityPromptService` 集中监听，不在每个 NPC 身上复制脚本。

## 2. 常青品质与审美标准

- **零穿透、零锁死鼠标**：任意弹窗打开时点击关闭按钮绝不触发挥刀/开火；第一人称模式下打开背包/商店立即可自由移动光标点选。
- **中文与 RichText 零乱码、零换行跳动**：打字机逐字浮现时，行尾汉字不会先出现在上一行又突然弹到下一行，也不出现 `` 乱码符。
- **防误购保护到位**：高价值消费具备清晰的确认摩擦（品名、价格、余额变化），杜绝连点两下误花光高级货币。
- **滚动体验丝滑到底**：网格最末一行完整可见，留有舒适底部呼吸边距，不被滚动条或圆角裁切遮挡。

## 3. 量化参数与反模式

| 子系统 / 参数 | 推荐标准值 | 工程说明 |
| :--- | :--- | :--- |
| 打字机速度 — 经典慢节奏 RPG | **15–30 字/秒** | 《Undertale》基准为 30 字符/秒 |
| 打字机速度 — 常规无配音对话 | **40–60 字/秒** | 严格按 `dt` 推进（禁按帧推进）；有配音时降至 **10–20 字/秒** |
| 打字机速度 — 快节奏 / 可跳过 | **60–120 字/秒** | 必配单次点击立即全显（`MaxVisibleGraphemes = -1`） |
| 模态 Z-Order 层级栈 | HUD `0–9` < 提示 `20–39` < 主遮罩/弹窗 `50–69` < 二次确认 `80–89` < Tooltip `100` | 需配合 `ZIndexBehavior.Sibling` 或独立 `DisplayOrder` |
| `ProximityPrompt.HoldDuration` | 点按 `0 s` / 长按 `0.5–4 s` | 宝箱/开锁等高意图交互用短长按防路过误触 |
| `ScrollingFrame` 滚动条内缩 | `Enum.ScrollBarInset.ScrollBar` / `Always` | 避免默认 `None` 遮挡最右侧格子 |

**常见反模式**：
- **用 `string.sub(text, 1, i)` 做中文/Emoji 打字机**：按字节切分会把 3 字节中文与多码点 Emoji 劈成乱码 ``，还会撕裂 `<font>` RichText 标签并在行尾疯狂跳行。
- **用 `#text` / `string.len(text)` 统计打字机总字数**：中文按字节数算会被放大 3 倍，导致句子显示完后卡顿数秒空等。
- **弹窗根节点只用 `Frame` 且不放 `Modal = true` 的 `GuiButton`**：第一人称模式下玩家打开商店后鼠标依然被锁死在屏幕中央，无法点击任何商品。

## 4. 当前阶段（S1–S3）避坑要点

- **S1 — `ScrollingFrame.AutomaticCanvasSize` 底部裁切 Bug**：Roblox 引擎在 `AutomaticCanvasSize` 搭配 `Scale` 子尺寸、`Scale` 间距、祖先 `UIScale != 1` 或子格挂 `UIAspectRatioConstraint` 时存在长期计算偏差，会导致最后一行滚不到底。最稳方案是停用 `AutomaticCanvasSize`，改为监听 `AbsoluteContentSize` 显式更新 `CanvasSize`。
- **S1 — `Active = false` 导致点击穿透触发战斗**：纯 `Frame` 默认 `Active = false`，模态遮罩与弹窗底板必须设 `Active = true`（或用透明 `TextButton` 兼做点击空白关闭 + `Modal = true`）。
- **S2 — 用 `MouseButton1Click` 漏掉触屏与手柄**：所有功能按钮一律改用 `GuiButton.Activated`。
- **S2 — `ProximityPrompt` 默认 `RequiresLineOfSight = true` 被薄栏杆挡住**：柜台后的商店 NPC 若被玻璃或装饰栏杆遮挡，提示会不弹出，需按场景决定是否关闭 `RequiresLineOfSight`。
- **S3 — 重复弹出同级窗口留下孤儿 `Modal = true` 按钮**：一旦某个隐藏不彻底的弹窗保留了 `Modal = true`，玩家关掉界面后第一人称视角锁鼠标会永久失效；统一由 Modal Stack 管理器维护唯一的 `Modal` 释放锚点。

**黄金代码片段（Luau — 稳定 `ScrollingFrame` 画布适配 + 字素安全打字机）**：
```luau
-- 1) 绕过 AutomaticCanvasSize + Scale/UIScale 裁切缺陷的稳定网格绑定
local function bindStableCanvasSize(
	sf: ScrollingFrame,
	layout: UIGridStyleLayout,
	bottomPadPx: number,
	ancestorScale: UIScale?
): RBXScriptConnection
	sf.AutomaticCanvasSize = Enum.AutomaticSize.None
	sf.ScrollingDirection = Enum.ScrollingDirection.Y
	sf.VerticalScrollBarInset = Enum.ScrollBarInset.ScrollBar

	local function refresh()
		local s = if ancestorScale then math.max(ancestorScale.Scale, 0.01) else 1
		sf.CanvasSize = UDim2.fromOffset(0, math.ceil(layout.AbsoluteContentSize.Y / s) + bottomPadPx)
	end
	refresh()
	return layout:GetPropertyChangedSignal("AbsoluteContentSize"):Connect(refresh)
end

-- 2) UTF-8 / 中文 / Emoji / RichText 安全的打字机（支持点按立刻全显）
local function countGraphemes(text: string): number
	local total = 0
	for _ in utf8.graphemes(text) do
		total += 1
	end
	return total
end

local function playTypewriter(label: TextLabel, fullText: string, charsPerSec: number, shouldSkip: () -> boolean)
	label.Text = fullText
	label.MaxVisibleGraphemes = 0
	-- 注意：若含 RichText 标签，可用 ContentText 统计可见字素数
	local total = countGraphemes(label.ContentText)
	local elapsed = 0
	while elapsed * charsPerSec < total do
		if shouldSkip() then
			break
		end
		elapsed += task.wait()
		label.MaxVisibleGraphemes = math.min(total, math.floor(elapsed * charsPerSec))
	end
	label.MaxVisibleGraphemes = -1
end
```

## 5. 专属实机验收红线

1. **第一人称与防穿透双通过**：在 `LockFirstPerson` 下打开背包/商店，光标自动解锁可点选，点击弹窗与暗色遮罩绝不触发背后武器攻击；关闭后立刻恢复第一人称锁鼠标。
2. **弹窗严格互斥**：连续按 `I`（背包）、`E`（商店）、`Esc`，同屏最多仅 1 个一级主面板，按 `Esc` 逐层关闭栈顶。
3. **滚动网格见底无裁切**：往背包放入 30+ 物品并在手机横竖屏与 PC 下滚至最底，最后一行与最右列完整无遮挡。
4. **中文与 Emoji 对话零乱码**：播放含中文、英文、RichText 彩色词与 Emoji 的对话，逐字出现无 ``、无行尾跳动，点击可瞬间全显。

## 6. 人类开发者教学与实战来源

- https://create.roblox.com/docs/reference/engine/classes/ScrollingFrame — Roblox 官方 `ScrollingFrame`（`AutomaticCanvasSize`、`AbsoluteContentSize`、`VerticalScrollBarInset`）API
- https://create.roblox.com/docs/reference/engine/classes/GuiButton — Roblox 官方 `GuiButton.Activated` 与 `Modal` 跨端行为 API
- https://create.roblox.com/docs/reference/engine/classes/Player/CameraMode — Roblox 官方确认 `LockFirstPerson` 下须通过可见 `GuiButton.Modal = true` 解锁鼠标
- https://create.roblox.com/docs/reference/engine/classes/StarterPlayer/CameraMode — Roblox 官方第一人称相机锁定与模态 UI 交互说明
- https://create.roblox.com/docs/reference/engine/classes/UserInputService — Roblox 官方 `gameProcessedEvent` 与 UI `Active = true` 拦截输入规则
- https://create.roblox.com/docs/reference/engine/classes/TextLabel/MaxVisibleGraphemes — Roblox 官方字素安全打字机属性与无跳行排版原理
- https://create.roblox.com/docs/ui/proximity-prompts — Roblox 官方 `ProximityPromptService` 集中监听与 `RequiresLineOfSight` 规范
- https://create.roblox.com/docs/tutorials/use-case-tutorials/ui/proximity-prompts — Roblox 官方长按交互（`HoldDuration`）与提示样式实战教程
- https://devforum.roblox.com/t/typewriter-effect-new-property-maxvisiblegraphemes-live/1092043 — Roblox 官方 `MaxVisibleGraphemes` 发布帖（解决 `string.sub` 与 `#text` 多字节缺陷）
- https://devforum.roblox.com/t/scrollingframeautocanvassize-does-not-take-listlayout-or-gridlayout-padding-size-into-account-properly/2928640 — `AutomaticCanvasSize` 忽略布局 `Scale` Padding 裁切问题复现与绕行方案
- https://devforum.roblox.com/t/automaticcanvassize-working-with-uilistlayout-and-uiscale-causes-wrong-automatic-size/1334861 — `AutomaticCanvasSize` 与 `UIScale` 混用引发尺寸错算问题分析
- https://www.uichallenges.design/guides/game-ui-design — 游戏 UI 模态层级栈、二次确认框与 Toast 停留时长指南
- https://unity.com/blog/video-game-ui-ux-basics — Unity 官方游戏 UI/UX 基础（六态完整性、信息分组与物品对比）
- https://www.reddit.com/r/gamedev/comments/ovaz4z/whats_a_good_text_speed_for_dialogue/ — 人类独立开发者实测对话打字机速度基准（15–30 / 40–60 / 60–120 字符/秒与点按跳过）
