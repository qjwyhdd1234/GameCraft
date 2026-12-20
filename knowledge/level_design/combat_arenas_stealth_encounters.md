# Skill: 战斗竞技场、掩体与潜行遭遇战（Combat Arenas & Stealth Encounters）

适用场景：TPS/FPS 战斗碗（Combat Bowl）白盒、高低差攻防、掩体阵列生成、潜行关卡（巡逻/视线锥/阴影/逃生回路）及 AI 自动化视线与寻路验收。

## 1. 全流程步骤（Full Workflow）

1. **定义沙漏节奏（Hourglass Macro Flow）**：用“窄走廊（叙事/整备/短战）↔ 战斗碗（开阔战术竞技场）”交替排布；走廊内避免连续投放高强度战局，战后与战前各留 1 个无威胁弹药/补给整备点。
2. **划分战斗碗 6 大区域**：参数化生成非对称 Arena，并显式标注 `PlayerTerritory`（安全、多掩体）、`EnemyTerritory`（高位/纵深、可含视野外增援门）、`PlayerFront` / `EnemyFront`（双方前线边界）、`Killzone`（中场少掩体死亡地带）与至少 2 条 `FlankLoops`（左右/高低绕后双通道，绕开 Killzone）。
3. **落点与开战方式（Foothold Selection）**：按体验目标三选一——① 玩家伏击（入口处可看见背对/未警觉敌人）；② 敌人伏击（中场触发线 + 诱饵资源，严禁无预警高难秒杀）；③ 远景观察 + 单向落差（Vista 平台提前观察布局后单向跳下，防玩家卡门口磨血）。
4. **分层投放掩体与高低差**：先铺设连接双方前线的 `Low Cover` 维持跨场视野，再在拐角、出入口与撤退节点补少量 `High Cover`；控制单区高台/层数 ≤ 3 层（底/中/顶），并确保玩家从入口即能读懂敌人位置与绕后方向。
5. **配置敌群分层与潜行感知**：单波活跃敌种控制在 2–3 类；多波敌人拆为 `Active Frontline`（3–4 名交战）与 `Reserve Layer`（后排掩体待命、逐个补位）。若支持潜行，叠加 AI 视线锥 + 射线遮挡检测（`Raycast`）+ 声音半径，并配置 `Unaware → Alert → Evasion/Search` 冷却回退回路。
6. **参数化验证与迭代**：在脚本里对 `Spawn`/`Front`/`Flank` 节点批量执行视线遮挡射线、掩体高度采样、导航网格（NavMesh）连通性与绕后闭环检测，再进入实机 30 秒交战循环测试。

## 2. 常青品质与审美标准（S4/S5-Ready）

- **30 秒战术循环可读性**：战斗碗能自然驱动“观察 → 压制/隐蔽 → 换位/绕后 → 接敌/撤退”的约 30 秒重复攻防节奏，而非原地站桩对射。
- **反对称地标定位**：竞技场两侧几何明显不对称，并在中场或出口处放置高对比度地标（喷泉、拱门、灯塔），玩家转身或绕后出口回望时能瞬间判断朝向。
- **少掩体原则与“切饼角”（Slicing the Pie）**：优先用低矮掩体保证全场动态可见（Epic *Gridlock* 原则），避免堆满高墙造成迷宫感；掩体转角留出渐进暴露角度，且杜绝整整齐齐的“掩体盒子阵列（Cover Boxes）”破坏沉浸感。
- **空间复用与攻守反转**：支持玩家突破绕后通道、清空核心威胁后反向接管敌方阵地/重武器，用同一块几何完成“进攻 → 防守”高潮反转。
- **潜行与强攻双解兼容**：敌人初始暴露在开阔中场、侧翼通道设“有风险的掩体间隙”供观察型玩家推进；被发现后必须有至少 1 条脱离视线锥的脱战回路（逃生阀），而非死胡同。

## 3. 量化参数与反模式（Quantitative Specs & Anti-Patterns）

换算基准：`1 stud = 0.28 m`（`1 m ≈ 3.57 studs`）。

| 参数项 | 公制（m） | Roblox（studs） | 适用与来源依据 |
| :--- | :--- | :--- | :--- |
| 高掩体高度（High Cover） | ≥ 1.75 m | ≥ 6.3 studs（常用 6.5–7.0） | 站立挡头防高打低；Uncharted 4 规范（The Level Design Book） |
| 低掩体高度（Low Cover） | 1.00–1.25 m | 3.6–4.5 studs | 蹲伏隐藏、站立越射/翻越；Uncharted 4 规范 |
| 非掩体矮物（Not Cover） | ≤ 0.50 m | ≤ 1.8 studs | 仅作视觉装饰/绊脚，不作掩护判定；Uncharted 4 规范 |
| 玩家包围盒（参考尺度） | W 0.6–1.0 × H 1.8 m | W 2.1–3.6 × H 5.0–6.4 studs | Unity/UE 常见胶囊体 & Roblox 常规 R6/Rthro 角色 |
| 绕后通道最小净宽（单人） | ≥ 2.0 m | ≥ 7.1 studs（推荐 8–10） | ≥ 2× 玩家宽度，防卡肩与转角刮蹭（The Level Design Book） |
| 常规单波活跃敌人/敌种 | 3–4 敌 / 2–3 种 | — | 超 4 敌用前后分层补位；防认知过载（Knock Knock / Encounter） |
| 单区最大垂直平面数 | ≤ 3 层（底/中/顶） | — | 防 3D 信息过载与低效绕路（The Level Design Book: Verticality） |
| AI 射线遮挡采样目标高度 | 蹲 0.9 / 站 1.5–1.7 m | 蹲 3.2 / 站 5.4–6.1 studs | 对齐眼高/胸高执行 `Raycast` 潜行可见性校验 |

**反模式（Anti-Patterns）**
- **全图高墙迷宫**：大量宽大高掩体切断全场视线，导致玩家看不到敌人、找不到绕后路线。
- **对称圆盘无方向**：两端完全镜像且无地标，转身即迷失主出口与敌人来向。
- **“门口磨血”死角**：玩家进入竞技场前就能无风险打完所有敌人，导致内部绕后与高低差彻底废置。
- **无逃生阀的纯单线潜行**：一旦被 1 名守卫发现，所有通道均处于视线锥内，无拐角/阴影/高台可脱战。
- **掩体高度模糊（Fuzzy Cover）**：随意摆放 0.7 m 或 1.45 m 道具，导致玩家以为安全却反复爆头受击。

## 4. 当前阶段（S1–S3）避坑要点

- **参数化掩体只锁 3 档高度**：AI 自动布景脚本必须把 `CoverTag` 硬编码为 `NOT_COVER (≤1.8)`、`LOW (3.6–4.5)`、`HIGH (≥6.3)` 三档，严禁随机缩放高度破坏翻越与射击视距。
- **多层穿透射线校验必须传 `targetY`**：对高台/斜坡/双层走廊执行 `Raycast` 检测视线遮挡与射击视距时，必须以各自地面的实际 `groundY + eyeHeightOffset` 计算起点与终点 `targetY`，严禁把所有单位拉平到同一 `Y=0` 平面判定。
- **NavMesh 与 FlankLoop 双检**：自动生成的掩体与 Killzone 两侧通道必须跑通 `PathfindingService` 从 `PlayerFront → FlankLeft/Right → EnemyTerritory` 的连通测试，防止装饰箱封死 AI 绕后或卡住玩家。
- **低成本灰盒区分软/硬掩体**：草丛/烟雾/阴影（Soft Cover，仅遮挡 AI 视线不挡子弹）与石墙/沙袋（Hard Cover）在 S1–S3 灰盒阶段即用不同材质色/CollisionGroup 明确区分，避免后期返工。
- **避免过度垂直抖动**：面向手柄/移动端或高节奏射击时，优先使用平坦离散平台 + 缓坡连接，避免高频高低起伏导致准星难以稳定水平追踪。
- **黄金参考代码（Roblox 三档掩体高度校验 + 潜行多层视线 Raycast）**：
```lua
-- 校验掩体高度档位，并按真实眼高 targetY 执行潜行视线遮挡检测
local function classifyCoverHeight(part: BasePart): string
	local h = part.Size.Y
	if h >= 6.3 then return "HIGH_COVER"
	elseif h >= 3.6 and h <= 4.5 then return "LOW_COVER"
	elseif h <= 1.8 then return "NOT_COVER"
	else return "FUZZY_INVALID" end -- 严禁出现模糊掩体高度
end

local function hasStealthSightline(guardPos: Vector3, targetPos: Vector3, isCrouching: boolean, ignoreList: { Instance }): boolean
	local eyeOffset = Vector3.new(0, 5.4, 0)
	local targetEyeY = isCrouching and 3.2 or 5.4
	local origin = guardPos + eyeOffset
	local dest = targetPos + Vector3.new(0, targetEyeY, 0)
	local params = RaycastParams.new()
	params.FilterType = Enum.RaycastFilterType.Exclude
	params.FilterDescendantsInstances = ignoreList
	local hit = workspace:Raycast(origin, dest - origin, params)
	return hit == nil
end
```

## 5. 专属实机验收红线（QA & Studio Verification）

- [ ] **入口读图测试（5 秒红线）**：站在 Arena 入口停 5 秒，肉眼与相机均可同时看到：至少 1 个威胁方向、1 处可用初始掩体、1 个地标/出口方向及绕后侧道线索。
- [ ] **掩体高度一致性实测**：抽检 10 处低掩体与高掩体，确认低掩体蹲下完全遮蔽 AI 射线、站立可越射；高掩体站立完全遮挡水平与常规高位弹道。
- [ ] **绕后双通道闭环**：从 `PlayerTerritory` 分别经左/右 `FlankLoop` 冲刺或潜行至 `EnemyTerritory` 侧后方，全程不进入 `Killzone` 中心无掩体带，且无卡脚/空气墙。
- [ ] **潜行状态机脱战验证**：故意触发 1 名守卫 `Alert`，在 5 秒内拐入高掩体/拐角脱离视线锥与声音半径，确认 AI 按 `Alert → Search/Evasion → Unaware` 正常回退。
- [ ] **增援与性能红线**：活跃交战敌人数受分层逻辑约束（≤ 4 名正面对枪），视野外增援门不发生“凭空在玩家背后刷怪（Backspawning）”。

## 6. 人类开发者教学与实战来源

1. **The Level Design Book — *Cover***：https://book.leveldesignbook.com/process/combat/cover
   - 蒸馏要点：Uncharted 4 三档掩体高度规范（High ≥ 1.75 m / Low 1.0–1.25 m / Not Cover ≤ 0.5 m）；Gears of War 低掩体优先与可见绕后理论；方向性 vs 独立式掩体与“切饼角（slicing the pie）”；潜行与掩体射击布局差异及“反掩体盒子”原则。
2. **The Level Design Book — *Encounter***：https://book.leveldesignbook.com/process/combat/encounter
   - 蒸馏要点：遭遇战三幕节奏；破解“门口僵局”的 3 种 Foothold（玩家伏击/敌方伏击/Vista 单向落差）；敌种复杂度表（1 教学、2 常规、3 复杂、4 混战、5+ 混乱）；Dana Nightingale *Dishonored* 潜行 Boss 流程图思维。
3. **Zi Peters (Game Developer) — *The Art of War: Gears of War - Knock Knock***：https://www.gamedeveloper.com/design/the-art-of-war-gears-of-war-knock-knock
   - 蒸馏要点：Hourglass（走廊↔战斗碗）宏观节奏；战斗碗 6 大组件（Player/Enemy Territory、Fronts、Killzone、Flank Route）；敌群前后双层补位（6 敌拆为 3+3）；空间复用与攻守反转；战前/战后整备与不对称地标。
4. **DiVA Portal Thesis (citing Randy Smith, GDC 2006) — *Examining the Essentials of Stealth Game Design***：https://www.diva-portal.org/smash/get/diva2:624222/FULLTEXT01.pdf
   - 蒸馏要点：潜行核心体验（利用机制突破严密布防的幻觉）；AI 感知限制（视线锥 + 射线遮挡 Ray Trace + 听觉噪声传播）；`Alert → Evasion/Search` 状态机与冷却重置机制。
5. **The Level Design Book — *Composition (Sightlines)***：https://book.leveldesignbook.com/process/blockout/massing/composition
   - 蒸馏要点：视线（Sightline）是可供观察与决策的空白通道，而非虚构的“装饰性引导线”，需靠体量对比与空间层级建立可识别度。
6. **Jaime Griesemer (Engadget Interview) — *Half-Minute Halo***：https://www.engadget.com/2011-07-14-half-minute-halo-an-interview-with-jaime-griesemer.html
   - 蒸馏要点：经典 *Halo*“30 秒核心乐趣循环”，用高频可重复的攻防交互（give and take）支撑整场战斗体验。
