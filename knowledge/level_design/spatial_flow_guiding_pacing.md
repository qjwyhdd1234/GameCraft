# Skill: 空间动线、视觉引导与节奏张弛（Spatial Flow, Guiding & Pacing）

> **适用场景**：在关卡拓扑草图（Layout）、灰盒动线编排、视距与地标布置、光色引导、交互可用性（Affordances）设计及单局/章节节奏曲线（Pacing / Kishōtenketsu / Loops）评审阶段使用。将“潜移默化的引导”转化为**可量化视距射线（Sightline Raycast）、明度对比与节拍状态机约束**。

## 1. 全流程步骤（Full Workflow）

1. **定义核心动线拓扑与节奏图（Flow & Beat Chart）**：在搭建前画出节点流程图（Flowchart）或节奏曲线（横轴分钟/路径长度，纵轴强度 `0–10` 或 `0–5`）。按 Valve 分类法标记每个节拍（Explore / Combat / Choreo / Puzzle），并明确是否采用 **起承转合（Kishōtenketsu）** 四段式或 **Teach → Test → Twist** 三段式教学。
2. **布置锚点地标与视距走廊（Landmarks / Weenies & Sightlines）**：确立出生点朝向（直接面向首段目标或关键框架），用高耸且剪影独特的地标（Weenie）建立远景锚点。在关键转角放置“开放空隙视线”（Sightlines）与**拒绝-奖励（Denial & Reward）**遮挡，使目标先可见、途中暂隐、再从更近的新角度重现。
3. **叠加分层引导信号（Layered Wayfinding Aids）**：遵循“先隐晦后直白”梯度叠加：环境建筑与叙事痕迹 → 几何轮廓与地面材质差异（Leading Lines / Ground Composition）→ 光源与色温/明度对比 → 面包屑（Breadcrumbing 收集物/金币）→ 明确标识/动态 UI 兜底。
4. **植入可信的交互可用性（Affordances & Boundaries）**：为可攀爬、可破坏、可通行物体建立全图一致的视觉语言（颜色/形状/磨损痕迹），并用“硬边界（实墙/高差）”与“软边界（栏杆/浅沟/半遮挡）”清晰区分不可去与可窥探区域。
5. **构建回流与捷径（Loops & Shortcuts）**：在非纯线性关卡中，让支线回流主路，并在高强度区块或 Boss 前设置单向门/电梯/可推倒障碍物等捷径，降低跑尸挫败并强化“空间是一个有机整体”的心理地图（Mental Map）。

## 2. 常青品质与审美标准（S4/S5-Ready）

- **尊重玩家自主权的“寻路（Wayfinding）”而非强迫操控**：优秀设计提供清晰空间信息帮助玩家构建心智地图（Kevin Lynch 五要素：Paths 路径、Edges 边界、Districts 区域、Nodes 节点、Landmarks 地标），同时允许玩家偏离主线探索支线，而非用假隐晦强行按头走直线。
- **反套路与真实荒野感例外**：高度地标化与面包屑会让地图显得像“迪士尼乐园”（安全可预测的 Architecture of Reassurance）；若体验目标是荒野迷失或探索解谜，应刻意克制人工路标，让地形本身承担寻路。
- **拒绝纯线性审美疲劳**：哪怕主线强引导（如 *Disneyland*），也常通过非致命支线分叉最终汇回主路，赋予“自由选择的幻觉”。
- **终局强度未必最高**：参照 *Dark Souls* / *Portal* / *Half-Life 2*，最终高潮或 Boss 战往往以主题升华和技巧综合检验为主，避免用冗长无喘息的极限强度耗尽玩家。

## 3. 量化参数与反模式（Quantitative Specs & Anti-Patterns）

> 换算基准：`1 m ≈ 3.57 studs`，标准角色高约 `1.8 m / 5.5 studs`。下列引导确定性（% Certainty）与结构比例蒸馏自 *The Level Design Book* 实证表及迪士尼/任天堂/Naughty Dog 实践。

| 维度 / 机制 | 关键量化指标 / 梯度 | 跨引擎 / Roblox 参考 | 校验方式 / AI 可执行规则 |
| :--- | :--- | :--- | :--- |
| **Sightline（开放视距）** | 确定性约 `35%`（情境工具） | 出生点到首地标直线距离 `15–60 m`（`54–215 studs`） | 从出生点相机高度向前做 Raycast，确保无遮挡且目标占视口显著剪影 |
| **Lighting & Color 对比** | 确定性约 `40%` | 关键出口亮度/饱和度显著高于背景暗部 | 通道入口处布置定向聚光/高对比色门框（如暗橙环境中的亮蓝门） |
| **地面构图 / 材质引导** | 确定性约 `55%`（如铁轨/木板/磨损带） | 路径边缘与地面材质明度差显著 | 检查主路径 Floor 材质/色相是否与两侧草地/杂物形成连续带状区隔 |
| **Breadcrumbing（面包屑）** | 确定性约 `80%` | 间距约 `2.5–5 m`（`9–18 studs`），串联可见 | 相邻引导收集物之间无遮挡视线，最多跳过 1 个仍可看见下一个 |
| **硬边界 / 全局 UI 兜底** | 硬屏障 `98%` / 全局 HUD `97%` | 无法逾越的墙体/深渊或动态标记 | 仅在测试证明自然引导失败率过高时逐级加码，避免开局即满屏箭头 |
| **Forced Perspective（强制透视）** | 迪士尼主街：逐层缩减 `1/8` | 1 层 `3/4`、2 层 `5/8`、3 层 `1/2` 比例 | 对远处非可达高塔/背景建筑按层微缩，用更小占地拉高纵深感 |
| **Kishōtenketsu（起承转合）** | 4 段独立闭环（约 3–5 分钟/关） | 起（安全演示）→ 承（加压练习）→ 转（规则反转）→ 合（收束释放） | 校验每段是否存在机制变体，且“起”阶段失败成本极低（安全区） |
| **强度波动（Pacing）** | 连续高强度战斗 ≤ `10 min` | 高强节点后接 Explore/Choreo 缓冲段 | 检查节奏表：相邻 Peak 间必须插入低强度恢复区（补给/风景/对话） |
| **Loops（循环节点间距）** | 支线偏离主线宜快速回流 | 每 `1–3 min` 移动时间提供 1 个捷径/回环 | 检查有向图（DAG/Graph）：死胡同须有明确奖励，非死胡同优先闭环 |

**反模式（Anti-Patterns）**：
- **迷信“纯靠几何收敛线就能隐形催眠玩家”**：*The Level Design Book* 明确警示，单靠墙体/管道汇聚（Leading Lines）却缺乏游戏目标关联时，玩家往往根本不会按设计师脑补的方式看过去。
- **破坏“信任契约（Trust Contract）”**：同一套颜色/形状一会儿能攀爬一会儿是纯装饰贴图（除生存恐怖刻意制造压力外），会立刻引发玩家挫败。
- **“只看地上不看天”盲区**：玩家默认平视移动方向，几乎不会主动抬头。高处目标必须靠动态元素（如 *Half-Life 2* 飞鸟）、强光柱或上仰框景（Framing）强行拉视线。
- **起手即高压 / 全程拉满**：没有“安静热身段”与低谷喘息，玩家感官迅速麻木，反而让真正的 Set Piece 失去冲击力。

## 4. 当前阶段（S1–S3）避坑要点

- **S1–S3 切忌用 HUD 箭头掩盖动线缺陷**：白盒测试期必须先关掉任务指引线和强提示 UI，观察真实玩家是否能仅靠体块、门洞与分区色块走通主线。
- **出生点朝向（Initial Spawn Orientation）必须硬锁**：线性/关卡制游戏生成玩家时，用程序显式对齐 `CFrame`/Forward Vector 指向首个视线目标，避免玩家一出生面对白墙。
- **区分“未写完的假门”与“可开捷径”**：S1–S3 用统一颜色编码（如橙/红表示锁死需从另一侧开、绿/亮白表示当前可通行），避免把设计师尚未完工的阻挡误当成视觉暗示。
- **单向捷径防软锁（Softlock）**：电梯、单向门、跌落坑在灰盒脚本期必须测试双向可达性及异常死亡后的出生点回退，绝不能把玩家永久困在已通关区或底坑。
- **光照别等美术阶段才做**：David Shaver（Naughty Dog）建议在 Blockmesh 阶段就带上基础颜色与引导光，因为光色本身是动线测试的一部分。
- **黄金参考代码（Roblox 出生点朝向锁地标 + Sightline 通视校验）**：
```lua
-- 强制对齐出生点朝向首个地标，并从眼高发射 Sightline 射线检查是否被意外遮挡
local function alignSpawnAndVerifySightline(spawnPart: BasePart, landmark: BasePart, ignore: { Instance }): boolean
	local flatTarget = Vector3.new(landmark.Position.X, spawnPart.Position.Y, landmark.Position.Z)
	spawnPart.CFrame = CFrame.lookAt(spawnPart.Position, flatTarget)
	local eyeOrigin = spawnPart.Position + Vector3.new(0, 5.4, 0)
	local params = RaycastParams.new()
	params.FilterType = Enum.RaycastFilterType.Exclude
	params.FilterDescendantsInstances = ignore
	local hit = workspace:Raycast(eyeOrigin, landmark.Position - eyeOrigin, params)
	return hit == nil or hit.Instance:IsDescendantOf(landmark)
end
```

## 5. 专属实机验收红线（QA & Studio Verification）

1. **盲测零提示通关率**：移除任务箭头与文字指引，让初次接触地图的测试者（或视线模拟脚本）从出生点出发，能在一眼内识别主路径方向，关键分叉口无长时间停顿折返。
2. **视距与遮挡射线检查**：在出生点与每个核心节点（Nodes），向下一目标地标或出口发射 Sightline 射线；若被意外柱体/杂物完全遮挡且非刻意“Denial & Reward”，必须调整构图或抬高地标。
3. **Affordance 一致性审计**：扫描全图所有可交互/可攀爬/可破坏物，确保 100% 共享同一套颜色/轮廓/材质标签；不可通行区域均具备显式物理阻挡与视觉否认（Denying Affordance）。
4. **节奏曲线无疲劳平台期**：核对关卡 Beat Sheet，开局需有低风险热身/教学区（`Ki`），高强度战斗/跳跃段后必须跟随低强度安全缓冲或奖励节点，禁止连续两段以上满强度无补给消耗。
5. **回流与捷径可达性闭环**：运行拓扑图连通性检查，所有主/支线均无“进入后无法返回且无死亡重置”的死锁节点；每条捷径解锁后均可缩短返回关键节点（篝火/存档点/大厅）的跑图时长 ≥ 40%。

## 6. 人类开发者教学与实战来源

- **The Level Design Book (Robert Yang et al.) — *Wayfinding***：https://book.leveldesignbook.com/process/blockout/wayfinding
  - 蒸馏要点：Kevin Lynch 心智地图五要素、Wayfinding 对比强迫引导的反思、四级引导确定性量化表 `1–20% / 35–60% / 70–93% / 95–98%`、玩家平视习惯与反寻路/荒野案例。
- **The Level Design Book (Robert Yang et al.) — *Pacing***：https://book.leveldesignbook.com/process/preproduction/pacing
  - 蒸馏要点：Valve 四类节拍 Explore/Combat/Choreo/Puzzle、*Portal* Teach-Test-Twist、强度曲线图、起手缓慢/高低交替/终局避免过度消耗、以及 *Assassin's Creed* 同心圆渗透圈层。
- **The Level Design Book (Robert Yang et al.) — *Disneyland (California, USA)***：https://book.leveldesignbook.com/studies/irl/disneyland
  - 蒸馏要点：蒸馏 Scott Rogers GDC 2009 演讲：Weenies 地标原理、主街 1/8 逐层缩减 Forced Perspective 强制透视、支线回流与 Architecture of Reassurance 批判。
- **Eurogamer (Tom Phillips) — *Nintendo's "kishōtenketsu" Mario level design philosophy explained***：https://www.eurogamer.net/how-nintendos-best-mario-levels-were-structured-using-chinese-poetry
  - 蒸馏要点：任天堂导演林田宏一拆解 *Super Mario 3D Land / 3D World* 的“起承转合”四段式关卡结构与第三步 `Ten` 反转哲学。
- **Game Developer (Tom Pugh) — *Level Design Tips and Tricks***：https://www.gamedeveloper.com/design/level-design-tips-and-tricks
  - 蒸馏要点：Affordances 信任契约、Leading Lines、Denial & Reward 遮挡-重现法则、软/硬边界、Breadcrumbing 面包屑与光照引导实战。
- **GDC Vault (David Shaver, Naughty Dog & Robert Yang, NYU) — *Invisible Intuition: Blockmesh and Lighting Tips to Guide Players and Set the Mood***：https://www.gdcvault.com/play/1025179/Level-Design-Workshop-Invisible-Intuition
  - 蒸馏要点：强调在 Blockmesh 灰盒阶段即同步色彩、光影与视觉语言，用 Affordance 与 Denying Affordance 减少对 HUD 标记和强制镜头的依赖。
