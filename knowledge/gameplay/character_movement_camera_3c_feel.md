# Skill: 3C 操控手感、角色移动、跳跃与相机控制（3C Movement, Jump Physics & Camera Feel）

> **适用场景**：开发或调优角色移动、跳跃/二段跳/攀爬/冲刺、第一/第三人称相机、锁敌镜头、跨端输入（键鼠/手柄/触屏）及平台操控手感时使用。目标是将人类设计师的**闭式跳跃曲线、双侧时间/空间宽容度、防穿墙弹簧臂相机与帧率无关积分**转化为可直接落地的工程代码与量化参数。

## 1. 全流程步骤（Full Workflow）

1. **用设计师语义参数推导跳跃物理（Closed-Form Jump Arc）**：严禁直接盲调重力 `g` 与初速度 `v0`。先定**目标跳跃高度 $h$**（studs/m）与**上升至顶点时长 $t_a$**（秒），用闭式公式反推：$g = \frac{2h}{t_a^2}$、$v_0 = \frac{2h}{t_a}$（或用冲刺水平半程 $x_h$ 与跑速 $v_x$ 反推：$g = \frac{2hv_x^2}{x_h^2}$、$v_0 = \frac{2hv_x}{x_h}$），保证调“利落度”时不破坏关卡可达距离。
2. **注入非对称重力、顶点悬停与可变跳高**：上升段使用基准重力；到达顶点 `vy <= 0` 后切换**下落重力倍率 `m = 1.5–3.0×`**（下落时长缩至 $t_a / \sqrt{m}$）消除漂浮感；按住跳跃键经过顶点附近可施加 **`0.5×` 悬停重力**增加微操窗口；松开跳跃键且仍在上升时做**单次速度截断（`vy *= 0.3–0.5`）**实现精准短跳。
3. **补齐双侧宽容机制（Coyote Time + Input Buffer + Corner Correction）**：离地后保留 `0.1 s` **土狼时间（Coyote Time）**、落地前提前 `0.1 s` 预存**输入缓冲（Jump Buffer）**；上升顶到平台边缘或横向冲刺擦边时，若偏移量严格小于阈值（如 `1/8–1/2` 格宽）即可脱困则自动顺滑纠正滑过（Corner Correction）。触发土狼跳时必须**赋值** `vy = v0` 而非叠加残余下落速度。
4. **搭建防穿模弹簧臂相机与平滑分频（3C Camera Stack）**：第三人称相机从角色挂点向目标位置发射**球体/胶囊体扫描（Spherecast/Shapecast，而非细射线）**，遇墙立即缩臂防穿模、离开后平滑回弹；分离**位置阻尼**与**旋转阻尼**，钳制俯仰角（`-60°` 到 `+80°`）；结合死区窗口、前进预瞄（Look-Ahead）与平滑权重兴趣点（POI）。所有自定义相机更新必须通过 `RunService:BindToRenderStep` 按明确整数优先级绑定。
5. **跨端输入解耦与实机手感回归**：使用 `ContextActionService` 或 Roblox 新一代 **Input Action System（`InputContext` + `InputAction`）** 解耦业务与按键，自动生成/映射移动触屏按钮与手柄摇杆死区；在 30 / 60 / 144 Hz 不同帧率下核查跳跃顶点高度一致与无相机 1 帧抖动。

## 2. 常青品质与审美标准（S4/S5-Ready）

- **操控响应“比真实物理更宽容”**：玩家评价“手感好”往往源于底层隐式容错（土狼时间、输入缓冲、边缘纠正、顶点滞空），只要时间窗不长到让人察觉“在空中凭空起跳”，宽容就是公平感本身。
- **速度与视角解耦清晰**：第三人称双摇杆/动作游戏中，移动方向基于相机朝向投影（Camera-Relative Movement），角色面朝向与移动方向可分离以支持侧移（Strafe）与锁敌（Lock-On）。
- **相机服务于空间可读性**：镜头应“主动为玩家预留前方视野”（Look-Ahead），在急停/转身时不乱甩；锁敌切换采用平滑 `LookAt` 插值，严禁瞬间硬切镜头引发眩晕。
- **参数必须可热调**：`JumpHeight`、`TimeToApex`、`FallGravityMult`、`CoyoteTime`、`JumpBuffer`、`CameraOffset`、`FOV` 全部收口至共享配置表（对接画布滑块调参），严禁硬编码散落脚本。

## 3. 量化参数与反模式（Quantitative Specs & Anti-Patterns）

| 参数 / 机制 | 推荐量化区间 / 公式 | 说明与换算 |
| :--- | :--- | :--- |
| 土狼时间（`JumpGraceTime`） | **`0.1 s`**（60 Hz 下 `6 帧`） | 保持 `跑速 × 土狼时间 < 角色宽度`，防“明显踏空仍能起跳” |
| 跳跃输入缓冲（Jump Buffer） | **`0.1 s`**（60 Hz 下 `6 帧`） | 过长会导致玩家忘记自己在空中按过键而落地误跳 |
| 边角纠正阈值（Corner Correction） | 约 **1/8 – 1/2 格宽**（Celeste `4 px / 8 px` 格） | 严格 `<` 判定（刚好完全撞正时不触发纠正） |
| 墙跳宽容距离 | 约 `2 px`（320×180 基准） | 允许在贴墙前极短距离/离墙瞬时触发墙跳 |
| 下落重力倍率（$m$） | **`1.5× – 3.0×`** 上升重力 | 例：`m=1.8, t_a=0.36s` → 下落 `0.268s`（总滞空 `0.628s`） |
| 顶点悬停重力（按住跳跃键） | **`0.5×`** 常规重力 | 仅在 `|vy|` 接近 0 的顶点区间生效 |
| 短跳松键速度截断（$c$） | **`0.3 – 0.5`**（仅松键瞬间触发 1 次） | `c=0.45` 时点按跳跃高度约为满跳的 $c^2 \approx 20\%$ |
| 3D 第三人称俯仰角限位 | **`−60°` 到 `+80°`** | 防止万向锁与倒置翻转 |
| 帧率无关积分（vs 欧拉法误差） | 精确式：`y += v*dt - 0.5*g*dt²; v -= g*dt` | 30 Hz 下半隐式欧拉误差达 **`9.3%`**，精确积分恒为 `0%` |
| Roblox `BindToRenderStep` 优先级 | 输入 `100` · 默认相机 `200` | 自定义相机绑在 `Camera.Value - 1` 或 `+ 1` |
| Roblox `InputContext` 默认优先级 | **`2000`**（配 `Sink = true`） | 阻断下层低优先级上下文误触发 |

**反模式（Anti-Patterns）**：
- **用可变 `dt` 跑显式/半隐式欧拉积分**：导致 30 Hz 手机端与 144 Hz PC 端跳高不一致，玩家在低帧率设备跳不上同一台阶。
- **每帧持续对上升速度乘以 `c`**：玩家松键后速度瞬间归零卡死在半空，或重置重力倍率漏判落地触发“超级跳（Superjump）”。
- **用细 `Raycast` 做相机防穿墙**：遇到门框/柱角易穿透看到墙体背面剔除，必须用 `Spherecast`/带半径胶囊扫掠。
- **全局无过滤监听 `UserInputService.InputBegan`**：弹窗打开、打字输入时仍误触技能/跳跃，且缺失移动端自动触控按钮支持。

## 4. 当前阶段（S1–S3）避坑要点

- **`BindToRenderStep` 传入枚举对象直接报错**：`Enum.RenderPriority.Camera` 是枚举项而非整数，必须写 `Enum.RenderPriority.Camera.Value - 1`（或 `+ 1`），且严禁在 `BindToRenderStep` 回调里做重型寻路/大表分配，否则直接卡死渲染管线。
- **土狼跳用 `+=` 叠加初速度**：角色踏空 0.08 s 时已有向下速度，叠加 `v0` 会导致跳高缩水；必须直接覆盖 `vy = v0`。
- **Roblox 新旧角色控制器选型**：常规项目用 `Humanoid`（重点调 `CameraOffset`、`FloorMaterial == Enum.Material.Air`、`AutoRotate`）；需要强物理/自定义斜坡滑动与模块能力时可选 **`ControllerManager`**（配合 `ControllerPartSensor`）或官方 **Character Controller Library (CCL)**（11 个预定义跨端动作槽位）。
- **自定义相机未切 `Scriptable` 引发拉扯抖动**：修改 `workspace.CurrentCamera.CFrame` 前必先设 `CameraType = Enum.CameraType.Scriptable` 禁用默认相机脚本，退出时 `UnbindFromRenderStep` 并恢复 `Custom`。

**黄金 Luau 实操片段（Roblox 精确重力/土狼时间/输入缓冲 + `BindToRenderStep` 弹簧臂相机骨架）**：
```luau
-- 1) 闭式跳跃参数换算 + 双侧时间宽容度（挂载于 StarterPlayerScripts）
local RunService = game:GetService("RunService")
local ContextActionService = game:GetService("ContextActionService")

local JumpConfig = {
	Height = 8.5,         -- studs
	TimeToApex = 0.36,    -- s
	FallMult = 1.9,
	CoyoteTime = 0.10,    -- s
	BufferTime = 0.10,    -- s
	ShortHopCut = 0.45,
}
local baseGravity = (2 * JumpConfig.Height) / (JumpConfig.TimeToApex ^ 2)
local jumpVelocity = (2 * JumpConfig.Height) / JumpConfig.TimeToApex

local coyoteTimer = 0
local bufferTimer = 0
local wasRisingCut = false

local function onJumpAction(_, inputState)
	if inputState == Enum.UserInputState.Begin then
		bufferTimer = JumpConfig.BufferTime
	elseif inputState == Enum.UserInputState.End then
		local char = game.Players.LocalPlayer.Character
		local hrp = char and char:FindFirstChild("HumanoidRootPart") :: BasePart?
		if hrp and hrp.AssemblyLinearVelocity.Y > 0 and not wasRisingCut then
			wasRisingCut = true
			local v = hrp.AssemblyLinearVelocity
			hrp.AssemblyLinearVelocity = Vector3.new(v.X, v.Y * JumpConfig.ShortHopCut, v.Z)
		end
	end
	return Enum.ContextActionResult.Sink
end
ContextActionService:BindAction("CustomJump", onJumpAction, true, Enum.KeyCode.Space, Enum.KeyCode.ButtonA)

-- 2) 防穿墙 Spherecast 弹簧臂相机（严格使用 .Value 整型优先级）
local camera = workspace.CurrentCamera
local camParams = RaycastParams.new()
camParams.FilterType = Enum.RaycastFilterType.Exclude
local function bindSpringArmCamera(targetRoot: BasePart, armOffset: Vector3)
	camera.CameraType = Enum.CameraType.Scriptable
	camParams.FilterDescendantsInstances = { targetRoot.Parent :: Instance }
	RunService:BindToRenderStep("GameCraft3CCam", Enum.RenderPriority.Camera.Value - 1, function(_dt: number)
		local origin = targetRoot.Position + Vector3.new(0, 2.2, 0)
		local desired = origin + armOffset
		local delta = desired - origin
		local hit = workspace:Spherecast(origin, 0.5, delta, camParams)
		local finalPos = if hit then origin + delta.Unit * math.max(1.5, hit.Distance - 0.25) else desired
		camera.CFrame = CFrame.lookAt(finalPos, origin)
	end)
end
```

## 5. 专属实机验收红线（QA & Studio Verification）

1. **跨帧率跳跃一致性**：在 30 / 60 / 144 Hz 下连续起跳实测，最高跳跃高度偏差 `≤ 2%`，无松键“卡半空”或下次起跳“超级跳”回归。
2. **双侧宽容度手感达标**：离台 `≤ 0.1 s` 内起跳可成功触发土狼跳且高度与平地一致；落地前 `≤ 0.1 s` 预按跳跃可在落地首帧立刻起跳。
3. **相机零穿墙与零 1 帧抖动**：贴墙、入窄门洞、转角 360° 旋转相机无看到墙体背面剔除；跑步与跳跃期间无肉眼可见的 1 帧镜头拉扯闪烁（确认 `BindToRenderStep` 使用整型优先级且无重负载）。
4. **跨端输入隔离干净**：打开背包/聊天/弹窗时按空格或技能键不会误触发角色动作；移动端触控按钮无缺失、不遮挡主操作区；角色死亡重生后所有绑定与相机引用自动刷新无报错。

## 6. 人类开发者教学与实战来源

- **SpriteCook — *Coyote Time, Jump Buffering, and Corner Correction***：https://www.spritecook.ai/blog/coyote-time-jump-buffering-corner-correction
  - 蒸馏要点：土狼时间 `0.1 s`、跳跃缓冲 `0.1 s`、严格 `<` 边角纠正阈值与跑速×土狼时间 < 角色宽约束。
- **Gigazine / Maddy Thorson — *Celeste Action Feel Breakdown***：https://gigazine.net/gsc_news/en/20200317-celeste-action-feel-things/
  - 蒸馏要点：*Celeste* 顶点 `0.5×` 悬停重力、2 px 墙跳宽容间距与上升/冲刺边角纠正。
- **GameDev Superpowers — *Jump Arcs from Height and Time***：https://gamedevsuperpowers.com/lessons/jump-arcs-from-height-and-time/
  - 蒸馏要点：闭式跳跃物理反推公式、下落重力倍率 `1.5–3×`、短跳截断 `0.3–0.5` 及 30/60/144 Hz 欧拉误差对比。
- **GMTK Platformer Toolkit Devlog — *Behind the Code***：https://gmtk.itch.io/platformer-toolkit/devlog/395523/behind-the-code
  - 蒸馏要点：`jumpCutOff` 重力缩放机制与漏做地面检查引发的超级跳 Bug 复盘。
- **Game Developer (Itay Keren, GDC 2015) — *Scroll Back: The Theory and Practice of Cameras in Side-Scrollers***：https://www.gamedeveloper.com/design/scroll-back-the-theory-and-practice-of-cameras-in-side-scrollers
  - 蒸馏要点：相机死区窗口、吸附、平滑插值、前进预瞄（Forward Focus）与兴趣点加权分类学。
- **GDC Vault (Squirrel Eiserloh) — *Math for Game Programmers: Juicing Your Cameras with Math***：https://gdcvault.com/play/mediaProxy.php?sid=1023146
  - 蒸馏要点：平滑阻尼相机与基于创伤值（Trauma）的相机抖动数学原理。
- **Roblox Creator Hub Documentation — *Character Controller Library***：https://create.roblox.com/docs/characters/character-controller-library
  - 蒸馏要点：模块化 CCL 角色控制器架构与 11 个跨端动作槽位规范。
- **Roblox Creator Hub Documentation — *ControllerManager***：https://create.roblox.com/docs/reference/engine/classes/ControllerManager
  - 蒸馏要点：物理驱动 `ControllerManager` 与 `ControllerPartSensor`（Floor/Ladder）API。
- **Roblox Creator Hub Documentation — *Humanoid***：https://create.roblox.com/docs/reference/engine/classes/Humanoid
  - 蒸馏要点：`CameraOffset`、`FloorMaterial` 与 `AutoRotate` 基础属性。
- **Roblox Creator Hub Documentation — *Camera.CameraType***：https://create.roblox.com/docs/reference/engine/classes/Camera/CameraType
  - 蒸馏要点：`Enum.CameraType.Scriptable` 接管默认相机逻辑规范。
- **Roblox Creator Hub Documentation — *RunService:BindToRenderStep***：https://create.roblox.com/docs/reference/engine/classes/RunService/BindToRenderStep
  - 蒸馏要点：整型优先级 `RenderPriority.Camera.Value` 与渲染管线阻塞注意事项。
- **Roblox Creator Hub Documentation — *ContextActionService***：https://create.roblox.com/docs/reference/engine/classes/ContextActionService
  - 蒸馏要点：按上下文绑定/解绑动作与自动移动端触控按钮。
- **Roblox Creator Hub Documentation — *Input Action System***：https://create.roblox.com/docs/input/input-action-system
  - 蒸馏要点：`InputContext`（`Priority = 2000`, `Sink = true`）与 `InputAction` 跨端绑定体系。
