# Skill: 非人生物与怪物建模全流程（Creatures & Monsters）

适用场景：四足野兽（狼/熊/坐骑）、巨龙与飞龙、虫族与蜘蛛、史莱姆、岩石/机械魔像、树精、触手怪、多臂异形、深海/奇幻 Boss 等一切非标准人形解剖结构的生物资产。

## 1. 全流程步骤（Full Workflow）

### 阶段 A：真实解剖参考与分离式白模（Anatomy Reference & Separate Blockout）
1. **幻想解剖必须扎根真实动物**：任何怪物都先锁定 1~2 种现实动物骨架作为力学锚点（例如：飞龙参考蝙蝠翼骨 + 猛禽后肢 + 鳄鱼躯干；巨狼参考犬科肩胛与跗关节；蜘蛛参考节肢步足三段比例），确保肌肉走向与承重站姿可信。
2. **用独立分体搭建大形（严禁过早合并）**：
   - 使用独立几何体 / Metaball / Skin Modifier 分别搭建头颅、颈部、胸腔、骨盆、四肢各段、尾巴与翅膀；
   - 保持各部位分离状态反复调整重心、步幅、背脊弧线与攻击特征剪影，确认**所有着地足掌共面落于 `Z=0`**，四视角与多角度效果图吻合后锁定大形。

### 阶段 B：有机主体雕刻与刚性外挂分件（Organic Sculpt + Rigid Appendages）
1. **肉身主体无缝融合（Voxel Remesh + Face Sets）**：
   - 将需要有机连成一体的肉身部件合并，执行 **Voxel Remesh** 消除所有生硬拼缝；
   - 利用 **Face Sets / Mask** 区分肌肉群（肩胛、肋骨、股四头肌、颈筋）与皮肤褶皱，先雕大肌肉体块与骨骼支撑点（肩峰、髋骨、脊柱棘突），**暂不雕微细鳞片/毛孔**。
2. **第一视觉焦点精雕（头颅与实体口腔）**：
   - 重点刻画头骨轮廓、眼眶深邃度、上下颚咬合关系；
   - 嘴部可张开的怪物**必须建出完整闭合的实体口腔内壁、舌头与独立牙齿**，严禁空心薄皮导致张嘴吼叫时从喉咙看穿背景。
3. **刚性外挂分件独立精雕嵌插**：
   - 角、獠牙、背刺、骨甲、锁链、破损枷锁、眼珠等刚性附件**不要与肉身强行合并重体素**（否则边缘糊成泥巴），而是单独精雕后精准嵌插进皮肤底座并做出皮肤翻边包裹感。

### 阶段 C：先重拓扑与 UV，再做 Multires 细节雕刻（黄金顺序！）
1. **重拓扑必须在微细雕刻之前**：
   - **主变形区（头、嘴、颈、躯干、四肢关节、尾巴）**：使用 `Shrinkwrap + Face Project` 规范四边面循环边（眼圈、口圈、关节 3 圈以上屈伸环），保证后续绑骨动画自然伸展；
   - **复杂非变形棘刺/鳍片/角**：可用 `Mask Extract + Quad Remesh` 快速生成规整低模网格。
2. **Multires 前的“零缺陷安检”（不可跳过！）**：
   - 在添加 `Multiresolution` 修改器雕刻皮肤纹路/鳞片之前，必须彻底检查低模：**`0` 破洞、`0` N-gon、`0` 倒置法线、`0` 重合顶点**——因为一旦上了 Multires 再去修底层拓扑，高模雕刻数据会立刻损坏。
3. **先拆 UV 再雕细节**：在低模上沿腹部中线、四肢内侧、下颚底面等隐蔽处切 Seam 展开 UV，确保重要区域（头面/背部焦点）占比充足、无拉伸、无重叠，然后再叠加 Multires 雕出鳞片、疤痕、皱纹、毛发簇。

### 阶段 D：非破坏性生物 PBR 与高烘低（Displacement-Driven Shading & Bake）
1. **从高模烘焙全套贴图**：三角化低模后，烘焙 `Normal`、`Displacement / Height`、`AO`、`Curvature / Cavity`。
2. **用烘焙数据 + 黑白遮罩驱动材质分层**：
   - 利用 `Cavity / Curvature + ColorRamp` 自动在鳞片缝隙压深污渍、在骨突与脊背提亮角质色；
   - 绘制黑白功能遮罩（B&W Mask）精准区分生物的**多质感反差**：
     - 潮湿口腔/眼球/黏液区（`Roughness 0.08–0.20` 湿亮反光 + 清漆感）；
     - 干燥鳞片/皮革躯干（`Roughness 0.55–0.75`）；
     - 粗糙骨角/石甲/蹄爪（`Roughness 0.78–0.92`）；
     - 弱点核心/毒囊/深海诱饵（独立 `Emissive` 发光通道）。
3. 导出前将程序化节点全量烘焙为引擎标准 `BaseColor + Normal + ORM + Emissive` 贴图，先跑 `512px/8spp` 诊断烘焙再出 `1024–2048px` 成品。

### 阶段 E：人类实战蒸馏补充（真实解剖锚点、翼膜环线与分区域 SSS 遮罩）
1. **真实动物解剖锚点与低模剪影锁死**（80 Level / Zhouli Tan / Kamil Tondera）：
   - 任何幻想怪兽（龙/巨兽/异形）必须先绑定 **2–3 种真实脊椎动物的骨骼与肌群解剖参考**（如猫科肩胛 + 蜥蜴颈椎 + 猛禽后肢）确保步态和重心可信。
   - 雕刻大形阶段严格锁定低分辨率（如 DynaMesh `≤ 100`），在剪影与比例彻底定稿前**严禁进入高密鳞片/皮肤毛孔雕刻**；全程高频**拉远镜头做剪影检查**，避免满身高频细节把主轮廓淹没成噪点；触须/菌丝/藤蔓类器官用程序化曲线管（Curve Tubes）批量生成。
2. **五步皮鳞细节、翼膜拓扑收束与分区域 SSS**（80 Level / Mike Moore）：
   - 皮肤/鳞片按 5 步推进（大肌群体积 → 关节折痕 → 方向性大鳞片布局 → 次级过渡小鳞 → 细微毛孔/划痕），Hero 级带翼怪物实战面数参考约 `46,912 polys`。
   - **翼膜/鳍状薄膜拓扑**：翼膜环线顺着指骨扇形展开，在手腕/翼根处做干净的环线收束（Loop Termination），避免把高密面一路拉进躯干。
   - **薄肉膜高 SSS vs 躯干低 SSS**：用厚度遮罩严格分离薄翼膜/耳廓的高透光（SSS 强度约 `15`）与厚实躯干的低透光（SSS `1–2`）；在贴图阶段可用法线绿通道（Normal Green）以 `10%–20%` Overlay 轻提皮肤微体积光影。
3. **分 Bake Groups 烘焙与 MikkT 法线空间**（FlippedNormals / Carlos Lemos）：将 `body / claws / teeth / tongue / horns` 拆为独立 **Bake Groups** 防止口腔内牙齿与舌头互相穿插投影；统一采用 **MikkT 切线空间**并在法线贴图倾斜处加辅助支撑环修正 Skew。

## 2. 常青品质与审美标准（S4/S5-Ready）

- **生命感与重心稳定**：哪怕是静止站姿，也能感受到生物的骨骼支撑、肌肉张力与重心落点（四足踏实、双足尾平衡、浮空怪有视觉升力结构）。
- **有机与刚性的质感戏剧冲突**：软肉/黏膜与硬骨/尖牙/金属枷锁形成强烈的轮廓软硬对比与粗糙度湿干对比，一眼就能读出生物的危险部位与攻击弱点。
- **动画骨架预留**：下颚能张开至少 `35°–50°` 不穿脸颊，四肢关节循环边清晰，翅膀/触手/尾巴自然舒展便于绑骨与刷权重。

## 3. 量化参数与反模式（Quantitative Specs & Anti-Patterns）

| 维度 | 推荐量化标准（Roblox / 实时引擎） | 典型反模式（严禁出现） |
| :--- | :--- | :--- |
| Boss / Hero 怪物面数 | `12,000 – 30,000` tris（含刚性角牙外挂） | 直接导出 30 万面雕刻高模或只用 10 个椭圆球拼怪兽 |
| 普通小怪面数 | `3,500 – 10,000` tris | 每只杂兵怪都用 25,000 面 + 4 张 4K 贴图 |
| 肉身过渡 | `Voxel Remesh` 有机无缝过渡 + 重拓扑四边面 | 脖子和躯干、大腿和屁股像塑料玩偶一样硬切拼缝 |
| 嘴部与眼部 | 实体闭合口腔 + 独立眼珠（带湿润高光） | 贴图画两只假眼睛、嘴巴张开看到身体背面空气 |
| 贴图集 | 1–2 套 `1024–2048px` PBR（头部 UV 高权重） | 整只怪统一单一颜色与单一粗糙度像泥塑白模 |

## 4. 当前阶段（S1–S3）避坑要点

- **严禁套用人形头盔分件流**：非人怪物不要机械拆成“头盔/肩甲/胸甲/披风”独立套壳；正确做法是**先锁整只解剖白模 → 肉身整体有机融合重拓扑 → 刚性外挂（角/牙/背甲）独立精雕嵌插**。
- **拓扑与 Multires 顺序严禁颠倒**：绝不在有破洞或 N-gon 的脏网格上加 Multires 或直接导出，先用 `Remesh / Quadriflow / Decimate` 清洗网格并校验流形（Manifold）。
- **自定义非标骨架规划**：若怪物后续需要进 Roblox/Unity 动起来，导出前确认嘴巴、尾巴、翅膀均处于中立微张/舒展态（不要紧闭上下牙或把翅膀叠进身体里），便于后续绑自定义骨架与自动权重计算。

- **未锁剪影先雕鳞片 & 口腔合并烘焙黑斑**：低模剪影未定就拉高面数雕鳞片必导致整体结构软塌；牙齿、舌头、利爪若不按 Bake Groups 独立拆组烘焙，口腔内部必出大片互相投影的黑糊脏斑。
- **Roblox 3D 导入与导出铁律**：单网格严格 **`≤ 20,000` tris** 且必须闭合水密（Watertight，0 破洞/0 零厚度薄皮）；Blender 导出 `.fbx` 时设 `Apply Scalings = FBX Unit Scale`、**关闭 `Add Leaf Bones`**、开启 `Copy + Embed Textures`；若含自定义 IK/挂点骨，Roblox Importer 必须手动勾选 `Keep Zero Influence Bones`（默认关闭会被删骨）。
- **黄金脚本（Blender 怪物网格导入前流形/三角面预算体检 + Roblox FBX 导出）**：
```python
import bpy, bmesh

def audit_and_export_creature_fbx(out_path: str, max_tris: int = 20000):
    for obj in bpy.context.selected_objects:
        if obj.type != "MESH":
            continue
        bm = bmesh.new()
        bm.from_mesh(obj.data)
        tris = sum(len(f.verts) - 2 for f in bm.faces)
        non_manifold = sum(1 for e in bm.edges if not e.is_manifold)
        bm.free()
        assert tris <= max_tris, f"{obj.name} 超过 Roblox 单网格上限: {tris} > {max_tris}"
        assert non_manifold == 0, f"{obj.name} 存在 {non_manifold} 条非流形边/破洞"
    bpy.ops.export_scene.fbx(
        filepath=out_path,
        use_selection=True,
        apply_scale_options="FBX_SCALE_UNITS",
        add_leaf_bones=False,
        bake_anim=False,
        path_mode="COPY",
        embed_textures=True,
    )
```

## 5. 专属实机验收红线（QA & Studio Verification）

1. **四视图 + 标尺同框终验**：输出前、侧、背、45° 俯视四视图，并与 `5.5 studs` 玩家人偶同框对比压迫感与体型比例。
2. **局部特写检查**：必查**头颅/口腔内壁特写**与**足爪落地特写**，确认无透空、无倒置法线、所有着地脚掌平稳共面落于 `Z=0`。
3. **湿干与弱点可读性**：在实机正常光与暗夜光下检查眼球/口腔湿润反光、躯干哑光反差及弱点自发光是否清晰且不过曝。
4. **几何与导出回读核验（工具依赖说明）**：当前主链未内置自动网格质检工具；导出后需借助当前环境可用的离线几何检查能力（如 Blender `--factory-startup` 脚本回读或 GLB 预检）确认 0 破洞、0 反转法线、0 浮件、缩放归 `1.0`。缺乏对应能力时应标为待人工核对/未自动验证。

## 6. 人类开发者教学与实战来源

- **Zhouli Tan (80 Level) — Sculpting a Kaiju-Themed Creature in ZBrush**：https://80.lv/articles/sculpting-a-kaiju-themed-creature-in-zbrush
  - 蒸馏要点：以真实动物解剖为怪兽骨架锚点；剪影定型前严格限制低分辨率（DynaMesh `≤ 100`）。
- **Mike Moore (80 Level) — Creating a Bat-Like Creature in ZBrush & Marmoset Toolbag**：https://80.lv/articles/creating-a-bat-like-creature-in-zbrush-marmoset-toolbag
  - 蒸馏要点：5 步皮鳞细节递进；翼膜环线与腕部 Loop Termination；`46,912 polys` 实战基准；薄翼膜 SSS `15` vs 躯干 `1–2` 遮罩分治；Normal Green `10%–20%` Overlay 轻提立体感。
- **Kamil Tondera (80 Level) — Sculpting and Texturing a Fungal Creature Inspired by The Last of Us**：https://80.lv/articles/sculpting-and-texturing-a-fungal-creature-inspired-by-the-last-of-us
  - 蒸馏要点：程序化曲线管批量生成触须/菌丝；频繁拉远镜头检视剪影对抗细节噪点。
- **FlippedNormals — Creating Creatures for Games: The Complete Masterclass**：https://flippednormals.com/products/creating-creatures-for-games-the-complete-masterclass
  - 蒸馏要点：游戏生物全管线分 Bake Groups（`body/claws/teeth/tongue`）防口腔穿插投影。
- **Carlos Lemos (80 Level) — Tutorial: How Normal Maps Work & Baking Process**：https://80.lv/articles/tutorial-how-normal-maps-work-baking-process
  - 蒸馏要点：MikkT 切线空间标准与倾斜投影 Skew 伪影的支撑环修正法。
- **Roblox Creator Hub — General Modeling Specifications**：https://create.roblox.com/docs/art/modeling/specifications
  - 蒸馏要点：单网格 `≤ 20,000` 三角面硬上限、水密闭合、无 N-gon、非零厚度与单导出单动画轨规范。
- **Roblox Creator Hub — Export Settings & 3D Importer**：https://create.roblox.com/docs/art/modeling/export-requirements 与 https://create.roblox.com/docs/studio/importer
  - 蒸馏要点：Blender FBX `FBX Unit Scale`、关闭 `Add Leaf Bones`、内嵌贴图及 Importer `Keep Zero Influence Bones` 默认剔除陷阱。
