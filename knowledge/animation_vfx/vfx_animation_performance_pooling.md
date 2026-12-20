# 动画与特效性能预算、粒子过绘剔除、对象池与跨端降级（VFX & Animation Performance, Overdraw & Pooling）

本指南聚焦实机 60 FPS 帧预算守卫，覆盖 GPU 透明过绘（Overdraw / Fill-Rate）控制、服务端零视觉实例原则、客户端对象池、`Animator` 256 轨防泄漏以及 MicroProfiler 性能定位。

## 1. 全流程步骤

1. **贯彻“服务端算逻辑、客户端播特效”架构（Server-Thin Replication）**：
   - 服务端仅计算命中、坐标与冷却，通过轻量 `RemoteEvent` 下发 `{effectId, origin, normal}`；**严禁在服务端创建粒子爆炸、受击火花或运行 `TweenService`**（服务端 Tween 每帧同步属性变化，既卡顿又吃爆带宽）。
   - 大规模装饰性 NPC 群集的 `Animator` 同样可纯客户端创建并结合距离剔除驱动，彻底消除服务端动画与同步压力。
2. **先控 GPU 过绘（Overdraw），再控粒子数量**：
   - 粒子数量少不代表不卡：在移动端，叠放 30–50 颗超大尺寸（`Size = 15–20`）的半透明烟雾粒子会让 GPU 对同一屏幕像素反复着色数十次，瞬间打满填充率（Fill-Rate）。
   - 收紧透明贴图裁切边距（减少纯透明死区），用小尺寸高对比粒子或硬切/滚屏网格替代大面积半透明烟雾层。
3. **高频 VFX 与投射物全面对象池化（CFrame Parking）**：
   - 避免高频 `Instance.new()` / `:Destroy()` 引发 GC 与渲染树重建；参考 `PartCache` 范式，启动时预克隆模板部件，闲置时将部件停泊到极远坐标（如 `CFrame.new(0, 1e6, 0)`，不反复改 `Parent`），需要时取出定位并 `Emit(n)`，寿命结束后归还池中（批量迁移可配合 `workspace:BulkMoveTo()`）。
   - 高频弹道/粒子绝不依赖 `Debris:AddItem()`（引擎硬封顶 1,000 个队列，超限会直接提前抹杀仍在飞行的对象）。
4. **客户端视距剔除与 `Animator` 轨道复用**：
   - 客户端在收到特效广播后，先检查 `(cameraPos - effectPos).Magnitude <= cullDistance`（例如战斗微粒 160–200 studs），超距直接跳过发射。
   - 统一封装 `animator:GetTrackByAnimationId(id) or animator:LoadAnimation(anim)`，杜绝 256 轨溢出；需要 Hitstop 或慢动作时调整 `ParticleEmitter.TimeScale`（`0.0` 冻结至 `1.0` 正常）而非销毁重建。
5. **跨端验收与 MicroProfiler 定位（勿手动劫持画质档位）**：
   - **不要**在脚本中读取 `UserGameSettings.SavedQualityLevel` 来手写画质开关（Roblox 官方明确警告这会干扰引擎自带的自动画质降级机制）。
   - 在 Studio 分别切换最低与最高 `Editor Quality Level` 测试，并在真机低端移动设备上检查 `Shift+F2` 与 MicroProfiler 关键标签：`Perform/Scene/UpdateView`、`Perform/Scene/RenderView`、`stepAnimation`、`updateInvalidatedFastClusters`（> 4 ms 即异常）、`ProcessPackets`。

## 2. 常青品质与审美标准

- **60 FPS 稳帧底线（16.67 ms / 帧）**：团战满技能爆发时帧率平滑无骤降，瞬时批量初始化/生成拆分为 `< 5 ms` 切片跨帧执行。
- **低过绘依然有冲击力**：靠清晰的色彩/明度对比与“快入慢出”节奏出效果，而非无脑把 `Rate` 拉满、把 `Size` 放大铺满整个屏幕。
- **零实例与零内存泄漏**：长时间游玩（30 分钟以上）后 `InstanceCount` 与 `LuaHeap` 保持平稳锯齿回收，无孤儿粒子部件、无断开前未清理的 `RBXScriptConnection`。
- **尊重引擎自动降级，做好距离剔除**：不与引擎画质系统对抗，只用合理的摄像机距离剔除与对象池上限守住移动端体验。

## 3. 量化参数与反模式

| 系统 / 指标 | 硬上限 / 目标预算 | 跨端说明与排查要点 |
| :--- | :--- | :--- |
| 60 FPS 单帧总预算 | **16.67 ms / 帧** | 重负载初始化拆分为 `< 5 ms` 切片（`task.wait()` / Parallel Luau） |
| 基准移动端渲染参考 | **< 1,000 Draw Calls**，**< 1,000,000 tris** | 通过 `Shift+F2` 在目标基准真机测量（Studio 模拟器同时跑服+客会高估内存） |
| `ParticleEmitter.Rate` 上限 | 桌面 **400/s**；移动 **100/s** | 同时存活粒子数 ≈ `Rate × Lifetime`；`Lifetime` 封顶 **20 s** |
| `ParticleEmitter.FlipbookFramerate` | **≤ 30 FPS** | 低内存移动设备会自动停用 Flipbook |
| `ParticleEmitter.TimeScale` | `0.0`（冻结）– `1.0`（正常） | 用于顿帧/子弹时间，零实例开销 |
| `Debris` 队列硬上限 | **1,000 个对象**（默认寿命 `10 s`） | 超限立刻销毁最旧对象；`MaxItems`/`addItem` 已废弃 |
| `Animator` 轨道上限 | **256 个 `AnimationTrack` / Animator** | 超限直接报错且新动画无法播放 |
| 引擎最低画质可视距离 | **≥ 500 studs** | 即使最低画质下地形水仍半透明、`Beam` 段数不减 |
| `updateInvalidatedFastClusters` 警戒线 | **> 4 ms** | 信号：高频创建/缩放角色、或每帧改 `Motor6D.C0/C1` 触发网格簇重建 |
| `PartCache` 对象池实测收益 | `0.006–0.007 ms` vs 非池化 `0.014 ms` | `ON_RAY_HIT` 提速约 2×，大幅减少 GC 抖动 |

**常见反模式**：
- **团战堆叠 50 颗 `Size = 20` 半透明烟雾**：三角面很少但像素填充率爆表，手机端瞬间掉到 15 FPS。
- **服务端跑 `TweenService` 与创建特效**：网络 `ProcessPackets` 飙升，客户端画面呈阶梯式卡顿。
- **把 `Debris:AddItem` 当成万能垃圾桶**：弹幕/连击高峰期一旦突破 1,000 个，正在飞行的关键特效和投射物会凭空蒸发展现穿帮。

## 4. 当前阶段（S1–S3）避坑要点

- **S1 — 服务端生成纯视觉 VFX**：任何爆炸、受击火花、残影、数字飘字必须在客户端本地池化生成；服务端只发极小载荷的 `RemoteEvent`。
- **S1 — 超大半透明粒子过绘杀手**：审查所有 `ParticleEmitter` 的 `Size` 与 `Rate × Lifetime`，禁止大面积全屏半透明叠层；必须做大范围雾效时改用 `Lighting.Atmosphere` 或低层数滚屏网格。
- **S1 — 孤儿部件与事件连接泄漏**：开启 `Workspace.PlayerCharacterDestroyBehavior` 并确保玩家离开/角色死亡时 `Disconnect()` 所有动画/特效监听，避免 `LuaHeap` 持续攀升。
- **S2 — 每帧改 `JointInstance.C0/C1` 或缩放化身**：直接导致 `updateInvalidatedFastClusters > 4 ms`；程序化骨骼偏移一律改写 `Motor6D.Transform`，频繁刷怪的 NPC 采用对象池复用。
- **S2 — 每次攻击重复 `Animator:LoadAnimation()`**：必踩 256 轨上限雷区，必须通过 `GetTrackByAnimationId` 或缓存表复用。
- **S3 — 脚本手改画质对抗 `SavedQualityLevel`**：官方明确反模式；改为在客户端做摄像机距离剔除与对象池硬上限。

**黄金代码片段（Luau — 客户端视距剔除 + CFrame 停泊对象池 + MicroProfiler 埋点）**：
```luau
local PARK_CF = CFrame.new(0, 1e6, 0)
local CULL_DIST = 180
local MAX_POOL_SIZE = 48

local pool: { BasePart } = {}

local function emitImpactPooled(vfxFolder: Folder, templatePart: BasePart, pos: Vector3, count: number)
	local cam = workspace.CurrentCamera
	if not cam or (cam.CFrame.Position - pos).Magnitude > CULL_DIST then
		return
	end

	debug.profilebegin("VFX_EmitPooled")
	local part = table.remove(pool)
	if not part then
		part = templatePart:Clone()
		part.Anchored = true
		part.CanCollide = false
		part.CanQuery = false
		part.CanTouch = false
		part.Parent = vfxFolder
	end

	part.CFrame = CFrame.new(pos)
	local emitter = part:FindFirstChildOfClass("ParticleEmitter")
	if emitter then
		emitter.TimeScale = 1
		emitter:Emit(count)
		task.delay(emitter.Lifetime.Max + 0.05, function()
			part.CFrame = PARK_CF
			if #pool < MAX_POOL_SIZE then
				table.insert(pool, part)
			else
				part:Destroy()
			end
		end)
	end
	debug.profileend()
end
```

## 5. 专属实机验收红线

1. **高频爆发稳帧且零服务端视觉流量**：连续释放 20 次范围技能时，MicroProfiler 中 `Perform/Scene/UpdateView`、`stepAnimation` 与 `updateInvalidatedFastClusters` 无 > 4 ms 异常尖峰，服务端 `Send` 带宽无特效级联增长。
2. **超距自动剔除**：摄像机拉远至 > 180 studs 时，装饰性爆发粒子不再消耗客户端发射开销。
3. **对象池复用与内存平稳**：高频发射 500 次特效后，`vfxFolder` 子实例数稳定在 `MAX_POOL_SIZE` 以内，`InstanceCount` 与 `LuaHeap` 不呈单调上涨。
4. **高低画质双通过**：在 Studio 最低与最高 `Editor Quality Level` 下技能核心轮廓均清晰可读，且控制台无 `256 AnimationTrack` 报错。

## 6. 人类开发者教学与实战来源

- https://create.roblox.com/docs/effects/particle-emitters — Roblox 官方粒子性能上限（桌面 400/s、移动 100/s、20 s 寿命、30 FPS Flipbook、过绘与低内存自动降级）
- https://create.roblox.com/docs/reference/engine/classes/ParticleEmitter/TimeScale — Roblox 官方 `ParticleEmitter.TimeScale`（0–1 顿帧/慢动作）API
- https://create.roblox.com/docs/reference/engine/classes/Debris — Roblox 官方 `Debris` 1,000 对象硬上限与 `MaxItems`/`addItem` 废弃说明
- https://devforum.roblox.com/t/partcache-for-all-your-quick-part-creation-needs/246641 — 开源 `PartCache` CFrame 停泊对象池与 MicroProfiler 实测基准（`0.006 ms` vs `0.014 ms`）
- https://create.roblox.com/docs/reference/engine/classes/Animator/LoadAnimation — Roblox 官方客户端/服务端动画同步与防重复加载说明
- https://create.roblox.com/docs/reference/engine/classes/Animator — Roblox 官方 `Animator:GetTrackByAnimationId` 轨道复用 API
- https://devforum.roblox.com/t/animationtrack-limit-of-256-tracks-for-one-animator-exceeded-new-animations-will-not-be-played/3846699 — Roblox 社区确认单 `Animator` 256 条 `AnimationTrack` 硬上限
- https://create.roblox.com/docs/performance-optimization/improve — Roblox 官方性能优化指南（客户端 VFX/Tween/NPC 动画、`FastCluster > 4 ms`、MicroProfiler 埋点、内存泄漏治理）
- https://create.roblox.com/docs/performance-optimization/design — Roblox 官方性能设计指南（16.67 ms 帧预算、基准 Draw Call/面数、500 studs 最小视距、禁止脚本对抗 `SavedQualityLevel`）
- https://create.roblox.com/docs/tutorials/curriculums/environmental-art/optimize-your-experience — Roblox 官方透明粒子过绘（Overdraw）优化教程
- https://fyrosgamesstudio.com/industry/game-vfx-performance-budgeting — 实时游戏 VFX 性能预算与 GPU 填充率/过绘优先原则
