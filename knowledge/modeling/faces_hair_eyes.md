# Skill: 人脸、毛发与二次元/写实头部专精（Faces, Hair & Eyes）

适用场景：不戴头盔的主角头部、NPC 面部特写、二次元/动漫角色头雕、写实/风格化人像、可做表情动画的头部网格、块面风格化发束与写实插片毛发（Hair Cards）。

## 1. 全流程步骤（Full Workflow）

### 阶段 A：三庭五眼比例与颅骨体块（Proportions & Cranial Planes）
1. **先立颅骨与面弓体块**：
   - 先用简化颅骨球体 + 下颌楔块锚定头型、眼眶凹槽深度、颧骨转折、鼻梁挺度与下巴收尖，确认**正面、正侧面（鼻尖-嘴唇-下巴 E 线）、45° 半侧面、仰俯视**四视角剪影准确。
   - **风格化 vs 写实比例差异**：写实人像遵循“三庭五眼、眼居中线”；二次元/风格化人像眼位略下移（约头高 `42%–46%`）、眼宽放大、鼻梁收细、下颌角圆润收窄、颅顶饱满留出发量空间。
2. **避免恐怖谷的第一铁律**：眼睛深度必须嵌在眉弓与颧骨构成的眼窝内（绝不把眼球贴在扁平脸皮表面）；嘴角向内微收带自然立体弧度，避免像平面贴画。

### 阶段 B：表情友好面部拓扑（Facial Animation Loops）
1. **五大核心循环边（Essential Facial Loops）**：
   - **眼眶环（Eye Mask Loop）**：绕双眼呈“8 字眼镜框”闭合循环，单眼上下眼睑各保留均匀对称顶点便于眨眼闭合；
   - **口轮匝肌环（Mouth Loop）**：绕上下唇同心闭合，嘴角自然过渡；
   - **鼻唇沟大环（Nasolabial Loop）**：从鼻梁上方绕过鼻翼与嘴角包住下巴，支撑微笑、呐喊、皱眉变形不折皱；
   - **下颌轮廓环（Jawline Loop）**：沿下巴经耳下延伸至额头，锁定干净侧脸剪影；
   - **额眉与鼻梁桥接**：极点（5-Edge Poles）严格藏在颧骨外侧或眉梢隐蔽处，绝不落在鼻梁中线、眼皮折痕或嘴角正中。
2. **口腔与双层眼球结构**：
   - 需张嘴说话的角色内置闭合实体口腔内袋 + 简模上下牙弓 + 舌头；
   - **眼球独立分体**：至少建出内层**虹膜凹陷球体** + 外层**略凸透明角膜高光球（写实）**，或风格化高光反光层，彻底消除“死鱼眼”呆滞感。

### 阶段 C：毛发两套工业级方案（Sculpted Strands vs Hair Cards）
1. **风格化/二次元角色 → 曲线块面发束（Stylized Curve Hair）**：
   - 用 **Bezier Curve + 自定义 Taper（锥形收尖）+ Bevel Profile（菱形/月牙截面）** 按 **底发层（包裹颅骨防露头皮）→ 主轮廓刘海/大束 → 次级碎发飘带** 三层铺设；
   - 发根深插进头皮底发层内，发梢自然弯曲收尖并错开长度与朝向，转 Mesh 后沿发束长度排直 UV（方便贴流向高光/天使环）。
2. **写实/半写实角色 → 头发插片（Hair Cards）**：
   - 先用不透明深色底发罩（Scalp Cap）封死头皮防露白；
   - 按“内层密片（大覆盖）→ 中层主束 → 外层细碎飞发（Flyaways）”叠放带 Alpha 的流向发丝片，**统一把头颅平滑代理球体法线通过 `Data Transfer` 传递到所有发片**，消除插片生硬明暗折痕。

### 阶段 D：面部专属着色与法线修整（Skin SSS & Anime Normal Edit）
1. **皮肤三区色温与粗糙度**：额头偏暖黄、颧骨/鼻尖/耳廓偏红润（微血管）、下颌/眼窝偏冷青；T 区（鼻梁/额头）略润（`Roughness 0.42–0.52`），双颊哑光（`Roughness 0.58–0.70`），嘴唇偏润（`Roughness 0.25–0.38`）。
2. **二次元/卡通面部专属法线传递（防鼻影黑斑）**：
   - 卡通着色器下，真实面部起伏常在鼻侧与脸颊投出难看的锯齿黑影；用一颗覆盖正脸的平滑椭球作为代理，通过 **`Data Transfer (CUSTOM_NORMAL)`** 把柔和球面法线传递到面部顶点（可配合顶点组权重保留下巴与眼眶阴影），即可获得干净通透的日系手办级受光。

### 阶段 E：颈部接缝与头部独立 UV 权重
- 头部与面部单独占一张高密 UV（或占全身贴图 `35%–45%` 面积），颈部接缝沿衣领或锁骨自然藏线，确保近景特写零像素颗粒感。

### 阶段 E：人类实战蒸馏补充（面部零极点嘴角、6 层发卡管线与双层眼球）
1. **面部表情环线与嘴角零极点铁律**（Polycount Wiki）：眼眶（Orbital）、鼻唇沟（Nasolabial）、口轮匝肌（Lip）与耳廓必须形成闭合平滑同心环线；**嘴角必须保持平滑 O 型环线且严禁出现极点或三角面**，否则张嘴微笑/呐喊必出尖刺折痕。
2. **实时游戏 6 层发卡管线与 Geometry Nodes 曲线转片**（80 Level / Natalie Jerabek / Georgian Avasilcutei / Daniel Bystedt）：
   - 复杂 Hero 发卡按 **6 层递进搭建**：`1. Hairline（发际线过渡）→ 2. Base（不透明底层遮头皮）→ 3. Volume（主蓬松体量）→ 4. Sparse（半稀疏过渡）→ 5. Flyaways（飞散碎发）→ 6. Baby Hair（胎毛）`；贴图采用 **6 档密度 4K 发卡图集**（附带独立眉毛/睫毛条）。
   - 用 `1` 层不透明底片 + `2` 层半稀疏交叉插片（Criss-Cross）消除侧视角纸片穿帮；执行 Twist Fix 修正发丝扭曲，发根启用 **Pixel Depth Offset（PDO）** 实现与头皮柔和过渡；高精古风 Hero 复杂盘发实战参考上限约 `46,221 tris`。
   - Blender 程序化提速：用 **Geometry Nodes 将 Hair Curves 直接转成贴合头皮法线且自带 UV 的 Hair Cards**，大幅缩短手动摆片耗时。
3. **双层眼球结构与皮肤 SSS 防蜡化**（80 Level LookDev）：
   - 眼球严格拆为**内凹虹膜层（Concave Iris）+ 外凸高折射角膜壳（Convex Cornea Shell w/ IOR）**，配合 Light Linking 专属眼神光（Catchlight）与 Thin Shadows（实时替代昂贵焦散 Caustics）。
   - 皮肤次表面散射（SSS）必须用厚度/区域遮罩限制强度（耳廓/鼻翼略高、额头/颧骨克制），杜绝“蜡像感”或“软糖透光感”。

## 2. 常青品质与审美标准（S4/S5-Ready）

- **45° 半侧面黄金检验**：半侧面轮廓线能清晰看到额头 → 眉弓微凸 → 眼窝微凹 → 颧骨弧度 → 鼻尖 → 人中 → 双唇微翘 → 下巴的流畅 S 型节奏。
- **发型剪影与层次**：关闭贴图看纯黑剪影，头发呈自然蓬松大团块 + 灵动发梢破形，绝非贴死头皮的“头盔帽”或炸开的“钢丝球”。
- **眼神光与生命感**：无论写实还是风格化，眼睛在不同光照角度下都有清晰的眼神高光与眼眶微阴影，不显空洞惊悚。

## 3. 量化参数与反模式（Quantitative Specs & Anti-Patterns）

| 维度 | 推荐量化标准 | 典型反模式（严禁出现） |
| :--- | :--- | :--- |
| 头部（含眼球/口腔）面数 | 主角 `3,000 – 8,000` tris；普通 NPC `1,200 – 3,000` tris | 整颗人头用 800 面硬棱多边形导致脸颊全是三角黑影 |
| 头发面数预算 | 风格化发束 `2,000 – 6,000` tris；写实 Hair Cards `4,000 – 12,000` tris | 用真实粒子毛发转百万面几何体直接导出 |
| 头部 UV 占比 | 独立 `1024px` 贴图，面部正面占 UV `≥ 60%` | 脸部只分到整张贴图角落的 `128×128` 像素 |
| 眼球与眼睑贴合 | 眼睑有真实厚度紧贴眼球表面，间隙 `< 1mm` | 眼球浮在眼皮前或眼皮直接切穿眼球黑洞 |
| 皮肤粗糙度 | 颊部 `0.58–0.70`，鼻额 `0.42–0.52`，唇部 `0.25–0.38` | 全脸 Roughness `0.15` 像抹满猪油的塑料娃娃 |

## 4. 当前阶段（S1–S3）避坑要点

- **Blender 5.2+ 面部平滑法线传递黄金片段（适用于二次元面部 & Hair Cards）**：
  ```python
  import bpy

  def transfer_smooth_normals(target_obj, proxy_obj, vg_name=None, mix_factor=0.85):
      """将平滑代理球体的自定义法线传递到面部或发片，消除生硬折痕与鼻侧黑斑。"""
      # 确保源与目标均启用平滑着色
      for obj in (proxy_obj, target_obj):
          if obj.type == "MESH":
              obj.data.polygons.foreach_set("use_smooth", [True] * len(obj.data.polygons))
              obj.data.update()
      mod = target_obj.modifiers.new("NormalTransfer", "DATA_TRANSFER")
      mod.object = proxy_obj
      mod.use_loop_data = True
      mod.data_types_loops = {"CUSTOM_NORMAL"}
      mod.loop_mapping = "POLYINTERP_NEAREST"
      mod.mix_mode = "REPLACE"
      mod.mix_factor = mix_factor
      if vg_name and vg_name in target_obj.vertex_groups:
          mod.vertex_group = vg_name
      bpy.context.view_layer.update()
      return mod
  ```
- **禁止用随机 Sculpt 直接出人脸**：若缺少高精度参考锚点，优先采用标准干净的基础头模拓扑微调比例 + 风格化发束曲线，比从球体盲雕的成品率高出数倍。

- **嘴角极点与发卡无不透明底层**：嘴角一旦残留 5 边极点或三角面，绑定做张口/微笑 BlendShape 必炸裂；头发严禁一上来全铺稀疏透明发卡（会一眼看穿头皮发秃），必须先铺满不透明 Base 层再用 PDO 过渡发根。

## 5. 专属实机验收红线（QA & Studio Verification）

1. **四向特写审视**：输出**正面、45° 半侧面、正侧面、微俯视**四张面部特写，核验五官无错位、侧脸 E 线自然、眼球贴合无穿帮、头皮无露白。
2. **绕光阴影测试**：让平行光从左侧、右侧、顶侧 3 个方向照射面部，确认鼻侧与眼眶阴影干净柔和、无怪异三角黑块。
3. **发梢与透明排序检查**：在实机背景前旋转观察头发轮廓，确认无深度排序穿帮、无悬浮断发。
4. **几何与导出回读核验（工具依赖说明）**：当前主链未内置自动网格质检工具；导出后需借助当前环境可用的离线几何检查能力（如 Blender `--factory-startup` 脚本回读或 GLB 预检）核验零倒置法线、零破洞、颈部接口对齐。缺乏对应能力时应标为待人工核对/未自动验证。

## 6. 人类开发者教学与实战来源

- **Polycount Wiki — Topology / Rogue Development Diary / HairTechnique**：http://wiki.polycount.com/wiki/Topology 、http://wiki.polycount.com/wiki/Roguedevelopmentdiary 、http://wiki.polycount.com/wiki/HairTechnique
  - 蒸馏要点：眼眶/鼻唇沟/口轮/耳廓同心环线；嘴角平滑 O 型零极点/零三角面法则；发卡必先铺不透明底层再叠透明层。
- **Natalie Jerabek (80 Level, 2025) — Designing a Real-Time Traditional Chinese Hairstyle in Blender**：https://80.lv/articles/designing-a-real-time-traditional-chinese-hairstyle-in-blender
  - 蒸馏要点：6 层发卡搭建顺序（Hairline/Base/Volume/Sparse/Flyaways/Baby Hair）、1 不透明 + 2 半稀疏交叉法、Twist Fix、发根 Pixel Depth Offset 与复杂 Hero 发型 `46,221 tris` 基准。
- **Georgian Avasilcutei (80 Level) — Creating Hair for Real-Time Game Characters**：https://80.lv/articles/creating-hair-for-real-time-game-characters
  - 蒸馏要点：6 档密度 4K 发卡图集规划与独立眉睫条排版。
- **Daniel Bystedt (80 Level) — Free Hair Cards From Curves Setup for Blender**：https://80.lv/articles/free-hair-cards-from-curves-setup-for-blender
  - 蒸馏要点：Blender Geometry Nodes 将 Hair Curves 程序化转换为贴合曲面法线与 UV 的发卡网格。
- **80 Level Character LookDev Breakdowns (Eyes & SSS)**：https://80.lv/articles/creating-photorealistic-geralt-of-rivia-in-houdini-substance-3d 、https://80.lv/articles/making-a-realistic-horse-in-zbrush-substance-3d-painter-marmoset-toolbag 、https://80.lv/articles/creating-a-stylized-character-in-kimono-with-zbrush-marvelous-designer
  - 蒸馏要点：双层眼球（内凹虹膜 + 外凸 IOR 角膜）、Light Linking 眼神光、Thin Shadows 替代焦散与皮肤 SSS 防蜡化/防软糖控制。
