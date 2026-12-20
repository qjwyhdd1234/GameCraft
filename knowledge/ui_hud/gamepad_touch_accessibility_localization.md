# 键鼠/触屏/手柄多端输入适配、无障碍与本地化（Multi-Input, Accessibility & Localization）

本指南整合 Roblox 2025–2026 `UserInputService.PreferredInput` 与无障碍原生 API、微软 Xbox 无障碍规范（XAG 102/103/104）、W3C 文本膨胀实证数据及 `LocalizationService` 混合本地化管线。

## 1. 全流程步骤

1. **用 `UserInputService.PreferredInput` 动态切换三端提示与控件**：
   - 严禁靠 `TouchEnabled` / `GamepadEnabled` 静态判断设备类型（触屏笔记本、手机连蓝牙键鼠、PC 插手柄都会被误判）。
   - 监听 `UserInputService:GetPropertyChangedSignal("PreferredInput")`，按 `KeyboardAndMouse`、`Touch`、`Gamepad`、`MicroGamepad` 实时切换按键图标（`E` / 触屏按钮 / 手柄 `X`）与操控面板。
2. **搭建闭环手柄 UI 焦点导航图（Gamepad Focus Trap）**：
   - 任何弹窗/菜单容器设置 `SelectionGroup = true`，并将 `SelectionBehaviorUp/Down/Left/Right` 设为 `Enum.SelectionBehavior.Stop` 防止摇杆/十字键跑出弹窗点到背后 HUD。
   - 打开弹窗时调用 `GuiService:Select(modal)`（配合 `SelectionOrder` 指定默认首选按钮），规则网格可显式连线 `NextSelectionUp/Down/Left/Right`；监听 `SelectionChanged` 防止当前选中行被销毁后焦点掉空为 `nil`。
3. **接入 Roblox 原生无障碍偏好与多通道冗余设计**：
   - 实时响应三项系统设置：`BackgroundTransparency = baseTrans * GuiService.PreferredTransparency`（背景不透明度增强）、`GuiService.ReducedMotionEnabled`（关闭位移动效/改淡入）、`GuiService.PreferredTextSize`（优先 `AutomaticSize + TextWrapped`，避免全盘 `TextScaled` 屏蔽用户系统大字号）。
   - 遵守 XAG 102/103/104：常规文本对比度 **≥ 4.5:1**、大字/图标 **≥ 3:1**；色盲冗余（颜色必配图标/形状/文字）；字幕支持缩放至 **≥ 200%**、单行 **≤ 40 字符**、最多 **2 行**、背景不透明度 `0–100%` 可调；防光敏闪烁 **≤ 3 次/秒**。
4. **落地“静态自动 + 动态脚本”混合本地化管线**：
   - 静态标题/按钮保持 `AutoLocalize = true` 由云端本地化表自动翻译。
   - **所有动态文本**（玩家名、数字、聊天、拼接文案）必须显式关闭 **`AutoLocalize = false`**，统一通过 `pcall` 包裹 `LocalizationService:GetTranslatorForPlayerAsync(player)` 与 `Translator:FormatByKey(key, args)` 格式化，并监听 `LocaleId` 变化即时刷新界面。
   - 预留语言膨胀空间：长文案留 **+30%–40%** 余量，短按钮标签留 **+80%–200%** 弹性空间（德/法/俄文极易撑爆短按钮），CJK 文本预留约 **1.5×** 行高。

## 2. 常青品质与审美标准

- **热插拔输入无缝切换**：PC 玩家拿起手柄的瞬间按键提示自动变为手柄键位，动一下鼠标立刻切回键鼠，不刷新场景、不卡死焦点。
- **纯手柄可完整通关所有界面**：从主菜单、背包翻页、商店二次确认到关闭弹窗，全程仅用十字键 + `A`/`B` 即可畅通无阻，无焦点逃逸或死胡同。
- **零硬编码图片文字与零翻译撕裂**：界面文字全部走可本地化文本节点（绝不把字烤死在 PNG 贴图里），不靠字符串拼接拼句子（用带占位符的 `FormatByKey` 兼容不同语序）。
- **包容性与高可读性**：色盲、低视力、听障及晕动敏感玩家均可通过多通道提示、字幕与减弱动效顺畅游玩。

## 3. 量化参数与反模式

| 规范维度 / 指标 | 标准值 / 阈值 | 来源与说明 |
| :--- | :--- | :--- |
| 标准文字 / HUD 对比度 | **≥ 4.5:1**（XAG 102 / WCAG AA） | 非纯色背景按最差对比区测算 |
| 大字 / 交互图形 / 禁用态对比度 | **≥ 3:1** | 主机大字 ≥52 px@1080p；PC ≥36 px@1080p |
| 高对比模式目标 | **≥ 7:1**（WCAG AAA） | 浅/深高对比主题切换 |
| 字幕缩放与排版 | 最高 **≥ 200%**；**≤ 40 字/行**；**≤ 2 行**（极限 3 行） | 背景不透明度 0–100% 可调；换人或静音 >1–2 分钟重显说话人 |
| 光敏防闪烁上限 | **≤ 3 次/秒** | 持续 >5 秒的闪烁/移动需可暂停或关闭 |
| 本地化膨胀 — 长文案（>70 字） | **+30%–40%**（德/荷均约 +40%） | 容器必须可换行或留足宽度 |
| 本地化膨胀 — 短按钮（≤10 / 11–20 字） | 总长 **200–300%** / **180–200%**（W3C 实证） | 短标签绝不卡死固定像素宽 |
| CJK 行高与最小字号 | 行高 **~1.5×**；字号 **≥ 9 px** | 汉字水平更短但垂直更密，避免上下行贴死 |

**常见反模式**：
- **用 `UserInputService.TouchEnabled` 决定是否显示手机触控摇杆**：导致触屏笔记本（Surface 等）误弹满屏手机按钮、隐藏键鼠提示。
- **动态数字/玩家名保留 `AutoLocalize = true`**：自动翻译器会乱翻玩家用户名、破坏排行榜数字格式或产出大量垃圾待翻词条。
- **直接裸调 `GetTranslatorForPlayerAsync()` / `FormatByKey()` 不加 `pcall`**：弱网环境或占位符字典不匹配时会直接抛异常中断整个 UI 初始化脚本。

## 4. 当前阶段（S1–S3）避坑要点

- **S1 — `PreferredInput` 替代旧式设备探测**：统一使用 `UserInputService.PreferredInput`（2025 年 6 月正式全量发布）及 `GetPropertyChangedSignal("PreferredInput")`。
- **S1 — 弹窗未锁手柄焦点**：忘记设 `SelectionGroup = true` + 四向 `SelectionBehavior = Stop`，手柄玩家推一下摇杆焦点就跑到弹窗背后误点 HUD。
- **S2 — 全盘滥用 `TextScaled = true` 破坏系统字号缩放**：`TextScaled` 会忽略玩家设置的 `GuiService.PreferredTextSize`，且同一行按钮因字数不同会缩出参差不齐的字号；正文与列表项优先用 `AutomaticSize + TextWrapped` 或统一字号等级。
- **S2 — 拼接多段翻译字符串（`t("You won ") .. n .. t(" gold")`）**：不同语言语序不同（如日/韩/德语动词后置）必出病句；必须用带具名占位符的 `Translator:FormatByKey("Key_WinGold", { Amount = n })`。
- **S3 — 未监听 `LocaleId` 变化**：玩家对局中途切换语言时，脚本动态生成的文本不会自动更新，须绑定 `translator:GetPropertyChangedSignal("LocaleId")`。

**黄金代码片段（Luau — `PreferredInput` 三端切换 + 手柄焦点闭环 + `pcall` 本地化）**：
```luau
local UserInputService = game:GetService("UserInputService")
local GuiService = game:GetService("GuiService")
local LocalizationService = game:GetService("LocalizationService")
local Players = game:GetService("Players")

-- 1) 响应式三端输入切换（绝不用 TouchEnabled 替代）
local function syncInputPrompts(onModeChanged: (Enum.PreferredInput) -> ())
	onModeChanged(UserInputService.PreferredInput)
	return UserInputService:GetPropertyChangedSignal("PreferredInput"):Connect(function()
		onModeChanged(UserInputService.PreferredInput)
	end)
end

-- 2) 手柄弹窗焦点闭环锁
local function trapGamepadFocus(modal: GuiBase2d)
	modal.SelectionGroup = true
	modal.SelectionBehaviorUp = Enum.SelectionBehavior.Stop
	modal.SelectionBehaviorDown = Enum.SelectionBehavior.Stop
	modal.SelectionBehaviorLeft = Enum.SelectionBehavior.Stop
	modal.SelectionBehaviorRight = Enum.SelectionBehavior.Stop
	GuiService:Select(modal)
end

-- 3) 安全的动态文本本地化（关闭 AutoLocalize + pcall + LocaleId 热刷新）
local function bindLocalizedText(label: TextLabel, key: string, getArgs: () -> { [string]: any })
	label.AutoLocalize = false
	local ok, translator = pcall(function()
		return LocalizationService:GetTranslatorForPlayerAsync(Players.LocalPlayer)
	end)
	if not (ok and translator) then
		return
	end
	local function render()
		local fmtOk, res = pcall(function()
			return translator:FormatByKey(key, getArgs())
		end)
		if fmtOk then
			label.Text = res
		end
	end
	render()
	translator:GetPropertyChangedSignal("LocaleId"):Connect(render)
end
```

## 5. 专属实机验收红线

1. **三端热切换零异常**：在 Studio Device/Controller Emulator 中切换 PC 键鼠、触屏与手柄，按钮提示与触屏控件实时切换无残留。
2. **手柄全程无焦点逃逸**：打开商店/背包后仅用手柄方向键向四边连按，光标严格锁在弹窗内；关闭弹窗后焦点清空恢复镜头操作。
3. **伪本地化膨胀测试（+40% 长度）**：将短按钮与长说明拉长 40%–80% 测试，无文字截断、无按钮撑破重叠；动态玩家名/金币未出现误翻译。
4. **无障碍偏好生效**：调低 `PreferredTransparency`、开启 `ReducedMotionEnabled` 时，面板底色自动加深、动效自动柔和过渡。

## 6. 人类开发者教学与实战来源

- https://create.roblox.com/docs/reference/engine/classes/UserInputService/PreferredInput — Roblox 官方 `PreferredInput` 跨端动态输入识别 API
- https://devforum.roblox.com/t/full-release-introducing-preferredinput-and-improved-touch-capabilities/3750890 — Roblox（2025 年 6 月）正式发布 `PreferredInput` 与替代 `TouchEnabled` 迁移说明
- https://create.roblox.com/docs/reference/engine/classes/GuiService/SelectedObject — Roblox 官方手柄 UI 焦点对象读写 API
- https://create.roblox.com/docs/reference/engine/classes/GuiBase2d/SelectionGroup — Roblox 官方手柄导航组边界 API
- https://create.roblox.com/docs/reference/engine/classes/GuiBase2d/SelectionBehaviorUp — Roblox 官方 `Escape` vs `Stop` 焦点锁闭规则
- https://create.roblox.com/docs/reference/engine/classes/GuiObject/NextSelectionUp — Roblox 官方网格手柄确定性导航连线 API
- https://create.roblox.com/docs/production/localization/localize-with-scripting — Roblox 官方脚本本地化、`pcall` 与 `LocaleId` 监听指南
- https://create.roblox.com/docs/reference/engine/classes/Translator/FormatByKey — Roblox 官方 `FormatByKey` 占位符参数与异常条件 API
- https://create.roblox.com/docs/reference/engine/classes/GuiBase2d — Roblox 官方 `AutoLocalize` 与 `RootLocalizationTable` 继承规则
- https://create.roblox.com/docs/production/publishing/accessibility — Roblox 官方无障碍指南（`PreferredTransparency`、`PreferredTextSize`、`ReducedMotionEnabled`）
- https://learn.microsoft.com/en-us/xbox/accessibility/xbox-accessibility-guidelines/102 — 微软 XAG 102 对比度标准（4.5:1 / 3:1 / 7:1 与各端大字定义）
- https://learn.microsoft.com/en-us/xbox/accessibility/xbox-accessibility-guidelines/103 — 微软 XAG 103 色盲与多通道音画冗余规范
- https://learn.microsoft.com/en-us/xbox/accessibility/xbox-accessibility-guidelines/104 — 微软 XAG 104 字幕规范（200% 缩放、40 字/行、2 行上限、背景不透明度）
- https://www.w3.org/International/articles/article-text-size.en.html — W3C 实证文本膨胀表（短标签 140%–300%，长文 130%）
- https://learn.microsoft.com/en-us/windows/win32/intl/internationalization-checklist — 微软国际化清单（德/荷文 +40% 膨胀与快捷键规范）
- https://gameaccessibilityguidelines.com/basic/ — 游戏无障碍基础清单（键位重映射、字号、色盲与字幕）
