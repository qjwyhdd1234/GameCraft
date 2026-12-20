# Skill: 自然地貌、生态分区与环境叙事（Terrain, Biomes & Environmental Storytelling）

**适用场景**：AI 程序化或半自动构建室外自然关卡、生态过渡带（Biome Transition）、植被/岩石簇散布与无文字环境叙事场景时调用。适用于 Unity、Unreal Engine 与 Roblox Studio 等跨引擎管线（统一使用 Y-up 或导入前做轴向转换，`1 stud = 0.28 m`）。

## 1. 全流程步骤（Full Workflow）

1. **锁基准尺度与主视线构图（Blockout First）**
   - 先定核心焦点（Focal Point / Main Landmark）与玩家主入口视点，用极简地形高度图 + 2–3 个大轮廓占位体完成空间占比与“呼吸空间（Breathing Room）”验证。
   - **前/中/远景分层规划**：前景放置低饱和框景物（岩石/低矮灌木/树根，留出中央通视走廊）；中景放置生态主体与玩法事件锚点；远景放置大尺度地貌轮廓与高耸地标，降低高频细节噪声。
2. **程序化海拔与坡度分层（Slope & Height Auto-Layering）**
   - 按地形法线与 `Vector3.Up` 夹角（坡度 `θ`）自动分配地表材质层：
     - 平缓区（`θ < 20°`）：草地 / 壤土 / 苔原（主生态层）。
     - 过渡坡（`20° ≤ θ < 40°`）：碎石 / 裸土 / 落叶泥层（使用高度遮罩 Height Blend，避免线性半透明糊边）。
     - 陡峭岩壁（`θ ≥ 40°`）：崖壁岩石层，并强制启用三平面映射（Tri-planar Mapping）消除垂直面纹理拉伸。
   - 在低洼与水源附近叠加湿度/高度遮罩（Wetness / Loam Mask），形成自然凹陷积土与湿润边缘过渡。
3. **60/30/10 主色调与玩法可读性绑定**
   - 锁定单一主调色板文件（Master Palette），各生态子调色板必须从主调色板衍生（先扩明度/饱和度阶梯，再谨慎加新色相）。
   - **60%** 低饱和主环境色（天空、地形、远山背景）；**30%** 辅助结构色（岩石、树干、建筑体块）；**10%** 高对比强调色（专属留给可交互物、采集点、任务路径或威胁源）。
4. **三级植被与石块簇散布（Hierarchical Cluster Scatter）**
   - 遵循“**核心大物件 → 次级中物件 → 边缘细碎过渡**”的扩散式散布规则（从大到小辐射，而非全图均匀撒点）：
     - **一级（锚点）**：大树/巨石，间距最宽，锁定主构图与阴影遮挡。
     - **二级（过渡）**：灌木/倒木/中石，沿一级外缘半径分布，填补轮廓断层。
     - **三级（地表融合）**：草丛/蕨类/落叶/碎石，按地形材质遮罩（Auto-Grass Mask）与湿度/曲率分布；用“植被擦除层（Foliage Eraser）”主动清空道路、广场与叙事交互区。
5. **5 点贴地与 AABB 避让校验**
   - 所有非悬浮自然物件在生成时执行 **5 点向下射线贴地**（底面包围盒中心 + 4 角），取最低支撑点或法线均值并允许可控嵌入式下沉（树根/岩石嵌入 `10%–25%` 高度以消除悬空）；检测相邻物件 AABB/胶囊体，阻止树干穿模道路、生成点或叙事核心道具。
6. **因果链环境叙事布景（Causal Environmental Storytelling）**
   - 按“**原因 → 过程 → 结果 → 动态/环境反应**”顺序摆放物件，让玩家通过主动观察（Pull Information）而非文字说教推断“这里发生过什么”（What Happened Here?）：
     - ① 物理地形与环境基底（塌方/水蚀/烧焦地表）；
     - ② 主事件核心道具（翻倒的马车、熄灭的营火、断刃）；
     - ③ 次级因果痕迹（散落的货物轨迹、车辙方向、烟灰与潮湿边缘、指向性的光照对比）；
     - ④ 交互/系统反应层（可破坏/可点燃/残留状态变化）。

## 2. 常青品质与审美标准（S4/S5-Ready）

- **色彩服务于玩法信息**：先确保“什么能交互 / 什么有危险 / 往哪走”在灰阶图与色盲滤镜下依然清晰，再追求写实或风格化氛围；禁止外来资产保留原贴图色相“临时凑合”（必须 Recolor-on-Import）。
- **少资产高复用**：大场景岩石优先用 2–3 个大轮廓简洁、多角度可用的基础模型，通过非均匀缩放 + 世界空间/Scale-Aware 双层法线混叠保持统一纹素密度（Texel Density）。
- **双面植被与体积感**：植被叶片启用双面着色与边缘绒毛/次表面散射（Fuzzy/SSS），法线贴图仅增强 R/G 通道、锁定 B 通道避免光照畸变；强化自阴影 AO 以呈现层次。
- **缩略图与眯眼测试（Squint Test）**：截图缩小至约 `231 px` 宽或模糊眯眼观察，主焦点剪影与 10% 强调色必须依然跳出，无碎片化视觉噪点。

## 3. 量化参数与反模式（Quantitative Specs & Anti-Patterns）

> 换算基准：Roblox `1 stud = 0.28 m`（`1 m ≈ 3.57 studs`）。表中坡度、比例与散布层级规则来自人类美术/关卡实践，具体数值范围与 Roblox 换算为 AI 程序化执行默认基准。

| 维度 / 参数 | 推荐米制范围 | Roblox Stud 换算 | AI 执行规则 / 说明 | 典型反模式（Anti-Pattern） |
| :--- | :--- | :--- | :--- | :--- |
| 地表坡度分层（草/土/崖） | `<20°` / `20°–40°` / `≥40°` | 同角度阈值 | 材质层必须用 Height Blend，陡坡启用 Tri-planar | 垂直悬崖拉伸草地贴图；生硬线性渐变糊成一团 |
| 颜色面积配比（主/辅/强调） | `60% / 30% / 10%` | 同视觉占比 | 60% 背景降饱和，10% 仅分配给可交互/威胁/目标 | 满屏高饱和荧光绿/多色互抢，主体被背景吞没 |
| 一级大树/巨石簇间距 | `10–25 m` | `36–89 studs` | 先定主构图锚点与通视走廊，再向外辐射 | 泊松/随机均匀铺满全图（“牙签森林”效应） |
| 二级灌木/中石辐射半径 | 距一级 `2–6 m` | `7–21 studs` | 围绕一级物件根部成簇分布，破除孤立感 | 灌木孤立飘在开阔草地正中，无母体关联 |
| 三级地表草石过渡宽度 | `1–3 m` 衰减带 | `3.6–10.7 studs` | 沿材质遮罩边缘由密到疏，道路用 Eraser 清空 | 植被直穿土路/木栈道或截断成死板直角边界 |
| 岩石/树干嵌入深度 | 资产高度 `10%–25%` | 同比例 | 5 点射线检测斜坡，低侧补埋避免边缘悬空 | 单点中心贴地导致斜坡一侧底面大面积悬空 |
| 前景框景安全净空宽度 | `≥ 4–8 m` 通视口 | `14–29 studs` | 前景物体避开玩家主行进轴线与出生点正前方 | 树冠/巨石直接堵死出生点第一眼视线 |
| 叙事微场景半径（单组） | `4–10 m` | `14–36 studs` | 每组 1 主焦点 + 3–6 次级因果道具 + 1 引导光 | 无因果关系的“随机垃圾堆”（Random Clutter） |

## 4. 当前阶段（S1–S3）避坑要点

- **禁止在未验证灰盒（Blockout）前精铺植被**：S1–S2 阶段只放 Terrain + 主体轮廓 + 简光验证尺度与呼吸空间，避免 S3 重构地形时大规模推倒重来。
- **跨引擎轴向与单位双重校验**：导出/生成前强制确认米制 vs. Stud 缩放（禁止把 `1 stud` 误当 `1 m`，否则尺寸偏差高达 3.57 倍）；Unity/Roblox 为 Y-up、Unreal 为 Z-up，脚本写入前校验法线朝向。
- **S1–S3 禁做全图随机噪点堆砌**：先确保每个生态区至少有 1 处干净的开阔负空间（Negative Space）和 1 条清晰主路径，宁可少放也不要让玩家卡死在碰撞体密集的灌木丛里。
- **材质/光照别提前“盖遮瑕”**：不要在 S1–S2 用重度后期（Bloom/高饱和 LUT/浓雾）掩盖地形比例失调或地表色彩脏乱，灰阶下可读才算通过。
- **黄金参考代码（Roblox 5 点贴地 + 坡度分层与 15% 嵌入防悬空模板）**：
```lua
-- 5 点射线采样地形最低支撑面与平均坡度，按 15% 高度嵌入式放置自然岩石/树根
local function placeNaturalPropOnSlope(model: Model, centerXZ: Vector3, embedRatio: number?, ignore: { Instance }): boolean
	local _, size = model:GetBoundingBox()
	local halfX, halfZ = size.X * 0.4, size.Z * 0.4
	local offsets = {
		Vector3.zero, Vector3.new(halfX, 0, halfZ), Vector3.new(-halfX, 0, halfZ),
		Vector3.new(halfX, 0, -halfZ), Vector3.new(-halfX, 0, -halfZ),
	}
	local params = RaycastParams.new()
	params.FilterType = Enum.RaycastFilterType.Exclude
	params.FilterDescendantsInstances = ignore
	local minY, normalSum, hits = math.huge, Vector3.zero, 0
	for _, off in ipairs(offsets) do
		local r = workspace:Raycast(centerXZ + off + Vector3.new(0, 200, 0), Vector3.new(0, -400, 0), params)
		if r then
			minY = math.min(minY, r.Position.Y)
			normalSum += r.Normal
			hits += 1
		end
	end
	if hits < 5 then return false end
	local slopeDeg = math.deg(math.acos(math.clamp(normalSum.Unit:Dot(Vector3.yAxis), -1, 1)))
	if slopeDeg >= 40 then return false end -- ≥40° 陡崖不放植被
	local sink = size.Y * (embedRatio or 0.15)
	model:PivotTo(CFrame.new(centerXZ.X, minY + size.Y * 0.5 - sink, centerXZ.Z))
	return true
end
```

## 5. 专属实机验收红线（QA & Studio Verification）

- [ ] **灰阶与眯眼测试**：关闭颜色（灰阶截屏）并缩至缩略图大小，主路径、可交互物与地形前中远三层明度仍可瞬间区分。
- [ ] **贴地与穿模零容忍**：实机沿主路径与斜坡环绕行走，检查岩石、树干、叙事道具无一处底面悬空（Air Gap > `0.15 m` / `0.5 stud`）或明显穿模阻挡通行。
- [ ] **坡度拉伸检查**：检查所有 `≥40°` 崖壁与河岸切面，确认无纵向纹理拉伸（UV Stretching）与重复平铺接缝。
- [ ] **生态边缘自然度**：随机抽查 3 处 Biome 交界或道路边缘，确认存在“大→中→小”三级过渡及高度/湿度遮罩融合，无硬切边界。
- [ ] **环境叙事盲测**：不看任何 UI 提示或文本，仅凭现场道具与光影能否在 5 秒内复述出“这里发生过什么事件/接下来应该留意什么”。
- [ ] **性能与视距裁剪**：在目标设备/Studio 中检查草丛与远景 LOD/Impostor 切换无剧烈 Pop-in，无多余散落高模堵塞碰撞查询。

## 6. 人类开发者教学与实战来源

1. **Harvey Smith（Arkane Studios）& Matthias Worch（LucasArts）** — GDC 2010: *“What Happened Here? – Environmental Storytelling”*
   - URL: https://www.worch.com/2010/03/11/gdc-2010/ （GDC Vault 条目：https://www.gdcvault.com/play/1012647/what-happened-here-environmental ）
   - 蒸馏要点：将环境作为叙事媒介，强调让玩家主动推断（Pull Information）而非被动接收文字灌输；结合道具、光照、贴图、构图与动态系统反应（Environmental Reaction）打造具有历史感与因果一致性的空间。
2. **Joshua Williams（Senior 3D Artist, Kixeye）** — 80 Level (2017): *Vegetation Production in Environment Design*
   - URL: https://80.lv/articles/vegetation-production-in-environment-design
   - 蒸馏要点：先完成主构图灰盒与呼吸空间（曾果断推翻过密植被重开空间）；大场景岩石只需 2 块简洁大轮廓基础型 + 世界空间/Scale-Aware 双层法线混叠；植被摆放按“大物件居中 → 小细节向外辐射至壤土”的分层过渡原则；叶片使用双面着色、Fuzzy Shading，且仅增强法线 R/G 通道、锁定 B 通道为 1。
3. **VEA Games** — 80 Level (2015): *Landscape Auto Material: Easy Natural Environments Creation*
   - URL: https://80.lv/articles/landscape-auto-material-easy-natural-environments-creation
   - 蒸馏要点：基于坡度角自动映射材质层、陡坡使用 Tri-planar 消除拉伸、层间采用 Height-mask 高度遮罩融合；按遮罩从大到小形成扩散式自动草地分布，并提供 Foliage Eraser 擦除层清理路径区域。
4. **Bugnet Blog** — *Color Palettes for Indie Games* (2026)
   - URL: https://bugnet.io/blog/color-palettes-for-indie-games
   - 蒸馏要点：将 60-30-10 法则落地为“60% 低饱和环境主色 / 30% 辅助结构色 / 10% 高对比交互与威胁强调色”；色彩首先是玩法信息而非单纯装饰；坚持主调色板文件约束与导入重着色（Recolor-on-Import），并用灰阶截图、色盲滤镜与 `231 px` 缩略图/眯眼测试验收。
5. **80 Level 案例拆解** — *Creating a Dreamy Game-Ready Landscape in UE4 & Substance Designer* (2021)
   - URL: https://80.lv/articles/creating-a-dreamy-game-ready-landscape-in-ue4-substance-designer
   - 蒸馏要点：利用三层坡度角自动混叠草/土/崖壁材质，并通过材质遮罩+手绘层驱动自动草地/花朵生成；通过强 AO 提升植被自阴影体积感，配合克制的景深减少远景噪点。
