# Skill: 水体、风格化材质与 PBR 烘焙全流程（Water, Stylized Materials & PBR Baking）

适用场景：风格化/写实水体（河流、湖泊、海洋、瀑布、水池）、程序化/手绘风格化材质制作、多材质合并烘焙、贴图通道打包（ORM）、色彩空间混合与跨引擎 PBR 资产落地。

## 1. 全流程步骤（Full Workflow）

### 模块 A：工业级 PBR 贴图烘焙全流程（Baking Pipeline）
1. **烘焙前四项铁律（缺一不可）**：
   - **应用所有变换**：高模与低模均执行 `Apply All Transforms`（Scale=`1.0`）；
   - **强制三角化低模（Triangulate Before Bake）**：给低模加 `Triangulate` 修改器并置于导出生效位，防止目标引擎自行剖分四边形导致法线贴图出现 X 型黑斑；
   - **UV 体检**：开启 `UV Stretch (Angle)` 确认低拉伸、`Select Overlap` 确认无非法重叠（对称镜像重叠岛需在烘焙时平移 `U+1.0` 避让）；
   - **命名与平滑组**：高/低模严格重合对齐，法线全蓝无翻转，合理设置 Cage Extrusion（通常 `0.01–0.03m`）防射线击穿对面。
2. **两段式烘焙防翻车**：
   - **Step 1 诊断烘焙**：先跑 `512px / 8 samples / Margin 4px`，快速检查接缝、笼子穿透、黑斑与 UV 岛渗色；
   - **Step 2 生产烘焙**：确认零瑕疵后再跑 `1024px` 或 `2048px / Margin 12–16px` 成品贴图。
3. **多材质合并烘焙与通道打包（Atlas Bake & Channel Packing）**：
   - 当一个资产由多种程序化/Shader 材质组成时，将 `BaseColor` 接入 `Emission` 节点走 `Emit` 通道一键烘焙进同一张共享贴图（避免受灯光影响）；`Normal` 走 `Normal` 通道烘焙。
   - **ORM 通道打包**：把三张单通道灰度图通过 `Combine Color` 合并后以 `Emit` 烘焙为一张贴图——`R = Metallic`（或 AO）、`G = Roughness`、`B = Ambient Occlusion`（按目标引擎约定对齐，Roblox `SurfaceAppearance` 使用独立 `MetalnessMap / RoughnessMap`，Unity/UE/glTF 标准使用 ORM 打包），立省 66% 显存与采样数。
4. **Compositor 轻度锐化（Crisp 1K/2K Trick）**：
   - 烘焙完成后，在 Blender Compositor 中将 **Color Management 设为 `Standard`（严禁 Filmic/AgX，否则色偏发灰）**，对 `BaseColor` 施加轻微 **Diamond Sharpen（系数 `0.05–0.15`）**，让 `1K` 贴图在实机中呈现接近 `2K` 的边缘锐利度。

### 模块 B：风格化材质通用 6 层架构（Stylized Material Stack）
无论岩石、木头、金属还是建筑石砖，均用以下非破坏性层次构建高级质感，彻底告别“单色塑料块”：
1. **Base Tone（色彩基调）**：在 **OKLab / OKLCH 感知均匀色彩空间**中做渐变混合（严禁直接 RGB 线性插值产生发脏发灰的中间泥色）。
2. **三档曲率高光（Broad / Mid / Sharp Curvature）**：宽曲率提亮大折面、中曲率勾勒结构转角、锐曲率点亮磨损硬边。
3. **顶光与底影梯度（Top-Down Gradient）**：利用物体空间或世界空间 Z 轴，顶部偏暖亮、底部偏冷暗，自然制造立体体积感与接地阴影。
4. **SoftLight 色彩微变**：叠加大尺度低频冷暖色斑，打破死板单色。
5. **反向 AO 缝隙积灰（Inverted AO Dirt）**：在凹槽、铆钉、接缝处压入深色泥土/铁锈/苔藓。
6. **粗糙度分层（Roughness Variation）**：绝不让整张 Roughness 是纯单色——在边缘磨损处降低粗糙度提亮反光，在凹缝积灰处提高粗糙度呈哑光。

### 模块 C：风格化水体着色器与层次规范（Stylized Water）
1. **混合模式铁律（`alpha:premul` vs `alpha:fade`）**：
   - 水体渲染优先使用 **预乘透明（`alpha:premul`）** 而非普通 `alpha:fade`——这样极浅透明水域依然能保留清晰明亮的天空/太阳镜面高光，不会在岸边变灰变塑料。
2. **深度驱动三层色彩体系（Depth-Based 3-Layer Tint）**：
   - **浅水交界层（Intersection）**：清澈透底偏暖青/亮绿；
   - **中深水雾层（Underwater Fog）**：随深度指数衰减过渡至饱和深蓝/深翠；
   - **深水散射层（Dual Near/Far Scattering）**：近景透光色与远景散射色双色过渡，配合 **菲涅尔（Fresnel）掠射反射** 让平视水面映出天空色彩、俯视水面看清河底。
3. **岸线泡沫防伪影公式**：
   - 岸边与礁石交界泡沫必须用深度差衰减调制（核心公式结构：`foamMask * (1.0 - foamDiff)`），确保泡沫波纹只贴着岸线与障碍物边缘起伏，**彻底消除深水区出现诡异正弦条纹伪影**。
4. **动态流动与水体生态配套**：
   - 双层不同方向与速度的法线/波纹 UV 滚动制造自然交错水波；
   - 瀑布/急流处用顶点色控制流速与白沫密度；岸线处必配湿润压暗的岸边石/泥地材质过渡（降低岸边石块 Roughness 至 `0.25–0.40` 模拟水浸感）。

### 阶段 E：人类实战蒸馏补充（8 层水体架构、RGB 色散焦散与手绘 Blur Slope）
1. **风格化水体 8 层工业架构与 1 图 4 用优化**（80 Level / Kolja Bopp et al.）：
   - 将水体拆为 8 层叠加：`基色与近/远散射（Near/Far Scatter）→ 双层反向平铺法线（放入 Vertex Interpolator 省像素着色器开销）→ 深度吸收渐变 → 焦散（Caustics）→ 岸边深度泡沫（PixelDepth - SceneDepth + DistanceToNearestSurface）→ 浪尖高光 → 折射扰动 → 物体交互涟漪`。
   - **贴图复用极限优化**：用 **1 张无缝灰度噪声图通过不同缩放/偏移/通道复用 4 次**驱动波纹、泡沫、折射与散射遮罩，大幅压低采样器与显存占用。
2. **色散焦散与坡度加速流向**（80 Level / Florian Gelzenleuchter）：焦散贴图对 R/G/B 三通道施加微小 UV 偏移制造水下 **RGB 色散（Chromatic Dispersion）**，并通过深度缓冲重建世界坐标投射到水底；瀑布/急流区域根据地表法线坡度自动加速 UV 滚动速度。
3. **风格化手绘 PBR 材质技法**（80 Level / Léo Thiery）：
   - 环境构件用 **`4×4 m` X 轴无缝平铺 Trim Sheet** 控成本；在曲率/AO 遮罩上施加 **`Blur Slope` 滤镜**打散生硬机械边，形成笔触感；叠加**自下而上的暗→亮垂直渐变**，阴影槽偏向**冷蓝/紫**而非死黑。
4. **烘焙伪影速查修复**（Polycount Wiki / N-Hance School）：遇到接缝黑线查 Hard Edge/UV Seam 同步与 Padding，遇到投影倾斜（Skew）查低模支撑环或 Cage 方向，遇到色带换 `16-bit` 输出。

## 2. 常青品质与审美标准（S4/S5-Ready）

- **色彩空间准确**：`BaseColor / Emissive` 使用 **sRGB** 色彩空间；`Normal / Roughness / Metallic / AO / Height` 严格使用 **Non-Color（Linear）** 空间，绝不搞反导致法线发黑或材质油腻。
- **反照率（Albedo）物理安全区间**：非金属深色材质（黑铁/焦炭/深布）Albedo 亮度不低于 `sRGB 40–50`（防死黑吃光），纯白雪/白墙不超过 `sRGB 230–235`（防过曝死白）。
- **一米看细节、十米看大面**：剥离无意义的高频噪点，用清晰的大色块渐变 + 精准曲率边缘高光 + 明显的 Roughness 对比撑起高级感。

## 3. 量化参数与反模式（Quantitative Specs & Anti-Patterns）

| 维度 | 推荐量化标准 | 典型反模式（严禁出现） |
| :--- | :--- | :--- |
| 贴图尺寸与 Margin | Hero `1024–2048px`（Margin `12–16px`）；Props `512–1024px`（Margin `8px`） | Margin 设 `0px` 导致 Mipmap 缩远后接缝全变黑线 |
| 色彩空间 | BaseColor=`sRGB`；Normal/ORM/Height=`Non-Color` | 把 Normal Map 存成 sRGB 导致全模型光照错乱发紫 |
| 水体透明度 | `alpha:premul` + 深度渐变 + Fresnel + 岸线衰减泡沫 | 一张纯蓝半透明平板没有任何深度渐变与高光 |
| PBR 粗糙度范围 | 抛光金属 `0.15–0.30`；旧金属 `0.35–0.55`；木/皮 `0.65–0.85`；石/布 `0.78–0.95` | 所有物体 Roughness 全默认 `0.5` 像同一批塑料玩具 |
| 法线坐标系 | 按目标引擎统一 OpenGL（`+Y`：Blender/Roblox/Unity/Godot）或 DirectX（`-Y`：UE） | 混用 DirectX 法线到 OpenGL 引擎导致凹凸全部反向 |

## 4. 当前阶段（S1–S3）避坑要点

- **Roblox 材质通道限制**：Roblox `SurfaceAppearance` 支持 `ColorMap`、`NormalMap`、`MetalnessMap`、`RoughnessMap`（四张独立图，不支持单张 ORM 打包直接拆分），导出给 Roblox 时自动拆分独立灰度图；导出给 glTF/Unity/Three.js 时输出 ORM 打包贴图。
- **Roblox 水体实操**：原生 Terrain Water 适合大面积写实水体；若做高颜值风格化水体，采用**自定义双层 MeshPart 水面（底层深度渐变色 + 顶层透明波动/岸线泡沫纹理）**或结合 `SurfaceAppearance` + 湿润岸石，避免单一平直半透明蓝色方块。
- **诊断烘焙省时铁律**：绝不直接盲跑 4K / 64spp 烘焙浪费数分钟——先用 `512px / 8spp` 几秒验证无穿帮无黑斑，再正式出高清成品。
- **Blender 5.2+ Cycles 两段式烘焙 + `Standard` 色彩空间无偏锐化黄金片段**：
  ```python
  import bpy

  def run_cycles_bake(low_obj, high_obj, image_name, bake_type="NORMAL", size=1024, samples=16, margin=12, extrusion=0.02):
      """执行高烘低 Cycles 烘焙（支持诊断 512px/8spp 与生产 1024-2048px），确保色彩空间正确。"""
      scene = bpy.context.scene
      scene.render.engine = "CYCLES"
      scene.cycles.device = "CPU"
      scene.cycles.samples = samples
      scene.render.bake.use_selected_to_active = high_obj is not None
      scene.render.bake.cage_extrusion = extrusion
      scene.render.bake.margin = margin
      scene.render.bake.margin_type = "EXTEND"

      is_data = bake_type in ("NORMAL", "ROUGHNESS", "AO")
      img = bpy.data.images.new(image_name, width=size, height=size, alpha=False, float_buffer=False)
      img.colorspace_settings.name = "Non-Color" if is_data else "sRGB"

      for mat in low_obj.data.materials:
          if not mat or not mat.use_nodes:
              continue
          nt = mat.node_tree
          tex = nt.nodes.new("ShaderNodeTexImage")
          tex.image = img
          nt.nodes.active = tex

      bpy.ops.object.select_all(action="DESELECT")
      if high_obj:
          high_obj.select_set(True)
      low_obj.select_set(True)
      bpy.context.view_layer.objects.active = low_obj
      bpy.ops.object.bake(type=bake_type)
      return img

  def setup_standard_diamond_sharpen(scene, factor=0.1):
      """烘焙贴图后处理锐化：强制 Standard 色彩管理防止 Filmic/AgX 色偏发灰。"""
      scene.view_settings.view_transform = "Standard"
      scene.view_settings.look = "None"
      scene.use_nodes = True
      nt = scene.node_tree
      flt = nt.nodes.new("CompositorNodeFilter")
      flt.filter_type = "SHARPEN_DIAMOND"
      flt.inputs["Fac"].default_value = factor
      return flt
  ```

- **UE5 Lumen 单层水体 Roughness=0 陷阱**：在 UE5 Lumen 管线下，Single Layer Water 若把 Roughness 设为绝对 `0.0` 易触发反射噪点或镜面异常，需保留极低非零粗糙度（如 `0.02–0.05`）并用深度差驱动岸边过渡；双层滚动法线优先塞进 Vertex Interpolator 减负。

## 5. 专属实机验收红线（QA & Studio Verification）

1. **三光照环境验材质**：在**正午强光、黄昏斜光、夜景微光**三种环境下观察材质，确认无死黑、无过曝死白、无塑料油光、凹凸光影方向正确（光源从上方照下时，凸起顶面亮、底面暗）。
2. **远近 Mipmap 接缝检视**：将相机拉远到 20–40 studs 观察 UV 接缝处，确认无因 Margin 不足导致的黑边/白边渗色。
3. **水体多视角检视**：分别以**45° 俯视（查水深透底渐变）、平视掠射（查 Fresnel 天空反光）、贴近岸线（查泡沫贴合与岸石湿润过渡）**三视角核验。
4. **几何与导出回读核验（工具依赖说明）**：当前主链未内置自动网格质检工具；导出后需借助当前环境可用的离线几何检查能力（如 Blender `--factory-startup` 脚本回读或 GLB 预检）核验所有贴图内嵌完整、色彩空间无误、无丢失路径。缺乏对应能力时应标为待人工核对/未自动验证。

## 6. 人类开发者教学与实战来源

- **Kolja Bopp et al. (80 Level, 2025) — How to Build Stylized Water Shader: Design & Implementation for Nimue**：https://80.lv/articles/how-to-build-stylized-water-shader-design-implementation-for-nimue
  - 蒸馏要点：8 层风格化水体架构；Vertex Interpolator 跑双层滚动法线；1 张噪声图复用 4 次；近/远散射色；`PixelDepth - SceneDepth` + `DistanceToNearestSurface` 岸边泡沫；UE5 Lumen Single Layer Water `Roughness=0` 陷阱。
- **Florian Gelzenleuchter (80 Level) — Caustic Surface Production Guide**：https://80.lv/articles/caustic-surface-production-guide
  - 蒸馏要点：水下 RGB 色散焦散、深度缓冲重建世界坐标投射、坡度驱动 UV 流速加速。
- **Léo Thiery (80 Level) — Making a Stylized Pottery Cart in Blender, Substance 3D Painter & UE5**：https://80.lv/articles/making-a-stylized-pottery-cart-in-blender-substance-3d-painter-ue5
  - 蒸馏要点：`4×4 m` X 轴平铺 Trim Sheet、遮罩叠加 `Blur Slope` 滤镜造手绘笔触、自下而上明度渐变与冷蓝/紫暗部着色。
- **Polycount Wiki — Texture Baking & Normal Map**：http://wiki.polycount.com/wiki/Texture_Baking 与 https://wiki.polycount.com/wiki/Normal_map
  - 蒸馏要点：切线空间一致性、Cage 控制与法线烘焙防接缝规范。
- **N-Hance School — Marmoset Bake Artifacts Glossary**：https://nhance-school.com/tools/glossary/marmoset-bake-artifacts
  - 蒸馏要点：烘焙黑边、投影倾斜（Skew）、法线反转与色带伪影的定位与修复清单。
