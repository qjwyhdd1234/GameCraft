# 布娃娃 Ragdoll、物理惯性、布料头发次级运动与关节限位（Ragdoll, Joint Limits & Secondary Motion）

本指南覆盖角色死亡/击飞布娃娃系统、关节解剖学角度限位、防抖动碰撞抑制以及披风/头发/尾巴的帧率无关次级物理运动。

## 1. 全流程步骤

1. **出生预构建、禁用而非销毁（Pre-build, Disable-Don't-Destroy）**：
   - 在角色出生（Spawn）时即预先为每个 `Motor6D` 创建对应的 `Attachment0`/`Attachment1`（直接读取 `motor.C0` / `motor.C1` 确保改骨架不偏移）、`BallSocketConstraint` 以及相邻肢体间的 `NoCollisionConstraint`，默认全部 `Enabled = false`。
   - 触发布娃娃时仅将 `Motor6D.Enabled = false`（绝不 `:Destroy()`），以便倒地起身时无损恢复动画控制。
2. **严格遵守进入与起身状态切换顺序**：
   - **进入布娃娃**：同一帧内先设置 `Humanoid.PlatformStand = true` 并调用 `Humanoid:ChangeState(Enum.HumanoidStateType.Physics)`（**严禁使用已废弃的 `HumanoidStateType.Ragdoll`**），**然后**再禁用 `Motor6D` 并启用 `BallSocketConstraint` 与 `NoCollisionConstraint`。顺序颠倒会让 Humanoid 控制器与物理求解器抢夺 1 帧，产生明显弹跳穿帮。
   - **恢复起身（Get-Up）**：禁用 `BallSocketConstraint` → 重新启用 `Motor6D` → `PlatformStand = false` → `Humanoid:ChangeState(Enum.HumanoidStateType.GettingUp)`。
3. **配置解剖学关节限位与轴对齐**：
   - 开启 `BallSocketConstraint.LimitsEnabled = true` 与 `TwistLimitsEnabled = true`，保证两侧 `Attachment.Axis`（黄轴）指向一致；扭转角由 `Attachment1` 与 `Attachment0` 的 **Y 轴夹角**决定。
   - 用 `NoCollisionConstraint`（直接填 `Part0`/`Part1`，无需 `Attachment`）屏蔽相邻肢体与饰品自碰撞；刚性装备/饰品优先使用 `RigidConstraint` 挂接到 `Attachment` 或 `Bone`。
4. **落地静止自动锚固与并发封顶（Settle-Then-Anchor）**：
   - 多数尸体仅在倒地后 **1–2 秒**内存在动态物理；监控根部速度，当 `AssemblyLinearVelocity.Magnitude < 0.5` 持续 **1.0 秒**后立即 `Anchored = true` 并禁用约束，将持续物理开销降至接近零。
   - 对 30 人服务器设置活跃布娃娃并发上限（如 **20 具**），超出时淘汰最旧尸体。
5. **帧率无关次级运动（披风 / 头发 / 尾巴）**：
   - 严禁写 `lerp(pos, target, 0.1)` 这类依赖帧率的插值；改用基于**半衰期（Half-Life）**的阻尼公式 `alpha = 1 - 2^(-dt / halfLife)` 或 Daniel Holden *Spring-It-On* 解析**临界阻尼弹簧（Critically Damped Spring）**实现无过冲跟随。
   - 头发/尾巴/围巾优先用 3–5 节 Verlet 弹簧骨链（带骨长约束与球/胶囊防穿模），旗帜优先用顶点波动，必要时再上真实布料模拟并按距离分 LOD。

## 2. 常青品质与审美标准

- **符合人体解剖学，拒绝“意大利面四肢”**：肩髋活动锥角宽、肘膝锥角窄且锁扭转，倒地后肢体自然垂落，不出现头颅 180° 反转或手肘反折。
- **物理求解稳定无抽搐**：相邻部件无自碰撞打架、无无限高频抖动、质量比合理（< 10:1），倒地后 1–2 秒内干脆停稳。
- **次级运动跨帧率手感一致**：30 fps 手机与 144 fps PC 上披风/马尾的飘动弹性与衰减速度完全一致，瞬移或冲刺时不抽风拉长。
- **性能与安全性兼顾**：仅纯装饰性尸体可下放客户端网络所有权，带状态/可复活角色的布娃娃必须维持权威安全边界。

## 3. 量化参数与反模式

**人体关节解剖学基准（AAOS）与布娃娃 `BallSocketConstraint` 建议限位**：

| 关节 | 解剖学参考活动度（AAOS） | 推荐 `UpperAngle` 锥角 | 扭转与稳定说明 |
| :--- | :--- | :--- | :--- |
| 颈部（Neck） | 屈/伸/侧屈 45°，旋转 ±80° | 适中收紧（禁用 180°） | 开启 `TwistLimitsEnabled` 防断头感 |
| 胸腰脊柱 | 屈 90°、伸/侧/旋 30° | 较肩髋更紧 | 开启扭转限位保持躯干整体感 |
| 肩部（Shoulder） | 屈 180°、展 160–180°、内/外旋 70–90° | **45°–90°** | 开启扭转限位 |
| 肘部（Elbow） | 屈 140–150°、伸 0° | **15°–30°** 窄锥角 | 开启扭转限位（Roblox 无单轴非对称限位） |
| 髋部（Hip） | 屈 120°、伸 20°、展 40° | **45°–90°** | 开启扭转限位 |
| 膝部（Knee） | 屈 135°、伸 0° | **15°–30°** 窄锥角 | 开启扭转限位 |
| 腕/踝（Wrist/Ankle） | 腕 60–80° / 踝 20–50° | 中/远距 LOD 可省略 | 避免 `5°–15°` 微小限位（易抖动，宁锁 `0°`） |

**物理求解与次级运动量化预算**：

| 参数项 | 推荐阈值 / 预算 | 说明 |
| :--- | :--- | :--- |
| 实时游戏布娃娃骨骼数 | **12–20 根** | 远少于 60–100+ 动画骨，中远距进一步减骨 |
| 动画 ↔ 物理混合时长 | 倒地 **0.15–0.25 s**；起身 **0.2–0.5 s** | 避免瞬间硬切失重感 |
| 相邻刚体质量比 | **< 10:1**（理想 2:1） | 超过 10:1 易引发约束抖动与穿模 |
| 布娃娃静止锚固判定 | `Velocity < 0.5` 持续 **1.0 s** | 满足后 `Anchored = true` 并禁用约束 |
| 单服活跃布娃娃上限 | **≤ 20 具**（30 人服基准） | 超出按 FIFO 淘汰最旧尸体 |
| 次级布料阻尼 / 拉伸率 | 阻尼 **0.3–0.5**；拉伸 **0%–5%** | 弹簧骨链长度误差 **< 1%**，零穿模 |
| 单角色次级运动耗时 | 弹簧骨链 **微秒级（µs）**；布料 **< 0.5 ms** | 优先弹簧骨链而非全网格布料模拟 |

**常见反模式**：
- **缺少 `NoCollisionConstraint`**：相邻肢体与帽子/护肩持续自碰撞，导致布娃娃在地面剧烈抽搐甚至飞天。
- **每帧重复调用 `ChangeState(Ragdoll)`**：触发已知死循环 Bug 反复派发 `Humanoid.Died`。
- **把可复活玩家布娃娃的网络所有权交给任意客户端**：外挂可直接篡改角色位置瞬移。

## 4. 当前阶段（S1–S3）避坑要点

- **S1 — `RequiresNeck = true` 导致非致命布娃娃瞬间暴毙**：禁用颈部 `Motor6D` 前，若只是击晕/击飞而非死亡，必须将 `Humanoid.RequiresNeck = false`，并统一改用 `Enum.HumanoidStateType.Physics`（绝不用已废弃的 `Ragdoll`）。
- **S1 — 玩家角色 `ChangeState` 所有权错位**：玩家角色的 `Humanoid:ChangeState(Enum.HumanoidStateType.Physics)` 应由**拥有该角色的客户端（LocalScript）**调用，服务端强制切换易产生同步抽搐；纯装饰性死亡尸体才适合交由客户端本地模拟。
- **S2 — `BallSocketConstraint` 不支持单轴非对称上下限**：Roblox 的 `BallSocketConstraint` 仅有对称锥角 `UpperAngle` 与 `TwistLowerAngle`/`TwistUpperAngle`；切勿设 `UpperAngle = 180` + `Twist = 0`（悬空时会产生剧烈回弹踢脚）。
- **S2 — 倒地时不处理 `MaxFrictionTorque`**：摩擦力矩为 0 时肢体像涂油一样无限滑溜，适当设置非零 `MaxFrictionTorque` 可大幅提升肉感与阻尼。
- **S3 — 依赖帧率的次级运动**：任何头发/披风脚本必须基于 `dt`（`1 - 2^(-dt / halfLife)`），并在角色单帧位移过大（如传送）时重置弹簧速度防鞭打拉长。

**黄金代码片段（Luau — 出生预构建布娃娃关节与安全切换顺序）**：
```luau
local JOINT_LIMITS: { [string]: { upper: number, tMin: number, tMax: number } } = {
	Neck = { upper = 35, tMin = -45, tMax = 45 },
	LeftShoulder = { upper = 75, tMin = -45, tMax = 45 },
	RightShoulder = { upper = 75, tMin = -45, tMax = 45 },
	LeftElbow = { upper = 25, tMin = -15, tMax = 15 },
	RightElbow = { upper = 25, tMin = -15, tMax = 15 },
	LeftHip = { upper = 70, tMin = -35, tMax = 35 },
	RightHip = { upper = 70, tMin = -35, tMax = 35 },
	LeftKnee = { upper = 25, tMin = -10, tMax = 10 },
	RightKnee = { upper = 25, tMin = -10, tMax = 10 },
}

local function prebuildRagdoll(character: Model)
	for _, desc in character:GetDescendants() do
		if desc:IsA("Motor6D") and desc.Part0 and desc.Part1 then
			local cfg = JOINT_LIMITS[desc.Name] or { upper = 45, tMin = -30, tMax = 30 }
			local a0 = Instance.new("Attachment")
			a0.CFrame = desc.C0
			a0.Parent = desc.Part0

			local a1 = Instance.new("Attachment")
			a1.CFrame = desc.C1
			a1.Parent = desc.Part1

			local socket = Instance.new("BallSocketConstraint")
			socket.Attachment0 = a0
			socket.Attachment1 = a1
			socket.LimitsEnabled = true
			socket.UpperAngle = cfg.upper
			socket.TwistLimitsEnabled = true
			socket.TwistLowerAngle = cfg.tMin
			socket.TwistUpperAngle = cfg.tMax
			socket.MaxFrictionTorque = 8
			socket.Enabled = false
			socket.Parent = desc.Part0

			local noCol = Instance.new("NoCollisionConstraint")
			noCol.Part0 = desc.Part0
			noCol.Part1 = desc.Part1
			noCol.Enabled = false
			noCol.Parent = desc.Part0
		end
	end
end

-- 进入非致命布娃娃（注意顺序：先 PlatformStand + Physics，再切约束）
local function setRagdollEnabled(character: Model, humanoid: Humanoid, enabled: boolean)
	if enabled then
		humanoid.RequiresNeck = false
		humanoid.PlatformStand = true
		humanoid:ChangeState(Enum.HumanoidStateType.Physics)
	end
	for _, desc in character:GetDescendants() do
		if desc:IsA("Motor6D") then
			desc.Enabled = not enabled
		elseif desc:IsA("BallSocketConstraint") or desc:IsA("NoCollisionConstraint") then
			desc.Enabled = enabled
		end
	end
	if not enabled then
		humanoid.PlatformStand = false
		humanoid:ChangeState(Enum.HumanoidStateType.GettingUp)
	end
end
```

## 5. 专属实机验收红线

1. **非致命击飞零暴毙**：连续触发 10 次击倒/起身，角色血量无异常归零，`Humanoid.Died` 不误触发，起身无骨架错位。
2. **落地无抽搐、无反折**：击飞落地后 1–2 秒内肢体自然停稳并自动锚固，无高频抖动、无手肘/膝盖反向折断。
3. **20 具尸体并发稳帧**：同屏触发 20 具布娃娃时物理帧耗时平稳，第 21 具生成时自动回收最旧实例。
4. **次级运动跨帧率一致**：30 fps 与 60+ fps 下披风/头发摆动自然，角色传送时不出现拉丝飞出。

## 6. 人类开发者教学与实战来源

- https://create.roblox.com/docs/reference/engine/classes/BallSocketConstraint — Roblox 官方 `BallSocketConstraint`（`UpperAngle`、`TwistLower/UpperAngle`、`MaxFrictionTorque`）API
- https://create.roblox.com/docs/physics/constraints/ball-socket — Roblox 官方 `BallSocketConstraint` 挂点轴对齐指南
- https://create.roblox.com/docs/reference/engine/classes/NoCollisionConstraint — Roblox 官方无 `Attachment` 部件级碰撞屏蔽 API
- https://create.roblox.com/docs/reference/engine/classes/RigidConstraint — Roblox 官方刚性挂接 `Attachment`/`Bone` API
- https://create.roblox.com/docs/reference/engine/enums/HumanoidStateType — Roblox 官方确认 `Ragdoll` 已废弃及推荐使用 `Physics`（16）
- https://create.roblox.com/docs/reference/engine/classes/Humanoid — Roblox 官方 `RequiresNeck` 与状态机说明
- https://simplified.media/guides/roblox-ragdoll-physics — Roblox 布娃娃工程指南（预构建、切换顺序、关节角度、静止锚固 `<0.5` 持续 1 s、20 具封顶与网络安全）
- https://mocaponline.com/blogs/mocap-news/ragdoll-physics-animation-guide — 跨引擎布娃娃骨架数（12–20）、混合时长（0.15–0.25 s / 0.2–0.5 s）与距离 LOD
- https://docs.unity.com/en-us/engine/6000.6/manual/physics-section/physics-overview/ragdoll/ragdoll-stability — Unity 官方布娃娃稳定性指标（质量比 <10:1、避开 5°–15° 小限位、10–20 迭代）
- https://gamedevsuperpowers.com/lessons/secondary-motion/ — 帧率无关半衰期阻尼公式 `1 - 2^(-dt/halfLife)`、弹簧骨链与布料预算
- https://openendedgroup.com/field4/movement_examples/ — Daniel Holden *Spring-It-On* 解析临界阻尼弹簧实现
- https://www.physio-pedia.com/Range_of_Motion_Normative_Values — AAOS 权威人体各关节活动度（ROM）参考表
- https://devforum.roblox.com/t/ragdoll-ballsocketconstraint-jittering/4537731 — Roblox 社区自碰撞引发 `BallSocketConstraint` 抖动复现与修复
- https://devforum.roblox.com/t/looping-humanoidchangestate-to-ragdoll-cause-death-to-fire-multiple-times/3609394 — 循环调用 `ChangeState(Ragdoll)` 引发重复死亡事件报告
- https://devforum.roblox.com/t/per-axis-ballsocketconstraint-limits/749163 — `BallSocketConstraint` 对称锥角限制与 `UpperAngle=180` 回弹分析
