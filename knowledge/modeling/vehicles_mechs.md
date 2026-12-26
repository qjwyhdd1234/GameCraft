# Skill: 载具与大型机械/机甲建模全流程（Vehicles, Ships & Mechs）

适用场景：汽车、越野车、卡车、马车、船只与帆船、飞船与战斗机、坦克装甲车、可驾驶机甲（Mech）与重型工程机械。

## 1. 全流程步骤（Full Workflow）

### 阶段 A：人机驾驶尺度与底盘布局（Ergonomics & Chassis Blockout）
1. **先放角色假人定座舱尺度**：以标准 `5.5 studs` 玩家人偶坐姿（坐高约 `3.5–4.0 studs`）为绝对标尺确定驾驶舱净空、车门开口、方向盘/操纵杆位置与视野高度，杜绝“车看着帅但角色坐进去头穿车顶”。
2. **底盘与离地间隙先行**：明确轴距、轮距、离地间隙（轿车 `0.6–0.9 stud`、越野车 `1.2–1.8 studs`、机甲脚踝跨度）与重心高度，用简单方盒 + 圆柱轮子在目标引擎测试转弯半径与爬坡不托底后再细化车身。

### 阶段 B：对称曲面车身与防橘皮工艺（Symmetry & Clean Curvature）
1. **全程对称镜像（Mirror Modifier）**：左右对称载具只建半边 + `Mirror (Clipping=True)`，直到非对称件（驾驶位、排气管、雨刮、舱门锁、战损划痕）阶段再应用镜像。
2. **流线车身防“橘皮波浪”（Sub-D / Clean Flow）**：
   - 车顶、引擎盖、翼子板等大曲率钣金件用**稀疏均匀的四边面引导曲线**配合 `Subdivision Surface`（仅在最终导出前压到合适档位）或 `Shrinkwrap` 到平滑 Guide Mesh，绝不在曲面上乱切三角面或随意 Boolean 挖孔导致反光条纹扭曲。
   - **钣金拼缝（Panel Gaps）**：车门、引擎盖、装甲板接缝采用真实微小内凹折边（`Inset + Extrude` 深度 `0.02–0.05 stud`）加 `Bevel`，让高光沿拼缝自然断开，立显工业精密感。
3. **机甲/坦克硬表面承重逻辑**：所有外甲板下方必须有深色内骨架（Inner Frame）、液压杆、轴承与散热格栅，关节处遵循与人形相同的 `0°` 同轴旋转轴与护甲避让行程。

### 阶段 C：独立可动件与透明玻璃规范（Articulated Sub-Parts & Glass）
1. **必拆独立子网格并精准归轴**：
   - **轮式载具**：`Wheel_FL / Wheel_FR / Wheel_RL / Wheel_RR`（枢轴严格在各轮几何旋转中心，胎面底部落 `Z=0`）、`Steering_Wheel`、`Door_L / Door_R`（枢轴在门轴铰链处）、`Turret_Yaw` + `Cannon_Pitch`（炮塔水平与俯仰双轴分离）。
   - **飞行器/船只**：`Propeller / Rotor`（桨叶中心轴）、`Rudder`（舵轴）、`Canopy_Hatch`（座舱盖转轴）、`Thruster_Glow`（独立尾焰/引擎发光件）。
   - **机甲**：按骨架层级拆为 `Pelvis / Torso / Arm_L / Arm_R / Leg_L / Leg_R / Cockpit_Hatch`，关节留足屈伸空隙防装甲互撞。
2. **透明玻璃与完整内室**：
   - 若车窗/座舱罩为透明或半透明材质，**玻璃必须单独分材质槽**（不与不透明车身共用 Alpha Blend），且驾驶舱内部必须建出仪表盘、座椅、方向盘与深色内壁（严禁空壳看穿底盘地面）。
   - 若为性能优先的远景/纯街机载具，改用**低粗糙度深色高反光车窗**（`Roughness 0.05–0.12`）配合清晰高光反射，避免无谓的半透明 Overdraw。

### 阶段 D：UV、共享车灯发光图集与 PBR 材质分层
1. **车漆与金属粗糙度强对比**：
   - 烤漆车身（`Metallic 0.2–0.6, Roughness 0.12–0.25` + Clearcoat 感）vs 哑光橡胶轮胎（`Metallic 0.0, Roughness 0.80–0.92`）vs 磨砂内骨架/底盘黑铁（`Metallic 0.85, Roughness 0.45–0.60`）vs 镀铬保险杠/轮毂（`Metallic 0.95, Roughness 0.12–0.22`）。
2. **共享车灯/仪表发光图集**：前大灯、刹车尾灯、转向灯、驾驶舱仪表盘与推进器喷口统一打包进共享 `Emissive` 贴图，方便引擎动态切换刹车灯/氮气加速亮灭。
3. **轮拱与底盘脏污渐变**：沿车辆高度底部 `0–25%` 叠加泥浆/灰尘（高粗糙度哑光），在装甲棱线与车门把手处叠加 Curvature 掉漆磨损。

### 阶段 E：物理碰撞简化与导出清场
1. 导出前全部执行 `Apply All Transforms`，烘焙前强制三角化，确认轮子与车身法线全蓝无翻转。
2. **碰撞体防卡地**：精细车身与轮毂在引擎中不直接用复杂三角网格碰撞，而是用**圆润底面简化碰撞盒（底部略抬高留出轮子接地）** + 真实圆柱/球体物理轮，防止载具过坡卡死或莫名飞天。

### 阶段 E：人类实战蒸馏补充（程序化高模、物理/视觉轮解耦与悬架约束顺序）
1. **真实尺度锚点与程序化高模流**（80 Level / Ilya Curichenkow）：
   - 科幻/架空载具与机甲必须绑定真实世界尺度锚点（如车门高、履带宽、驾驶员坐姿空间），防止近看像玩具模型。
   - 复杂装甲板用非破坏程序化高模链 **`Crease = 1.0 → Subsurf → Remesh → Corrective Smooth`** 替代繁琐手工卡线；减震弹簧用**双骨骼梯度权重**实现真实压缩形变；重型载具按功能拆 **7 组模块化贴图集**，金属加工刀痕重点做在 **Roughness 通道**而非全糊在 Albedo；炮管留出独立后坐行程（如 `50 cm`）便于绑定回弹。
2. **物理轮（PhysWheel）与视觉轮（VisWheel）解耦及悬架解算顺序**（Epic Games UE Docs / Unity Docs）：
   - 载具根节点锁定世界原点 **`(0, 0, 0)`**、朝向 **`Z-up / X-forward`**（UE 标准）；严格解耦物理碰撞轮与视觉渲染轮，双叉臂悬架按 **`POS_Hub → LAT_ArmUp → LAT_Hub`** 严格顺序执行 `CopyBone` 与 `LookAt` 约束防止单帧滞后抖动。
   - Unity `WheelCollider` 纵向 Y 偏移按 **`Suspension Distance × 0.5`** 对齐视觉轮心；车载天线物理链采用质量 **`0.5x` 指数递减**并开启 **`Enable Projection`** 防止高速急转拉断关节。
3. **硬表面加权法线跨引擎保留**（Varsity Tutors）：车壳遵循 **`Bevel → Weighted Normal`**（`Face Area` 200:1 大面权重主导），导出 FBX 选 **`Normals Only`**，目标引擎导入选项设为 **`Import Normals`** 防止重算覆盖平滑车漆高光。

## 2. 常青品质与审美标准（S4/S5-Ready）

- **工业结构自洽**：车轮有轮拱避让空间与刹车盘/轮轴连接，机甲有重心平衡脚掌与液压连杆，船体有龙骨与吃水线，绝不出现“轮子贴在实心铁板外面”或“机甲腿细得撑不住躯干”。
- **曲面反光流畅**：沿车身侧面扫过一条高光带（MatCap / 实机太阳反射）应顺滑连续，无锯齿折痕或凹陷塌坑。
- **驾驶舱可读性**：车头方向、进出门位置、武器/推进器朝向在 1 秒内清晰可辨。

## 3. 量化参数与反模式（Quantitative Specs & Anti-Patterns）

| 维度 | 推荐量化标准（Roblox / 实时引擎） | 典型反模式（严禁出现） |
| :--- | :--- | :--- |
| 玩家主力载具/机甲面数 | `8,000 – 25,000` tris（含 4 轮与简配内室） | 一台小汽车做到 `150,000` tris 或用 6 个方盒拼车 |
| 背景/交通流载具面数 | `1,500 – 4,500` tris（深色反光实心窗） | 路边停放的装饰车也做全套高模内饰和透明窗 |
| 车轮圆润度 | 主角车轮 `20–24` 边圆柱；远景车轮 `12–16` 边 | 8 边多边形车轮滚动时像八角形抖动 |
| 独立子件与枢轴 | 4 个车轮/炮塔/舱门独立命名，枢轴精确在旋转中心 | 车轮和车身合并成一个死网格无法转动转向 |
| 材质槽与贴图 | 车身 `1` 套 `1024–2048px` PBR + 独立玻璃槽 + 共享车灯 Emissive | 每个螺丝、灯罩、仪表单独建 15 个材质球 |

## 4. 当前阶段（S1–S3）避坑要点

- **Blender 5.2+ 车轮与对称脚本黄金规范**：
  ```python
  import bpy

  # 1) 镜像对称 + 自动焊合中心线（车身主体）
  body = bpy.data.objects["Chassis_Body"]
  m_mir = body.modifiers.new("Mirror", "MIRROR")
  m_mir.use_axis = (True, False, False)
  m_mir.use_clip = True
  m_mir.merge_threshold = 0.002

  # 2) 硬表面倒角 + 加权法线（消除钣金曲面黑斑）
  m_bev = body.modifiers.new("Bevel", "BEVEL")
  m_bev.width = 0.02
  m_bev.segments = 2
  m_bev.limit_method = "ANGLE"
  m_bev.angle_limit = 0.5236  # 30 deg
  m_wn = body.modifiers.new("WeightedNormal", "WEIGHTED_NORMAL")
  m_wn.keep_sharp = True

  # 3) 车轮独立归轴到几何中心（便于引擎绕 X 轴自转）
  for wname in ("Wheel_FL", "Wheel_FR", "Wheel_RL", "Wheel_RR"):
      w = bpy.data.objects.get(wname)
      if w:
          bpy.context.view_layer.objects.active = w
          with bpy.context.temp_override(selected_editable_objects=[w], active_object=w):
              bpy.ops.object.origin_set(type="ORIGIN_GEOMETRY", center="BOUNDS")
  bpy.context.view_layer.update()
  ```
- **Roblox 载具实机规范**：载具装饰壳体设为 `CanCollide = false`（仅保留底层简化碰撞块 + `VehicleSeat` + 圆柱物理轮），避免高模网格碰撞体在加速转弯时触发物理抖动炸飞。

- **车漆高光丢失与悬架单帧抖动**：FBX 导出未选 `Normals Only` 或引擎选了 `Compute Normals` 会彻底毁掉 `Bevel → Weighted Normal` 的顺滑曲面反光；双叉臂悬架若 `CopyBone`/`LookAt` 更新顺序颠倒，行驶中连杆必出现肉眼可见的错位滞后。

## 5. 专属实机验收红线（QA & Studio Verification）

1. **四轮接地与轮拱避让检查**：四个车轮底面严格共面落于 `Z=0`；前轮左右转向 `±30°` 时胎面绝不穿入翼子板/轮拱。
2. **座舱尺度同框检查**：放入 `5.5 studs` 坐姿角色，确认头部不穿车顶、双腿不穿仪表台、视线越过引擎盖。
3. **高光扫描与透明检查**：旋转光照检查车身钣金无波浪折痕；透视玻璃后能看到完整内室无穿地透空。
4. **几何与导出回读核验（工具依赖说明）**：当前主链未内置自动网格质检工具；导出后需借助当前环境可用的离线几何检查能力（如 Blender `--factory-startup` 脚本回读或 GLB 预检）确认子件命名规范、缩放归 `1.0`、零倒置法线。缺乏对应能力时应标为待人工核对/未自动验证。

## 6. 人类开发者教学与实战来源

- **Ilya Curichenkow (80 Level, 2026) — Creating a Game-Ready Fictional Military Vehicle in 3D**：https://80.lv/articles/creating-game-ready-fictional-military-vehicle-in-3d
  - 蒸馏要点：真实尺度锚点；`Crease=1.0 → Subsurf → Remesh → Corrective Smooth` 程序化高模；双骨梯度权重减震弹簧；7 组模块化贴图集；加工刀痕做在 Roughness 通道；50 cm 独立炮管后坐行程。
- **Epic Games UE Documentation — How to Build a Double Wishbone Suspension Vehicle in Unreal Engine**：https://dev.epicgames.com/documentation/unreal-engine/how-to-build-a-double-wishbone-suspension-vehicle-in-unreal-engine
  - 蒸馏要点：`PhysWheel` 与 `VisWheel` 解耦；`POS_Hub`/`LAT_ArmUp`/`LAT_Hub` 严格约束更新顺序；根节点 `(0,0,0)` Z-up X-forward；天线质量 `0.5x` 指数衰减 + `Enable Projection`。
- **Varsity Tutors — Use Weighted Normal and Bevel Workflows for Hard-Surface Shading**：https://www.varsitytutors.com/learner/subjects/blender/lessons/use-weighted-normal-and-bevel-workflows-for-hard-surface-shading-intro
  - 蒸馏要点：`Bevel → Weighted Normal` 大面权重主导与 `FBX Normals Only` + 引擎 `Import Normals` 跨管线保真。
- **Unity Documentation — Wheel Collider Tutorial**：https://docs.unity.com/en-us/engine/6000.6/manual/physics-section/physics-overview/collision-section/collider-shapes/wheel-colliders/wheel-collider-tutorial
  - 蒸馏要点：`WheelCollider` Y 轴偏移量 = `Suspension Distance × 0.5` 对齐视觉轮心法则。
