# Skill: 开放世界、主城枢纽与兴趣点密度（Open World, Hubs & Towns）

**适用场景**：AI 设计或校验开放世界大地图、区域探索动线、主城枢纽（Hub-and-Spoke）、城镇功能分区与远景地标可见性时调用。适用于 Unity、Unreal Engine 与 Roblox Studio 等跨引擎管线（统一基准 `1 stud = 0.28 m`，`1 m ≈ 3.57 studs`）。

## 1. 全流程步骤（Full Workflow）

1. **定义空间拓扑与主城 Hub 架构（Macro Topology）**
   - 先画全局拓扑骨架：主城/安全区采用 **Hub-and-Spoke（辐射枢纽）**，中心为强辨识度中央广场与地标，向外辐射 3–6 条通往不同生态区/副本的分支（Spokes）；外部区域优先混合 **Arena/POI（多出入口兴趣点）**、**Corridor（峡谷/河道引导通道）** 与 **Loopback（自然闭环回程）**，避免纯直线死胡同或重复往返疲惫。
   - 为全图 POI 预先编号并按功能归类（任务枢纽/商店/工坊/挑战/风景地标），先定“功能逻辑”，再落具体建筑。
2. **塞尔达三角法则地形雕刻（Triangle Rule Massing）**
   - 用三种尺度的三角形/锥体轮廓塑造起伏地形与天际线，消除对强制地图问号（Question Marks）与“侦探视觉”的依赖：
     - **大三角形（地标）**：远景高耸山峰、尖塔、城堡，作为全图永久方向锚点。
     - **中三角形（视线遮挡与悬念）**：丘陵、崖壁、弯道建筑群，主动遮蔽后方内容，驱动玩家选择“翻越”还是“绕行”，并在转角制造揭示惊喜（Reveal）。
     - **小三角形（微观节奏）**：起伏土坡、石阶、低矮岩脊，用于切换操作节奏（攀爬/滑翔/奔跑/减速观察）。
   - 若某三角形用于隐藏秘密/收集品，必须为其添加**规则外异常特征**（如额外小峰、缺口或孤立凹坑），保持全图视觉语言一致、绝不滥用。
3. **40 秒兴趣点密度排布（40-Second Pacing Rule）**
   - 以玩家默认常态移速（步行/奔跑/骑乘）计算可见半径：确保玩家在野外移动时，**每约 40 秒内必定有至少 1 个值得关注的事件/目标进入视野**（如野生动物群、巡逻 NPC、营地炊烟、异常遗迹、资源节点或远景新地标）。
   - 同时布置动态生态层（守卫巡逻、铁匠打铁、农夫劳作、兽群迁徙），避免世界沦为静态博物馆。
4. **远景地标、视线走廊与地平线校验（Spatial Composition）**
   - 区分**真实可导航地标**（玩家可到达、与当前目标相关）与无效天空盒装饰；通过**高度、体量/疏密、朝向破格（偏离网格旋转）、形状对比（方中放圆）**建立层级。
   - **优先构建真实 Sightline（视线走廊＝留空的开阔通视通道）与 Vista（高处概览视野）**，不要迷信截图式“引导线（Leading Lines）”——真实玩家不会按静态摄影构图走位。
5. **城镇街区功能分区与动线加宽（District Zoning）**
   - 将主城/大镇清晰划分为功能与视觉语言各异的街区：**中心/政务广场（Central）、商业/集市、工业/工坊（Industrial）、居住（Residential）、历史/核心地标区（Historical）**。
   - 为主干道、广场与多人高密度聚集点**刻意留宽尺度（Oversizing）**，降低移动摩擦与碰撞卡顿；采用“**地形 → 建筑体块 → 环境细化**”三阶段锁死灰盒后再细化。
6. **分块流送与预算约束（Streaming & AABB Guard）**
   - 大地图按网格切分 Streaming Chunks，配置近景加载/邻块预加载/多级 LOD 与远景 Impostor/Billboard。
   - 所有城镇建筑、摊位、路灯与 NPC 锚点执行 **AABB 净空避让校验**（门前保留完整进出缓冲矩形、主干道无障碍贯通），并按 Chunk 设定物件数、材质与贴图分辨率预算（移动端参考 `1024×1024` + 图集/Trim Sheet 复用）。

## 2. 常青品质与审美标准（S4/S5-Ready）

- **“先有空间层级，再谈镜头构图”**：开放世界是 360° 游玩的立体空间，不是单角度截图；以玩家任意位置 3 秒内能否通过地标与天际线回答“我在哪、大方向去哪”为核心审美标准。
- **Hub 必须随进度演进**：主城反复回访极易产生重复感，应结合进度变化（新 NPC 入驻、快捷门开启、节日/状态变化）维持新鲜感，使其成为节奏上的“舒缓奖励站”。
- **系统一致性高于堆量**：塔楼/高台等视野锚点应放在“诱发偏离主路去探索”的侧翼，而不是强制锁死线性顺序的关门；同类视觉提示（如特定强调色或建筑曲线）全图含义唯一。
- **统一工业管线与性能纪律**：城市级资产高度依赖模块化构件、Trim Sheet、Shared Materials（BaseColor/Normal/ORM）与实例化批处理（Instancing），而非逐栋独立贴图。

## 3. 量化参数与反模式（Quantitative Specs & Anti-Patterns）

> 换算基准：Roblox `1 stud = 0.28 m`（`1 m ≈ 3.57 studs`）。其中“40 秒法则”源自 CDPR 实测，“大/中/小三角形”与“空间层级/街区划分”源自任天堂/The Level Design Book/80 Level；具体米制距离与 Stud 换算按常见移速 `5 m/s`（慢跑/步行参考，`1 stud = 0.28 m`）及多人城镇动线经验给出。

| 维度 / 参数 | 推荐米制范围 | Roblox Stud 换算 | AI 执行规则 / 说明 | 典型反模式（Anti-Pattern） |
| :--- | :--- | :--- | :--- | :--- |
| 40 秒法则 POI 视野间距 | `~150–200 m`（按 `4–5 m/s` 计） | `~535–715 studs` | 每 `40 s` 航程内 ≥1 个新事件/目标进入视野 | 长达 2–3 分钟空旷跑图，毫无视觉变化与反馈 |
| 大型主地标高度（主城/山峰） | `40–120+ m` | `143–429+ studs` | 确保跨越中三角形丘陵后仍清晰破出天际线 | 主地标被周边民房或山坡完全遮蔽，失去定位功能 |
| 中型遮挡丘陵/建筑群跨度 | `25–80 m` | `89–286 studs` | 制造“看不见背面”的悬念，诱发翻越或绕行 | 平坦大饼地图一览无余，毫无探索期待感 |
| 主城辐射干道宽度（多人） | `8–16 m` | `29–57 studs` | 刻意加宽，保证双向通行+停靠不堵人 | 按真实狭窄小巷等比缩建，多人卡门与视角穿墙 |
| 次级街巷 / 商铺通道宽度 | `4–7 m` | `14–25 studs` | 保持 ≥ 2 倍角色包络宽 + 镜头旋转余量 | 两侧摆满无功能杂物箱子挤占可走宽度 |
| 门前 AABB 进出净空区 | `≥ 3 m × 3 m` | `≥ 10.7 × 10.7 studs` | 禁止生成摊位、灯柱或 NPC 站位堵门 | NPC 或装饰盆栽卡死玩家进出建筑的唯一通道 |
| 城镇功能街区数量（Hub） | `3–5 个` 分区 | 同拓扑数量 | 中心广场 + 商贸 + 工坊 + 居住 + 历史/地标区 | 建筑随机混排、无功能聚类，玩家每次找商店迷路 |
| 单机/开放世界 Chunk 流送 | `128–256 m` 方格 | `457–914 studs` | 近景加载+邻块预载，远景切换 LOD/Impostor | 全城常驻内存或无预加载导致贴图/建筑突兀 Pop-in |

## 4. 当前阶段（S1–S3）避坑要点

- **禁止用静态截图思维做开放世界（Shot Composition Fallacy）**：S1–S3 不要为了某个“宣传图角度”强行摆放伪造引导线或无用天空盒巨物；必须以真实玩家跑图（Playtest）与多角度 Sightline 为准。
- **严禁未锁比例灰盒就做建筑精模**：多人主城最常见返工是道路过窄、广场挤不下人群；S1–S2 必须先用带色块的功能体块（Blockout）实机跑完 Hub-and-Spoke 动线。
- **防止 40 秒法则沦为“机械计时刷怪器”**：若只是在固定间隔机械弹出敌人，玩家很快会察觉套路感并破坏沉浸；应混合静态遗迹、动态生态（动物/NPC 日程）与地形悬念（中三角形 Reveal）。
- **校验跨引擎坐标与原点漂移**：大地图远离世界原点 `(0, 0, 0)` 时留意浮点精度与物理/物品异常，并确认导入缩放严格按 `1 stud = 0.28 m` 对齐角色包络与楼梯坡度。
- **黄金参考代码（Roblox 40 秒 POI 间距与门前 10.7 studs AABB 净空巡检）**：
```lua
-- 校验开放世界 POI 之间是否满足 40 秒视觉密度（535–715 studs）及门前净空区无堵塞
local function auditPoiDensity(poiPositions: { Vector3 }, maxGapStuds: number?): { number }
	local limit = maxGapStuds or 715
	local isolatedIndices = {}
	for i, posA in ipairs(poiPositions) do
		local nearest = math.huge
		for j, posB in ipairs(poiPositions) do
			if i ~= j then nearest = math.min(nearest, (posA - posB).Magnitude) end
		end
		if nearest > limit then table.insert(isolatedIndices, i) end
	end
	return isolatedIndices
end

local function isDoorClearanceFree(doorFrontCFrame: CFrame, ignore: { Instance }): boolean
	local params = OverlapParams.new()
	params.FilterType = Enum.RaycastFilterType.Exclude
	params.FilterDescendantsInstances = ignore
	-- 3m x 3m = 10.7 x 10.7 studs 进出缓冲净空盒
	local hits = workspace:GetPartBoundsInBox(doorFrontCFrame, Vector3.new(10.7, 8, 10.7), params)
	return #hits == 0
end
```

## 5. 专属实机验收红线（QA & Studio Verification）

- [ ] **40 秒盲跑计时测试**：从任意主城出口出发沿非传送路径连续移动，记录两次看到值得关注的新事件/POI 的间隔，超 `45 s` 空白带必须补入中三角形地形悬念或轻量事件。
- [ ] **三秒定位测试**：在主城与野外各随机传送到 3 个点位，不打开小地图（Minimap），3 秒内是否能指出主地标方向与最近功能街区。
- [ ] **视线走廊与天际线验证**：检查所有主干道入口与高处 Vista，确认地标轮廓完整破出天际线且无“假天空盒地标”误导玩家撞空气墙。
- [ ] **AABB 通行与多人压力检查**：沿主城所有门洞、楼梯、集市通道实机走通，无卡脚、无镜头穿墙、无摊位/NPC 堵塞门前 `3 m × 3 m`（`10.7 × 10.7 studs`）净空。
- [ ] **Loopback 与回城体验**：检查主要分支或地下城出口是否提供合理 Loopback 闭环或便捷返程，避免清空区域后长距离枯燥折返。
- [ ] **Streaming 与 LOD 检查**：高速移动穿越至少 2 个 Chunk 边界，确认无明显黑屏卡顿、建筑突然闪烁消失或贴图分辨率崩塌。

## 6. 人类开发者教学与实战来源

1. **Holly Green / Game Developer（综合任天堂 GDC 2017 *Breaking Conventions with The Legend of Zelda: Breath of the Wild* 与 CEDEC 2017 *Field Level Design*）** — *5 design lessons learned from Breath of the Wild* (2023)
   - URL: https://www.gamedeveloper.com/design/5-design-lessons-learned-from-i-the-legend-of-zelda-breath-of-the-wild-i-
   - 蒸馏要点：通过“三角法则（Triangle Theory）”用大（地标）、中（遮蔽背面制造悬念）、小（调控操作节奏）三种尺度的三角形组织地形与地平线，减少对强制导航/侦探视觉的依赖；塔楼等路标应诱发玩家偏离主路自由探索而非锁死线性顺序。
2. **Derek Strickland / TweakTown（引述 CD Projekt RED 活世界设计师 Bartosz Von Ochman 于 noclip *The Witcher 3* 纪录片）** — *Witcher 3's '40 second rule' kept players engaged* (2017/2020)
   - URL: https://www.tweaktown.com/news/59420/witcher-3s-40-second-rule-kept-players-engaged/index.html
   - 蒸馏要点：CDPR 通过玩家测试制定“40 秒法则”——确保玩家在开放世界探索时每 40 秒就能看到并关注到新事物（鹿群、敌对生物、漫游 NPC 或世界事件），同时配合动态生态让世界始终显得鲜活。
3. **The Level Design Book** — *Composition* (2022)
   - URL: https://book.leveldesignbook.com/process/blockout/massing/composition
   - 蒸馏要点：强调 3D **空间构图（Spatial Composition）** 远重于 2D 截图构图，揭穿“引导线（Leading Lines）”谬误；主张用高度、体量/疏密、朝向与形状对比建立层级，通过真实的 **Sightline（留空通视走廊）** 与 **Vista（概览视野）** 辅助判断，且地标必须真实有用而非无效天空盒装饰。
4. **The Level Design Book** — *Typology* (2023)
   - URL: https://book.leveldesignbook.com/process/layout/typology
   - 蒸馏要点：系统总结 **Hub-and-Spoke（辐射枢纽，需随回访更新内容以免枯燥）**、**Arena/POI（多出入口兴趣点）**、**Corridor（可控节奏通道）** 与 **Loopback（自然闭环回程，消除清图后乏味折返）** 等拓扑模式及其适用场景。
5. **Bohdan Verteletskyi（Lead World Designer）** — 80 Level (2026): *Designing Large-Scale Mobile Game Cities: Production, Optimization, & Worldbuilding Expertise*
   - URL: https://80.lv/articles/designing-large-scale-mobile-game-cities-production-optimization-worldbuilding-expertise
   - 蒸馏要点：在 20 km² 多人开放世界城市中预先规划 200+ POI 并划分为中心/工业/居住/历史四大功能街区；刻意加宽街道与开阔广场（Oversizing）以降低高密度多人移动摩擦；按“地形 → 建筑 → 细化”推进，并用网格化 Streaming Chunk、多级 LOD/Impostor、Trim Sheet 图集与 `1024×1024` 移动端贴图预算保障性能。
