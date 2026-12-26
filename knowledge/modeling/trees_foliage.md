# Skill: 树与自然植被建模全流程（Trees & Foliage）

适用场景：乔木（橡树/松树/樱花/枯树/古树）、灌木、草丛、花草、藤蔓、蕨类、苔藓、树篱等自然植被资产；涵盖程序化参数树与风格化叶片卡片（Foliage Cards）两套工业级流程。

## 1. 全流程步骤（Full Workflow）

### 阶段 A：生态定调与剪影设计
1. **明确生态位与体量**：先锁定树种、树龄（幼树/成年树/枯老树）、目标场景距离（Hero 近景 / Mid 中景 / Background 远景）与风格（写实 / 风格化低模 / 卡通体块）。
2. **先做剪影与大块面，严禁一上来抠单片叶子**：用极简主干 + 2~4 个树冠包络球体确认远景剪影、重心偏移与根部抓地感。
3. **单物种必出多变体**：任何植被物种至少产出 **2~5 个变体**（弯曲方向、枝干分叉角度、冠幅高度、缺枝或倾斜差异），避免平铺复制产生机械重复感。

### 阶段 B：树干与分枝（参数化 5 步骨架法）
1. **Step 1 主干与树皮（Trunk & Root Flare）**
   - 沿平滑贝塞尔/样条曲线生成锥形收窄主干（底部粗、顶部细），底部必须带 **根部喇叭口外扩（Root Flare，`0.3–0.5 stud`）** 与 **2–4 条入土主根**，底部端面略微下探 `0.15–0.3 stud` 防止斜坡悬空。
   - 主干自然弯曲度按树龄控制：幼树 `0.05`、基准成年树 `0.095`、扭曲老树 `0.24`（严禁笔直圆柱）。
   - 树皮纹理采用**纵向拉伸各向异性噪声**（沿 U/V 纵向拉长），并叠加基部苔藓/泥土暗色渐变。
2. **Step 2 递归多级分枝（Recursive Branching）**
   - 建立 **3 级递归骨架**（主干 → 一级主枝 → 二级侧枝 → 末端小枝），一级主枝默认 `10–14` 根（推荐基准 `12` 根），起始分叉高度位于树干 `37%–75%` 区间，分叉夹角 `22°–71°`。
   - **冠幅呼吸感联动法则**：若预览时发现树冠拥挤、内部黑糊，优先**调大主枝分叉角度**并**下调最低起枝高度**，而非硬塞更多叶片。
   - 枝干衔接处略微嵌入父枝并保持平滑半径衰减，严禁悬浮断枝。
3. **Step 3 叶片与叶片卡制作（Leaf & Foliage Card）**
   - **参数化真叶/叶卡底图**：叶宽遵循 `width = k * length`（狭长叶 `k = 0.344`，阔叶 `k = 0.614–0.726`），边缘锯齿用波形函数调制（细齿 `0.007–0.017`，深裂叶 `0.210`），叶脉按 `1/9.4` 间距分布并带轻微 V 型折角。
   - **高密裁剪降 Overdraw**：使用 Alpha 透明叶卡时，网格边缘必须**紧贴叶片 Alpha 轮廓切割**（通常 4–12 面/片），彻底裁掉大块纯透明空白区，防止引擎半透明叠加（Overdraw）导致帧率暴跌。
   - **主动降频（Reduce Visual Frequencies）**：风格化植被切忌在贴图里堆砌高频像素杂点；剥离微碎噪点，保留**顺滑的基部→尖端色彩渐变**与清晰的大剪影，确保在游戏常规视距下干净通透。
4. **Step 4 树冠集群与法线统一（Canopy Clustering & Normal Transfer）**
   - **只挂末端小枝**：叶片/叶簇仅附着在末端细枝（每根末端枝 `3–5` 簇），树冠内膛保留 `15%–25%` 透光负空间（Negative Space），让枝干结构若隐若现。
   - **法线传递（Transfer Vertex Normals — 核心质变步）**：在整棵树冠或整株灌木外包裹一个**平滑球体/半球包络代理网格（Normal Proxy Dome）**，将代理网格的平滑法线通过 `Data Transfer` 修改器传递到所有叶片/叶卡顶点，消除扁平卡片的生硬明暗折痕，让树冠像一个整体雕塑般柔和受光。
   - **风场权重（Wind Vertex Color）**：若目标引擎支持顶点风动，用单通道 RGB 顶点色刷写摆动权重（树干根部 `0.0` 锁死，叶梢 `1.0`），避免纯线性机械渐变，按枝簇做微错位。
   - **枯树/冬季变体**：将叶片层开关置空即可直接生成枯树/冬季变体，保留完整枝干轮廓。
5. **Step 5 配方化与多级 LOD（Recipe & 5-Tier LOD）**
   - 将参数固化为可复现 JSON 配方（`assets/recipes/trees.json`，含 `seed`、弯曲度、起枝高度、枝角、叶宽比、锯齿振幅、色板），支持语音或参数微调实时重算。
   - 输出 **5 级源头 LOD**：
     - `LOD0`（Hero 近景）：完整主干 + 3 级枝 + 完整叶簇 + 法线传递；
     - `LOD1`：剔除内膛遮挡叶片，减面 `30%–40%`；
     - `LOD2`（Mid 中景）：合并为简化叶团网格；
     - `LOD3`：简化低面主干 + 极简包络冠；
     - `LOD4`（远景）：`2 三角面 / 4 顶点` 正交 Billboard 或十字公告板。

### 阶段 C：人类实战蒸馏补充（法线分层、背面复制与防 Overdraw）
1. **三类植被法线分治策略**（80 Level / Justin Wallace）：
   - **普通叶簇/常规树冠**：使用外包络球体 `Data Transfer` 传递球面法线，并将 Blender `Normal Edit` / `Data Transfer` 混合系数设为 **`mix_factor = 0.8`**（而非 `1.0` 纯平球面），保留约 20% 微弱叶片立体起伏（Inasa Fujio）。
   - **草丛/地被植物**：将法线统一指向正上方 **`Z-Up`（`Alt+L` Point-to-Target）**，并在引擎中关闭草地接触阴影/光追阴影，使草根与地形 RVT/地表着色无缝衔接。
   - **灌木/低矮丛**：用细分立方体代理盒做 `Data Transfer` 法线传递，比纯球体更贴合地被体块。
2. **双面叶卡必须“先复制翻转背面，再做自定义法线”**（Polycount Wiki）：若依赖引擎自动双面（Auto Two-Sided）渲染，引擎常会重置或反转背面自定义法线导致背光面黑斑；正确做法是在 Blender 中显式复制叶卡、翻转背面法线并微偏 `0.001m`，再对整体执行法线传递。
3. **叶卡裁剪与 UV 保护**：使用 Knife/切割工具沿叶卡 Alpha 轮廓紧贴裁剪时，开启 Blender **`Correct Face Attributes`**，确保新增顶点自动插值 UV 不拉伸；远景配合世界空间噪声色偏与距离去饱和 + Alpha Cutoff 降低 Overdraw。

## 2. 常青品质与审美标准（S4/S5-Ready）

- **剪影优先原则**：关闭贴图仅看纯黑剪影时，仍能一眼辨认树种（松树的层叠伞状、橡树的宽阔团簇、垂柳的下垂帘状、灌木的放射团状）。
- **色彩层次（OKLab/OKLCH 过渡）**：同一株植被必须具备三层明度/色相过渡——**树冠顶面受光暖亮色 → 中部主色调 → 内膛与根部冷暗遮蔽色**，严禁全树单一纯绿。
- **透光呼吸感**：树冠外缘有自然参差的叶片轮廓破形，内部能看到 `20%` 左右的主枝与天空漏光，杜绝“实心西兰花球”或“绿色棒棒糖”。
- **地景融合**：树基部与地面接壤处配有根部隆起、落叶或草丛过渡，绝不出现一根光秃秃的圆柱直插平地。

## 3. 量化参数与反模式（Quantitative Specs & Anti-Patterns）

| 维度 | 推荐量化标准（Roblox / 实时引擎） | 典型反模式（严禁出现） |
| :--- | :--- | :--- |
| Hero 树总面数 | `8,000 – 18,000` tris（含树干+叶簇） | 单棵背景树超过 `50,000` tris 拖垮场景 |
| 中景树 / 灌木面数 | 树 `3,000 – 8,000` tris；灌木 `300 – 1,500` tris；草丛 `40 – 150` tris | 用高模单叶几何体铺草地 |
| 主干根部外扩 | `Root Flare 0.3 – 0.5 stud`，入土下探 `0.15 – 0.3 stud` | 笔直圆柱直接放在 `Z=0`，斜坡上露缝悬空 |
| 叶卡透明留白 | 紧贴 Alpha 轮廓裁切，空白占比 `< 20%` | 巨大矩形 Quad 放一片小叶导致严重 Overdraw |
| 法线处理 | 统一由外包络球体 `Transfer Normals` | 保留各叶片原始面法线，导致树冠像碎纸片发黑发花 |
| 贴图与材质 | 树干与叶卡共用材质图集或双材质槽；Alpha Clip / Masked 优先于 Alpha Blend | 每片叶子独立材质、使用半透明 Alpha Blend 引发深度排序穿帮 |

## 4. 当前阶段（S1–S3）避坑要点

- **禁止用低面 ICO 球硬糊树冠**：不要只用 3 个光滑圆球拼成“棒棒糖树”（除非明确指定极简 Low-Poly 风格）；即使做风格化体块树，也要通过随机置换 + 多层簇状叠放 + 统一法线传递做出蓬松层次。
- **Blender 5.2+ 无头脚本兼容**：禁止调用已废弃的 `use_auto_smooth`，统一使用 `Smooth by Angle` 或 `Data Transfer` 传递自定义法线；修改器应用前调用 `bpy.context.view_layer.update()`，导出 GLB/FBX 时务必勾选保留 Custom Normals。
- **Blender 5.2+ 树冠外包络法线传递黄金片段（核心质变步）**：
  ```python
  import bpy

  def apply_canopy_normal_transfer(foliage_obj, proxy_dome_obj):
      """将平滑外包络球体法线传递到所有树叶/叶卡顶点，消除扁平卡片黑花折痕。"""
      for obj in (proxy_dome_obj, foliage_obj):
          obj.data.polygons.foreach_set("use_smooth", [True] * len(obj.data.polygons))
          obj.data.update()
      mod = foliage_obj.modifiers.new("CanopyNormals", "DATA_TRANSFER")
      mod.object = proxy_dome_obj
      mod.use_loop_data = True
      mod.data_types_loops = {"CUSTOM_NORMAL"}
      mod.loop_mapping = "POLYINTERP_NEAREST"
      mod.mix_mode = "REPLACE"
      mod.mix_factor = 1.0
      bpy.context.view_layer.update()
      with bpy.context.temp_override(object=foliage_obj, active_object=foliage_obj):
          bpy.ops.object.modifier_apply(modifier=mod.name)
      bpy.data.objects.remove(proxy_dome_obj, do_unlink=True)
      bpy.context.view_layer.update()
  ```
- **Roblox 导入限制**：单 MeshPart 上限 `20,000` tris（Hero 树控制在 `≤ 18,000` tris 留安全余量）；若使用 `SurfaceAppearance`，叶卡优先用 `AlphaMode = Transparency` 或带正确 Alpha 通道的 `ColorMap` 并检查背面可见性（`DoubleSided = true`）。
- **语音/参数快速迭代**：保留 `assets/recipes/trees.json` 配方驱动能力，改树形时修改配方参数重生成，不要在脏网格上反复叠加破坏性修改器。

- **法线传递混合系数与双面先后顺序**：严禁直接对单面叶卡传完法线再靠引擎强制双面翻转（易出黑块）；需双面受光时先显式复制并翻转背面再传法线，风格化树冠 `mix_factor` 优先用 `0.8` 保留蓬松层次而非 `1.0` 死板圆球。

## 5. 专属实机验收红线（QA & Studio Verification）

1. **四向剪影与仰视检查**：在 Blender 渲染图与 Roblox 实机中，必须检查**平视、45°俯视、树下仰视**三个视角——仰视时树干与枝干连接必须自然无穿帮、无悬浮叶团。
2. **光照一致性检查**：旋转场景太阳光方向，树冠受光面与背光面应呈整体柔和球面过渡；若出现大面积黑白斑驳碎片，说明法线传递未生效或导出丢失了自定义法线。
3. **接地与碰撞红线**：树根底部稳定落于 `Z=0` 以下微探区间，平地与轻度斜坡均无悬空；碰撞盒（Collision）仅包裹树干下半段，树冠设为无碰撞（`CanCollide = false`）防止挡住角色或相机。
4. **几何与导出回读核验（工具依赖说明）**：当前主链未内置自动网格质检工具；导出后需使用当前环境可用的离线几何检查能力（如 Blender `--factory-startup` 脚本回读或 GLB 预检）确认无倒置法线、无超标面数、无丢失贴图、缩放已归 `1.0`。若当前环境缺少对应自动检查能力，应明确标为待人工核对/未自动验证，不得虚构已通过。

## 6. 人类开发者教学与实战来源

- **Polycount Wiki — Foliage**：http://wiki.polycount.com/wiki/Foliage
  - 蒸馏要点：双面叶卡需在编辑自定义法线前显式复制并翻转背面以防引擎重置法线；交叉面片（Crossing Planes）与三面体（Tri-Planes）适用场景；Dome/Sphere Normal Thief 球面法线传递原理。
- **Inasa Fujio (Patreon) — Stylized Tree Tutorial**：https://www.patreon.com/Inasa/posts/stylized-tree-25192376
  - 蒸馏要点：风格化单棵树 `3,000–5,000 tris` 实战预算；Blender 法线编辑采用 `Mix Factor = 0.8` 保留微弱叶面层次；世界空间噪声着色、远距去饱和与 Alpha Cutoff 控 Overdraw。
- **Sam Ailura / Emma Collins (80 Level) — How to Sculpt & Texture Props and Foliage for a Stylized 3D Scene**：https://80.lv/articles/how-to-sculpt-and-texture-props-and-foliage-for-a-stylized-3d-scene
  - 蒸馏要点：吉卜力/原神式蓬松球面法线传递法；手绘叶卡图集排版与 UV 拉伸检查流程。
- **Justin Wallace / Gloria Levine (80 Level) — Using Blender & Substance 3D Designer to Make a Stylized Diorama in Unreal Engine 5**：https://80.lv/articles/using-blender-substance-3d-designer-to-make-a-stylized-diorama-in-unreal-engine-5
  - 蒸馏要点：三类植被法线分治（树冠球面 / 草地 `Alt+L` Z-Up / 灌木细分盒 `Data Transfer`）；裁切叶卡开启 `Correct Face Attributes` 防 UV 拉伸；草地关接触阴影实现与地表 RVT 无缝融合。
