# 四端响应式布局、刘海安全区与多分辨率适配（Responsive Multi-Screen & Safe-Area Layout）

本指南面向桌面（16:9）、平板（4:3）、手机横竖屏（19.5:9 刘海/灵动岛）及主机（10 英尺电视）四端统一适配，沉淀 Apple HIG、Material 3 触控人因标准与 Roblox Studio `ScreenInsets` / `UIFlexItem` / 约束体系。

## 1. 全流程步骤

1. **采用“移动端横屏优先（Mobile-First）”设计工作流**：
   - 先在最小视口预算（如 iPhone 横屏 `844×390`、竖屏 `390×844`）上排布核心交互与可读性，再向平板（`1024×768`）、桌面（`1280×720` / 4K）与主机（8–10 英尺视距）展开。
   - 在 Studio 中用 **Device Emulator** 覆盖 `19.5:9` 刘海机、`4:3` iPad、`16:9` PC 及手柄模式实测；小屏下把低频入口折叠进汉堡抽屉，大屏再展开。
2. **用 `ScreenInsets` 严格隔离全屏背景与安全区交互**：
   - 非交互背景底图、全屏暗色遮罩与晕影使用 `ScreenInsets = Enum.ScreenInsets.None` 铺满刘海与圆角。
   - **所有可点击按钮、文字与核心 HUD** 必须放在 `ScreenInsets = Enum.ScreenInsets.CoreUISafeInsets` 的 `ScreenGui` 内，同时避开硬件刘海/灵动岛与 Roblox 系统顶栏。
3. **主容器纯 `Scale` + `AnchorPoint` 锚定 + 三件套约束**：
   - 顶层位置与尺寸一律用 `Scale`（仅细边框、小图标或 `UIStroke` 厚度用 `Offset`），并正确设置 `AnchorPoint`：居中弹窗 `(0.5, 0.5)`、右下角 `(1, 1)`、右上角 `(1, 0)`。
   - 组合三件套防极端屏幕变形：正方形技能格/小地图加 `UIAspectRatioConstraint`；主面板加 `UISizeConstraint`（防 4K 巨化或手机缩成蚂蚁）；整体比例微调加 `UIScale`。
   - 按钮行/标签栏采用 `UIListLayout` + `UIFlexItem`（`Fill` 1:1 弹性伸缩）或 `UIGridLayout`，彻底杜绝手算坐标导致的换屏互叠。
4. **落地移动端拇指区与“视觉/热区分离”规范**：
   - 高频战斗按钮放在屏幕底侧拇指自然弧线内，低频设置/商店退到顶部安全角。
   - 保持视觉清爽同时不牺牲命中率：把 `24–32 px` 的图标放进透明的 **`44–48 px`** 按钮热区框内，相邻按钮保持 **≥ 8 px** 间距防误触。
   - 触屏端避免硬编码右下角坐标压住系统 `JumpButton`：检测到触屏时定位 `JumpButton` 并相对其排布自定义技能键。
5. **文本自适应防极小/极大失控**：
   - 使用 `TextScaled = true` 时**必须**成对添加 `UITextSizeConstraint`（`MinTextSize >= 10–12`，官方建议不低于 `9 px`；设合理 `MaxTextSize` 防 4K 标题炸框）。

## 2. 常青品质与审美标准

- **四端零裁切、零重叠、零变形**：在 `1280×720`、`844×390`、`390×844`、`1024×768` 四套视口下，所有按钮完整落在安全区内，图标保持正确纵横比，文字不截断、不溢出边框。
- **人因触控一次点准**：核心操作热区符合国际触控物理基准（约 7.3–9 mm），拇指区操作顺手且绝不与系统摇杆/跳跃键打架。
- **比例弹性而非死板等比缩放**：`4:3` 平板与 `19.5:9` 全面屏依靠锚点贴边 + `UIFlexItem` 弹性分配留白，而非把整个画面粗暴拉扁或四周留巨宽黑边。

## 3. 量化参数与反模式

**跨端触控热区、间距与字号人因基准**：

| 参数项 | 行业 / 官方标准值 | 说明 |
| :--- | :--- | :--- |
| iOS 最小触控热区（Apple HIG） | **44 × 44 pt**（~7.3 mm） | 边缘极端底线 28×28 pt，游戏主按钮不低于 44 pt |
| Android / Material 3 触控热区 | **48 × 48 dp**（~7.6–9 mm） | 推荐通用跨端目标（游戏内 ≥ 42–48 px） |
| 桌面鼠标准星最小热区 | **44 × 44 dp**（Material 3） | 兼顾高分屏与触控板精度 |
| 相邻按钮最小间距 | **≥ 8 dp**（Material 3）/ **12 pt**（iOS 边角） | 防止团战手指误触相邻技能 |
| 手机握持分布（Hoober 实证） | **49%** 单手、**36%** 托持、**15%** 双手 | 单手握持中 67% 用右拇指，33% 用左拇指 |
| 主机视距规范 | **8–10 英尺**（10-foot UI） | 放大字号与边距，主机端隐藏默认聊天窗 |
| `UITextSizeConstraint.MinTextSize` | **≥ 9 px**（默认 `1 px` 极易不可读） | 建议常规正文 ≥ 12–14 px，同时设 `MaxTextSize` |

**Roblox `Enum.ScreenInsets` 四种安全区模式对照**：

| 枚举值 | 生效缩进范围 | 推荐场景 |
| :--- | :--- | :--- |
| `None`（0） | 无缩进，铺满整块屏幕 | 仅限非交互背景图、暗色遮罩、晕影、黑屏转场 |
| `DeviceSafeInsets`（1） | 仅避开刘海/灵动岛/屏幕圆角 | 自定义顶层视觉（不自动避开 Roblox 顶栏按钮） |
| `CoreUISafeInsets`（2） | 同时避开硬件刘海 **+** Roblox 顶栏 | **所有交互式 HUD、按钮与状态栏默认首选** |
| `TopbarSafeInsets`（3） | 硬件安全区 + 顶栏可用净空区 | 与 `GuiService.TopbarInset` 对齐的自定义顶栏小件 |

**Roblox `UIFlexItem` 弹性伸缩模式**：
- `Grow`（1:0）：仅放大不缩小（小屏易溢出）
- `Shrink`（0:1）：仅缩小不放大（大屏易留空）
- `Fill`（1:1）：双向自适应填满（推荐用于响应式标签栏与按钮行）
- `Custom`：自定义 `GrowRatio` / `ShrinkRatio` 权重分配

**常见反模式**：
- **主面板用纯像素 `UDim2.fromOffset(600, 450)`**：在 iPhone 横屏（高度仅 390 px）直接上下裁爆，4K 屏缩成邮票。
- **`TextScaled = true` 不配 `UITextSizeConstraint`**：小屏字缩到 4 px 看不清，大屏字胀到 90 px 挤爆按钮。
- **交互式 HUD 放在 `ScreenInsets = None` 下**：顶部按钮直接被 iPhone 灵动岛或 Roblox 系统菜单盖死点不到。

## 4. 当前阶段（S1–S3）避坑要点

- **S1 — 漏设 `AnchorPoint` 导致横竖屏漂移**：右下角元素若保留默认 `AnchorPoint = (0, 0)`，从 `16:9` 切到 `19.5:9` 或 `4:3` 时会直接偏移或飞出屏幕；贴边元素必须匹配对应象限 `AnchorPoint`。
- **S1 — `UISizeConstraint` / `UIAspectRatioConstraint` 静默覆盖布局器**：当 `UIListLayout` / `UIGridLayout` 的子项挂了尺寸或纵横比约束时，约束优先级高于布局器；且 `UIGridLayout.AbsoluteCellSize` 不包含 `UIScale` 或约束带来的缩放结果。
- **S2 — 混用 `IgnoreGuiInset = true` 与 `GuiService:GetGuiInset()`**：`GetGuiInset()` 返回的顶栏缩进像素仅在 `IgnoreGuiInset == false` 时对应；现代项目应优先直接配置 `ScreenGui.ScreenInsets` 而非依赖旧版 `SafeAreaCompatibility = FullscreenExtension`。
- **S2 — 移动端技能键压住系统 `JumpButton`**：触屏端右下角默认存在 Roblox 跳跃键，排布自定义攻击/闪避键时需动态查找 `TouchGui` 内的 `JumpButton` 并避让。
- **S3 — 视觉图标与点击热区强绑导致小图标点不中**：不要为了按钮好看把 `ImageButton` 缩成 `24×24`，改为外层 `48×48` 透明按钮 + 内层居中 `24×24` 图标。

**黄金代码片段（Luau — 响应式约束三件套 + 安全区读取 + `UIFlexItem` 弹性行）**：
```luau
local GuiService = game:GetService("GuiService")

-- 1) 读取安全区顶栏缩进（适用于 IgnoreGuiInset = false 容器）
local topLeftInset: Vector2, bottomRightInset: Vector2 = GuiService:GetGuiInset()

-- 2) 为文本与卡片附加防极端变形约束
local function applyResponsiveConstraints(panel: Frame, titleLabel: TextLabel)
	panel.AnchorPoint = Vector2.new(0.5, 0.5)
	panel.Position = UDim2.fromScale(0.5, 0.5)
	panel.Size = UDim2.fromScale(0.68, 0.72)

	local sizeClamp = Instance.new("UISizeConstraint")
	sizeClamp.MinSize = Vector2.new(320, 240)
	sizeClamp.MaxSize = Vector2.new(880, 620)
	sizeClamp.Parent = panel

	titleLabel.TextScaled = true
	local textClamp = Instance.new("UITextSizeConstraint")
	textClamp.MinTextSize = 12 -- 官方建议 >= 9 px
	textClamp.MaxTextSize = 30
	textClamp.Parent = titleLabel
end

-- 3) 响应式弹性按钮行（UIListLayout + UIFlexItem.Fill）
local function makeFlexChild(btn: GuiObject, minHeightPx: number)
	local flex = Instance.new("UIFlexItem")
	flex.FlexMode = Enum.UIFlexMode.Fill
	flex.Parent = btn

	local clamp = Instance.new("UISizeConstraint")
	clamp.MinSize = Vector2.new(48, math.max(44, minHeightPx))
	clamp.Parent = btn
end
```

## 5. 专属实机验收红线

1. **四端视口零越界体检**：通过 `qa_check_ui` 实测 Desktop `1280×720`、iPhone 横屏 `844×390`、iPhone 竖屏 `390×844`、iPad `1024×768`，0 越界、0 按钮重叠、0 刘海/顶栏冲突。
2. **触控热区达标**：所有移动端可交互按钮实测尺寸均 `≥ 44×44 px`（最低底线 `42×42 px`），相邻按钮间距 `≥ 8 px`，且不遮挡系统 `JumpButton`。
3. **文字约束无极值失控**：所有 `TextScaled = true` 标签均挂有 `UITextSizeConstraint`（`MinTextSize >= 9`），在 `390×844` 竖屏与 4K 屏下均清晰完整无截断。

## 6. 人类开发者教学与实战来源

- https://create.roblox.com/docs/reference/engine/enums/ScreenInsets — Roblox 官方 `ScreenInsets` 四模式（`None`/`DeviceSafeInsets`/`CoreUISafeInsets`/`TopbarSafeInsets`）规范
- https://create.roblox.com/docs/reference/engine/classes/ScreenGui — Roblox 官方 `ScreenGui` 安全区与 `IgnoreGuiInset` 交互说明
- https://create.roblox.com/docs/reference/engine/classes/GuiService/GetGuiInset — Roblox 官方 `GuiService:GetGuiInset()` API
- https://create.roblox.com/docs/ui/position-and-size — Roblox 官方 `UDim2` Scale/Offset、`AnchorPoint` 与移动端 `JumpButton` 避让指南
- https://create.roblox.com/docs/ui/size-modifiers — Roblox 官方 `UISizeConstraint`、`UIAspectRatioConstraint` 与 `UITextSizeConstraint` 约束指南
- https://create.roblox.com/docs/reference/engine/classes/UITextSizeConstraint — Roblox 官方 `MinTextSize >= 9 px` 建议与默认极值说明
- https://create.roblox.com/docs/reference/engine/classes/UIScale — Roblox 官方 `UIScale` 等比缩放倍率 API
- https://create.roblox.com/docs/reference/engine/classes/UIFlexItem — Roblox 官方 `UIFlexItem`（`Grow`/`Shrink`/`Fill`/`Custom`）弹性布局 API
- https://create.roblox.com/docs/ui/list-flex-layouts — Roblox 官方列表与弹性布局实战文档
- https://create.roblox.com/docs/reference/engine/classes/UIGridLayout — Roblox 官方网格布局与约束覆盖优先级说明
- https://create.roblox.com/docs/production/publishing/adaptive-design — Roblox 官方多端自适应设计准则
- https://create.roblox.com/docs/projects/cross-platform — Roblox 官方跨平台开发与视口分类指南
- https://create.roblox.com/docs/production/publishing/console-guidelines — Roblox 官方主机 8–10 英尺电视 UI 规范
- https://m3.material.io/foundations/designing/structure — Google Material Design 3 触控目标（48×48 dp、8 dp 间距）与指针目标（44×44 dp）规范
- https://www.appetiteui.com/blog/touch-target-size-ios-android — iOS 44pt vs Android 48dp 物理尺寸对照与“视觉/热区分离”实践
- https://www.uxmatters.com/mt/archives/2013/02/how-do-users-really-hold-mobile-devices.php — Steven Hoober 手机握持方式与拇指热区实证数据
- https://www.smashingmagazine.com/2016/09/the-thumb-zone-designing-for-mobile-users/ — 移动端拇指自然操作区交互设计指南
