# Skill: 人形角色与分层服饰建模全流程（Humanoid Characters & Layered Outfits）

适用场景：玩家主角、人形 NPC、人形 Boss（骑士/守夜人/法师/刺客/机甲战士/科幻特工），涵盖**硬甲（头盔/肩甲/胸甲/臂铠/战靴）+ 软布（披风/风衣/长袍/战裙/围巾）**分层服饰全流程。

## 1. 全流程步骤（Full Workflow）

### 阶段 0：多角度三视图锚定与人体尺标
1. **体型比例严格以多角度效果图为准**：严禁机械套死固定头身比或肩膀倍率；标准 `5.5 studs` 玩家人偶仅作为同框高度标尺使用。
2. **先立分层架构表**：动工前把整套角色拆为明确的**核心锚件 → 次级硬甲 → 躯干服饰 → 四肢关节 → 软布垂坠 → 随身配件**层级，规划好每一层的内外嵌套顺序与接缝锚点（`seamAnchors`）。

### 阶段 A：分部件逐件精雕与母版锁定（`model_part_sculpt` 闭环）
1. **初始化分件清单**：调用 `model_part_sculpt(op='init_plan', asset_kind='character')` 建立有序部件清单（禁止把整套复杂角色塞进单个巨型脚本一次性生成粗陋几何）。
2. **Part 1 核心锚件先行（头颅/头盔）**：
   - 先雕琢第一视觉焦点（头盔/头部/面甲），再以此锚定颈部、肩宽与全身比例。
   - **实体内颅与内衬铁律**：头盔、兜帽、高领、披风内侧**必须内置实体内颅/内衬厚度**（`Solidify` + 暗色内衬材质），严禁单面空壳导致低仰角或缝隙看穿背面透空。
3. **逐件验收与母版锁定**：
   - 每完成 1 组部件（如 `Part 1 头盔` → `Part 2A 肩甲+护喉` → `Part 2B 胸甲/大衣主身` → `Part 3 四肢与战靴`），先按当前环境可用的离线几何检查能力核验法线/破洞/缩放（当前主链未内置自动网格质检工具，缺能力时标注待人工核对）并生成 `compare_sheet`（左：效果图局部放大｜右：单件多角度渲染），主动列出 **≥3 处微观差距**修正后再调用 `ask_user` 请用户拍板锁定母版（`lock_part`）。
   - **已锁定母版禁止私自篡改**；后续部件读取 `seamAnchors` 精准对接。若某组部件合做过于复杂导致品质下降，立刻 `split_part` 再拆细。

### 阶段 B：硬甲工艺与同轴可动关节（Hard Armor & Coaxial Joints）
1. **60/30/10 造型节奏**：`60%` 利落大块甲片与留白（视觉休息区）、`30%` 结构翻边/分片叠甲/皮带扣具、`10%` 浮雕徽章/战损划痕/铆钉细节。
2. **同轴可动关节铁律（防动画穿模撕裂）**：
   - 所有需绑定 `Motor6D / Armature` 旋转的肢体关节（肩、肘、腕、髋、膝、踝），上下两段严格保持 **`0°` 同轴对齐**，轴心误差 `< 2cm`。
   - 关节内段末端做**凸球冠（Convex Joint Cap）**并保留 **`≥ 15%` 嵌套余量**进入外段护甲筒内，确保抬臂、屈膝、跨步时绝不露黑洞或割裂断开。
3. **硬甲边缘厚度与倒角**：所有甲片边缘必须有真实板厚与翻边（Flange/Trim）+ `Bevel + Weighted Normal`，彻底摆脱“薄铁皮纸片感”。

### 阶段 C：软布服饰物理垂坠（Blender Cloth Sim）
1. **软布必走物理模拟**：披风、风衣下摆、长袍、围巾、战裙**必须使用 Blender `Cloth Sim`（搭配角色身体 Collision 碰撞体 + Pin Group 固定肩领腰带）**生成真实重力垂坠与自然衣褶——**严禁**用 `sin/cos` 数学波浪或硬表面网格硬捏软布！
2. **软布厚度与封底**：Cloth Sim 烘烤定形（Apply）后，按需微调局部折痕并加真实厚度（`Solidify`），低仰角检查下摆与袖口内壁完整封口无透空。
3. **跨步活动余量**：长风衣/战裙下摆前后开衩或留出跨步钟形扩张余量，防止跑步动画时大腿穿出衣摆。

### 阶段 D：重拓扑、分区 PBR 烘焙与防串色
1. **按材质大类拆分贴图集**：复杂角色拆为 **3–5 套独立 `1024px` PBR 贴图**（如：头盔/面部 1 套、上身硬甲 1 套、布料风衣 1 套、四肢战靴 1 套），避免把全身几十个部件硬塞进单张贴图导致全身马赛克。
2. **两段式烘焙防翻车**：
   - 烘焙前强制三角化；
   - 先跑 **诊断烘焙（`512px / 8spp / margin 4px`）** 核对法线接缝、笼子（Cage）穿透与 UV 渗色；
   - 确认无瑕疵后再跑 **生产烘焙（`1024–2048px / margin 12–16px`）**，ORM 通道打包并做轻度 Diamond Sharpen（Color Management = `Standard`）。
3. **材质层级对比**：拉高抛光金属甲（低粗糙高金属度）、哑光厚呢/帆布风衣（高粗糙零金属度）、半哑光皮革绑带（中粗糙）与暗色内衬的质感反差，并用 Curvature 边缘磨损 + AO 缝隙污渍落地写实/风格化质感。

### 阶段 E：总装、导出与 19 项深度回读
1. 汇总全部锁定母版，确认整体站立于 `Z=0`（鞋底双脚共面贴地），面部/胸口朝向统一（规范前向），所有子件 `Apply All Transforms`（Scale=`1.0`）。
2. 导出 `.glb/.fbx` 后使用当前环境可用的离线回读检查（如 Blender `--factory-startup` 脚本或 GLB 预检；当前主链未内置自动网格质检工具），确认 0 反转法线、0 破洞、0 浮件、0 孤立碎片；缺少对应工具时标为未自动验证。

### 阶段 E：人类实战蒸馏补充（单轴关节 3/2 环线、布料层级与风格化做旧减法）
1. **单轴铰链关节“外 3 内 2”环线法**（Polycount Wiki）：手肘、膝盖、指节等单轴弯曲关节采用**伸展侧 3 条环线、压缩侧 2 条环线（3 Outer / 2 Inner Loops）**，并将所有 5 边极点（Poles）移出高形变区，避免大幅屈伸时出现纸片塌陷或网格穿插。
2. **服装褶皱分级与风格化降噪**（80 Level / Alsu Rakhimova / Maria Florencia Nespola Mangariello）：
   - 先锁死由重力与拉扯驱动的**一级大褶皱**，再做次级褶皱与滚边（Piping）；写实服装叠加平铺 **Fabric Detail Normal**（区分牛仔布经纬张力 vs 皮革厚度与粒面参数），并在中性 HDRI 下做 LookDev。
   - **风格化角色减法铁律**：主动剥离第三级细碎噪点褶皱，并将做旧磨损强度回退 **`30%–40%`**，保持画面干净利落。
3. **高模烘焙与 Blender 布料默认参数**（Frédéric Arsenault / Varsity Tutors）：
   - 护甲与配件高模用 `Dynamic Subdiv 5 / Crease 2` 控棱角，按部件拆 **Bake Groups** 防互相投影，烘焙采用 `16x–64x` 采样 + `Extreme Padding` + `Soften 0.1`。
   - Blender 实时/预解算布料起步基准：质量 **`0.3 kg`**、`Quality Steps = 5`，分别调校 **Tension / Compression / Shear / Bending** 四组独立弹簧，并用 **`Pinning` 顶点组**锚定肩部/腰带防止滑落。

## 2. 常青品质与审美标准（S4/S5-Ready）

- **360° 无死角剪影**：前、侧、背、3/4、低仰角五个视角都具备清晰辨识度与完整结构——背面披风扣具、背部甲片、靴底纹路绝不草率敷衍。
- **穿戴逻辑真实**：肩甲有皮带固定在胸甲上，风衣有领口与衣襟叠压，护腕收在袖口外侧，每一件装备都“穿得上去、挂得住”，绝无凭空漂浮的装饰环。
- **动画友好结构**：A-Pose 或微自然 T-Pose 建模，肩部、腋下、肘膝与裆部预留 `3` 圈以上变形循环边（Joint Loops），确保绑骨后挥剑、冲刺、蹲伏不塌陷不撕裂。

## 3. 量化参数与反模式（Quantitative Specs & Anti-Patterns）

| 维度 | 推荐量化标准（Roblox / 实时引擎） | 典型反模式（严禁出现） |
| :--- | :--- | :--- |
| 角色整身总面数 | Hero 主角/Boss `15,000 – 35,000` tris；普通 NPC `6,000 – 15,000` tris | 盲目细分达 `200,000+` tris 或偷懒用 500 面火柴方块 |
| 关节同轴与嵌套 | `0°` 同轴、轴心误差 `< 2cm`、凸球冠嵌套 `≥ 15%` | 肢体截断留空缝，一抬胳膊露出空心黑洞 |
| 软布衣褶 | Blender `Cloth Sim` 物理垂坠 + `Solidify` 厚度 | 用正弦函数波浪或圆锥体假装披风（硬卡纸感） |
| 贴图集规划 | 头部/面部优先高密 UV，全身拆 3–5 套 `1024px` PBR | 全身塞单张 `512px` 贴图导致面部和徽章全糊 |
| 骨架与权重预算 | 人形 21–27 骨（含次级披风/裙甲骨），单顶点 `≤ 4` 骨影响 | 刚性金属胸甲随手臂权重拉扯变橡皮泥 |

## 4. 当前阶段（S1–S3）避坑要点

- **Blender 5.2+ 无头脚本铁律**：调用 `blender --background --factory-startup --python-exit-code 1`；禁止已移除的 `use_auto_smooth`（改用 `Smooth by Angle`）；渲染引擎统一 `BLENDER_EEVEE`；操作符上下文使用 `bpy.context.temp_override(...)`；修改几何/变换后必调 `bpy.context.view_layer.update()`。
- **Blender 5.2+ 无头 `Cloth Sim` 软布垂坠烘焙 + `Solidify` 封口黄金片段**：
  ```python
  import bpy

  def bake_cloth_drape(cloth_obj, collider_objs, pin_vg_name="PinTop", settle_frame=35, thickness=0.015):
      """无头模式下运行真实 Cloth Sim 垂坠并定形，附带实体厚度防止低仰角空壳透空。"""
      for col in collider_objs:
          if not any(m.type == "COLLISION" for m in col.modifiers):
              col.modifiers.new("BodyCollision", "COLLISION")
              col.collision.thickness_outer = 0.012

      m_cloth = cloth_obj.modifiers.new("ClothDrape", "CLOTH")
      m_cloth.settings.quality = 6
      m_cloth.settings.mass = 0.35
      m_cloth.settings.bending_stiffness = 0.8
      if pin_vg_name in cloth_obj.vertex_groups:
          m_cloth.settings.vertex_group_mass = pin_vg_name
      m_cloth.collision_settings.use_collision = True
      m_cloth.collision_settings.use_self_collision = True
      m_cloth.collision_settings.distance_min = 0.008

      scene = bpy.context.scene
      scene.frame_start = 1
      scene.frame_end = settle_frame
      for f in range(1, settle_frame + 1):
          scene.frame_set(f)
      bpy.context.view_layer.update()

      with bpy.context.temp_override(object=cloth_obj, active_object=cloth_obj):
          bpy.ops.object.modifier_apply(modifier=m_cloth.name)

      m_sol = cloth_obj.modifiers.new("ClothThickness", "SOLIDIFY")
      m_sol.thickness = thickness
      m_sol.offset = -1.0
      m_sol.use_rim = True
      bpy.context.view_layer.update()
  ```
- **禁止一次性脚本硬凑全身**：哪怕用户只说“做一个骑士”，也必须遵守分件锁母版流程，先锁定 Part 1 头盔/头部再推进下一件，绝不交出一堆圆球圆柱拼出的积木人。
- **防空壳与防悬浮自检**：必拍一张 **低仰角（Low-Angle Upward）** 视角检查兜帽内部、领口内部、披风下摆与靴底，提前消灭单面透空。

- **极点进关节与风格化过度脏旧**：严禁把 5 边极点留在腋下、肘窝、膝窝等高形变区；风格化服装严禁套用写实高密微褶和重度泥污，务必删掉三级碎褶并将做旧回退 30%–40%。

## 5. 专属实机验收红线（QA & Studio Verification）

1. **五视角 + 效果图对照**：输出**正、侧、背、3/4、低仰角**五视图并与 Stage 0 多角度效果图逐件比对轮廓、头身比、装备层叠关系。
2. **标尺同框校验**：与标准 `5.5 studs` 玩家人偶同框对比体量，确认身高、肩宽与武器比例符合定位。
3. **双脚落地与零浮件**：鞋底双足稳稳共面贴于 `Z=0`；所有徽章、肩带、扣具紧贴主体无悬浮缝隙。
4. **几何与导出回读核验（工具依赖说明）**：当前主链未内置自动网格质检工具；导出后需借助当前环境可用的离线几何检查能力（如 Blender `--factory-startup` 脚本回读或 GLB 预检）核验 0 反转法线、0 破洞、0 未应用缩放、完整贴图打包。缺乏对应能力时应标为待人工核对/未自动验证。

## 6. 人类开发者教学与实战来源

- **Polycount Wiki — Topology / Limb Topology / Rogue Development Diary**：http://wiki.polycount.com/wiki/Topology 、https://wiki.polycount.com/wiki/Limb_Topology 、http://wiki.polycount.com/wiki/Roguedevelopmentdiary
  - 蒸馏要点：单轴铰链关节“外 3 内 2”环线法（3 outer / 2 inner loops）；极点远离高形变区原则。
- **Alsu Rakhimova (80 Level) — Designing Clothes for a 3D Character in Marvelous Designer**：https://80.lv/articles/designing-clothes-for-a-3d-character-in-marvelous-designer
  - 蒸馏要点：一级大褶皱优先于次级/滚边细节；中性 HDRI LookDev 验收；平铺 Fabric Detail Normal 增强近景布纹。
- **Maria Florencia Nespola Mangariello (80 Level, 2026) — Creating a Stylized Character in Kimono with ZBrush & Marvelous Designer**：https://80.lv/articles/creating-a-stylized-character-in-kimono-with-zbrush-marvelous-designer
  - 蒸馏要点：风格化服装主动剥离三级碎褶保轮廓清晰；风格化磨损做旧强度回退 30%–40%。
- **Frédéric Arsenault (80 Level) — Stylized Character Art Workflow from Blockout to Render**：https://80.lv/articles/001agt-stylized-character-art-workflow-from-blockout-to-render
  - 蒸馏要点：`Dynamic Subdiv 5 / Crease 2` 硬边卡线；分 Bake Groups 烘焙与 `16x–64x` + `Extreme Padding` + `Soften 0.1`。
- **Marvelous Designer — Denim & Leather Cloth Simulation**：https://www.marvelousdesigner.com/explore/denim-leather-cloth-simulation
  - 蒸馏要点：牛仔布（经纬拉伸张力）与皮革（厚度、弯曲刚度、粒面）独立物理参数区分。
- **Varsity Tutors — Set Up Basic Cloth Simulation and Collision Objects in Blender**：https://www.varsitytutors.com/learner/subjects/blender/lessons/set-up-basic-cloth-simulation-and-collision-objects-intro
  - 蒸馏要点：Blender 布料起步基准（`0.3 kg`、`Quality Steps=5`、四组独立弹簧 Tension/Compression/Shear/Bending、`Pinning` 顶点组）。
