# Skill: 日常场景道具与可交互机关建模全流程（Scene Props & Interactive Mechanisms）

适用场景：家具桌椅、路灯火把、宝箱木桶、货架摊位、告示牌、控制台仪表盘、拉杆开关、压力板、可开启闸门、陷阱齿轮等静态装饰道具与可动/可交互机关。

## 1. 全流程步骤（Full Workflow）

### 阶段 A：功能叙事与运动拆解（Function & Articulation Plan）
1. **先明确用途与交互状态**：区分三类道具：
   - **静态叙事道具（Static Prop）**：烘托世界观与生活痕迹（木桶、书架、餐桌、货箱）。
   - **可破坏/可拾取道具（Breakable / Pickup）**：需要独立完整六面、明确重心与清晰的高亮轮廓（药水瓶、补给箱、陶罐）。
   - **可交互机关（Interactive Mechanism）**：在建模前必须先列出**静态底座（Base）**与**活动部件（Moving Parts）**的清单、运动类型（旋转铰链 / 直线滑动 / 弹起下压）和精确行程（如盖子绕 X 轴掀开 `0°→105°`、拉杆前后摆动 `±35°`）。
2. **体量对照角色锚定**：所有道具必须对照 `5.5 studs`（约 `1.7m`）角色尺度标定——桌面高 `2.5–3 studs`、椅面高 `1.5–1.8 studs`、门把手/拉杆操作高度 `3–3.5 studs`、宝箱宽 `3–4 studs`。

### 阶段 B：大形块面与机械结构建模
1. **轮廓剪影 + 60/30/10 细节分配**：
   - `60%` 主体大结构（箱体、桌板、灯柱底座）；
   - `30%` 功能连接件（金属包角、木箍、铰链、支架、底座脚垫）；
   - `10%` 视觉焦点（锁扣、符文核心、仪表指针、把手、发光指示灯）。
2. **分体穿插建模（Intersecting Sub-Parts）**：钉子、金属包边、合页、表盘指针等小零件作为独立子体插入主体并删掉贴合面的隐藏背板，避免为了强行一体无缝而制造灾难级布线。
3. **活动部件必须具备真实避让与内腔**：
   - 可打开的宝箱/抽屉/门：内部必须有完整厚度的内壁与底板，合页轴线严格落在盖子后缘，开合全程**零穿模**。
   - 齿轮/活塞/拉杆：槽口留出 `5%–10%` 机械间隙，拉杆底座开真实导槽而非让铁棍直接插穿实心铁块。

### 阶段 C：枢轴绑定与拓扑优化
1. **活动件枢轴（Pivot）精准归轴**：
   - 静态道具：Origin 放在**底部几何中心（`Z=0`）**，拖进场景即稳稳落地。
   - 可动子部件（箱盖、门扇、拉杆、仪表指针、转轮）：每个活动部件拆为独立命名子网格（如 `Chest_Base`、`Chest_Lid`、`Chest_Latch`），且**枢轴直接对齐机械转轴中心**，导出到引擎后用一条旋转/Tween 或 `Motor6D / HingeConstraint` 即可直接驱动，无需手算偏移矩阵。
2. **局部化减面与倒角**：溶解平直面上不影响剪影的分割线，关键棱边保留 `1-Segment Bevel + Weighted Normal` 捕捉高光，避免“锋利纸片边”。

### 阶段 D：UV、烘焙与叙事质感（Storytelling Materials）
1. **烘焙前强制三角化**：保证法线贴图在不同引擎中零着色畸变。
2. **视觉焦点倾斜 UV 权重（Hero Texel Priority）**：锁扣、表盘、铭牌、屏幕、交互按钮在 UV 中分配 `1.5×–2×` 面积，背面板与底面缩小，让玩家近看交互区极其锐利。
3. **通道打包与锐化**：将 `Metallic (R) + Roughness (G) + AO (B)` 打包成单张 ORM 贴图；BaseColor 烘焙后在 Blender Compositor（Color Management 设为 `Standard`）做轻微 **Diamond Sharpen**，让 `1K` 贴图呈现接近 `2K` 的边缘锐度。
4. **交互信号视觉引导（Affordance）**：可交互部位（拉杆握柄、按钮、锁孔、机关核心）使用高对比材质/微自发光（Emissive）/磨损亮边，与暗沉底座拉开明度差，让玩家不靠文字提示也能一眼看出“这里能点/能拉”。

### 阶段 E：材质磨损与故事感
- 在把手、边缘、踏板处叠加**边缘磨损掉漆（Curvature Edge Wear）**，在接缝与螺丝周围叠加**暗色油污/灰尘（Inverted AO）**，避免道具像刚出厂的塑料玩具。

### 阶段 E：人类实战蒸馏补充（语义原点、Collection 导出管线与 ORM 打包）
1. **三类语义原点（Semantic Origins）与导出管线**（The Technical Artist）：
   - **落地道具**设底面正中（Base-Center）；**贴墙/网格模块**设网格角点（Grid-Corner）；**可动机关（箱盖/拉杆/门扇）**严格设在铰链/转轴中心（Hinge-Axis）。
   - 用 Blender **Collection 即导出管线**：正式资产归入 `SM_*` 集合，辅助高模/布尔源归入 `_source` 集合并在导出时自动剔除；FBX 导出预设锁定 `FBX All`、`Bake Space Transform`、`Smoothing: Face / Normals Only`、`Add Leaf Bones: Off`，并注意跨引擎轴向与 `100x` 缩放换算。
2. **Texel Density 量化公式与屏幕占比法**（Rebus / Beyond Extent / Paul H. Paulino）：
   - 遵循 **`TD = TextureResolution / WorldSize`**：背景道具 **`5.12 px/cm`**，玩家近距离交互 Hero 道具 **`10.24–20.48 px/cm`**；按屏幕占比法（Screen Relation Method）为不可见底面缩减 UV 面积，把像素集中到正面交互区。
3. **预三角化烘焙与 ORM 通道严格约定**（Polycount Wiki / PLAYTEX / g-soos）：
   - 烘焙前必须对低模**显式三角化**（防止 Blender 与目标引擎内部三角化对角线不同步导致法线 X 交叉阴影），先跑低分辨率测试烘焙确认无 Cage 穿刺，再出 `16-bit` 成品并留足 Edge Padding。
   - **ORM 打包规范**：`R = AO`（无贴图默认填 `255`）、`G = Roughness`（默认 `128`）、`B = Metallic`（默认 `0`），**强制关闭 sRGB（Linear/Non-Color）**；若源图为 Unity Smoothness 需先执行 `255 - v` 反转，并按目标引擎（glTF / UE / Unity HDRP）核对通道槽位。

## 2. 常青品质与审美标准（S4/S5-Ready）

- **交互可读性（Visual Affordance）**：玩家在 3 秒内扫视房间，就能分清哪些是背景家具、哪些是可开启/可拉动的机关。
- **结构自圆其说**：灯笼有挂钩与燃料/光源、宝箱有合页与锁舌、控制台有走线与散热栅格，经得起第一人称凑近观察。
- **风格与材质统一**：木纹粗细、金属粗糙度、倒角宽度与同场景建筑和角色保持同一美术语言。

## 3. 量化参数与反模式（Quantitative Specs & Anti-Patterns）

| 维度 | 推荐量化标准 | 典型反模式（严禁出现） |
| :--- | :--- | :--- |
| 普通静态道具面数 | `200 – 1,500` tris（木桶/椅/灯） | 一只普通木桶做到 15,000 面 |
| Hero 复杂机关面数 | `2,000 – 6,000` tris（宝箱/控制台/齿轮门） | 把可动盖子与底座合并成单个死网格无法打开 |
| 贴图分辨率 | 小道具 `512px`（或拼合 Props Atlas `2048px`）；Hero 机关 `1024–2048px` | 每个小杯子、小书本单独配一张 2K 贴图 |
| 活动件命名与枢轴 | `Prop_Base` + `Prop_Lid` / `Prop_Lever`，枢轴精确在转轴上 | 枢轴全留在世界原点，引擎里一旋转整个盖子飞出去 |
| 粗糙度区分 | 木头 `0.65–0.85`，铁件 `0.35–0.55`，磨亮把手 `0.2–0.35`，玻璃/发光件低粗糙 | 全道具统一默认 Roughness `0.5` 毫无材质区分 |

## 4. 当前阶段（S1–S3）避坑要点

- **拒绝“零厚度薄片”**：桌布、灯罩、箱盖、告示牌必须有真实厚度（`Solidify`），绝不留单面平面导致背面穿帮。
- **多道具优先共用图集**：同一房间内的 4~8 个小道具尽量在一次脚本中统一排布 UV 到一张 `2048px` Props Atlas，显著减少 Roblox 上传素材数与运行内存。
- **机关动画预演**：在 Blender 导出前，直接用脚本把活动子件旋转到极限开启角（如 `0°` 与 `95°`）各截一张图，提前发现盖子撞后沿、拉杆穿面板等硬伤。

- **烘焙前必三角化 + ORM 禁开 sRGB**：未预先三角化的四角面在引擎重算对角线必出 X 形法线伪影；ORM 打包图若误开 sRGB 会导致 Roughness 与 AO 曲线整体发亮发假。
- **Roblox `SurfaceAppearance` 与 glTF 命名陷阱**：`SurfaceAppearance` 的贴图属性多为 Plugin Security（运行时脚本不可改），仅 `Color`、`EmissiveStrength` 及 `EditableImage` 可动态调；另金属度反光依赖 `Lighting.EnvironmentSpecularScale = 1`（为 `0` 时金属贴图彻底失效）；glTF 导入时若节点与网格同名会自动追加 `_Node` 后缀。
- **黄金脚本（Roblox 可交互机关铰链 Tween 驱动，零偏移矩阵直接绕转轴开合）**：
```lua
-- 适用于 Blender 已将 Chest_Lid 枢轴精准归至铰链轴心的资产
local TweenService = game:GetService("TweenService")

local function toggleHingedLid(lidPart: BasePart, closedCFrame: CFrame, isOpen: boolean)
	local targetAngle = if isOpen then math.rad(-100) else 0
	local goal = { CFrame = closedCFrame * CFrame.Angles(targetAngle, 0, 0) }
	local info = TweenInfo.new(0.45, Enum.EasingStyle.Back, Enum.EasingDirection.Out)
	TweenService:Create(lidPart, info, goal):Play()
end
```

## 5. 专属实机验收红线（QA & Studio Verification）

1. **姿态极限测试（机关专属）**：在 Blender 或 Roblox 中实际驱动机关从关闭态到开启态全程动画，确认**转轴无漂移、零穿模、内腔无漏光/反面**。
2. **尺度与接地检查**：摆放在标准角色旁核对操作高度合理；底座稳落 `Z=0` 无悬浮无下陷。
3. **远近辨识度**：中景一眼识别出道具类别与可交互高亮部位；近景检查锁扣/表盘/木纹无 UV 拉伸与黑边。
4. **几何与导出回读核验（工具依赖说明）**：当前主链未内置自动网格质检工具；导出后需借助当前环境可用的离线几何检查能力（如 Blender `--factory-startup` 脚本回读或 GLB 预检）确认子网格命名清晰、缩放归 `1.0`、零倒置法线。缺乏对应能力时应标为待人工核对/未自动验证。

## 6. 人类开发者教学与实战来源

- **The Technical Artist — Blender For Game Artists**：https://thetechnicalartist.com/blender/for-games.html
  - 蒸馏要点：三类语义原点（底中/角点/铰链轴）；`SM_*` 与 `_source` 集合分离导出管线；FBX 导出规范（`FBX All`、`Bake Space Transform`、`Smoothing: Face/Normals Only`、`Add Leaf Bones: Off`）及跨引擎 100x/轴向换算。
- **Rebus Render Farm (Beyond Extent / Paul H. Paulino) — Texel Density Basics Every Artist Should Know**：https://rebusfarm.net/blog/texel-density-basics-every-artist-should-know
  - 蒸馏要点：`TD = Res / WorldSize` 计算公式；背景 `5.12 px/cm` vs Hero `10.24–20.48 px/cm` 标准；Screen Relation Method 优先级分配。
- **Polycount Wiki — Texture Baking**：http://wiki.polycount.com/wiki/Texture_Baking
  - 蒸馏要点：烘焙前强制低模三角化同步对角线、先低分辨率试烘查 Cage 穿刺、Edge Padding 防 Mipmap 渗色、16-bit 精度防色带。
- **PLAYTEX AI & g-soos — ORM Texture Packer Spec**：https://www.playtex.ai/orm-texture-packer 与 https://g-soos.github.io/ORM-Packer/
  - 蒸馏要点：`R=AO(255)`、`G=Roughness(128)`、`B=Metallic(0)` 非 sRGB 打包标准、Smoothness 反转（`255 - v`）与 glTF/Unity HDRP 槽位对照。
- **Roblox Creator Hub — SurfaceAppearance & MetalnessMap**：https://create.roblox.com/docs/reference/engine/classes/SurfaceAppearance 与 https://create.roblox.com/docs/reference/engine/classes/SurfaceAppearance/MetalnessMap
  - 蒸馏要点：`SurfaceAppearance` 贴图属性运行时只读、`EmissiveStrength` 防过曝钳位及 `EnvironmentSpecularScale = 1` 金属反光前提。
- **Roblox Creator Hub — 3D Importer (FBX / glTF)**：https://create.roblox.com/docs/studio/importer
  - 蒸馏要点：`Scale Unit` 默认 Studs、`Set Pivot to Scene Origin` 及 glTF 同名节点自动加 `_Node` 后缀的层级差异。
