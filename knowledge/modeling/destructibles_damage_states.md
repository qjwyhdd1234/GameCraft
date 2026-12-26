# Skill: 可破坏资产、破碎断面与多阶段损毁态全流程（Destructibles & Damage States）

适用场景：可砸碎的木箱/陶罐/木桶、可爆破的石墙/掩体/石柱、可砍伐的树木断裂截面、可破坏门窗与 Boss 战可损毁场景构件。

## 1. 全流程步骤（Full Workflow）

### 阶段 A：三态资产规划（Intact → Damaged → Fractured）
1. **明确状态机与切换方式**：
   - **完整态（`Intact`）**：单一体干净闭合低模（正常渲染开销最低，绝不在完好时就把 20 块碎片塞进场景跑物理）；
   - **半损/战损态（`Damaged`，可选）**：外壳裂纹、缺角、凹陷与露出内部钢筋/木碴，用于受击 50% 血量视觉反馈；
   - **破碎态（`Fractured_Chunks`）**：受击击毁瞬间替换完整态，由 `6–16` 块独立闭合凸碎块（`Chunk_01 ~ Chunk_N`）组成，带精确内部断面与独立重心枢轴。
2. **按材质物理规律定碎块形态**：
   - **木头（木箱/木门/木柱）**：沿木纹方向纵向撕裂为**细长尖锐木条/木板**，而非圆润鹅卵石；
   - **石头/混凝土（石墙/石柱/雕像）**：呈**棱角分明的多面体块状**（大主块 + 中碎块 + 少量小碴）；
   - **陶瓷/玻璃（花瓶/玻璃窗）**：薄壳放射状片状碎片，边缘锋利。

### 阶段 B：干净闭合切割与内部断面材质（Clean Fracture & Interior Material）
1. **切割前必须流形闭合（Manifold Check）**：破碎切割（Cell Fracture / 多次 Bisect 平面切割）前确保原模型完全闭合、零破洞、零重叠面，且已 `Apply All Transforms`。
2. **双材质槽铁律（Exterior vs Interior）**：
   - 碎片**外表面（Slot 0）** 保持原资产完好时的外观贴图与 UV，确保在引擎中从 `Intact` 切换为 `Fractured` 的第 1 帧肉眼**完全无缝无闪烁**；
   - 切割生成的**内部断面（Slot 1）** 自动赋予专属截面材质（新鲜浅色木碴 / 粗糙浅灰石芯 / 暗色陶土断面），并自动做 Box/Smart UV 投影，杜绝断面拉伸糊成一条条花纹！
3. **碎块数量与薄片清理**：
   - 单个可破坏物控制在 **`6–14` 块主力碎块**（小型碎屑交给粒子 VFX 表现，不要用 80 块真实物理网格拖爆 CPU）；
   - 删除体积过小或纸片状的退化碎块（`< 0.05 stud` 厚度），防止物理引擎穿透地面抖动。

### 阶段 C：独立枢轴、外爆初速度与生命周期
1. **逐块归轴到自身质心**：每一块碎片 `Chunk_01 ~ Chunk_N` 必须执行 `Origin to Geometry (Center of Mass)`，确保在引擎里施加冲量（Impulse）后绕自身真实重心翻滚飞散，而不是绕原箱子中心诡异公转。
2. **防互相嵌卡微收缩**：在生成最终碎块时，将各碎块沿自身中心微缩 `1%–2%`（或留出 `0.01 stud` 极微缝隙），防止切换瞬间所有刚体因初始重叠而在物理引擎里爆炸式弹飞。
3. **碰撞与清理规范**：碎块设为 `CollisionFidelity = Hull`（简化凸包），与玩家角色设独立碰撞组（不把玩家绊倒或卡住），并在引擎端 `2.5–5s` 后缩容淡出 + `Debris:AddItem` 彻底销毁。

### 阶段 E：人类实战蒸馏补充（破碎模式映射、预建内断面槽与性能休眠）
1. **按材质力学映射 6 种破碎算法**（Epic Games / Michael Balog）：
   - **Uniform / Cluster** → 混凝土/石块/砖墙；**Radial** → 玻璃/冰面弹孔放射裂纹；**Planar / Slice** → 顺纹理木板劈裂；**Mesh Cut** → 预设计英雄建筑精准断裂线。
   - 破碎后执行 **`Auto-Cluster` + `Enforce Cluster Connectivity`** 保证悬空碎片合理串联，用 **`Geo Merge and Tiny Geo`** 清理 `< 2%` 微小碎渣，并将非破坏装饰件（如窗框/钉子）挂为 **`Embedded Geometry`** 随主块脱落。
2. **Blender Cell Fracture 预建内断面槽 + 完好/破碎双态切换**（Kids With Sticks / Leanne Werner）：
   - 执行 Cell Fracture **之前**，必须先在原模型上创建 **Material Index 1（`inside` 断面材质槽）**，破碎后按材质槽一键选中全部内部断面统一投射 UV 并施加 **`Edge Split`** 保证断面棱角锋利。
   - 实时游戏采用 **Base Mesh（完好低模）+ `dest`（隐藏破碎组）瞬间替换**；击碎瞬间施加定向冲量与 **`5x` 角速度扰动**增强飞散张力，碎片落地后禁用 Tick/NavMesh，通过 `OnComponentSleep` + **15 秒强制休眠（ForceSleep）** 锁死物理开销；Web/轻引擎可 `Bake to Keyframes` 导出动画 GLB。
3. **破损态视觉可读性与战术色分层**（80 Level / Stellar Jockeys）：建筑/掩体进入破损态后应主动**降低饱和度与明度对比**（模拟扬尘、焦黑与碎渣退后背景），将高饱和警示色（如亮红）严格留给仍具交互/引爆价值的玩法道具。

## 2. 常青品质与审美标准（S4/S5-Ready）

- **切换第 0 帧零穿帮**：把 `Intact` 与 `Fractured` 叠加在同一点，外轮廓、贴图朝向与光照受光完全一致，玩家看不到任何“突然换模”的明暗跳变。
- **内外材质戏剧反差**：深褐旧木箱砸碎后露出明亮粗糙的新鲜木芯，青苔老石墙炸开后露出浅灰粗糙的碎石断面，打击反馈瞬间翻倍。
- **体量节奏（大-中-小）**：碎块大小有明显层次（2–3 块大主体 + 4–6 块中块 + 粒子飞屑），杜绝像切豆腐一样均匀等大的正方块。

## 3. 量化参数与反模式（Quantitative Specs & Anti-Patterns）

| 维度 | 推荐量化标准（Roblox / 实时引擎） | 典型反模式（严禁出现） |
| :--- | :--- | :--- |
| 单个物体碎块数 | `6 – 14` 块主力碎块（小碎渣走 ParticleEmitter） | 切出 `60+` 块真实刚体碎块导致一砸卡顿掉帧 |
| 碎块总面数 | 全部碎块合计 `≤ 2.5×` 完整态面数（通常 `800–3,000` tris） | 每块碎片高模细分导致总面数飙到 4 万面 |
| 断面材质与 UV | 独立 `Slot 1` 内部断面材质 + 规整 Box UV | 断面沿用外表面 UV 拉伸出丑陋长条花纹或透空无底 |
| 碎块枢轴与碰撞 | 逐块归轴到质心、`Hull` 凸包碰撞、与玩家不互卡 | 所有碎块共用世界原点，飞散时绕原点打转 |

## 4. 当前阶段（S1–S3）避坑要点

- **Blender 5.2+ 无头多面切割 + 断面材质槽 + 逐块归质心黄金片段**：
  ```python
  import bpy, bmesh, mathutils

  def bisect_split_with_interior(obj, plane_co, plane_no, interior_mat_idx=1):
      """对闭合网格执行单次干净平面切割并封口，为断面赋予 interior_mat_idx 材质槽，返回切出的两半。"""
      created = []
      for clear_side in ("outer", "inner"):
          dup = obj.copy()
          dup.data = obj.data.copy()
          bpy.context.collection.objects.link(dup)
          bm = bmesh.new()
          bm.from_mesh(dup.data)
          geom = list(bm.verts) + list(bm.edges) + list(bm.faces)
          res = bmesh.ops.bisect_plane(
              bm,
              geom=geom,
              plane_co=mathutils.Vector(plane_co),
              plane_no=mathutils.Vector(plane_no).normalized(),
              use_snap_center=False,
              clear_outer=(clear_side == "outer"),
              clear_inner=(clear_side == "inner"),
          )
          cut_edges = [e for e in res["geom_cut"] if isinstance(e, bmesh.types.BMEdge)]
          if cut_edges:
              cap = bmesh.ops.contextual_create(bm, geom=cut_edges)
              for f in cap.get("faces", []):
                  f.material_index = interior_mat_idx
          bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
          bm.to_mesh(dup.data)
          bm.free()
          dup.data.update()
          with bpy.context.temp_override(selected_editable_objects=[dup], active_object=dup):
              bpy.ops.object.origin_set(type="ORIGIN_CENTER_OF_VOLUME", center="MEDIAN")
          created.append(dup)
      bpy.context.view_layer.update()
      return created
  ```
- **不要依赖未启用的 Cell Fracture 插件**：Blender 无头模式（`--factory-startup`）默认未启用第三方/扩展插件，用 `bmesh.ops.bisect_plane` 递归随机斜切 3–4 刀即可 100% 零依赖生成 `6–12` 块干净闭合凸碎块，且天然就是凸包（Convex Hull），引擎物理碰撞零畸变！

- **Shipping 打包 CPU 读取崩溃与碎渣物理雪崩**：UE 等引擎在重导入破碎网格时可能重置 `bAllowCPUAccess` 导致打包后运行时崩溃，需在导入后校验；任何实时物理碎片必须加 **15 秒 ForceSleep 兜底**并清理 Tiny Geo，避免上百碎块永动抖动拖垮帧率。

## 5. 专属实机验收红线（QA & Studio Verification）

1. **爆炸展开视图检验（Exploded View）**：在 Blender 中将全部碎块沿各自质心向外平移 `0.5 stud` 截图，核验每块碎片**完全闭合无空壳、内部断面材质与 UV 清晰无拉伸、零纸片碎片**。
2. **无缝替换检验**：对比 `Intact` 与拼合态 `Fractured` 的同机位渲染，确认外轮廓与外表面贴图完全一致。
3. **物理爆散实测**：在引擎中施加径向冲量，确认碎块自然翻滚落地、不穿地、不把玩家卡飞，并在设定时间后彻底清理无残留。
4. **几何与导出回读核验（工具依赖说明）**：当前主链未内置自动网格质检工具；对 `Intact` 与 `Fractured` 需借助当前环境可用的离线几何检查能力（如 Blender `--factory-startup` 脚本回读或 GLB 预检）确认零倒置法线、零非流形破洞。缺乏对应能力时应标为待人工核对/未自动验证。

## 6. 人类开发者教学与实战来源

- **Kids With Sticks (80 Level) — Creating a Destructible Object in Unreal Engine 4 & Blender**：https://80.lv/articles/creating-a-destructible-object-in-unreal-engine-4-blender
  - 蒸馏要点：Base Mesh + 隐藏 `dest` 替换管线；按材质槽批量选内部断面投射 UV + `Edge Split`；冲量与 `5x` 角速度；禁 Tick/NavMesh + `OnComponentSleep` + 15 秒 ForceSleep；重导入重置 `bAllowCPUAccess` 崩溃避坑。
- **Michael Balog (Epic Games, 2026) — Chaos Destruction: Fracture and Clustering**：https://dev.epicgames.com/community/learning/tutorials/k84m/unreal-engine-chaos-destruction-fracture-and-clustering
  - 蒸馏要点：Uniform/Cluster/Radial/Planar/Slice/Mesh Cut 材质破碎映射；`Auto-Cluster`、`Enforce Cluster Connectivity`、`Embedded Geometry` 与 `Geo Merge and Tiny Geo` 清理。
- **Leanne Werner (Medium) — Creating Cell Fractured Animations Using Blender and React Three Fiber**：https://medium.com/@leannewerner/creating-cell-fractured-animations-using-blender-and-react-three-fiber-dbd0299d4767
  - 蒸馏要点：Cell Fracture 前预创建 Material Index 1（`inside`）自动分配断面材质；烘焙刚体动画为关键帧（`Bake to Keyframes`）导出 GLB 流程。
- **Stellar Jockeys (80 Level, 2026) — How Brigador Killers Makes Blowing Up Buildings Part of the Strategy**：https://80.lv/articles/how-brigador-killers-makes-blowing-up-buildings-part-of-the-strategy
  - 蒸馏要点：破损废墟主动降对比度与饱和度（尘灰化退景），高饱和红色严格保留给可引爆战术道具。
