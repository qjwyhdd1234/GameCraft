# Skill: 跳台跑酷、机关谜题与教学引导（Platforming, Obby & Puzzles）

> **适用场景**：3D/2.5D 跳台跑酷（Obby）、平台跳跃关卡、机关解谜房、无文字引导教学段（Onboarding），以及 Roblox/通用引擎的跳跃可达性、谜题逻辑与存档节奏自动化校验。

## 1. 全流程步骤（Full Workflow）

1. **锁定运动参数基准**：先读取角色默认物理量（Roblox：`WalkSpeed=16 studs/s`、`JumpPower=50`、`Gravity=196.2 studs/s²`；`1 stud = 0.28 m`），计算纯物理最大跳高 `H_max = v_y² / (2g)` 与平地最大跳距 `D_max = v_x × (2 v_y / g)`，并留出安全余量作为白盒网格上限。
2. **用四步起承转合（Kishōtenketsu）编排单个核心机制**：每段关卡只锚定 1 个核心机制——**起**（零死亡风险的 Safe-to-Fail 初次体验）→ **承**（基础组合/节奏加速）→ **转**（反直觉变体或双机制叠加）→ **合**（无提示的综合精通考核与奖励结算）。
3. **逆向构建谜题依赖图（Puzzle Dependency Chart）**：从终点门/目标反推前置条件，用有向无环图（DAG）而非流程图描述 `AND` 依赖；检查每个幕（Act）是否呈“**菱形展开—收束**”拓扑（先放开 2–3 条可并行子谜题，再收束至阶段瓶颈门），消除死锁与纯单线枯燥感。
4. **植入输入宽容与存档防挫败**：为平台边缘跳跃配置土狼时间（Coyote Time `80–133 ms`）与跳跃预输入缓冲（Jump Buffer `60–80 ms`），并在每次起跳后立即清零计时器；按“失败 5–8 次后给予可选辅助”的原则布设存档点与低惩罚重生。
5. **批量公式校验与闭环实机测试**：运行脚本扫描相邻跳台的水平间隙、垂直高差与目标平台宽度；随后通过无问卷的**行为观察测试**记录真实玩家的卡点、犹豫与坠落热点，按“缩减非预期难度、保留核心乐趣”迭代。

## 2. 常青品质与审美标准（S4/S5-Ready）

- **单概念高纯度**：每个关卡或岛屿只围绕 1 个可一句话说清的动词/机关展开，避免在同一段内堆砌互不相关的教学。
- **有机教学（Organic Tutorial）**：教学段利用空间构图、光照焦点、安全围栏与可破坏反馈自然引导视线；玩家无需阅读弹窗即可完成首次正确操作。
- **公平且可预期的物理手感**：所有“极限跳”必须在玩家视觉反应（`150–200 ms`）与输入宽容窗内稳定通过；绝不以“像素级边缘起跳”或“遮挡视线的盲跳”充当难度。
- **节奏呼吸感**：紧张的连续跳跃后必须接一段安全平台、存档点或景观视线打开区，形成“紧—松—惊—收”的体验波峰，单段时长控制在通勤/碎片会话友好区间（约 `1.5–4 分钟`）。

## 3. 量化参数与反模式（Quantitative Specs & Anti-Patterns）

| 指标/参数 | 推荐值（米制） | 推荐值（Roblox Studs） | 适用/说明与校验规则 |
| :--- | :--- | :--- | :--- |
| 单位换算基准 | `1.00 m` | `3.571 studs`（`25/7`） | `1 stud = 0.28 m`（`7/25 m`），全场景统一 |
| 默认角色身高 / 移速 | `1.40 m` / `4.48 m/s` | `5.0 studs` / `16 studs/s` | `WalkSpeed = 16`，`AgentHeight = 5` |
| 最大跳高（理论 / 引擎实测） | `1.78 m` / `2.00 m` | `6.37 studs` / `7.16 studs` | `50²/(2×196.2)≈6.37`；Roblox `CalculateJumpHeight` 约 `7.16` |
| 最大平地跳距（参考） | `3.53 m` | `12.60 studs` | 理论抛物线；**AI 校验须以实测安全值打折** |
| **安全跳台间隙（常规/进阶）** | `1.76–2.46 m` / `2.65–3.00 m` | `6.3–8.8` / `9.5–10.7 studs` | 取 `D_max` 的 `50–70%`（常规）与 `75–85%`（进阶） |
| **安全跳台高差（常规/进阶）** | `1.12–1.40 m` / `1.54–1.68 m` | `4.0–5.0` / `5.5–6.0 studs` | 绝不超过 `0.85 × H_max` |
| 最小落地平台边长 | `1.12–1.68 m` | `4.0–6.0 studs` | 低于 `3×3 studs` 仅限高难挑战段 |
| 土狼时间（Coyote Time） | `80–133 ms`（60fps：`5–8 帧`） | 同左 | 精密向 `100 ms`（Celeste）；休闲向 `133 ms`（Odyssey）；硬核 `50 ms` |
| 跳跃预输入（Jump Buffer） | `60–80 ms`（略短于土狼时间） | 同左 | 防止过早按键无响应，落地瞬时消费并清零 |
| 可变跳高松键重力倍率 | `2.0×–3.0×` | 同左 | 提前松开跳跃键截断抛物线，消除飘浮感 |
| 存档点间距（常规 Obby） | 每 `3–5` 个难点 / `20–45 s` 进度 | 同左 | 死亡后 `≤ 1 s` 无缝重生，禁长加载 |
| 辅助机制触发阈值 | 连续失败 `5–8` 次（可选） | 同左 | 如可选跳过/护盾，不剥夺硬核玩家无辅助成就 |

**反模式（Anti-Patterns）**：
- **用流程图代替依赖图**：导致强行单线锁死，玩家在一个机关卡住后无其他并行目标可做。
- **未清零宽容计时器**：`_coyote_timer` 或 `_jump_buffer_timer` 在起跳后未归零，引发空中二段跳或落地误跳 bug。
- **教学期惩罚过重**：玩家在第一次接触新机关时直接坠崖死亡并退回长距离起点。
- **盲跳与纵深错觉**：没有投影阴影、参照物或明确边缘色差的高低差跳跃。

## 4. 当前阶段（S1–S3）避坑要点

- **S1 白盒公式优先于美术修饰**：在放置任何纹理/道具前，先用纯色 `Part` 跑通 `D_gap ≤ 0.85 × D_max`、`ΔH ≤ 0.85 × H_max` 的全路径跳台校验；若后续需修改 `WalkSpeed/JumpPower`，必须同步重算全图。
- **S2 Safe-to-Fail 护栏与假死亡区**：初见机关下方先铺设缓冲平台或安全回流斜坡，让玩家低成本试错；待进入“承/转”阶段后再移除保护网。
- **S3 依赖图无环检查**：AI 生成谜题脚本时必须输出 `nodes[]` 与 `requires[]` 的 JSON 列表，自动检测循环依赖、孤立不可达道具（死端）以及单通道过长（连续串联 `> 4` 个无分支节点）。
- **黄金参考代码（Roblox 跳台公式可达性校验 + 土狼时间/跳跃预输入防二段跳模板）**：
```lua
-- 校验相邻两块跳台是否在安全可达范围内（默认取理论极限的 85%）
local function isJumpGapSafe(fromPos: Vector3, toPos: Vector3, walkSpeed: number, jumpPower: number): boolean
	local g = workspace.Gravity
	local hMax = (jumpPower * jumpPower) / (2 * g)
	local dMax = walkSpeed * (2 * jumpPower / g)
	local deltaH = toPos.Y - fromPos.Y
	local horizDist = Vector3.new(toPos.X - fromPos.X, 0, toPos.Z - fromPos.Z).Magnitude
	return deltaH <= hMax * 0.85 and horizDist <= dMax * 0.85
end

-- 土狼时间 (100ms) + 预输入缓冲 (80ms)，起跳瞬间必须清零双计时器防二段跳
local COYOTE_TIME, JUMP_BUFFER = 0.10, 0.08
local coyoteTimer, bufferTimer = 0, 0
local function stepPlatformerJump(humanoid: Humanoid, dt: number, jumpPressed: boolean)
	local grounded = humanoid.FloorMaterial ~= Enum.Material.Air
	coyoteTimer = grounded and COYOTE_TIME or math.max(0, coyoteTimer - dt)
	bufferTimer = jumpPressed and JUMP_BUFFER or math.max(0, bufferTimer - dt)
	if coyoteTimer > 0 and bufferTimer > 0 then
		humanoid:ChangeState(Enum.HumanoidStateType.Jumping)
		coyoteTimer, bufferTimer = 0, 0 -- 关键：立刻清零防空中二段跳
	end
end
```

## 5. 专属实机验收红线（QA & Studio Verification）

- [ ] **公式可达性 100% 通过**：全路线无任何一段间隙 `> 0.90 × D_max` 或高差 `> 0.90 × H_max`（特殊弹簧/冲刺加成除外，且加成参数已显式标注）。
- [ ] **零死锁 / 零软锁**：谜题 DAG 无环、无不可回收的一次性消耗品、重生后机关状态可正确重置或保持已解锁。
- [ ] **重生与存档安全**：每个 `Checkpoint` 上方无低矮碰撞体阻挡，出生点不与岩浆/杀伤区（KillBrick）重叠。
- [ ] **真实盲测无卡死**：至少 1 轮无口头提示实测中，新玩家在“起”阶段无需死亡超过 1 次即可理解核心操作。
- [ ] **输入宽容验证**：若含自定义跳跃控制器，确认 `coyote_timer` 与 `jump_buffer_timer` 在起跳/贴墙跳瞬间清零。

## 6. 人类开发者教学与实战来源

- **Koichi Hayashida（Nintendo EAD Tokyo）/ Christian Nutt（Game Developer）** — *The Structure of Fun: Learning from Super Mario 3D Land's Director*：https://www.gamedeveloper.com/design/the-structure-of-fun-learning-from-i-super-mario-3d-land-i-s-director
  - 蒸馏要点：提出单关单核心概念、四步起承转合（Kishōtenketsu：介绍→展开→惊奇转折→收束精通）、辅助方块失败阈值权衡（NSMB Wii 8 次 / 3D Land 5 次 / 团队探讨 3 次），以及“观察面部与操作而非问卷”的测试法。
- **Maddy Thorson（*Celeste*，引自 sharik.fr Game Feel Cookbook）** — *Coyote Time & Jump Buffering in Godot 4*：https://sharik.fr/game-feel/blog/en/coyote-time-godot/
  - 蒸馏要点：核验人类视觉反应约 `150–200 ms`，Celeste 土狼时间 `JumpGraceTime = 0.1s`（60fps 下 6 帧）、Mario Odyssey `133 ms`、Super Meat Boy `~50 ms`，Jump Buffer 推荐 `80 ms`，可变跳高松键重力倍率 `2.0–3.0×`，并指出起跳必须清零计时器防二段跳。
- **Ron Gilbert（Grumpy Gamer）** — *Puzzle Dependency Charts*：https://grumpygamer.com/puzzle_dependency_charts/
  - 蒸馏要点：区分依赖图（设计用）与流程图（解题用）；从目标反向拆解 `AND` 前置依赖，利用“菱形展开—收束”保持多条并行谜题并按 Act 收束，避免死端与纯线性瓶颈。
- **Roblox Creator Hub / DevForum** — *Humanoid.JumpPower* & *Calculate jump height from JumpPower* & *Stud (unit)*：https://create.roblox.com/docs/reference/engine/classes/Humanoid/JumpPower 、https://devforum.roblox.com/t/how-to-calculate-how-many-studs-a-player-can-jump-based-on-jumppower/100480 、https://roblox.fandom.com/wiki/Stud_(unit)
  - 蒸馏要点：默认 `CharacterJumpPower=50`、`Gravity=196.2 studs/s²`、`1 stud = 0.28 m`；运动学公式 `H = JumpPower² / (2g)` 与引擎函数 `workspace:CalculateJumpHeight(196.2, 50) ≈ 7.1585 studs` 差异提示，须保留安全折扣。
