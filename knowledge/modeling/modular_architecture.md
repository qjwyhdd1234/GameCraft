# Skill: 模块化建筑与室内外硬表面建模全流程（Modular Architecture & Hard-Surface Kits）

适用场景：墙体、地板、屋顶、门窗、立柱、楼梯、护栏、廊桥、城墙、室内隔断、科幻/奇幻/现代建筑套件及大型场景硬表面结构。

## 1. 全流程步骤（Full Workflow）

### 阶段 A：网格体系与粒度规划（Grid & Granularity）
1. **先定整数网格基准（Lego Snapping）**：所有建筑模块严格对齐统一的整数网格尺寸：
   - 通用米制：`2m × 2m` 或 `4m × 4m` 标准墙幅，墙厚 `0.2m`（室内）或 `0.4m`（外墙），层高 `3m` 或 `4m`。
   - Roblox 体系：`4 / 8 / 12 / 16 studs` 标准跨度，墙厚 `1 stud` 或 `2 studs`，单层净高 `12–16 studs`（适配 `5.5 studs` 角色 + 相机余量）。
2. **粒度随场景体量缩放**：
   - 小型室内/院落：拆到单面墙、单扇窗、门框、踢脚线、吊顶梁。
   - 大型街区/城市：模块粒度放大到**整段立面、整层楼块或整栋基础壳体**，切忌用 500 块单扇窗去拼一座城。
3. **先做白盒实机拼装，再做精细雕刻（Test Blockout First）**：在细化任何一根柱子之前，先用极简灰盒模块在目标引擎（Roblox Studio）里拼出完整房间/街区，验证门洞高度、楼梯坡度、拐角拼接、内外墙衔接无误后，再进入细节建模。

### 阶段 B：枢轴规范与防穿帮设计（Pivot & Seam Engineering）
1. **硬表面枢轴铁律**：
   - 墙体/地板/屋檐：枢轴（Origin）设在**左下角底边吸附点（Corner Snap）**或**底边正中（Bottom-Center）**，保证网格吸附与 90° 旋转严丝合缝。
   - 独立柱/门框/拱门：枢轴设在**底部正中**。
2. **拐角遮缝件（Corner Trim / Pillar）**：内外墙 90° 交汇处必配专用立柱、角线或包边条，彻底遮盖接缝并强化建筑结构承重感，同时杜绝两个墙面共面重叠引发的 **Z-Fighting（闪烁穿模）**。
3. **室内外双面与厚度**：玩家可进出的建筑必须拥有真实墙厚与门窗框深度，严禁使用单面纸片墙导致从内往外看“透视消失”。

### 阶段 C：拓扑局部化与硬表面锐利度（Hard-Surface Craft）
1. **拓扑三原则**：
   - **局部化布线（Localize Geometry）**：只在开窗、拱门、倒角处增加结构线，用 Knife 重定向循环并溶解延展到平面的冗余边；
   - **溶解非剪影边（Dissolve Non-Silhouette Edges）**：平面上不改变外轮廓的切割线一律清理，每步可用撤销/重做对比确认剪影零变化；
   - **分体穿插减面（Intersecting Sub-Parts）**：通风口、铆钉、檐口托架、门把手等附件作为同一物体内的独立子网格直接插入主墙体并**删除贴墙不可见底面**，靠烘焙 AO 自然落地。
2. **倒角与加权法线（Bevel + Weighted Normal）**：所有硬表面直角必须做细微倒角（`0.02–0.05m` / `0.05–0.15 stud`）以捕捉高光边缘；大块硬表面优先采用 **1-Segment Bevel + Weighted Normal** 替代高密细分，低面数即可获得极佳金属/石材反光质感。

### 阶段 D：材质分组、Trim Sheet 与发光图集
1. **按材质家族合并贴图**：将所有木质构件（梁/框/檐）归入一套木料 Trim Sheet，所有石材/砖墙归入一套石料材质，大幅压低 Draw Call。
2. **从套件反推 Trim Sheet**：先确定套件中高频出现的横条元素（踢脚线、腰线、檐口、门框线、窗棂），将它们按水平带排入一张可无缝平铺的 Trim Sheet，用 UV 映射复用到 80% 的建筑构件上。
3. **共享发光图集（Shared Emissive Atlas）**：把所有窗户、灯牌、门缝、发光仪表统一打包进**同一张共享 Emissive 贴图**，实现夜景一键点亮且零多余材质开销。
4. **打破模块化重复感（Break Repetition）**：
   - 每类高频墙面提供 **字母变体命名**（`Wall_Plain_A / B / C`、`Wall_Window_A / B`，**严禁用 `Wall_37` 这种无意义纯数字编号**）；
   - 通过顶点色混合污渍/苔藓、贴花（Decal）、墙根碎石/杂草融合件打破笔直重复接缝。

### 阶段 E：命名、导出与引擎拼装检查
1. 导出前全部执行 `Apply All Transforms`（Scale=`1.0`），烘焙前强制三角化，确认法线全蓝、零重合面。
2. 套件清单随资产附带尺寸表（如 `BaseGrid = 8 studs, WallHeight = 14 studs, WallThick = 1 stud`），方便后续 AI 或关卡脚本精确坐标拼装。

### 阶段 F：人类实战蒸馏补充（Midpoly 加权法线、Trim Sheet 网格与 UV 拉直）
1. **Midpoly 1-Segment Bevel + Weighted Normal 严格顺序**（Blacksteinn / Varsity Tutors）：
   - 修改器栈必须严格保持 **`Bevel` 在 `Weighted Normal` 之前**，`Bevel` 开启 `Clamp Overlap = True`；`Weighted Normal` 设 `Weighting Mode = Face Area`、`Weight = 50`（大平面主导法线）。
   - 仅在大弧面/大型拱门使用 `2–3` 段倒角；布尔挖洞（门窗/圆柱穿孔）后用 `Set Face Strength` 或从光滑高模圆柱 `Data Transfer` 法线消除曲面拉扯阴影。
2. **Trim Sheet 量化排布与防接缝规范**（Frozenbyte Wiki / Alex Nevarez）：
   - Trim 条带高度严格按**可被 10 整除的网格**划分，支持非正方形贴图（按纵横比缩放 UV）；法线贴图拼接过渡带填充中性平法线 **`RGB(128, 128, 255)`** 消除拼接硬线。
   - 带镂空雕花的 Trim 材质使用 **`Alpha Test`（Alpha Clip）而非 `Alpha Blend`**；遵循 Texel Density 基准（如 `200 px/m` 或 `10.24 px/cm`），最大单张贴图分辨率受 UV 跨度上限约束（约 `64000 / UV tile span`）。
   - 先做带棋盘格 Texel Density 的 **Texel Blockout** 并切 Flat Shader 检查剪影，再进入细节；垂直 Trim 边缘做轻微倒角倾角以抓高光；烘焙使用 `_high`/`_low` 严格后缀与 `16-bit/ch` Position/Normal。
3. **建筑 UV 拉直与顶点刷色准备**（80 Level / Justin Wallace）：弧形拱门与砖墙 UV 统一用 **`To Grid by Shape` 拉直**保证砖缝笔直；拉伸模块时开启 **`Correct Face Attributes`**（旋转模块时关闭）；大面积墙体保留适量中间环线供引擎顶点刷污渍/苔藓。

## 2. 常青品质与审美标准（S4/S5-Ready）

- **结构力学可信**：屋檐下有托架/斗拱，大跨度有承重柱与过梁，高墙有扶壁或底部勒脚（Plinth）收脚，视觉上“站得稳、扛得住”。
- **人机尺度舒适**：门洞宽 `≥ 5–6 studs`、高 `≥ 9–10 studs`；走廊净宽 `≥ 10–12 studs`（防止第三人称相机撞墙）；楼梯单级高 `≤ 1 stud`、踏步深 `≥ 1.5 studs`（角色可丝滑直走不卡顿）。
- **视觉主次分明**：墙面大面积留白让位给门窗、招牌、屋檐与转角结构，绝不在每平方米墙面上都糊满杂乱雕花。

## 3. 量化参数与反模式（Quantitative Specs & Anti-Patterns）

| 维度 | 推荐量化标准（Roblox / 实时引擎） | 典型反模式（严禁出现） |
| :--- | :--- | :--- |
| 标准墙体网格 | 宽 `4/8/16 studs`，高 `12–16 studs`，厚 `1–2 studs` | 任意小数尺寸（如 `7.34 studs`）导致拼接处处错缝 |
| 单模块面数 | 普通墙/地板 `20–300` tris；雕花门窗/拱门 `800–2,500` tris | 一面平墙用 8,000 面布尔挖洞产生海量窄长三角面 |
| 门洞 / 走廊净空 | 门洞 `≥ 5×9 studs`；室内走廊宽 `≥ 10 studs` | 门洞紧贴角色身高导致进门卡头、室内相机穿墙 |
| 命名规范 | `Prefix_Category_Variant`（`Arch_Wall_Window_A`） | `Cube.042`、`Wall_37` 无法语义检索与自动拼装 |
| 接缝与重叠 | 端点严格对齐网格，转角加包边柱，零共面重叠 | 两块墙体直接互相穿插导致远近视角疯狂闪烁（Z-Fighting） |

## 4. 当前阶段（S1–S3）避坑要点

- **禁止布尔直出不清理**：在 Blender 脚本中使用 `Boolean` 挖门窗洞后，必须清理孤立顶点、N-gon 与细长三角面，最好直接用规则 Loop Cut 挤出窗口，拓扑更干净且倒角不炸裂。
- **Roblox Studio 建筑碰撞优化**：复杂雕花墙/屋顶的精细网格将 `CollisionFidelity` 设为 `Box` 或 `Hull`，或用简洁不可见 `Part` 做精确碰撞盒；楼梯必须铺设平滑不可见斜坡碰撞（Invisible Ramp）以保证角色跑步上下楼不抖动。
- **单件先验再拼城**：每次生成新建筑套件，先拼一个 `2×2` 转角测试单元进 Studio 实机截图，验证网格吸附、材质朝向与光照接缝，确认无误再批量扩建。

- **修改器顺序与 UV 属性开关铁律**：`Weighted Normal` 永远排在 `Bevel` 之后且 `Bevel` 开 `Clamp Overlap=True`；拉伸建筑模块时开 `Correct Face Attributes`、旋转时必须关闭以免 UV 错乱；Trim 镂空一律用 `Alpha Test` 禁止 `Alpha Blend`。
- **Roblox `CollisionFidelity` 运行时只读陷阱**：`MeshPart.CollisionFidelity`（含门洞凹腔必用的 `PreciseConvexDecomposition` 与外墙/雕花常用的 `Hull`/`Box`）**无法在运行时被脚本修改**，必须在 Studio 导入/编辑阶段配置好，或用不可见简模 `Part` 承载精确碰撞。
- **黄金脚本（Blender 建筑模块 1-Segment Bevel + Weighted Normal 标准栈 + Origin 归底）**：
```python
import bpy
from mathutils import Vector

def prep_modular_arch_piece(obj, bevel_width: float = 0.03):
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)
    # 将原点精确归至底面中心 (Z=0)
    bbox = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
    min_z = min(v.z for v in bbox)
    cx = (min(v.x for v in bbox) + max(v.x for v in bbox)) * 0.5
    cy = (min(v.y for v in bbox) + max(v.y for v in bbox)) * 0.5
    bpy.context.scene.cursor.location = (cx, cy, min_z)
    bpy.ops.object.origin_set(type="ORIGIN_CURSOR")
    obj.location = (0.0, 0.0, 0.0)
    # 严格顺序：1-Segment Bevel -> Weighted Normal
    bev = obj.modifiers.new("ArchBevel", "BEVEL")
    bev.width, bev.segments, bev.use_clamp_overlap = bevel_width, 1, True
    wn = obj.modifiers.new("ArchWN", "WEIGHTED_NORMAL")
    wn.mode, wn.weight = "FACE_AREA", 50
```

## 5. 专属实机验收红线（QA & Studio Verification）

1. **网格吸附无缝检查**：在 Studio 中按标准步长（如 `8 studs`）拼接 4 块墙 + 1 处 90° 转角 + 1 块地板 + 1 块屋顶，贴近接缝观察确认**零透光缝隙、零 Z-Fighting 闪烁**。
2. **角色通行与相机实测**：放入 `5.5 studs` 标准角色，走过门洞、走廊与楼梯，确认不卡头、不卡脚、第三人称相机不穿出墙外。
3. **内外光照与朝向检查**：进入室内确认无背面透明穿帮，窗户发光图集与外部日照在昼夜切换下均自然。
4. **几何与导出回读核验（工具依赖说明）**：当前主链未内置自动网格质检工具；导出后需借助当前环境可用的离线几何检查能力（如 Blender `--factory-startup` 脚本回读或 GLB 预检）确认每个模块原点规范、无倒置法线、UV 密度统一。缺乏对应能力时应标为待人工核对/未自动验证。

## 6. 人类开发者教学与实战来源

- **Blacksteinn / Mikhail Kalabin (ArtStation) — MIDPOLY: THE ULTIMATE GUIDE WITH ALL WORKING NUANCES**：https://www.artstation.com/blogs/blacksteinn/7o3WB/midpoly-the-ultimate-guide-with-all-working-nuances
  - 蒸馏要点：1 段倒角 + Weighted Normals 完整工业管线；大弧面 2–3 段倒角策略；布尔切割曲面用 `Set Face Strength` 与光滑高模 `Data Transfer` 消除阴影拉扯。
- **Frozenbyte Wiki — 3D Asset Workflow: Tile Textures and Trimsheets**：https://wiki.frozenbyte.com/index.php/3D_Asset_Workflow:_Tile_Textures_and_Trimsheets
  - 蒸馏要点：10 等分 Trim 网格、非正方形贴图纵横比 UV、`RGB(128,128,255)` 平法线过渡边、`Alpha Test` 优先于 `Alpha Blend`、`200 px/m` TD 与贴图上限估算公式。
- **Alex Nevarez (ArtStation) — Crafting Modular Assets for Stylized Environments**：https://www.artstation.com/blogs/alexnevarez/EKGPo/crafting-modular-assets-for-stylized-environments-optimized-trim-sheets-and-unique-textures
  - 蒸馏要点：雕刻前先做 Texel Blockout 与 Flat Shader 剪影验收；`_high`/`_low` 烘焙命名；`16-bit/ch` Position/Normal 与垂直 Trim 边缘微倒角抓高光。
- **Justin Wallace / Gloria Levine (80 Level) — Using Blender & Substance 3D Designer to Make a Stylized Diorama in Unreal Engine 5**：https://80.lv/articles/using-blender-substance-3d-designer-to-make-a-stylized-diorama-in-unreal-engine-5
  - 蒸馏要点：`To Grid by Shape` 拉直拱门/砖墙 UV；拉伸开/旋转关 `Correct Face Attributes`；`10.24 TD` 基准与墙面顶点刷色环线预留。
- **Varsity Tutors — Use Weighted Normal and Bevel Workflows for Hard-Surface Shading**：https://www.varsitytutors.com/learner/subjects/blender/lessons/use-weighted-normal-and-bevel-workflows-for-hard-surface-shading-intro
  - 蒸馏要点：`Bevel` 必须位于 `Weighted Normal` 之前、`Clamp Overlap=True`、`Face Area` 权重 `50` 的硬表面标准配置。
- **Roblox Creator Hub — CollisionFidelity & TriangleMeshPart**：https://create.roblox.com/docs/reference/engine/enums/CollisionFidelity 与 https://create.roblox.com/docs/reference/engine/classes/TriangleMeshPart
  - 蒸馏要点：`Box`/`Hull`/`PreciseConvexDecomposition`/`Tunable` 碰撞保真度选型，以及 `CollisionFidelity` 运行时脚本只读不可改的引擎约束。
