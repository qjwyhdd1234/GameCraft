# Skill: 战斗状态机、判定盒、连招窗口与打击反馈（Combat State Machines, Hitboxes & Juice）

> **适用场景**：开发近战/远程动作战斗、连招派生、闪避无敌帧（i-frames）、弹反格挡（Parry）、韧性硬直（Poise/Stagger）、扫掠式判定盒（Hitbox/Hurtbox）与打击感反馈（Hitstop 顿帧 / Trauma 震屏 / 击退 / 闪白）时使用。

## 1. 全流程步骤（Full Workflow）

1. **建立严谨的三段式攻击状态机（Startup → Active → Recovery）**：每个招式显式拆分为**前摇 Startup**（预警可读、无伤害判定）→ **活跃 Active**（开启判定盒）→ **后摇 Recovery**（硬直破绽）。将 **Hitstop/顿帧时间放在三段计时之外**（暂停角色动作推进，但震屏、粒子与音效继续播放），并统一用**秒/毫秒**或显式基准帧率（`60 Hz`）存表，杜绝 30 fps 与 60 fps 帧数混用。
2. **设计取消窗口与连招衰减（Cancel Windows & Combo Scaling）**：在活跃帧或命中确认（Hit-Confirm）后开放有限的**取消窗口**（可派生下段普攻、闪避或格挡），配合 `0.1–0.15 s` 输入缓冲让连招丝滑不吞键；对连续命中施加**伤害递减/修正**（如 `100% → 100% → 80% → 70%` 至保底 `10%`），防止无限连秒杀。
3. **用扫掠查询替代 `.Touched` 并做单次挥砍去重**：严禁依赖 `BasePart.Touched` 做快速近战判定。使用 `workspace:Blockcast` / `Spherecast` / `Shapecast`（从上一帧位置扫掠到当前帧位置）或武器挂点射线组防穿透（Tunneling）；为每次挥砍创建独立的 **`hitModels` 去重表**，在起手清空，确保同一刀多帧活跃期对同一目标只结算 1 次。
4. **联机判定与回滚校验（Client Feel + Server Authority）**：客户端命中瞬间可先行播放火花、闪白与微顿帧保零延迟手感，但伤害、击退、韧性与无敌帧必须经服务端校验；竞技 PvP 可维护 **`200–1000 ms`** 历史位置快照做延迟补偿（Lag Compensation / Rewind）。
5. **叠加“打击感三件套”Juice Stack**：
   - **分级 Hitstop（顿帧）**：按轻/重/暴击/电击甜点分级冻结攻守双方，**仅抖动可视网格偏移，严禁移动物理根部/受击盒（Hurtbox）**。
   - **Trauma 创伤式震屏**：维护单标量 `trauma ∈ [0, 1]`，命中累加 `+0.2–0.5` 并线性衰减，实际震幅取 `trauma²` 或 `trauma³`；**3D 相机优先仅用旋转轴（Pitch/Yaw/Roll）+ 平滑 Perlin 噪声**，禁用纯随机白噪声平移。
   - **瞬时微反馈**：目标受击闪白、受击粒子沿法线爆开、攻击者微后坐力、击退用 `ApplyImpulse()` 而非直接覆盖速度。

## 2. 常青品质与审美标准（S4/S5-Ready）

- **前摇可读性与打击确认闭环**：轻攻击起手干脆，重攻击有清晰蓄力轮廓与预警色；命中/格挡/暴击在音效、粒子颜色、顿帧时长与震屏档位上必须有明显区分度。
- **攻守帧数公平透明**：闪避 i-frames 与弹反有效窗以人类可感知节奏为锚点，且受击/弹反判定框与视觉武器模型一致，不出现“空气刀”或“刀穿身体不掉血”。
- **多人混战防卡肉**：借鉴 *Smash* 多人人数缩放因子（2P=`1.0`、4P=`0.862`、8P=`0.75`），在多人同屏场景适当压缩顿帧上限，避免第三方被频繁定身。

## 3. 量化参数与反模式（Quantitative Specs & Anti-Patterns）

| 机制 / 参数 | 行业参考数值 / 公式 | 上下文说明 |
| :--- | :--- | :--- |
| 常规动作游戏微顿帧（Hitstop） | **`40 – 80 ms`**（60 fps 下 `2.4–4.8 帧`） | 独立动作/Vlambeer 系轻重击基础甜点 |
| *Smash Ultimate* 顿帧公式 | `⌊⌊⌊(0.65d+6)·h·e·s⌋·p⌋·c⌋` | `d` 伤害、`h` 招式倍率（尖端甜点 `1.25×`、偏弱 `0.7×`）、`e` 电击 `1.5×`、`s` 盾挡 `0.67×`、`c` 下蹲 `0.67×` |
| 重击顿帧上限参考（60 fps） | `d=15%` 时约 `8–15 帧`（`133–250 ms`）；多人上限 `20–30 帧` | 避免超长定身打断节奏 |
| 经典翻滚无敌帧（i-frames） | *MH* 约 **`200–217 ms`**（`13f @ 60fps`）；*Elden Ring* 约 **`433 ms`**（`13f @ 30fps`） | 严禁混用 30 fps 与 60 fps 帧数 |
| 弹反窗口（参考 *Elden Ring* 金色弹反） | 前摇 `4f` / 活跃 **`12f @ 60fps`（`200 ms`）** / 后摇 `13–17f` | 视动作游戏硬核度按 `120–250 ms` 配置 |
| Trauma 震屏曲线 | `trauma ∈ [0, 1]`，命中 `+0.2–0.5`，震幅 = **`trauma²` 或 `trauma³`** | 三次方下 `0.30/0.60/0.90` → `3%/22%/73%` 强弱对比鲜明 |
| 服务端延迟补偿快照窗 | **`200 – 1000 ms`** | 高延迟 PvP 近战/射击回溯检验 |
| Roblox 扫掠查询硬上限 | 距离 `≤ 1024 studs` · Block 边长 `≤ 512` · Sphere 半径 `≤ 256` | 传入 `Terrain` 或超限尺寸会直接抛错 |

**反模式（Anti-Patterns）**：
- **用 `BasePart.Touched` 做挥砍判定**：`Touched` 仅在物理模拟位移时触发，**纯 `CFrame` 动画挥刀永不触发**；高速挥动直接穿透目标（Tunneling）；挂 `Humanoid.Touched` 还会在全身肢体创建大量 `TouchTransmitter` 浪费性能。
- **活跃帧无去重**：一刀扫过 8 帧连续掉血 8 次秒杀 Boss。
- **顿帧期间震动物理根部/受击盒**：造成后续连击因位置抖动莫名挥空（必须只抖可视模型偏移）。
- **3D 相机用纯白噪声平移震屏**：极易引起眩晕和廉价抖屏感。
- **客户端直接改写服务端受控体的 `AssemblyLinearVelocity` 做击退**：易失败或被外挂篡改，应统一在服务端用 `ApplyImpulse()`。

## 4. 当前阶段（S1–S3）避坑要点

- **`Shapecast` / `Blockcast` 只返回首个命中对象**：若一刀需要横扫同时击中多个敌人（Cleave），必须循环重投并把已命中 `Model` 追加进 `RaycastParams.FilterDescendantsInstances`，或沿扫掠轨迹改用 `workspace:GetPartBoundsInBox` / `GetPartBoundsInRadius` + `OverlapParams`。
- **第一人称 Viewmodel 未锚定根部**：从非锚定 Viewmodel 发射判定盒会出现严重坐标漂移，务必锚定 Viewmodel Root。
- **装饰特效件误入查询**：所有纯装饰 VFX 部件设 `CanCollide = false`、`CanTouch = false`，降低物理引擎广播开销。

**黄金 Luau 实操片段（Roblox 扫掠多目标横扫判定 + 单次挥砍去重 + Trauma 旋转 Perlin 震屏）**：
```luau
-- 1) 多目标防穿透 Blockcast 横扫 + 挥砍去重（每次挥砍新建 hitModels 表）
local function sweepMeleeHitbox(
	attackerModel: Model,
	prevCFrame: CFrame,
	currCFrame: CFrame,
	hitboxSize: Vector3,
	hitModels: { [Model]: boolean }
): { Model }
	local delta = currCFrame.Position - prevCFrame.Position
	if delta.Magnitude < 0.01 then return {} end

	local params = RaycastParams.new()
	params.FilterType = Enum.RaycastFilterType.Exclude
	local exclude: { Instance } = { attackerModel }
	for m in pairs(hitModels) do table.insert(exclude, m) end
	params.FilterDescendantsInstances = exclude

	local newlyHit: { Model } = {}
	for _ = 1, 8 do -- 最多单帧横扫穿透 8 个目标
		local result = workspace:Blockcast(prevCFrame, hitboxSize, delta, params)
		if not result or not result.Instance then break end
		local target = result.Instance:FindFirstAncestorWhichIsA("Model")
		if not target then break end
		table.insert(exclude, target)
		params.FilterDescendantsInstances = exclude
		if not hitModels[target] and target:FindFirstChildOfClass("Humanoid") then
			hitModels[target] = true
			table.insert(newlyHit, target)
		end
	end
	return newlyHit
end

-- 2) 3D 旋转型 Trauma Perlin 震屏（绑于 RenderPriority.Camera.Value + 1）
local trauma = 0
local function addTrauma(amount: number)
	trauma = math.clamp(trauma + amount, 0, 1)
end
local function applyTraumaShake(camera: Camera, baseCFrame: CFrame, dt: number, decayRate: number)
	trauma = math.max(0, trauma - decayRate * dt)
	local shake = trauma * trauma * trauma
	local t = os.clock() * 28
	local pitch = math.rad(2.2) * shake * math.noise(t, 0.5)
	local yaw   = math.rad(1.8) * shake * math.noise(0.5, t)
	local roll  = math.rad(3.0) * shake * math.noise(t, t)
	camera.CFrame = baseCFrame * CFrame.Angles(pitch, yaw, roll)
end
```

## 5. 专属实机验收红线（QA & Studio Verification）

1. **零穿透与零多段误判**：高速挥刀测试中，薄目标（如木桩/站立 NPC）**100% 稳定命中**；单次挥砍活跃期内同一目标只扣血 **1 次**；横扫同时覆盖 3 个目标时均能准确结算。
2. **顿帧/震屏分离无偏**：开启 Hitstop 时攻守动画短暂停顿，但粒子、音效、震屏正常播放，连续派生连招不因震动丢失受击盒。
3. **无敌帧与弹反精准可控**：翻滚 i-frames 与弹反窗口用统一时间单位（ms/秒）校验，在 30 fps 与 60 fps 下体感一致，无“动画未出完先掉血”或“已结束仍无敌”。
4. **物理击退与清理干净**：服务端通过 `ApplyImpulse()` 施加击退无客户端拉扯报错；所有临时判定盒与 VFX 通过 `Debris` 或对象池回收，连战 100 刀无内存/部件泄漏。

## 6. 人类开发者教学与实战来源

- **SmashWiki — *Hitlag***：https://www.ssbwiki.com/Hitlag
  - 蒸馏要点：*Smash* 系列精确顿帧公式、伤害/电击/甜点/盾挡/下蹲倍率、人数缩放系数与帧数上限。
- **Source Gaming (Masahiro Sakurai, Famitsu Vol. 490-1) — *Thoughts on Hitstop***：https://sourcegaming.info/2015/11/11/thoughts-on-hitstop-sakurais-famitsu-column-vol-490-1/
  - 蒸馏要点：樱井政博顿帧哲学、攻守同步冻结与“仅抖动视觉表现、不动受击盒”铁律。
- **Fighting Game Glossary (Infil) — *Hits / Frame Data***：https://glossary.infil.net/?t=Hits
  - 蒸馏要点：Startup/Active/Recovery 帧数据定义、顿帧独立计时原则与连招伤害修正概念。
- **GDC Vault (Squirrel Eiserloh) — *Math for Game Programmers: Juicing Your Cameras with Math***：https://gdcvault.com/play/mediaProxy.php?sid=1023146
  - 蒸馏要点：Trauma 创伤标量 `trauma²`/`trauma³` 震屏曲线、3D 仅旋转轴 + Perlin 平滑噪声规范。
- **Egmatic — *How to Make Your Game Feel Good (Vlambeer Juice Principles)***：https://egmatic.com/blog/how-to-make-your-game-feel-good
  - 蒸馏要点：40–80 ms 动作微顿帧基准、闪白、粒子爆裂与击退/后坐力反馈闭环。
- **Roblox DevForum — *Raycast Hitbox 4.01 for all your melee needs***：https://devforum.roblox.com/t/raycast-hitbox-401-for-all-your-melee-needs/374482
  - 蒸馏要点：挂点帧间射线扫掠近战判定与 `HitStart`/`HitStop` 单次去重表模式。
- **Roblox Creator Hub Documentation — *WorldRoot:Shapecast***：https://create.roblox.com/docs/reference/engine/classes/WorldRoot/Shapecast
  - 蒸馏要点：`Shapecast` 扫掠碰撞机制、1024 studs 距离上限与 `Terrain` 限制。
- **Roblox Creator Hub Documentation — *WorldRoot:Blockcast***：https://create.roblox.com/docs/reference/engine/classes/WorldRoot/Blockcast
  - 蒸馏要点：`Blockcast` 最大边长 512 studs 限制与返回首个命中的扫掠行为。
- **Roblox Creator Hub Documentation — *WorldRoot:Spherecast***：https://create.roblox.com/docs/reference/engine/classes/WorldRoot/Spherecast
  - 蒸馏要点：`Spherecast` 最大半径 256 studs 限制与球体扫掠用法。
- **Roblox Creator Hub Documentation — *BasePart.Touched***：https://create.roblox.com/docs/reference/engine/classes/BasePart/Touched
  - 蒸馏要点：`.Touched` 仅在物理模拟运动下触发、`CFrame` 更新不触发的底层缺陷。
