# UI 微交互 Juice、数值跳动、延迟扣血残影与动效曲线（UI Juice, Micro-Interactions & Easing）

本指南将 *Juice It or Lose It* 动效原则、血条延迟扣血残影规范与 Roblox Studio `TweenService` / `UIGradient` / `UIStroke` / `CanvasGroup` 性能边界整合为可直接复用的 UI 反馈工程标准。

## 1. 全流程步骤

1. **先手感响应，再叠视觉润色（Feel-First Layering）**：
   - 任何按钮点击必须在 **< 100 ms** 内给出视觉/听觉反馈（> 3 秒无反馈即被感知为卡死）；每次调优只改一个时长或曲线参数，避免过度堆叠引起晕动疲劳。
   - **用 `UIScale` 驱动按钮缩放**：悬浮（Hover）与按下（Press）微弹一律对按钮子级的 `UIScale.Scale` 做 Tween，绝不直接改按钮 `Size`（避免在 `UIListLayout`/`UIGridLayout` 中触发整行布局重排抖动）。
2. **三层延迟扣血残影血条（Damage Ghost Trail & Heal Preview）**：
   - **扣血**：底层槽 + 残影条（浅黄/白）+ 前景真实血条。受击第 0 帧前景血条**立刻跳到最新血量**（确保精确可读），残影条停顿 **200 ms** 后用 `Quint/Out` 在 **250 ms** 内追平；若停顿期内再次连击，前景继续下跳、残影保持连击前高点并重置停顿计时。
   - **回血（反向逻辑）**：白色预览条立刻跳到目标血量，主血条停顿 **150 ms** 后平滑涨满。
   - **健康色阶防发褐**：绿 → 黄（`50%–44%`）→ 红（`25%–19%`）分段过渡，切忌绿直接线性插值到红（中间会变成脏泥褐色）；低于 `25%` 触发 `2.5 Hz` 低血脉冲警告。
3. **零实例客户端滚动数值（Rolling Currency Counter）**：
   - 仅在客户端视觉层做金币/经验跳动（绝不中途篡改服务端 `leaderstats`）。直接在 `RenderStepped` 中用指数阻尼 `val += (target - val) * (1 - math.exp(-12 * dt))` + `math.round()` 格式化，不创建多余 `NumberValue` 实例；搭配**等宽字体**（如 `Enum.Font.Code`）防止数字 `1` 与 `8` 宽度不同引起文字左右乱晃。
4. **用 `UIGradient` 实现零裁切进度条与扫光（Sheen Sweep）**：
   - 进度条用硬阶跃 `Transparency` `NumberSequence` 配合 `Tween` 修改 `UIGradient.Offset`，比改遮罩框尺寸更省布局开销。
   - 稀有卡牌/高光按钮扫光：将倾斜 `25°–45°` 的半透明白色 `UIGradient.Offset` 从 `(-1, 0)` 线性扫到 `(1, 0)`（`Linear` 仅用于连续旋转或循环扫光，其余 90% 交互用 `EaseOut`）。
5. **非阻塞 Toast 与阻断弹窗严格分工，谨慎用 `CanvasGroup` 整组淡入**：
   - 拾取物品、常规保存成功、非致命提示一律用角落自动消失的 **Toast（停留 2–5 s，零点击成本）**；仅不可逆或高价值消费才弹阻断确认框。
   - 面板整体淡入淡出可用 `CanvasGroup.GroupTransparency`（要求祖先 `ZIndexBehavior = Sibling` 且面板尺寸静态），切忌用 `CanvasGroup` 包裹整个 HUD 或几十个动态格子。

## 2. 常青品质与审美标准

- **克制且有分量的微反馈**：按钮按下微缩（`0.95–0.98`）、悬停微抬（`1.04–1.06`）、面板弹出带轻微 `Back/Out` 过冲回弹，干脆利落不拖泥带水。
- **信息瞬时准确、动效服务可读性**：扣血瞬间玩家一眼看清剩余真实血量，同时通过 200 ms 残影直观感受刚吃下多大一管伤害。
- **尊重减弱动效（Reduced Motion）**：检测到 `GuiService.ReducedMotionEnabled` 时将位移动效切换为瞬切或柔和淡入，不强行高频震屏闪白。
- **不打断心流**：日常正向反馈全走轻量非阻塞 Toast，不弹“恭喜获得 10 金币 [确定]”这种打断战斗的垃圾模态框。

## 3. 量化参数与反模式

| 微交互 / 动效类型 | 推荐时长 | 缓动曲线（`TweenInfo`） | 关键数值与阈值 |
| :--- | :--- | :--- | :--- |
| 瞬时响应感知红线 | **< 100 ms** | — | 0.1–1 s 跟手；> 3 s 显卡顿 |
| 按钮按下反馈（Press） | **100–150 ms** | `Quad` / `Out` | `UIScale` 缩至 **`0.95–0.98`** |
| 按钮悬停反馈（Hover） | **150–200 ms** | `Quad` / `Out` | `UIScale` 放至 **`1.04–1.06`** 或边框高亮 |
| 面板展开 / 收起 | **200–300 ms** | `Quint` 或 `Back` / `Out` | 展开可用 `Back/Out` 微弹，收起用 `Quint/Out` |
| Toast 进出与停留 | **300 ms** 进/出 | `Quint` / `Out` | 停留 **2–5 s**（按阅读字数） |
| 扣血残影血条 | **200 ms** 停顿 → **250 ms** 追平 | `Quad` / `Quint` + `Out` | 前景第 0 帧瞬跳，残影延迟追平 |
| 受击血条微震 / 闪白 | 震动 **300 ms** / 闪白 **70 ms** | 指数衰减 | 闪白 ≈ 4 帧（60 fps）；Y 轴振幅 ≈ X 轴 1/3 |
| 回血预览条 | **150 ms** 停顿 → **500 ms** 涨满 | `Out` | 预览条先瞬跳至目标值 |
| 低血预警脉冲 | **2.5 Hz**（每 24 帧一峰） | `Sine` | `< 25%` 触发；色阶：绿→黄 `50–44%`，黄→红 `25–19%` |
| 经验条 / 进度条过渡 | **500 ms** | `Quint` / `Out` | `TweenInfo.new(0.5, Quint, Out)` |

**常见反模式**：
- **对文字的 `UIStroke.Thickness` 做 Tween 动画**：每帧强制引擎重新光栅化并缓存字形描边，导致严重掉帧与文字闪烁；应改为动画化 `UIStroke.Transparency`、`Color` 或 `UIScale`。
- **把 `Enum.EasingStyle.Bezier` 或 `Spring` 传进 `TweenInfo.new()`**：运行时会直接抛出错误。
- **把 `UICorner` 直接挂在 `ScrollingFrame` 上**：`ScrollingFrame` 不支持 `UICorner`，且普通 `Frame` 上的 `UICorner` 只裁切输入热区、**不裁切**子视觉元素。

## 4. 当前阶段（S1–S3）避坑要点

- **S1 — `CanvasGroup` 显存超限变成黑块/白板**：`CanvasGroup` 受客户端 `QualityLevel` 纹理上限约束，超出后整块区域直接渲染成空白或黑框；动态改尺寸还会每帧重建离屏纹理。只对静态尺寸的局部淡入面板临时使用，绝不包全屏 HUD。
- **S2 — 同属性并发 Tween 互相静默覆盖**：对同一对象的同一属性连续调用 `TweenService:Create():Play()` 会静默取消旧动画；务必按控件缓存活跃 `Tween` 并在新触发前显式 `:Cancel()`。
- **S2 — 数值跳动出现长小数（如 `124.999998`）与文字抖动**：必须 `math.round()` 取整并搭配等宽字体。
- **S3 — 同级多 `UIStroke` 未设 `ZIndex`**：同级多个 `UIStroke` 若 `ZIndex` 相同则渲染顺序未定义，叠层描边务必显式指定 `ZIndex`。

**黄金代码片段（Luau — 延迟扣血残影 + 按钮 `UIScale` 微弹 + 零实例金币滚动）**：
```luau
local TweenService = game:GetService("TweenService")
local RunService = game:GetService("RunService")
local GuiService = game:GetService("GuiService")

-- 1) 延迟扣血残影血条（前景瞬跳，残影停顿 200ms 后 250ms 追平）
local ghostTween: Tween?
local function updateHealthBar(liveBar: Frame, ghostBar: Frame, ratio: number)
	ratio = math.clamp(ratio, 0, 1)
	liveBar.Size = UDim2.fromScale(ratio, 1)
	if ghostTween then
		ghostTween:Cancel()
	end
	if GuiService.ReducedMotionEnabled then
		ghostBar.Size = UDim2.fromScale(ratio, 1)
		return
	end
	ghostTween = TweenService:Create(
		ghostBar,
		TweenInfo.new(0.25, Enum.EasingStyle.Quint, Enum.EasingDirection.Out, 0, false, 0.2),
		{ Size = UDim2.fromScale(ratio, 1) }
	)
	ghostTween:Play()
end

-- 2) 按钮 UIScale 微弹（不触发布局器重排）
local function bindButtonJuice(button: GuiButton)
	local scale = button:FindFirstChildOfClass("UIScale") or Instance.new("UIScale")
	scale.Parent = button
	local active: Tween?
	local function tweenScale(target: number, dur: number)
		if active then active:Cancel() end
		local t = if GuiService.ReducedMotionEnabled then 0 else dur
		active = TweenService:Create(scale, TweenInfo.new(t, Enum.EasingStyle.Quad, Enum.EasingDirection.Out), {
			Scale = target,
		})
		active:Play()
	end
	button.MouseEnter:Connect(function() tweenScale(1.05, 0.15) end)
	button.MouseLeave:Connect(function() tweenScale(1.0, 0.15) end)
	button.MouseButton1Down:Connect(function() tweenScale(0.96, 0.1) end)
	button.MouseButton1Up:Connect(function() tweenScale(1.02, 0.12) end)
end

-- 3) 零实例客户端滚动金币（配合 Enum.Font.Code 等宽字体防抖）
local displayedCoins, targetCoins = 0, 0
local function bindRollingCounter(coinLabel: TextLabel): RBXScriptConnection
	coinLabel.Font = Enum.Font.Code
	return RunService.RenderStepped:Connect(function(dt)
		if math.abs(targetCoins - displayedCoins) < 0.5 then
			displayedCoins = targetCoins
		else
			displayedCoins += (targetCoins - displayedCoins) * (1 - math.exp(-12 * dt))
		end
		coinLabel.Text = tostring(math.round(displayedCoins))
	end)
end
```

## 5. 专属实机验收红线

1. **连击扣血残影清晰连贯**：快速连续扣血 3 次，前景条帧级准确更新，残影条清晰展示累计损血并平滑回落，无 Tween 冲突卡死。
2. **微交互零布局抖动**：在 `UIListLayout` / `UIGridLayout` 中快速滑过并连点按钮，相邻按钮位置纹丝不动（证明走的是 `UIScale` 而非改 `Size`）。
3. **无文字描边闪烁与黑块**：动效期间文字边缘无闪烁掉帧，低画质档位下无 `CanvasGroup` 变黑或发糊现象。
4. **减弱动效开关生效**：开启系统减弱动效后，按钮与血条仍准确反馈状态且无晃动/闪烁。

## 6. 人类开发者教学与实战来源

- https://create.roblox.com/docs/reference/engine/datatypes/TweenInfo — Roblox 官方 `TweenInfo` 签名、默认值、只读约束及 `Bezier`/`Spring` 报错说明
- https://create.roblox.com/docs/reference/engine/enums/EasingStyle — Roblox 官方缓动曲线（`Quad`/`Quint`/`Back`/`Elastic`/`Bounce`/`Linear`）说明
- https://create.roblox.com/docs/reference/engine/classes/TweenService — Roblox 官方 `TweenService:Create`/`GetValue` 及同属性覆写行为
- https://create.roblox.com/docs/reference/engine/classes/CanvasGroup — Roblox 官方 `CanvasGroup` `Sibling` 约束与显存超限空白退化说明
- https://create.roblox.com/docs/reference/engine/classes/UIStroke — Roblox 官方 `UIStroke` 分层 `ZIndex` 及文字 `Thickness` 动画掉帧警告
- https://create.roblox.com/docs/reference/engine/classes/UICorner — Roblox 官方 `UICorner` 仅裁切输入与不支持 `ScrollingFrame` 说明
- https://create.roblox.com/docs/ui/appearance-modifiers — Roblox 官方 `UIGradient` 进度/扫光与外观修饰器文档
- https://create.roblox.com/docs/learn/more/rounded-corners — Roblox 工程团队解析 `CanvasGroup` 离屏纹理开销与圆角渲染机制
- https://www.spritecook.ai/blog/health-bar-ui-damage-trail-low-hp-warning — 血条延迟扣血残影量化标准（200 ms 停顿、250 ms 追平、70 ms 闪白、2.5 Hz 低血脉冲与 G→Y→R 色阶）
- https://egmatic.com/blog/how-to-make-your-game-feel-good — *Juice It or Lose It* 动效分层、40–80 ms 顿帧与防过度 Juice 原则
- https://robertcelt95.medium.com/micro-interactions-that-dont-annoy-the-3-second-rule-for-ui-animation-9881300cd187 — UI 微交互时长规范（<100 ms 瞬时、100–150 ms 点击、150–200 ms 悬停、300 ms Toast）
- https://medium.com/@shreeshashtha005/toast-notifications-vs-confirmation-pop-ups-why-both-matter-in-ux-38f759601a7f — 非阻塞 Toast 与高风险确认弹窗的 UX 边界
- https://devforum.roblox.com/t/help-with-numbervalue-tween/1267389 — Roblox 金币数值跳动 `math.round()` 防小数与客户端插值实践
- https://devforum.roblox.com/t/progress-bar-help/4424594 — Roblox `UIGradient.Offset` 进度条与 `Quint/Out` 0.5 s 缓动范式
