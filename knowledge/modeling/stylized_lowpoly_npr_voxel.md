# Skill: 非 PBR 艺术风格建模专线（Low-Poly 色板 / 三渲二 NPR / 体素 Voxel）

适用场景：明确指定 **Low-Poly 扁平低模（如 Roblox 派对/模拟/休闲爆款）、二次元三渲二（Anime / Toon / Cel-Shaded）、纯手绘无金属度风格（Hand-Painted Diffuse-Only）或体素方块风格（Voxel / MagicaVoxel）** 的全品类资产——此类风格绝不能机械照搬写实高烘低 PBR 流程。

## 1. 全流程步骤（Full Workflow）

### 专线 A：Low-Poly 极简低模 + 调色板 UV 法（Gradient Palette Workflow）
1. **整场景共用 1 张微型调色板图（`64×64` 或 `256×256`）**：
   - 将整个游戏/生物群系的所有主题色块与竖向明暗渐变条（顶亮→底暗）排进**同一张 Color Palette 贴图**；
   - 建模阶段完全不做高模烘焙、不做法线贴图，整张地图上百个资产共享 **1 个材质球 + 1 张贴图**，Draw Call 降至极限。
2. **极简剪影 + 精准硬折面**：
   - 树、山石、房屋、载具用低面数多边形直出（树 `150–600` tris、石头 `30–120` tris、房屋 `200–800` tris）；
   - 通过 **缩放 UV 岛为极小点** 精准落到对应色块上（纯色面）或 **沿纵向拉长 UV 岛** 落到渐变条上（自带顶暖底冷体积感！）。
3. **平滑与硬边取舍**：纯 Low-Poly 宝石/晶体风格全开 Flat Shading；柔和现代低模（如《纪念碑谷》/Roblox 精致模拟类）对曲面保留 Smooth + `Smooth by Angle`（`35°–45°`）加局部硬边。

### 专线 B：二次元三渲二 / 卡通渲染（Anime / Toon NPR）
1. **清晰分段剪影优先于表面微纹理**：
   - 卡通渲染（Step Ramp / Cel Shading）下，微碎凹凸法线会造成画面极脏；**把高频细节收进干净的 BaseColor 线稿与大色块**，几何体保持简洁饱满的大块面。
2. **自定义平滑法线与描边（Custom Normals & Inverted-Hull Outline）**：
   - 面部与圆润服饰通过 `Data Transfer` 传递平滑代理体法线，保证明暗交界线像手绘动画一样利落平滑；
   - 若目标引擎需要模型级黑色/深色描边，使用 **Solidify 反转法线外扩壳（Inverted Hull）**：`Thickness = -0.008 ~ -0.02`、`Flip Normals = True`、赋予深色（比主色暗 50% 的同色系，而非死黑）独立材质槽并开启背面剔除（Backface Culling），通过顶点组（Vertex Group）控制描边粗细（发梢/鼻尖/眼睛内部权重设 `0` 避免糊成黑团）。
3. **赛璐璐色阶控制**：主光面、次级二分阴影、边缘 Rim Light（轮廓光）三层明度清晰拉开，暗部色相向冷紫/深蓝微偏，绝不用纯黑乘法压暗导致脏灰。

### 专线 C：体素建模（Voxel / MagicaVoxel 风格）
1. **严格统一体素栅格步长（Voxel Grid Scale）**：
   - 全项目所有体素资产共享同一个基础体素尺寸（如 `1 voxel = 0.25 stud` 或 `0.5 stud`），严禁把 0.1 stud 精度的精细武器放到 1.0 stud 粗糙体素角色手里造成“像素密度割裂（Mixels）”。
2. **贪心网格合并减面（Greedy Meshing / Limited Dissolve）**：
   - 原始体素直接导出会产生海量无用内部面与共面碎方格；导出前必须**删除全部被遮挡的内部方块面**，并在共面同色区域执行 `Limited Dissolve` / Greedy Meshing，通常可压减 `70%–90%` 面数同时保持 100% 原始方块剪影。
3. **微倒角或顶点色烘焙 AO**：体素接缝处用轻量顶点色 AO（Ambient Occlusion）压暗内角，让每个方块台阶清晰立体。

### 阶段 E：人类实战蒸馏补充（PixPal 调色板属性图、三渲二切线描边与体素 Greedy Meshing）
1. **Low-Poly 结构化调色板与多属性伴随图**（Imphenzia PixPal Pro）：
   - 采用 **`256×256` 暖→冷结构化色板**，并配套同坐标的 **`Attributes.png`（R=Metallic, G=Roughness, B=LED/Emissive）** 与 **`Masks.png`**，实现单套极简材质驱动全场景金属/塑料/自发光。
   - 借助 **`V > 1.0`** UV 越界区映射 `64×64` 5 级灰度图案叠加层（砖纹/木纹/网格），在不增加材质数量的前提下丰富表面质感。
2. **《罪恶装备 Xrd》三渲二（Cel-Shading）核心工程规范**（GDC 2015 / Junya Motomura / ASW Academy）：
   - **平滑描边法线必须存入 `Tangent`（切线）通道，严禁存入顶点色**：顶点色不随骨骼蒙皮矩阵旋转，角色抬手或转头时外扩描边会错位炸裂；存入切线通道后 GPU 蒙皮会自动同步旋转平滑法线，彻底消除硬边描边断口。
   - **顶点色 4 通道职责**：分别控制阴影阈值偏移（Shadow Threshold，如锁死下巴/鼻底永久卡通阴影）与描边粗细权重（权重为 `0` 时关闭接缝处描边）。
   - **内描线与脸部法线**：UV 内描线严格对齐像素横竖轴防锯齿；角色脸部用平滑代理球体做 **`Data Transfer` 法线传递**，消除鼻梁/颧骨上的杂乱写实阴影。
3. **体素（Voxel）Greedy Meshing 减面算法**（0 FPS / V-Optimizer）：
   - 对比 `8×8×8` 实心区块面数：原始逐体素渲染（Stupid）约 `3,072` quads → 仅剔除相邻隐藏面（Culling）降为 `384` quads → **贪心合并网格（Greedy Meshing）** 仅需 **`6` quads**（较 Culling 再砍约 **90%** 面数）。
   - 合并前必须在二维切片掩码（2D Slice Mask）中同时编码 **材质 ID + 法线朝向位 + 顶点 AO 档位**，确保仅合并完全同质的共面体素，避免破坏体素拐角 AO 阴影。

## 2. 常青品质与审美标准（S4/S5-Ready）

- **风格纯度零混搭**：Low-Poly 场景里绝不混入一张写实照片树皮贴图；三渲二角色里绝不混入高噪点写实锈铁 Normal Map；体素世界里严格遵守同一体素密度。
- **色彩设计替代材质堆砌**：非 PBR 风格的灵魂在于 **OKLab/OKLCH 和谐色板 + 明度 60/30/10 分布 + 极具辨识度的夸张剪影**。
- **极致性能红利**：单场景资产面数与贴图显存应比 PBR 流程低 `5×–10×`，在手机端稳定满帧。

## 3. 量化参数与反模式（Quantitative Specs & Anti-Patterns）

| 风格专线 | 推荐量化标准 | 典型反模式（严禁出现） |
| :--- | :--- | :--- |
| Low-Poly 色板流 | 整场景 `1` 张 `64–256px` 色板图；单道具 `40–400` tris | 给 Low-Poly 树配 4 张 2K PBR 法线和金属度贴图 |
| 三渲二 NPR | 干净大面 + 平滑法线传递 + 同色系深色描边（非死黑） | 在卡通脸上塞满高频法线噪点导致阴影碎裂发脏 |
| 体素 Voxel | 全场统一体素尺寸 + 删内面 + Greedy Meshing 减面 `≥70%` | 混用不同大小的体素块（Mixels）或直接导出未合并的 5 万个立方体 |

## 4. 当前阶段（S1–S3）避坑要点

- **Blender 5.2+ 调色板 UV 快速映射 & 卡通反转描边壳黄金片段**：
  ```python
  import bpy, bmesh

  def assign_palette_uv(obj, u: float, v: float, face_indices=None):
      """Low-Poly 调色板 UV 法：将指定面全部映射到色板贴图 (u, v) 坐标点。"""
      me = obj.data
      bm = bmesh.new()
      bm.from_mesh(me)
      uv_layer = bm.loops.layers.uv.verify()
      target_faces = bm.faces if face_indices is None else [bm.faces[i] for i in face_indices]
      for f in target_faces:
          for loop in f.loops:
              loop[uv_layer].uv = (u, v)
      bm.to_mesh(me)
      bm.free()
      me.update()

  def add_inverted_hull_outline(obj, outline_mat, thickness=0.012, vg_name=None):
      """三渲二 NPR 外扩反转描边壳（需在引擎/材质开启 Backface Culling）。"""
      if outline_mat.name not in [m.name for m in obj.data.materials if m]:
          obj.data.materials.append(outline_mat)
      mat_idx = len(obj.data.materials) - 1
      mod = obj.modifiers.new("ToonOutline", "SOLIDIFY")
      mod.thickness = thickness
      mod.offset = 1.0
      mod.use_flip_normals = True
      mod.material_offset = mat_idx
      if vg_name and vg_name in obj.vertex_groups:
          mod.vertex_group = vg_name
      bpy.context.view_layer.update()
      return mod
  ```
- **Roblox 色板/描边注意**：Roblox 导出 Low-Poly 色板时，色板贴图每个色块至少留 `8×8 px` 缓冲区且 UV 点落于色块正中心，防止 Mipmap 缩远采样串色；Inverted Hull 描边在 Roblox 中将 `DoubleSided = false` 即可原生利用背面剔除呈现干净卡通黑边。

- **三渲二描边法线存顶点色必炸裂 & 体素合并丢 AO**：带骨骼动画的卡通角色严禁把平滑描边法线塞进顶点色（蒙皮后方向不转必断线），必须写入 Tangent 通道；体素做 Greedy Meshing 时若掩码漏掉 AO 档位与法线朝向，合并后相邻面片会丢失拐角环境光遮蔽。

## 5. 专属实机验收红线（QA & Studio Verification）

1. **远近 Mipmap 串色检查（Low-Poly）**：将相机拉远到 40–80 studs 观察色块边缘，确认无相邻色板渗色杂线。
2. **三向光照卡通阶梯检查（NPR）**：旋转太阳光核查明暗交界线平滑利落，描边在五官/发梢处无黑坨粘连。
3. **体素密度一致性检查（Voxel）**：将角色、道具、建筑并排摆在同框，核验所有体素方块边长严格一致且无多余内面。
4. **几何与导出回读核验（工具依赖说明）**：当前主链未内置自动网格质检工具；导出后需借助当前环境可用的离线几何检查能力（如 Blender `--factory-startup` 脚本回读或 GLB 预检）确认面数与贴图数量严格落在轻量化预算内。缺乏对应能力时应标为待人工核对/未自动验证。

## 6. 人类开发者教学与实战来源

- **Imphenzia Docs — PixPal Pro Palette Workflow**：https://imphenzia.com/docs/pixpalpro/
  - 蒸馏要点：`256×256` 暖→冷结构化调色板 + `Attributes.png`（R=Met / G=Rough / B=LED）+ `Masks.png` + `V > 1.0` `64×64` 5 级灰度纹理叠加管线。
- **Junya Motomura (Arc System Works, GDC 2015) — Guilty Gear Xrd's Art Style: The X Factor Between 2D and 3D**：https://media.gdcvault.com/gdc2015/presentations/Motomura_Junya_GuiltyGearXrd.pdf （延伸解说：https://www.docswell.com/s/ASW_Academy/5LVY67-GG-Toonline-Eng 、https://www.scribd.com/document/354217782/GuiltyGearXrd-s-Art-style-The-X-factor-between-2d-and-3d 、https://discussions.unity.com/t/guilty-gear-xrd-shader-test/650399 ）
  - 蒸馏要点：平滑描边法线存 Tangent 通道随骨骼蒙皮旋转；顶点色控阴影阈值与描边粗细（`0` 关接缝）；轴对齐内描线与面部 `Data Transfer` 平滑法线。
- **0 FPS — Meshing in a Minecraft Game (Part 1 & Part 2)**：https://0fps.net/2012/06/30/meshing-in-a-minecraft-game/ 与 https://0fps.net/2012/07/07/meshing-minecraft-part-2/
  - 蒸馏要点：Stupid (`3072` quads) → Culling (`384` quads) → Greedy Meshing (`6` quads，约 90% 进一步减面)；2D 切片掩码编码材质 ID + 法线方向位 + AO 再合并。
- **V-Optimizer — Voxel Mesh Optimizer**：https://vailor1.itch.io/v-optimizer
  - 蒸馏要点：游戏引擎体素资产离线贪心合并与贴图烘焙实战标准。
