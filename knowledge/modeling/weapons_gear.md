# Skill: 武器与装备建模全流程（Weapons & Gear）

适用场景：冷兵器（单手剑、双手巨剑、长戟、战斧、匕首、镰刀）、远程与热兵器（弓弩、手枪、步枪、科幻射线枪）、防具与法器（盾牌、法杖、圣典、箭袋、背包、提灯）。

## 1. 全流程步骤（Full Workflow）

### 阶段 A：握持尺度与剪影功能规划
1. **以手掌与角色为绝对尺标**：
   - 先锚定握柄直径与长度（适配 `5.5 studs` 角色手掌：单手握柄粗 `0.22–0.32 stud`、长 `0.9–1.2 studs`；双手巨剑/长戟握柄长 `1.8–2.5 studs`；盾牌背带/握把留出小臂穿入余量）。
   - 武器全长必须与攻击判定距离（Hitbox）一致：匕首 `2–2.5 studs`、单手剑 `4–5 studs`、双手巨剑 `6.5–8 studs`、长戟/法杖 `7.5–9.5 studs`。
2. **三段式视觉层次（60/30/10）**：
   - 刀剑/斧戟：刃身（攻击区，亮金属/清晰刃脊）→ 护手与格挡件（视觉重心，雕花/符文/宝石）→ 握柄与配重球（防滑缠布/皮革，压暗防抢戏）。
   - 枪械/科幻武器：机匣主体 → 枪管/瞄具/弹匣（可动拆卸区）→ 握把与枪托（人体工学暗色哑光）。
   - 盾牌/法杖：正面大盾徽/法杖核心晶体（视觉焦点）→ 金属包边/铆钉（结构保护）→ 背面握把与加固横梁（不可偷工减料留光板）。

### 阶段 B：硬表面精准建模与分件构造
1. **核心组件分体穿插（Multi-Part Assembly）**：
   - 将刃身、护手、握柄、缠带、配重球、枪管、弹匣、扳机、盾牌包边与握把建为同一物体内（或独立父子层级）的**独立子部件**，删掉互相嵌入处的不可见端面。
   - **可动/可换部件独立命名与归轴**：枪械的滑套（`Slide`）、弹匣（`Magazine`）、扳机（`Trigger`）、枪口挂点（`MuzzlePoint`），或法杖的悬浮旋转核心（`Orb_Core`），必须拆为独立子网格并对齐真实运动轴。
2. **锋利刃脊与硬表面倒角（Sharp Silhouette + Catching Bevels）**：
   - 刀刃截面采用**菱形或六边形带血槽（Fuller）**结构，刃脊与护手转折处用 `1-Segment Bevel + Weighted Normal` 制造清晰锐利的高光线，绝不把剑身做成扁平纸片。
   - 缠布/皮革握柄采用真实螺旋带缠绕微凸起（或烘焙法线），杜绝纯圆柱贴个格子图敷衍。
3. **拓扑局部化与剪影保真**：
   - 护手弯弧、枪管圆柱（`12–16` 边近景 / `8–12` 边第三人称）保证圆润剪影；平直剑身中段溶解多余横切边，只在弧度转折与刃尖处加密。

### 阶段 C：握持枢轴与挂点标准（Grip Pivot & Attachments）
1. **统一右手握持枢轴（Grip Origin）**：
   - 将整把武器的根原点（Origin）精准放在**主手握柄正中**，且朝向严格统一：
     - 刃尖/枪口指向 **前方（`-Z` 或 `+Y`，按引擎导出规范统一）**；
     - 刃口/准星指向 **上方（`+Z` / `+Y`）**；
     - 护手左右对称居中。
   - 导出后引擎挂进手掌 `RightGripAttachment` 时可实现零偏转直接贴手。
2. **VFX 刀光与枪口锚点预留**：冷兵器预留 `Trail_Tip`（刃尖）与 `Trail_Base`（刃根）两个空对象/挂点；枪械/法杖预留 `Muzzle` / `CastPoint` 与 `ShellEject` 挂点。

### 阶段 D：UV 倾斜分配与高精 PBR 烘焙
1. **第一/第三人称 UV 优先级**：
   - 玩家最常近看的**护手、枪身侧面、瞄具、刃面纹饰、盾面徽章**分配最高 Texel Density；握柄内侧与盾背略缩小；对称件（左右对称护手/剑身双面）在无文字/非对称战损前提下可**镜像叠放 UV** 翻倍清晰度（烘焙前需将镜像 UV 岛平移 `+1.0 U` 防止烘焙冲突）。
2. **烘焙前强制三角化**：避免狭长剑身三角面剖分反转导致刃面出现“X 型黑影折痕”。
3. **强烈材质反差（Material Contrast）**：
   - 刃口抛光钢（`Metallic 0.9–1.0, Roughness 0.15–0.28`）vs 护手古铜/黑铁（`Metallic 0.85, Roughness 0.35–0.50`）vs 握柄缠布/皮革（`Metallic 0.0, Roughness 0.72–0.88`）vs 宝石/符文（低粗糙 + 自发光 Mask）。
   - 用 Curvature 提亮刃缘磨白与护手磕碰，用 Inverted AO 压暗护手与刃根接缝油污/血渍。

### 阶段 E：人类实战蒸馏补充（FPS 像素密度、UV 优先级缩减与生命周期做旧）
1. **第一人称武器 TD 与非对称 UV 预算**（80 Level / Andrew Stokaliuk）：
   - FPS 近景持握武器主区 Texel Density 达 **`120–170 px/cm`**；长条配件（如消音器/长枪管）优先采用**非正方形贴图（如 `4096×2048`）**避免正方形贴图撑出 `234 px/cm` 的无谓像素浪费。
   - **分级缩减不可见 UV 壳**：常驻遮挡/底面 UV 缩至基准的 **`50%`**，仅在换弹瞬间露出的弹匣/内部件缩至 **`30%`**，将高像素留给枪机、准星与握把。
2. **硬边必拆 UV 缝 & 双组 Bevel Shader 提速**（Polycount Wiki / Andrew Stokaliuk）：
   - 严格执行 **`Hard Edge ⇒ UV Seam`**（硬边处必须断开 UV 壳并留足 Padding，否则法线烘焙必出黑边）；对称镜像件接缝处保持中性平法线 **`RGB(128, 128, 255)`**，并用 Explode 或 `_high`/`_low` Match-by-Name 防相邻零件交叉投影。
   - 高模倒角拆为 **`base`（大倒角）** 与 **`small_det`（微倒角）** 两组 Bevel Shader 烘焙，可省去繁琐卡线并保持全枪倒角宽度一致。
3. **生命周期做旧顺序 & 3m/5m 可读性检查**（Andrew Stokaliuk）：材质叠加必须按真实制造与使用顺序：**基体金属/烤漆 → 加工划痕/边缘掉漆 → 手握油脂粗糙度变化 → 硝烟/泥尘积灰**；在 **3m 与 5m 视距**下检视大轮廓与明暗对比，确保远看依旧利落不糊成一团灰。

## 2. 常青品质与审美标准（S4/S5-Ready）

- **第一人称检视级精度**：即便把相机贴到武器前 30cm 旋转审视，刃脊折线、护手连接结构、缠布收口、螺丝铆钉与盾牌背面握把依然完整可信。
- **剪影辨识度**：纯黑剪影下能立刻区分武器定位（轻盈细剑、厚重斩首巨剑、科幻脉冲步枪、古树法杖）。
- **视觉重心与配重合理**：护手厚度能包住剑根，配重球与刃长协调，盾牌背面有手臂绑带与主握把，绝不出现“头重脚轻纸片感”。

## 3. 量化参数与反模式（Quantitative Specs & Anti-Patterns）

| 维度 | 推荐量化标准（第三人称 / 第一人称） | 典型反模式（严禁出现） |
| :--- | :--- | :--- |
| 第三人称武器面数 | `1,500 – 4,500` tris（盾牌/法杖 `2,000 – 5,000`） | 一把小匕首做到 `30,000` tris |
| 第一人称 Hero 武器 | `5,000 – 12,000` tris（瞄具/枪口圆润无折角） | 第一人称视角下枪管只有 6 条边呈锯齿六边形 |
| 贴图与材质 | 单套 `1024px`（第三人称）或 `2048px`（第一人称）ORM 打包 | 一把剑拆 6 个独立 2K 材质球 |
| 握持枢轴 | 精确在握柄手掌中心，刃尖朝向规范 | 枢轴在剑尖或世界原点，装备进手后倒插手臂 |
| 材质与战损 | 金属/皮革/宝石粗糙度明确分层 + 刃缘高光 | 全武器单一灰白金属色无粗细变化像锡纸 |

## 4. 当前阶段（S1–S3）避坑要点

- **细长剑身防着色撕裂**：长条形剑身/枪管极易因自动平滑角度不当产生斜向黑影；务必在刃脊与护手硬边标 Sharp 或加 `1-Segment Bevel + Weighted Normal`，且**烘焙前必须三角化**。
- **镜像 UV 烘焙防花图**：使用对称重叠 UV 时，烘焙阶段必须把镜像半边 UV 向 U+1 移出 `[0,1]` 象限，防止两面射线打架产生噪点斑块。
- **Roblox Tool / 导入与金属反光规范**：单网格面数硬上限 **20,000 tris** 且必须 watertight；装备在角色手上的武器 MeshPart 必须关闭碰撞（`CanCollide = false, Massless = true`），防止把角色卡飞；若武器使用 `SurfaceAppearance` 金属贴图，场景 `Lighting.EnvironmentSpecularScale` 必须设为 `1`（默认 `0` 会导致金属彻底无高光）。攻击判定走服务端 Hitbox/Raycast 而非物理刚体碰撞。
- **硬边不拆 UV 缝与镜像中线接缝**：任何锐边（Sharp Edge）若未在 UV 断开并留 Padding，烘焙法线必沿棱线出现明显黑线；对称武器中轴镜像面法线须垂直于对称平面（法线贴图中性色 `128,128,255`）以消除中线折痕。
- **黄金参考代码（Roblox 武器安全挂手 Motor6D 模板）**：
```lua
-- 将武器模型以零物理干扰挂载到 R15 右手，并同步清除多余碰撞
local function equipWeaponToRightHand(character: Model, weaponModel: Model, gripOffset: CFrame?)
	local rightHand = character:FindFirstChild("RightHand")
	local handle = weaponModel.PrimaryPart or weaponModel:FindFirstChild("Handle")
	if not (rightHand and rightHand:IsA("BasePart") and handle and handle:IsA("BasePart")) then return end
	for _, part in ipairs(weaponModel:GetDescendants()) do
		if part:IsA("BasePart") then
			part.CanCollide = false
			part.Massless = true
			part.Anchored = false
		end
	end
	weaponModel.Parent = character
	local motor = Instance.new("Motor6D")
	motor.Name = "WeaponGripMotor"
	motor.Part0 = rightHand
	motor.Part1 = handle
	motor.C0 = gripOffset or CFrame.new(0, -0.2, -0.1)
	motor.Parent = rightHand
end
```

## 5. 专属实机验收红线（QA & Studio Verification）

1. **手掌同框试握检查**：将武器挂到标准角色右手后，检查**正/侧/背/持握特写**四视角——手掌严密握住握柄（无悬浮、无手指穿透护手）、刀刃朝向与挥砍方向一致。
2. **反光扫描检查**：在实机或 Blender 中绕武器旋转光照，确认刃面反光流畅笔直、无三角面“X 型”阴影断裂。
3. **可动件与挂点检查**：确认枪械弹匣/滑套运动无穿模，刀光 `Trail_Tip / Trail_Base` 与枪口 `Muzzle` 位置准确。
4. **几何与导出回读核验（工具依赖说明）**：当前主链未内置自动网格质检工具；导出后需借助当前环境可用的离线几何检查能力（如 Blender `--factory-startup` 脚本回读或 GLB 预检）核验零倒置法线、零破洞、零超标面数、缩放归 `1.0`。缺乏对应能力时应标为待人工核对/未自动验证。

## 6. 人类开发者教学与实战来源

- **Andrew Stokaliuk (80 Level, 2026) — Breakdown: How to Make a Weapon Look Realistic and Eye-Catching**：https://80.lv/articles/breakdown-how-to-make-a-weapon-look-realistic-and-eye-catching
  - 蒸馏要点：FPS 武器 `120–170 px/cm` TD、隐藏壳 `50%` / 换弹壳 `30%` UV 缩减、长配件 `4096×2048` 矩形贴图、`base`/`small_det` 双组 Bevel Shader、3m/5m 可读性验收与生命周期做旧顺序。
- **Blacksteinn / Mikhail Kalabin (ArtStation) — MIDPOLY: THE ULTIMATE GUIDE**：https://www.artstation.com/blogs/blacksteinn/7o3WB/midpoly-the-ultimate-guide-with-all-working-nuances
  - 蒸馏要点：硬表面 1 段倒角 + Weighted Normal 控面数与高光锐利度。
- **Polycount Wiki — Smoothing Groups**：http://wiki.polycount.com/wiki/Smoothing_Groups
  - 蒸馏要点：`Hard Edges ⇒ UV Seams` 铁律与平滑组切分对烘焙法线黑边的影响机制。
- **Polycount Wiki — Normal Map**：https://wiki.polycount.com/wiki/Normal_map
  - 蒸馏要点：Explode / Match-by-Name 防部件交叉烘焙、对称镜像中轴使用中性平法线 `(128,128,255)` 消除接缝。
- **Roblox Creator Hub — 3D Modeling Specifications**：https://create.roblox.com/docs/art/modeling/specifications
  - 蒸馏要点：单网格 ≤ `20,000` 三角面、watertight 封闭体与无 N-gon 导出规范。
- **Roblox Creator Hub — SurfaceAppearance.MetalnessMap**：https://create.roblox.com/docs/reference/engine/classes/SurfaceAppearance/MetalnessMap
  - 蒸馏要点：`Lighting.EnvironmentSpecularScale = 0` 会禁用金属反光，武器 PBR 金属质感需配 `EnvironmentSpecularScale = 1`。
