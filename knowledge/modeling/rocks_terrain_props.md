# Skill: 山石、悬崖与地形地貌件建模全流程（Rocks, Cliffs & Terrain Props）

适用场景：独立巨石、风格化礁石、悬崖峭壁模块、岩石堆、阶梯岩板、洞穴石柱、碎石散落群与地形融合地貌件。

## 1. 全流程步骤（Full Workflow）

### 阶段 A：体块搭建与平面切割（Blockout & Bisect）
1. **多体块叠加构图**：用 2~5 个不同比例的缩放立方体（主石 + 辅石 + 压脚小石）搭出不对称的金字塔或阶梯状剪影，遵守 **大-中-小（Primary / Secondary / Tertiary）** 体量节奏。
2. **Bisect 平面斜切定形**：在进入雕刻前，先用 **Bisect（勾选 Fill）** 对立方体做大角度斜切，切出干净利落的地质节理大面，并将底部切平落在 `Z=0`。
3. **应用变换**：在雕刻与重拓扑前必须执行 `Apply Scale & Rotation`（`Ctrl+A`），避免笔刷变形或体素尺寸畸变。

### 阶段 B：独立雕刻与融合去内面（Sculpt & Voxel Remesh）
1. **分块精雕**：对每块子岩石单独做 **Voxel Remesh**（体素尺寸按体量取 `0.02–0.05m` 或相对比例 `0.3–0.4`），使用 `Scrape / Flatten / Clay Strips / Trim Dynamic / Pinch` 刻画出**干净的平直折面 + 清晰硬朗的棱线 + 少量有意识的裂缝**。
2. **切忌“土豆疙瘩病”**：严禁在整块石头上胡乱刷满高频凹凸噪点；风格化岩石的灵魂在于**大块平面的留白**与**棱角转折处的局部崩口/裂纹**。
3. **合并重体素去内面**：确认整体构图后，将所有子岩石合并（`Join`），执行一次更精细的 **Voxel Remesh**（约原体素 `0.6–0.7x`，如 `0.25` 档），一键融合接缝并**彻底消灭所有藏在内部的冗余面**。

### 阶段 C：低模减面、去底与 UV 展开
1. **保留剪影减面（Decimate / Retopo）**：使用 `Decimate (Collapse)` 或重拓扑压到目标预算（Hero 巨石 `1,500–3,500` tris，悬崖大模块 `3,000–6,000` tris，中远景/碎石 `150–600` tris），确保外轮廓硬朗棱线不塌陷。
2. **按使用方式决定是否删底**：
   - **纯接地固定石/悬崖**：用 Bisect 切平底部并删除完全埋入地下的不可见底面，省出 UV 空间。
   - **可 360° 翻转复用的模块岩（Organic Kit）**：保留完整闭合六面几何体，并将 **Origin 设在几何中心**，方便关卡设计师旋转、倒置、互相穿插拼出 10 倍以上的地形变化。
3. **沿自然裂缝拆 UV**：沿岩石天然凹槽/折角标记 Seam；展开后必须打开 **UV Stretch（Angle 模式）** 确认整体呈深蓝无拉扯，执行 **Select Overlap** 确保重叠面为 `0`，并清理隐藏的极小内部三角面。

### 阶段 D：烘焙与风格化材质栈（Triangulate → Bake → Stylized Stack）
1. **烘焙前强制三角化（Triangulate Before Bake）**：对低模执行三角化（或添加不可逆顺序的 Triangulate 修改器）后再烘焙法线，杜绝目标引擎重新剖分四边形导致的法线接缝/黑斑。
2. **必备基础贴图**：烘焙 `Normal`、`AO`、`Curvature`、`Position / World-Space Z Gradient`、`Bent Normal / Top-Down Light`。
3. **风格化 6 层材质栈**：
   - `Layer 1` 基础岩色（低饱和度冷灰/暖褐基调）；
   - `Layer 2` **三级曲率边缘高光（Broad / Mid / Sharp Curvature）**：用不同模糊半径的曲率蒙版逐层提亮棱线，制造手绘削面质感；
   - `Layer 3` **自上而下顶光 + 底部反向阴影**：利用 World-Space Z 渐变让石顶更亮暖、石底更暗冷，自然锚定地面；
   - `Layer 4` **SoftLight 色彩微变**：叠加柔和的大尺度冷暖色斑打破单调灰；
   - `Layer 5` **反向 AO 缝隙积灰**：在凹缝压深色泥土/铁锈增强体积对比；
   - `Layer 6` **世界法线 Z + 曲率蒙版苔藓/积雪**：只在朝上的平坦顶面（`Normal.Z > 0.65`）生长苔藓或积雪，顺带提供地形色彩衔接。

### 阶段 E：导出前清场与地形融合件配套
1. 执行 `Merge by Distance` 消除重合顶点，开启 `Face Orientation` 确认全部纯蓝无反面，执行 `Apply All Transforms`。
2. 配套产出 **融合过渡件（Blending Pieces）**：1 组碎石堆（Rubble Pile）+ 1 组地面小石子散落（Pebble Scatter），按**大→中→小**规律从崖壁根部向外辐射，彻底消除岩石直插地表的硬切线。

### 阶段 C：人类实战蒸馏补充（11 层非破坏修改器栈、五级尺度与 ORH 通道）
1. **11 层非破坏程序化风格化岩石修改器栈**（Artistic Asset / kylsonnbatista）：从极简 34 面低模基体出发，按序叠加 `Bevel → Subsurf → Remesh → 3 频段 Displace（强度递减 0.09 / 0.03 / 0.01）→ 双层 Decimate → Bevel → Smooth → Weighted Normal → Triangulate`，游戏低模直接调低第二层 `Decimate` 比率即可一键出多级 LOD。
2. **五级地貌尺度层级（严禁单岩无限放大）**（Polycount Environment Art）：岩石套件必须按 **Pebbles（碎石）→ Rocks（石块）→ Boulders（巨石）→ Cliffs（悬崖模块）→ Mountains（远景山体）** 5 档独立建包与定 Texel Density，严禁把一颗中景小石头放大 20 倍充当悬崖。
3. **先切硬平面再加裂纹（防蜡质感/泥巴感）**（ZBrush 实战共识）：风格化切面岩严禁过度依赖模糊平滑笔刷（如滥用 `Trim Dynamic` 会把硬棱磨成蜡质圆泥块）；应先用 `Bisect` / `Planar` / `Trim Smooth Border` 切出清晰受光大平面与锐利棱线，再沿棱线做次级崩口与裂纹。
4. **ORH 通道打包与双 UV 策略**（80 Level / Justin Wallace）：无金属度的天然岩石将 Metallic 通道替换为 Height，打包为 **`ORH`（R=AO, G=Roughness, B=Height）**，驱动引擎顶点色高度混合（泥土/积雪/Z-Up 苔藓）；大型悬崖采用**双 UV（UV0 宏观烘焙 AO/法线 + UV1 微观无缝平铺岩纹）**保证近看高清。

## 2. 常青品质与审美标准（S4/S5-Ready）

- **地质逻辑自洽**：同区域所有岩石共享一致的**层理走向与断裂角度**（例如斜 25° 的沉积岩层或垂直柱状玄武岩），禁止同场景混搭风格割裂的随机噪点块。
- **70/20/10 细节分配**：`70%` 干净利落的平直岩面作为视觉休息区，`20%` 清晰折角与二级阶梯，`10%` 精细裂纹、崩口与苔藓点缀。
- **多面可用性**：一块优秀的模块化岩石从前、后、左、右、倒置 5 个角度看都应具备不同的剪影特征，能支撑整片山体搭建而不显重复。

## 3. 量化参数与反模式（Quantitative Specs & Anti-Patterns）

| 维度 | 推荐量化标准 | 典型反模式（严禁出现） |
| :--- | :--- | :--- |
| Hero 巨石 / 悬崖模块面数 | Hero 石 `1,500–3,500` tris；悬崖墙 `3,000–6,000` tris | 未减面直接导出 10 万面雕刻高模 |
| 碎石 / 背景石面数 | `100–600` tris | 背景碎石仍用 5,000 面 |
| UV 密度与重叠 | Overlap = `0`，Stretch 为蓝色，Texel Density 统一 | 自动 Smart UV 碎成上千岛导致边缘渗色黑线 |
| 枢轴（Pivot）规范 | 纯接地石在底部中心；360° 模块岩在几何中心 | 枢轴漂移在网格外部数米处 |
| 材质粗糙度 | 干燥岩石 `Roughness 0.75–0.92`，湿润/苔藓区 `0.45–0.65` | 整块石头油亮反光像塑料（Roughness `< 0.3`） |

## 4. 当前阶段（S1–S3）避坑要点

- **拒绝“噪点球”敷衍**：在脚本建模时，不要只生成一个 Sphere 加一层 Perlin Noise 就叫石头——必须采用 **多体块叠加 + 平面切削（Voronoi/Plane Flatten）+ 边缘倒角** 来构造清晰的平面与棱线。
- **Blender 5.2+ 岩石 Bisect 斜切 + Voxel Remesh 去内面 + 烘焙前三角化黄金片段**：
  ```python
  import bpy, bmesh, mathutils

  def bevel_slice_and_remesh_rock(rock_obj, slice_planes, voxel_size=0.04, target_ratio=0.12):
      """对多体块岩石执行斜切定形、体素融合去内面、保剪影减面与烘焙前强制三角化。"""
      bm = bmesh.new()
      bm.from_mesh(rock_obj.data)
      for co, no in slice_planes:
          geom = list(bm.verts) + list(bm.edges) + list(bm.faces)
          res = bmesh.ops.bisect_plane(
              bm, geom=geom,
              plane_co=mathutils.Vector(co),
              plane_no=mathutils.Vector(no).normalized(),
              clear_outer=True, clear_inner=False,
          )
          cut_edges = [e for e in res["geom_cut"] if isinstance(e, bmesh.types.BMEdge)]
          if cut_edges:
              bmesh.ops.contextual_create(bm, geom=cut_edges)
      bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
      bm.to_mesh(rock_obj.data)
      bm.free()

      with bpy.context.temp_override(selected_editable_objects=[rock_obj], active_object=rock_obj):
          bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)
      m_rem = rock_obj.modifiers.new("FuseRemesh", "REMESH")
      m_rem.mode = "VOXEL"
      m_rem.voxel_size = voxel_size
      m_rem.use_smooth_shade = True
      m_dec = rock_obj.modifiers.new("LowPolyDecimate", "DECIMATE")
      m_dec.ratio = target_ratio
      m_tri = rock_obj.modifiers.new("BakeTriangulate", "TRIANGULATE")
      m_tri.quad_method = "BEAUTY"
      m_tri.keep_custom_normals = True
      bpy.context.view_layer.update()
  ```
- **烘焙前置防翻车**：诊断烘焙先跑 `512px / 8spp / margin 4px` 验证接缝与法线，确认无黑斑后再出 `1024–2048px / margin 12–16px` 成品贴图。
- **Roblox 碰撞体精度**：悬崖与可攀爬岩石若作为玩家行走表面，在 Roblox 中将 `CollisionFidelity` 设为 `PreciseConvexDecomposition`（避免 `Hull` 导致玩家浮空在凹槽上方）；纯装饰碎石设为 `CanCollide = false`。

- **禁用单一小石无限缩放充当悬崖**：放大 5 倍以上必导致 Texel Density 崩坏与切面比例失真；严格按 5 级地貌尺度分包，并优先用 `ORH` 通道（省掉无用 Metallic）实现地表高度混合与 Z-Up 苔藓。

## 5. 专属实机验收红线（QA & Studio Verification）

1. **三距审视**：近景检查棱线曲率高光与贴图清晰度（无拉伸糊斑），中景检查平面块面节奏（不脏不碎），远景检查剪影识别度（不像一团灰泥）。
2. **拼接穿插验证**：将同一块模块岩复制 3 份，分别旋转 90°/180° 并轻微缩放穿插，观察接缝处是否自然融合成山体，且无 Z-Fighting 闪烁。
3. **接地与行走测试**：岩石落于地形上时底边无漏光悬空；玩家角色走到岩壁边不穿模、不卡脚、不被空气墙顶出半米。
4. **几何与导出回读核验（工具依赖说明）**：当前主链未内置自动网格质检工具；导出后需借助当前环境可用的离线几何检查能力（如 Blender `--factory-startup` 脚本回读或 GLB 预检）确认零内面、零倒置法线、零重叠 UV。缺乏对应能力时应标为待人工核对/未自动验证。

## 6. 人类开发者教学与实战来源

- **kylsonnbatista (Artistic Asset) — Procedural Stylized Rocks (Blender Project & Breakdown)**：https://artisticasset.com/downloads/procedural-stylized-rocks/ （视频拆解：https://www.youtube.com/watch?v=j6BOmLrcpDM）
  - 蒸馏要点：34 面基体 + 11 层非破坏修改器栈（三频段 `Displace 0.09/0.03/0.01` + 双 `Decimate` + `Weighted Normal` + `Triangulate`）实现风格化岩石程序化量产与一键低模化。
- **Polycount Environment Art — How to plan cliff packs for game environments?**：https://polycount.com/discussion/235383/how-to-plan-cliff-packs-for-game-environments-any-good-references-or-breakdowns-for-other-games
  - 蒸馏要点：五级地貌尺度层级规划（Pebbles / Rocks / Boulders / Cliffs / Mountains），杜绝单块岩石无限缩放复用导致的比例与像素密度失衡。
- **Justin Wallace / Gloria Levine (80 Level) — Using Blender & Substance 3D Designer to Make a Stylized Diorama in Unreal Engine 5**：https://80.lv/articles/using-blender-substance-3d-designer-to-make-a-stylized-diorama-in-unreal-engine-5
  - 蒸馏要点：岩石用 `ORH`（AO/Roughness/Height）替代无用 Metallic 驱动高度混合与 Z-Up 苔藓；大型悬崖双 UV（宏观烘焙 + 微观平铺）。
- **r/ZBrush Stylized Rock Sculpting Breakdown**：https://www.reddit.com/r/ZBrush/comments/ysmlqt/new_to_zbrush_easiest_way_to_make_this_kind_of/
  - 蒸馏要点：避免过度使用 `Trim Dynamic` 产生蜡质圆滑感；先用平面切割（`Bisect`/`Planar`/`Trim Smooth Border`）锁死锐利大块面，再叠加细部裂纹。
