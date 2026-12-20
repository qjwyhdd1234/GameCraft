# Skill: 地下城、室内建筑动线与多层立体结构（Dungeons, Interiors & Verticality）

适用场景：地下城 Lock-and-Key 钥匙锁拓扑规划、魂系/银河城立体捷径互联（Shortcuts & Loops）、多层室内建筑上下净空与防第三人称相机撞墙尺度规范。

## 1. 全流程步骤（Full Workflow）

1. **先画任务依赖图（Mission Graph），再落物理平面**：与几何布局解耦，先用有向依赖图定义 `Start`、`Boss/Exit`、小钥匙/门（`Key → Lock`）、关键道具/能力障碍（`Item/Ability → Obstacle`）、机关开关（`Switch A/B → Barrier`）及软/硬门禁（`Hard` 强制 vs `Soft` 可凭技巧绕过）。
2. **反向校验拓扑可解性与非线性度**：从 `Boss/Goal` 反向回溯到 `Start`，核验“每把锁的拓扑层级必低于其对应钥匙（Lock is lower than its key）”，杜绝软锁（Softlock）与死循环；适度引入双路径/分支汇聚提升探索选择权。
3. **映射立体互联与捷径（3D Cross-Section & Loopbacks）**：在剖面视角规划 ≤ 3 个核心高度平面（底/中/顶），将远端探索区通过**单向门（从内开启）、可踢落梯子、纵向电梯或单向落差**回环连接到早期 Hub/安全区。
4. **锁死建筑与防穿模尺度（Metrics First）**：建灰盒前先定统一玩家碰撞体、门洞、墙高、楼梯坡度与**第三人称相机净空**；优先用模块化套件（Modular Kit）拼装，确保每层地板高度严格匹配楼梯步数整数倍。
5. **布设垂直地标与视觉锚点**：在上下层开口、中庭天井、电梯井或高窗处设置可见地标/远景预览，让玩家直观感知“我在上方/下方某处看过这里”，用上下关系替代纯东西南北罗盘指引。
6. **执行多层寻路与相机碰撞验收**：对每层平面分别采样 `targetY` 做垂直净空与射线检测，并用第三人称相机在最窄走廊、门洞转角及楼梯间实机扫描防撞墙/穿墙。

## 2. 常青品质与审美标准（S4/S5-Ready）

- **结构真实感与惊喜回环**：捷径开启瞬间能让玩家脑内 3D 地图“咔嗒”拼合（FromSoftware 式无缝探索）；回环应符合建筑逻辑，避免过于生硬、像在刻意讨好玩家的传送门。
- **主次动线清晰分层**：宽阔明亮通道承担主循环（Primary Circulation），窄道/通风管/侧梯承担潜行与捷径次循环（Secondary Circulation）；门洞尺寸始终小于所在走廊以容纳门框并暗示过渡。
- **垂直叙事与单向承诺**：利用重力不对称性——向下掉落（One-way drop）轻快且天然切断退路，强迫玩家专注下一段挑战；向上攀爬则需付出明确空间成本（楼梯/坡道/梯子）与回报预期。
- **室内外视野对比与防幽闭**：室内通道不宜长期低于 3.0 m（除非刻意营造压抑/恐怖氛围）；在长廊节点适时插入挑高中庭或采光窗缓解幽闭，同时提供远景方向线索。
- **第三人称相机呼吸感**：相机始终有平滑的推进与绕转缓冲空间，仅在极端窄缝才允许拉近贴身，绝不频繁弹跳或直接穿入墙体背面暴露空洞（Backface）。

## 3. 量化参数与反模式（Quantitative Specs & Anti-Patterns）

换算基准：`1 stud = 0.28 m`（`1 m ≈ 3.57 studs`）。

| 参数项 | 公制（m） | Roblox（studs） | 适用与来源依据 |
| :--- | :--- | :--- | :--- |
| 角色参考碰撞体 | W 0.6–1.0 × H 1.8 m | W 2.1–3.6 × H 5.0–6.4 studs | Unity/UE 常规胶囊体 & WoLD 180×60×60 cm 基准 |
| 标准室内墙高（层高基线） | 3.0 m（偏宏大 4.0 m） | 10.7 studs（常用 11–12 / 14） | FPS/常规室内舒适下限；WoLD 300/400 uu 规范 |
| 第三人称室内建议净空 | ≥ 3.5–4.5 m | ≥ 12.5–16.1 studs | 预留俯仰相机臂与头顶 HUD 余量，防顶棚压镜头 |
| 墙体厚度（Interior Wall） | 0.10–0.20 m | 0.4–0.7 studs（推荐 ≥ 1.0） | 防薄壁穿模/漏光/相机穿墙；WoLD & TLDB 规范 |
| 常规门洞（W × H） | 1.1–1.4 × 2.1–2.3 m | 3.9–5.0 × 7.5–8.2 studs | 再加 0.1–0.2 m（0.4–0.7 studs）门框余量；WoLD |
| 第三人称双人/舒适走廊净宽 | ≥ 2.0–3.0 m | ≥ 7.1–10.7 studs（推荐 10–12） | ≥ 2× 角色宽度为底线；留出相机水平偏移绕转空间 |
| 现代楼梯踏步（H × D） | 0.15 × 0.30 m | 0.54 × 1.07 studs | 坡度约 30–35°；20 阶 = 3.0 m 整层高度（WoLD） |
| 楼梯平台/折返（Landing） | 每 12–16 阶设 1 平台 | — | 防超长工业感直梯失控，改善视野转折（TLDB） |
| 同区域最大楼层平面数 | ≤ 3 层（底/中/顶） | — | 超过 3 层易导致认知混乱与路径重复（TLDB） |

**反模式（Anti-Patterns）**
- **线性伪迷宫**：表面有很多拐角死胡同，但 Mission Graph 实际是一条直线，死胡同毫无奖励或捷径价值。
- **拓扑软锁（Softlock）**：把钥匙锁在需要该钥匙打开的门后，或单向落差下方没有出口/回环梯。
- **写实住宅尺度直搬游戏**：照抄现实 2.4 m 层高与 0.9 m 窄门，第三人称相机在转身和跳跃时疯狂撞墙抽搐。
- **层高与楼梯步数错位**：非整数倍层高导致楼梯末端悬空或多出半阶绊脚石（如 4.0 m 墙配 0.15 m 踏步 = 26.6 阶）。
- **无视觉锚点的多层堆叠**：上下层全靠贴图相似的封闭楼梯井连接，玩家完全无法建立空间方位感。

## 4. 当前阶段（S1–S3）避坑要点

- **先验 Mission Graph JSON，再造几何**：AI 生成地下城时先输出 `{nodes, edges, key_id, lock_id, lock_type}` 并做拓扑排序/可达性 BFS 校验，确认 `Start → Boss` 存在至少 1 条无软锁通路后，再映射到网格/模块化房间。
- **分层 `targetY` 严格隔离射线检测**：多层垂直穿插结构中，导航、刷怪落地、掉落物吸附和门洞畅通检测必须指定当前楼层的 `targetY` 与上下搜索区间（如 `[floorY - 1, floorY + layerHeight]`），严禁全局垂直向下打无限长射线导致上层道具/AI 吸附到下层地板。
- **墙厚下限硬约束 ≥ 1 stud**：灰盒阶段虽理论墙厚 0.4–0.7 studs，但在 Roblox 物理与第三人称相机球体/射线碰撞下易穿壁透视，建议模块化内墙统一 ≥ `1.0–1.5 studs`。
- **网格对齐层高 & 灰盒棋盘贴图**：S1–S3 灰盒优先采用带标尺的棋盘/网格占位材质（Triplanar/World-aligned），禁止纯色大块面丢失比例与深度感；建立小型 Metrics Zoo 测试走廊、门洞、楼梯与单向落差。
- **捷径门标记双向状态**：脚本生成的单向捷径门必须明确区分 `LockedSide`（提示“从另一侧打开”）与 `UnlockSide`（可交互拉杆/推门），并在解锁后持久化状态避免回环失效。
- **黄金参考代码（Roblox 分层 targetY 地面吸附 + 单向捷径门状态模板）**：
```lua
-- 在多层立体地牢中仅检测当前楼层高度区间 [floorY - 1, floorY + layerHeight] 的地面
local function snapToLayerFloor(x: number, z: number, floorY: number, layerHeight: number, ignore: { Instance }): number?
	local origin = Vector3.new(x, floorY + layerHeight - 0.5, z)
	local params = RaycastParams.new()
	params.FilterType = Enum.RaycastFilterType.Exclude
	params.FilterDescendantsInstances = ignore
	local result = workspace:Raycast(origin, Vector3.new(0, -(layerHeight + 1.5), 0), params)
	return result and result.Position.Y or nil
end

-- 单向捷径门：仅允许从 UnlockSide 交互开启并持久化解锁状态
local function bindOneWayShortcutDoor(door: BasePart, unlockPrompt: ProximityPrompt)
	door:SetAttribute("ShortcutUnlocked", false)
	unlockPrompt.Triggered:Connect(function()
		if door:GetAttribute("ShortcutUnlocked") then return end
		door:SetAttribute("ShortcutUnlocked", true)
		door.CanCollide = false
		door.Transparency = 0.8
		unlockPrompt.Enabled = false
	end)
end
```

## 5. 专属实机验收红线（QA & Studio Verification）

- [ ] **拓扑可达性与防软锁校验**：在不依赖穿模/BUG 的前提下，遍历所有 `Key → Lock`、`Switch → Barrier` 与 `Shortcut` 路径，确认无循环依赖、无死锁、无未使用的废钥匙。
- [ ] **第三人称相机防撞墙扫描**：操控角色以最大旋转角速度穿越最窄走廊、门洞、L 型拐角及楼梯井，确认相机不穿墙露底、不剧烈抖动遮挡角色头部。
- [ ] **上下净空与跳跃测试**：在最低室内顶棚、门洞上方与楼梯拐角处连续跳跃，确认角色不卡顶棚碰撞体、相机不被压入角色体内。
- [ ] **多层垂直穿插零漏网**：站在上层平台向下方楼层观察/丢投射物，确认楼板无单面透视缝隙、梯子/电梯井开口大小匹配角色碰撞盒且底部落地无掉出地图。
- [ ] **捷径回环感知测试**：从深处开启单向门或踢落梯子回到早期区域，玩家应能在 3–5 秒内认出熟悉的 Hub 地标并确认往返耗时显著缩短。

## 6. 人类开发者教学与实战来源

1. **Boris (BorisTheBrave.Com) — *Lock and Key Dungeons***：https://www.boristhebrave.com/2021/02/27/lock-and-key-dungeons/
   - 蒸馏要点：抽象钥匙锁定义（道具/能力升级/密码/事件标志）；硬门禁 vs 可技巧绕过的软门禁；将任务图（Mission Graph）与物理空间解耦的设计方法，以及多锁多钥匙与非线性度分析（引用 Joris Dormans）。
2. **Mark Brown (Game Maker's Toolkit) — *How my Boss Key dungeon graphs work***：https://www.patreon.com/GameMakersToolkit/posts/how-my-boss-key-13801754
   - 蒸馏要点：标准化地下城图论符号（入口/Boss/小钥匙/锁门/关键道具/机关开关）；从 Boss 反向回溯验证流程；“锁的层级必低于其对应钥匙”的拓扑校验原则。
3. **The Level Design Book — *Verticality***：https://book.leveldesignbook.com/process/layout/flow/verticality
   - 蒸馏要点：同区域推荐 ≤ 3 个高度平面（底/中/顶）；重力不对称（单向落差向下流动 vs 向上爬升成本）；垂直地标替代指南针指引；手柄/主机平台应减少高频高低起伏，优先离散平坦层+缓坡。
4. **The Level Design Book — *Metrics***：https://book.leveldesignbook.com/process/blockout/metrics
   - 蒸馏要点：物理度量 vs 建筑度量；Unity/UE 角色胶囊体、墙高、门洞与最小走廊宽（≥ 2× 玩家宽度）参考表；楼梯 30–35° 坡度与每 12–16 阶设平台；Metrics Zoo 测试图与世界对齐网格贴图方法。
5. **World of Level Design (AlexG) — *UE4: Guide to Player Scale and World/Architecture Dimensions***：https://www.worldofleveldesign.com/categories/ue4/ue4-guide-to-scale-dimensions.php
   - 蒸馏要点：标准建筑比例基准——角色 180 cm、平均墙高 300 cm（偏宽大 400 cm）、墙厚 10–20 cm、门洞 210–230×110–140 cm、踏步 15×30 cm（20 阶严格匹配 300 cm 整层高）。
6. **Yoann Pignole (Game Developer) — *Third person camera design with free move zone***：https://www.gamedeveloper.com/design/third-person-camera-design-with-free-move-zone
   - 蒸馏要点：第三人称相机高度、距离、俯仰角、水平偏移与碰撞/遮挡处理优先级（优先保持最小距离绕转/拉近，绝不轻易穿入角色模型）。
7. **James Roha (Medium) — *World Design lessons from FromSoftware***：https://medium.com/@Jamesroha/world-design-lessons-from-fromsoftware-78cadc8982df
   - 蒸馏要点：魂系无缝回环世界（单向门、垂梯、跨层电梯）；前期用三维剖面草图规划垂直关系；高低层远景地标相互呼应以强化探索成就感。
