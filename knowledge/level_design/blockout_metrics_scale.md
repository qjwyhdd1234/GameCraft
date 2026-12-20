# Skill: 白盒灰盒与人机尺度指标（Blockout, Metrics & Scale）

> **适用场景**：在关卡原型（S1–S3）、3D 灰盒/白盒搭建（Blockout/Blockmesh）、模块化建筑套件（Modular Kit）定义及跨引擎（Roblox Studio / UE5 / Unity）尺寸校验阶段使用。目标是把人类设计师依赖“手感”的比例规则转化为**可程序化校验的 AABB、射线净空与移动包络约束**。

## 1. 全流程步骤（Full Workflow）

1. **锁定核心角色物理指标（Player / Physics Metrics）**：在摆任何墙体前，从引擎配置实测角色碰撞体（Capsule/AABB 宽×深×高）、眼高/相机挂载点、Walk/Run 速度、最大可爬坡度（MaxSlopeAngle）、自动跨台阶高度、单次跳跃最大高度/水平距离、坠落伤害阈值。
2. **搭建 Metrics Zoo（指标测试场）**：创建独立开发者测试图，陈列标准墙高、门洞、楼梯、斜坡、掩体、跳跃缺口与怪物/NPC 碰撞体参照，使用**世界空间对齐网格贴图（World-Aligned / Triplanar Grid）**替代纯色块，确保缩放物体时网格比例恒定。
3. **粗网格起形（Coarse-Grid Blockout）**：草图确认拓扑后，先落中心地面（0,0,0）与**标准人形参照体（Scale Figure）**。以角色宽度为基准开启大步长网格吸附（UE 50/100 cm、Unity 1–2 m、Roblox 2/4 studs、Quake 32/64 u），仅用基础体块（Primitives/CSG/Modular Kit）搭出可通行闭环。门洞直接留空隙，楼梯优先用斜坡（Ramp）替代以加速迭代。
4. **程序化净空与可达性校验（Automated Clearance Check）**：在编辑器内运行脚本检测：① 沿关键路径做角色 AABB Sweep / 胶囊体投射，拦截卡头、卡门与斜坡角超限；② 对跳跃平台做抛物线包络采样（类似 *Psychonauts 2* 的 Jump Preview 工具），确保关键路径跳跃需求 ≤ 极限值的 75%–80%；③ 检查第三人称相机后方与上方防穿墙净空。
5. **实机步行测试（Playtest with Gravity）**：禁止仅用编辑器自由飞行视角评审尺度。必须以完整重力、碰撞与移速跑通关键路径，并在“太小/太大/憋屈”处直接大改或重建灰盒——白盒阶段修改成本最低。

## 2. 常青品质与审美标准（S4/S5-Ready）

- **比例服务于“感觉真实”而非现实建筑复制**：游戏世界普遍存在尺度夸张（如 *Skyrim* 全境仅约 14 平方英里但感觉辽阔，角色奔跑速度远超常人）。标准是**内部一致性**——同类型门窗、台阶、掩体全图共享同一套 Building Metrics。
- **对比塑造非常规体验**：标准尺寸确立基准线后，刻意偏离指标才能产生情绪张力（如陡梯制造紧张与不适、挑高大厅制造神圣/压迫感、矮窄通风道制造幽闭感）。
- **模块化一次测量、全局复用**：定型后将门洞、墙段、楼梯固化为网格对齐的 Modular Kit，避免零散手捏造成尺寸漂移。
- **贴图与材质克制**：白盒期使用浅灰/分区色块网格贴图（不同楼层或墙地拉高明度差），既避免纯色丢失景深与尺度感，也避免高频写实贴图干扰比例判断。

## 3. 量化参数与反模式（Quantitative Specs & Anti-Patterns）

> 换算基准：`1 m ≈ 3.57 studs`；Roblox 标准 R15 角色高约 `5.5 studs`（对应人类参考 `1.8 m`）。程序化校验时应以实际绑定 `Humanoid`/碰撞胶囊体尺寸为准，下表提供默认跨引擎起点。

| 构件 / 指标 | 公制 / UE5 / Unity 参考 | Roblox Studs 参考 | 程序化校验公式 / 说明 |
| :--- | :--- | :--- | :--- |
| 角色碰撞盒（宽 × 高） | UE `60×176 cm` / Unity `1.0×1.8 m` | 约 `2.0–3.0 × 5.5 studs` | 碰撞盒通常大于可视模型以防卡顿 |
| 眼高（1P 相机） | UE `152 cm` / Unity `1.5–1.7 m` | 约 `4.5–5.0 studs` | 1P 眼高通常略低于模型真实眼睛位置 |
| 标准墙体（厚 × 高） | UE `20×300–400 cm` / Unity `0.1–0.2×3.0 m` | 厚 `≥ 1.0` × 高 `11–14 studs` | 墙高 ≈ 角色高 `150%–200%`；防穿透厚 ≥ 1 stud |
| 标准门洞（宽 × 高） | UE `110–140×210–230 cm` / Unity `1.25×2.5 m` | 宽 `4.0–5.0` × 高 `7.5–9.0 studs` | 门宽需比走廊窄以留门框（另加 `0.5–0.7 studs`） |
| 最小走廊宽 | UE `150 cm` / Unity `2.0 m` | 最小 `5.5–7.0`；3P 推荐 `9–12 studs` | 绝对底线 `≥ 2×` 角色宽；3P 需留相机摆臂净空 |
| 最低 / 常规净高 | Quake 极限 `57 u` / 常规 `128 u` | 最低 `7.0`；常规 `11–14 studs` | 3P 镜头/跳跃战斗区建议 `≥ 14–16 studs` |
| 台阶（踏高 × 踏深） | UE `15×25–30 cm` / 美国 `7×11 in` | 踏高 `0.5–0.6` × 踏深 `0.9–1.1 studs` | 坡度 `30°–35°`（`arctan(7/11)=32°`）；每 `12–16` 级设平台 |
| 斜坡坡度 | Quake 推荐 `1:2`（`26.57°`） | `≤ 30°`（优先对齐世界轴） | 避免对角线 AABB 斜坡导致有效坡度变陡 |
| 怪物 / NPC 空间余量 | Quake 规则：≥ `2×` 怪物宽高 | 距墙/顶额外留 `≥ 1.5–2 studs` | 如大体型单位必须置于 2 倍体高的房间防止寻路卡死 |
| 重生到目标跑图时长 | *Dirty Bomb* 基准 `8–12 s` | `跑速 × (8–12 s)` | `WalkSpeed=16` 时约 `128–192 studs`（过长产生挫败） |

**反模式（Anti-Patterns）**：
- **纯色白盒 / 提前上精细贴图**：纯色丢失距离参照；过早贴高频材质掩盖比例错误并提高迭代成本。
- **在关键路径逼迫极限操作**：把最大跳跃距离/火箭跳等极限指标放主线，导致多数玩家反复坠落。
- **按现实比例硬搬尺寸**：真实住宅门窄（`~91 cm` / 36 in）、房顶矮，放进游戏尤其是第三人称镜头下会严重憋屈穿墙。
- **迷信单一指标表（过度 RGD 化）**：数字只是辅助决策的工具，无法替代实机走图的手感验证。
- **过早雕刻地形或玩弄样条线**：在主干结构未验证前沉迷地形刷子与复杂曲线，忽略可玩性与动线。

## 4. 当前阶段（S1–S3）避坑要点

- **S1–S3 严禁精细建模与外部 3D 软件往返**：白盒期在引擎内用几何体/模块化方块完成，避免“改一块石头要导出→编译→进包验证一小时”的低效循环。
- **Roblox R15 自动缩放陷阱**：启用 `AutomaticScalingEnabled` 时不同玩家 `BodyHeightScale`/`BodyWidthScale` 会改变体型；门洞、走廊与天花板必须按**上限体型**而非最低 R6 体型校验净空。
- **台阶高度与整墙高度的除尽坑**：按 `15 cm` 踏高配 `400 cm` 墙高会得到 `26.6` 级（出现残缺台阶）。早期统一让 `墙高 = 踏高 × 整数`（如 `300 = 15×20` 或 Roblox `12 = 0.6×20`）。
- **相机 FOV 与速度感知联动**：未锁定基础 `FOV`（建议水平 `60°–90°`）与 `CameraOffset`/眼高前，空间显得太大或太小往往是镜头参数而非几何体本身的问题。
- **移动端 `AutoJumpEnabled` 兼容**：低矮装饰边缘（< `1.5 studs`）可能误触移动端自动跳跃，阻挡物/栏杆碰撞需高于跳跃触发阈值。

**黄金 Luau 实操片段（Roblox 角色尺度与跳跃跨度自动校验，直接挂入 `studio_execute_luau` 体检）**：
```lua
-- 按当前 StarterPlayer / Workspace 重力实时核算安全跳跃与门洞净空指标
local StarterPlayer = game:GetService("StarterPlayer")
local g = workspace.Gravity
local v = StarterPlayer.CharacterJumpPower
local speed = StarterPlayer.CharacterWalkSpeed
local maxJumpH = (v * v) / (2 * g)
local airTime = (2 * v) / g
local maxJumpDist = speed * airTime
print(string.format(
    "[MetricsAudit] SafeJumpH<=%.2f (Max %.2f) | SafeGap<=%.2f (Max %.2f) | MinDoor>=4.5x8.0 | MinCorridor3P>=9.0 studs",
    maxJumpH * 0.8, maxJumpH, maxJumpDist * 0.8, maxJumpDist
))
```

## 5. 专属实机验收红线（QA & Studio Verification）

1. **零卡滞全路径通行**：使用目标引擎实际碰撞胶囊体（Roblox 含最大允许 R15 缩放体型）沿关键路径执行自动/人工遍历，门洞、走廊、楼梯、转角 **0 卡头、0 蹭墙停滞、0 掉出世界**。
2. **相机净空无穿模**：在最窄走廊、门洞转角及低矮屋檐下旋转第三人称镜头 360°，相机不得频繁贴脸拉近至遮挡角色或穿出外墙看到背面剔除。
3. **关键路径跳跃与坡度安全余量**：主线所有平台跳跃高度/距离 `≤ 角色极限值的 80%`；所有必经斜坡角度 `≤ MaxSlopeAngle - 10°` 且无“看似可走实际滑落”的假斜坡。
4. **AABB 与墙厚防穿透检查**：所有可碰撞外墙厚度 `≥ 0.2 m`（Roblox `≥ 1.0 stud`），无相邻模块错位缝隙导致视线漏光或角色卡缝。
5. **Metrics Zoo 回归同步**：任何核心角色移速、重力、跳跃力或体型调整后，必须在 1 轮迭代内重新跑通 Metrics Zoo 验证所有既有建筑指标。

## 6. 人类开发者教学与实战来源

- **The Level Design Book (Robert Yang et al.) — *Metrics***：https://book.leveldesignbook.com/process/blockout/metrics
  - 蒸馏要点：区分 Player/Physics Metrics 与 Building Metrics；强调世界对齐网格贴图、Metrics Zoo、*Psychonauts 2* Jump Preview 弧线预览、相机 FOV/眼高对速度感知的影响，及 Unity/Unreal/Quake 基准表与 RGD 批判。
- **The Level Design Book (Robert Yang et al.) — *Blockout***：https://book.leveldesignbook.com/process/blockout
  - 蒸馏要点：白盒五法 Primitives/Brushes/Modular/Sculpting/Splines、标准迭代循环、Scale Figure、*Dirty Bomb* 8–12 秒跑图节奏基准与不适合传统灰盒的特例。
- **The Level Design Book (Robert Yang et al.) — *Quake metrics***：https://book.leveldesignbook.com/process/blockout/metrics/quake
  - 蒸馏要点：AABB 碰撞壳体 Hull 0/1/2 与斜坡对角线变陡暗坑、台阶/坡度 1:2 比例、以及“怪物空间 ≥ 2× 宽高”防卡死法则。
- **World of Level Design (AlexG) — *UE5: Complete Guide to Player Scale, Environment Dimensions and Creating to Proportions***：https://www.worldofleveldesign.com/categories/ue5/guide-to-scale-dimensions-proportions.php
  - 蒸馏要点：UE5 标准 180 cm 角色参照、墙厚 20 cm / 高 300–400 cm、门宽 110–140 × 高 210–230 cm、台阶 15×30 cm 与整墙高度除尽计算坑。
- **Roblox Creator Hub Documentation — *Humanoid***：https://create.roblox.com/docs/reference/engine/classes/Humanoid
  - 蒸馏要点：R15 `BodyHeightScale`/`BodyWidthScale`/`HeadScale` 与 `AutomaticScalingEnabled` 机制、`CameraOffset`、`AutoJumpEnabled` 触屏行为约束。
