# UI 渲染性能、CanvasGroup 显存预算、Draw Call 与状态驱动架构（UI Performance, Virtualization & State Management）

本指南聚焦中大型游戏 UI 在移动端与低端设备上的帧率与显存守卫：严控 `CanvasGroup` 离屏纹理预算、100+ 物品虚拟化滚动对象池、消除逐帧布局重排（Reflow）、世界空间 UI 距离剔除以及状态驱动与连接防泄漏架构。

## 1. 全流程步骤

1. **严控 `CanvasGroup` 离屏纹理预算与生命周期**：
   - `CanvasGroup` 将子树合成为一张上限 **`1024×1024 px`** 的离屏 GPU 纹理（仅在祖先 `ZIndexBehavior = Sibling` 时生效，且强制 `ClipsDescendants = true`）。
   - **严禁**把整屏 `ScreenGui` 包进 `CanvasGroup`，**严禁**每帧动态改变其尺寸（触发逐帧重分配显存），且**`Visible = false` 不会释放显存**；仅在局部面板做整体淡入/淡出期间临时挂入，或用完直接销毁。
2. **对 100+ 物品列表实施“虚拟化滚动 + 固定槽位对象池”**：
   - 面对 200–10,000 件背包/图鉴/排行榜项，绝不一次性克隆全部卡片。
   - 依据 `ScrollingFrame.CanvasPosition.Y`、`AbsoluteWindowSize.Y` 与固定行高实时算出当前可见索引 `[firstIdx, lastIdx]`，仅维护约 **24–40 个复用槽位**（可见行数 + 1–2 缓冲行），滚动时原地重绑定数据与坐标；筛选排序一律在纯 Luau 数据数组上完成，绝不遍历几百个 UI 实例反复开关 `Visible`。
3. **消灭逐帧 `UIListLayout` 重排与贴图显存浪费**：
   - 禁止在 `RenderStepped`/`PreRender` 中每帧无条件写入 `Text`、`Size`、`Visible` 或 `CanvasSize`（触发 `UpdateUILayouts` 重算并击穿 `LayerCollector` 缓存），改为**数据变更驱动（Dirty Check）**。
   - 大量小图标合并进图集（Sprite Sheet），用 `ImageRectOffset` / `ImageRectSize` 切分以减少 Draw Call；小图标贴图控在 `≤ 256×256`，大图 `≤ 512×512`（显存只看像素面积：`800×800` 阴影 PNG ≈ 2.5 MB，`1024²` = 4× `512²`）。
4. **给所有世界空间 UI（`BillboardGui` / `SurfaceGui`）加上距离剔除**：
   - `BillboardGui.MaxDistance` 默认为 `0`/`inf`（全图无限远渲染！），必须按场景设明确上限（如 50–150 studs）；`SurfaceGui.MaxDistance` 默认 `1000` studs，室内屏幕应下调并合理控制 `PixelsPerStud`。
   - 所有非交互世界标签统一设 `Active = false`，减少无谓输入命中检测。
5. **采用状态驱动架构与严格 `Destroying` 清理防泄漏**：
   - 复杂系统推荐采用声明式状态驱动（如 `react-lua` / `Fusion`）或在 `StarterPlayerScripts` 中按「数据 Store → 渲染器 → 控制器」解耦，不写千行过程式单脚本。
   - 所有 `RBXScriptConnection` 集中登记到清理表（Maid/Trove），在 `gui.Destroying:Once(...)` 与 `Players.PlayerRemoving` 时彻底 `Disconnect()` 并清空以玩家为键的缓存表，杜绝 `LuaHeap` 与 `InstanceCount` 泄漏。

## 2. 常青品质与审美标准

- **万件背包与零散面板同等丝滑**：无论背包有 10 件还是 5,000 件物品，打开瞬间无卡顿、快速拖动滚动条稳定 60 FPS。
- **低端手机无糊屏、无黑块**：不滥用 `CanvasGroup` 导致低画质档位下文字发虚或显存爆掉变黑框，用合理层级与小图集兼顾美观与低显存。
- **零内存与连接泄漏**：连续开关界面 100 次或多次重生后，开发者控制台的 `LuaHeap`、`InstanceCount` 与 `PlaceScriptMemory` 平稳回落不单调上涨。
- **清晰的数据单向流**：玩法状态与 UI 表现解耦，数据变一次界面刷一次，排查 Bug 有迹可循。

## 3. 量化参数与反模式

| 性能指标 / 资源 | 量化上限 / 阈值 | 工程影响与监控手段 |
| :--- | :--- | :--- |
| `CanvasGroup` 单纹理硬上限 | **1024 × 1024 px** | 移动端低画质（Quality ≤ 3）下 >512 px 即降采样发糊；爆显存变空白/黑块且无脚本回调 |
| `CanvasGroup` 引擎遥测浪费 | **~60%** 仅用于圆角裁切 | 无需淡入/染色时勿滥用 `CanvasGroup` |
| 非压缩 UI 贴图显存开销 | `800×800` PNG ≈ **2.5 MB**；`1024²` = **4×** `512²` | 与磁盘 PNG 压缩体积无关，严控像素面积 |
| UI 图标分辨率预算 | 小图标 **≤ 256×256**；常规大图 **≤ 512×512** | 多个小图标用图集 + `ImageRectOffset/Size` 合批 |
| 虚拟化滚动槽位池规模 | **~24–40 个复用槽位** | 可流畅承载 **100–100,000+** 条数据 |
| `BillboardGui.MaxDistance` | 默认 **`0`/`inf`**（无限远） | 必须显式封顶（如 **50–150 studs**） |
| `SurfaceGui.MaxDistance` | 默认 **`1000` studs** | 室内屏幕建议收紧至 **60–150 studs** |
| 性能排查指标 | `Shift+F2`、`render/renderUITexture`、`LuaHeap`、`InstanceCount` | 定位 UI 纹理爆内存、Draw Call 过高与连接泄漏 |

**常见反模式**：
- **整个 `ScreenGui` 套一层 `CanvasGroup` 做淡入**：瞬间撞 `1024×1024` 纹理上限，低画质手机全屏文字发糊，多弹几个窗口直接整块变黑。
- **用 `Visible = false` 隐藏 20 个 `CanvasGroup` 面板**：离屏显存完全不释放，后台持续吃爆移动端 VRAM。
- **一次性生成 500 个 `ScrollingFrame` 物品格子**：打开背包卡顿数百毫秒，每次筛选触发 500 次布局重排。

## 4. 当前阶段（S1–S3）避坑要点

- **S1 — `CanvasGroup` 显存泄漏与无预警黑块**：Roblox 当前不暴露 `ExceededMemoryCap` 属性给脚本检测，所以必须从架构上把关：同一时刻活跃 `CanvasGroup` 数量极小、尺寸静态、隐藏后销毁或拆出。
- **S1 — `ScrollingFrame` 大列表未虚拟化**：超过 60–100 项的背包/商店/排行榜必须走固定槽位池虚拟化，绝不 `for i = 1, 500 do template:Clone() end`。
- **S2 — `RenderStepped` 中无条件写 `label.Text = ...`**：即使字符串没变，频繁触碰属性也会引发多余桥接与潜在重排；写入前先做值相等判断 `if nextText ~= lastText then`。
- **S2 — 遗忘 `Deferred` 信号模式下 `Destroying` 时序**：在 `Deferred` 信号行为下，`Destroying` 回调执行时实例可能已处于销毁态，清理代码只应 `Disconnect()` 连接和清表，不要再读写已销毁子对象属性。
- **S3 — 到处堆 `800×800` PNG 阴影贴图**：每张吃 ~2.5 MB 显存，优先使用小尺寸 9-Slice（`SliceCenter`）或原生程序化 `UIShadow`。

**黄金代码片段（Luau — 虚拟化滚动槽位池 + `Destroying` 零泄漏清理）**：
```luau
-- 1) 虚拟化 ScrollingFrame 槽位池（100–10,000+ 条数据恒定仅用 ~24–40 槽位）
local function bindVirtualizedList<T>(
	scroll: ScrollingFrame,
	items: { T },
	rowHeight: number,
	pool: { Frame },
	renderRow: (slot: Frame, item: T, index: number) -> ()
): RBXScriptConnection
	scroll.AutomaticCanvasSize = Enum.AutomaticSize.None
	scroll.CanvasSize = UDim2.fromOffset(0, #items * rowHeight)

	local function refresh()
		local viewH = scroll.AbsoluteWindowSize.Y
		local offsetY = scroll.CanvasPosition.Y
		local firstIdx = math.max(1, math.floor(offsetY / rowHeight) + 1)
		local lastIdx = math.min(#items, math.ceil((offsetY + viewH) / rowHeight) + 1)

		for i, slot in pool do
			local idx = firstIdx + (i - 1)
			if idx <= lastIdx then
				slot.Position = UDim2.fromOffset(0, (idx - 1) * rowHeight)
				slot.Visible = true
				renderRow(slot, items[idx], idx)
			else
				slot.Visible = false
			end
		end
	end

	refresh()
	return scroll:GetPropertyChangedSignal("CanvasPosition"):Connect(refresh)
end

-- 2) 集中清理 RBXScriptConnection 防止 LuaHeap 泄漏
local function bindCleanupOnDestroy(gui: GuiObject, connections: { RBXScriptConnection })
	gui.Destroying:Once(function()
		for _, conn in connections do
			if conn.Connected then
				conn:Disconnect()
			end
		end
		table.clear(connections)
	end)
end
```

## 5. 专属实机验收红线

1. **低画质零糊屏零黑块**：将 Studio 画质调至最低档（Level 1–3）实测全部 HUD 与弹窗，文字锐利无发糊，无 `CanvasGroup` 变黑/空白现象。
2. **大列表瞬开稳帧**：向背包/排行榜灌入 500 条测试数据，打开界面与极速上下拖动期间帧率平稳，场景中实际格子实例数恒定在槽位池上限（≤ 40）以内。
3. **反复开关零内存泄漏**：连续打开关闭商店/背包 50 次，开发者控制台 `InstanceCount` 与 `LuaHeap` 回归基线无持续爬升。
4. **世界 UI 全量封顶**：核查所有 `BillboardGui` 与 `SurfaceGui` 均设置了明确 `MaxDistance`（无 `0`/`inf`），非交互标签 `Active = false`。

## 6. 人类开发者教学与实战来源

- https://create.roblox.com/docs/reference/engine/classes/CanvasGroup — Roblox 官方 `CanvasGroup`（`Sibling` 约束、显存上限、空白退化与静态尺寸建议）API
- https://create.roblox.com/docs/learn/more/rounded-corners — Roblox 工程团队深度解析（`1024×1024` 纹理上限、~60% 裁切浪费、800×800 PNG ≈ 2.5 MB 显存与原生 `UIShadow`）
- https://create.roblox.com/docs/performance-optimization/improve — Roblox 官方性能优化指南（贴图分辨率 256²/512²、图集合批、避免 `RenderStepped` 重排与内存泄漏治理）
- https://create.roblox.com/docs/reference/engine/classes/BillboardGui/MaxDistance — Roblox 官方 `BillboardGui.MaxDistance` 默认 `0`/`inf` 无限远说明
- https://create.roblox.com/docs/reference/engine/classes/SurfaceGui/MaxDistance — Roblox 官方 `SurfaceGui.MaxDistance` 默认 1000 studs 距离剔除说明
- https://create.roblox.com/docs/ui/in-experience-containers — Roblox 官方世界空间 UI 容器性能与使用指南
- https://create.roblox.com/docs/reference/engine/classes/GuiObject/Active — Roblox 官方 `Active` 输入拦截控制 API
- https://create.roblox.com/docs/reference/engine/classes/Instance/Destroying — Roblox 官方 `Destroying` 清理钩子与 `Deferred` 信号时序说明
- https://devforum.roblox.com/t/canvasgroups-are-blurry-when-set-to-1010/2136621 — 开发者实测 `CanvasGroup` 全屏模糊阈值与 `render/renderUITexture` MicroProfiler 指标
- https://devforum.roblox.com/t/canvasgroup-makes-its-content-low-quality-at-certain-sizes-and-graphics-level-3-or-below/2946471 — 实测画质 ≤ 3 时 `CanvasGroup` 低清降采样触发条件
- https://devforum.roblox.com/t/using-many-canvasgroups-is-unworkable-until-proper-memory-management-methods-are-implemented/3502537 — 实证 `Visible = false` 不释放 `CanvasGroup` 显存导致后续面板空白
- https://devforum.roblox.com/t/having-several-canvasgroup-objects-active-at-once-breaks-rendering-with-no-real-defined-limit/3930525 — 多 `CanvasGroup` 超显存变黑/空白且无脚本检测信号分析
- https://devforum.roblox.com/t/how-do-i-optimize-a-scrolling-frame-for-over-1000-frames/952022 — Roblox 1,000+ 项 `ScrollingFrame` 虚拟化槽位池实战方案
- https://devforum.roblox.com/t/how-to-react-roblox/2964543 — `react-lua` 声明式状态驱动 UI 架构实践
