# 步态循环、动作状态混合、AnimationPriority 与事件标记（Locomotion, Blending & Animation Events）

本指南面向角色移动、战斗动作状态机与程序化混合，整合 GDC 动画工业原则（Jonathan Cooper *Game Anim*、Dan Lowe / Ryan Duffin GDC Bootcamp）与 Roblox Studio `Animator` / `AnimationTrack` / `IKControl` 实战规范。

## 1. 全流程步骤

1. **确立“响应性 vs 预备动作”分工（Anticipation vs Responsiveness）**：
   - **玩家主动操作（跳跃、闪避、轻击）**：采用极短前摇（60 fps 下 2–4 帧，约 33–67 ms），优先让物理位移/判定立刻生效，再由动画姿态追随或混合，绝不让冗长动画锁死玩家决策。
   - **重击与敌人技能**：拉长可读性预备动作（Telegraph），给玩家留出识别、格挡或闪避的窗口。
2. **搭建 `Animator` 与轨道缓存池（严禁重复 `LoadAnimation`）**：
   - 在**服务端**创建 `Animator`（挂在 `Humanoid` 或 `AnimationController` 下）以确保网络同步能力；等 `Animator` 进入 `Workspace` 后再加载动画。
   - 玩家角色动画由**所属客户端**触发播放（引擎自动同步到服务端与其他客户端）；非玩家 NPC 动画若需全服同步则在**服务端**播放（或大规模群集纯客户端驱动）。
   - 始终通过 `Animator:GetTrackByAnimationId(animId)` 复用轨道或用表缓存，绝不在每次挥砍时重复调用 `Animator:LoadAnimation()`。
3. **规划逐关节优先级分层（`AnimationPriority` & 上半身遮罩替代方案）**：
   - Roblox 目前不提供 Unity Avatar Mask 式原生骨骼遮罩，但 `AnimationPriority` 是**逐关节（Per-Joint）**结算的：制作“边跑边挥砍/换弹”时，在上半身动作剪辑中**删除骨盆与双腿关键帧**，并以 `Action`–`Action4` 优先级播放，下半身会自动继续播放 `Movement`/`Idle`。
   - 换弹、挥砍、举枪等精准定位动作必须用 **Override（覆盖）**；呼吸、脊椎微晃等细微叠加才用 **Additive（叠加）**。
4. **步态同步与防滑步（Foot Sliding Prevention）**：
   - 依据地面实际速度动态缩放步态轨速度：`track:AdjustSpeed(groundSpeed / authoredStrideSpeed)`，或在 Walk/Run 之间用 `AdjustWeight(weight, fadeTime)` 按比例平滑过渡。
   - 在落脚帧打上 `KeyframeMarker`（如 `"FootStep"`）驱动脚步声与尘土；复杂斜坡或台阶通过 `IKControl`（`SmoothTime = 0.05`）将脚部吸附到射线命中的真实地面。
5. **用事件标记驱动战斗判定与特效（`GetMarkerReachedSignal`）**：
   - 在动作剪辑中埋入 `HitStart`、`HitEnd`、`VfxBurst`、`ComboCancel` 等 `KeyframeMarker`（可携带 `paramString`），运行时监听 `track:GetMarkerReachedSignal(name)`，彻底淘汰已废弃的 `KeyframeReached`。

## 2. 常青品质与审美标准

- **操作跟手优先于动画完整**：玩家随时可通过闪避、跳跃或移动取消后摇（Recovery），不因播放冗长收招动画产生“泥泞感”。
- **零滑步、零瞬切（No Foot Sliding / No Popping）**：步速与位移速度严丝合缝，姿态切换通过合理 `fadeTime` 平滑融合，不出现僵直滑行或 1 帧突跳。
- **动作层级互不打架**：下半身步态、上半身战斗、受击硬直与大招演出按优先级清晰分层，高优先级动作结束时能平滑淡出回退到底层步态。
- **声画判定帧对齐**：音效、粒子爆发与伤害判定盒由同一套动画事件标记驱动，杜绝写死 `task.wait(0.35)` 导致动作加速/减速后音画脱节。

## 3. 量化参数与反模式

**Roblox `Enum.AnimationPriority` 逐关节结算层级（从高到低，单关节累计权重达 `1.0` 即停止）**：

| 枚举名 | 数值 | 优先级（1 最高） | 推荐用途 |
| :--- | :---: | :---: | :--- |
| `Action4` | `5` | 1 | 最高覆盖：终结技、过场演出、强控眩晕、弹反 |
| `Action3` | `4` | 2 | 覆盖 `Action2`：受击硬直、打断动作 |
| `Action2` | `3` | 3 | 覆盖 `Action`：重击连段、翻滚闪避 |
| `Action` | `2` | 4 | 标准攻击、换弹、装备武器、表情动作 |
| `Movement` | `1` | 5 | 走、跑、冲刺、游泳、攀爬 |
| `Idle` | `0` | 6 | 自定义待机姿态 |
| `Core` | `1000` | 7（最低） | Roblox 默认角色动画与商店动画包 |

**混合时序与动作节奏基准**：

| 参数 / 节奏项 | 默认 / 推荐量化值 | 说明 |
| :--- | :--- | :--- |
| `Play(fadeTime, weight, speed)` 默认 | `fadeTime = 0.1s`, `weight = 1`, `speed = 1` | 权重在 `fadeTime` 内从 `0` 线性过渡到目标值 |
| `AdjustWeight(weight, fadeTime)` 默认 | `fadeTime = 0.1s` | 同优先级多条轨道按权重比例混合 |
| `Stop(fadeTime)` 默认 | `fadeTime = 0.1s` | 无论当前权重多少，均耗时完整 `fadeTime` 降至 `0` |
| 玩家跳跃前摇（60 fps） | **2–4 帧**（33–67 ms） | 完整跳跃弧线约 20–40 帧（30 fps 减半） |
| 常规落地缓冲（60 fps） | **4–8 帧**（67–133 ms） | 仅高空重摔才拉长缓冲 |
| 命中顿帧 Hitstop（60 fps） | **0–3 帧**（0–50 ms） | 命中瞬间同时冻结攻防双方动画 |
| 演出/全屏动作淡出回步态 | **0.2–0.5 s** | 避免回切 Idle/Movement 时生硬弹回 |
| `IKControl.SmoothTime` | **`0.05 s`**（`0` 为无平滑） | 临界阻尼弹簧收敛，无过冲抖动 |

**常见反模式**：
- **使用已废弃的 `Humanoid:LoadAnimation()` / `AnimationController:LoadAnimation()`**：官方已废弃，必须改用 `Animator:LoadAnimation()`。
- **上半身动作夹带腿部关键帧**：以 `Action` 播放时直接覆盖 `Movement`，导致角色边砍边像雕塑一样平移滑步。
- **用 `task.wait(固定秒数)` 代替 `GetMarkerReachedSignal`**：一旦通过 `AdjustSpeed` 调整攻速或施加 Hitstop，伤害判定与特效就会彻底错位。

## 4. 当前阶段（S1–S3）避坑要点

- **S1 — 重复 `Animator:LoadAnimation()` 触发 256 轨上限崩溃**：每次调用都会分配新 `AnimationTrack`，超过 256 条后新动画全部静默失效；务必用 `GetTrackByAnimationId` 或字典缓存复用。
- **S1 — 客户端本地创建 `Animator`**：在客户端 `Instance.new("Animator")` 加载的动画**永远不会**复制到其他玩家；`Animator` 必须由服务端创建。
- **S2 — 在 `Animator` 进入 `Workspace` 前调用 `LoadAnimation`**：因无法获取 `AnimationClipProvider` 会直接报错；需等待角色/NPC 挂载到 `Workspace` 后再加载。
- **S2 — 直接用 `==` 比较 `WeightCurrent` 与 `WeightTarget`**：二者为浮点数，需用 `math.abs(track.WeightCurrent - track.WeightTarget) < 0.001`；且对正在淡出的轨道再次调用 `Stop()`/`AdjustWeight()` 无效，须先 `Play()`。
- **S3 — 将 `IKControl.Weight = 0` 当作关闭开关**：`SmoothTime` 和 `Pole` 仍可能残余影响姿态；彻底关闭 IK 必须设 `ikControl.Enabled = false`。
- **S3 — 资产未加载完就读取 `track.Length`**：在资源就绪前 `Length` 返回 `0`，直接做除法会得到 `inf`/`nan`；须配合 `ContentProvider:PreloadAsync()` 或守卫 `if track.Length > 0`。

**黄金代码片段（Luau — 轨道复用、平滑混合与事件标记绑定）**：
```luau
local function getOrLoadTrack(animator: Animator, anim: Animation): AnimationTrack
	local existing = animator:GetTrackByAnimationId(anim.AnimationId)
	return existing or animator:LoadAnimation(anim)
end

local function playOrAdjust(track: AnimationTrack, fadeTime: number, weight: number, speed: number)
	if not track.IsPlaying then
		track:Play(fadeTime, weight, speed)
	else
		track:AdjustSpeed(speed)
		track:AdjustWeight(weight, fadeTime)
	end
end

local function bindCombatTrack(animator: Animator, attackAnim: Animation, onHitStart: (string) -> ())
	local track = getOrLoadTrack(animator, attackAnim)
	track.Priority = Enum.AnimationPriority.Action
	track:GetMarkerReachedSignal("HitStart"):Connect(onHitStart)
	-- Ended 在淡出完全结束后触发（区别于 Stopped 在播放主体结束时触发）
	track.Ended:Connect(function()
		-- 清理单次挥砍状态
	end)
	return track
end
```

## 5. 专属实机验收红线

1. **步态零滑步**：角色在 Walk / Run / Sprint 切换及斜坡行走时，脚底与地面相对滑动不明显，速度变化时动画播速同步自适应。
2. **上下半身并行无冲突**：边跑边挥砍或换弹时，双腿保持自然奔跑，上半身完整执行攻击动作且无骨盆锁死。
3. **高优动作准确打断与恢复**：受击（`Action3`）或眩晕（`Action4`）能立刻覆盖普通攻击（`Action`），结束后平滑淡出回到待机/移动。
4. **连击百次无轨泄漏**：连续触发 300 次以上动作后，控制台无 `AnimationTrack limit of 256` 报错，且 `HitStart` 判定时刻与武器视觉挥过帧完全一致。

## 6. 人类开发者教学与实战来源

- https://create.roblox.com/docs/reference/engine/enums/AnimationPriority — Roblox 官方 `AnimationPriority`（`Core` 到 `Action4`）逐关节优先级与权重结算规则
- https://create.roblox.com/docs/reference/engine/classes/Animator — Roblox 官方 `Animator` 与 `GetTrackByAnimationId` 轨道复用 API
- https://create.roblox.com/docs/reference/engine/classes/Animator/LoadAnimation — Roblox 官方客户端/服务端动画同步规则、Workspace 前置要求与防重复加载警告
- https://create.roblox.com/docs/reference/engine/classes/AnimationTrack — Roblox 官方 `Play(fadeTime, weight, speed)`、`AdjustWeight`、`Length` 加载时机与浮点权重说明
- https://create.roblox.com/docs/reference/engine/classes/AnimationTrack/Stop — Roblox 官方 `Stop(fadeTime)` 完整淡出行为与已淡出轨道注意事项
- https://create.roblox.com/docs/animation/events — Roblox 官方 `KeyframeMarker` 与 `GetMarkerReachedSignal` 事件驱动规范
- https://create.roblox.com/docs/reference/engine/classes/IKControl — Roblox 官方 `IKControl`（`SmoothTime=0.05`、`Enabled=false`、`Priority`）API
- https://create.roblox.com/docs/reference/engine/classes/Humanoid/LoadAnimation — Roblox 官方废弃 `Humanoid:LoadAnimation()` 迁移公告
- https://create.roblox.com/docs/reference/engine/classes/AnimationController/LoadAnimation — Roblox 官方废弃 `AnimationController:LoadAnimation()` 迁移公告
- https://devforum.roblox.com/t/animation-blend-masks/2960523 — Roblox 社区确认当前无原生 Blend Mask 及逐关节剪辑分层替代实践
- https://www.gamedeveloper.com/production/the-12-principles-of-animation-in-video-games — 游戏化 12 动画原则（玩家短前摇响应 vs 敌人长前摇预告）
- https://gdcvault.com/play/1023114/Animation-Bootcamp-The-Animate-Button — GDC 2016 Dan Lowe（Adjustment Blending 叠加调整混合）
- https://gdcvault.com/play/1020024/Animation-Bootcamp-Using-the-Power — GDC 2014 Ryan Duffin（Layered Animation 分层动画架构）
- https://mocaponline.com/blogs/mocap-news/platformer-animation-guide — 60 fps 动作帧数基准（跳跃前摇 2–4 帧、落地缓冲 4–8 帧、Hitstop 0–3 帧）
- https://mocaponline.com/blogs/mocap-news/animation-layers-guide — Override vs Additive 分层原则与 0.2–0.5 s 演出回切混合时长
