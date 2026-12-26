# GameCraft · 角色与生物建模工具协议与门禁总纲（精简总控）

> 本文件只保留 GameCraft 角色/怪物建模的**跨品类工具协议、分件锁母版流程、Blender 5.2+ 无头铁律与质检门禁**；具体品类全流程工艺与参数已下沉至按需精准挂载的 `knowledge/modeling/*.md` 专项 Skill（人形服饰、非人怪物、人脸毛发、武器装备、非 PBR 风格专线等），避免重复冗余。

## 1. Stage 0 视觉锚定与双子线边界
- **多角度效果图先行**：无图或显式要求出图时先走 Stage 0 调 `generate_concept_art` 生成（或 `expand_angles` 扩出）4 视角一致三视图，用户拍板后再开雕。
- **体型比例完全由效果图实测决定**：严禁套死固定身高倍率或头身比；预览里的 `5.5 studs` 玩家人偶仅作同框视觉尺标。
- **按“身体形态”分双子线（不按敌我阵营）**：
  - **人形与服饰**：走 `model_part_sculpt` 分部件逐件精雕锁母版 + Cloth Sim 软装（详见自动挂载的 `modeling/humanoid_characters_outfits.md` / `modeling/faces_hair_eyes.md`）。
  - **非人怪物与生物体**：走整只解剖白模重心锁定 + 肉身有机融合 + 刚性角牙外挂嵌插（详见自动挂载的 `modeling/creatures_monsters.md`）。

## 2. `model_part_sculpt` 分件精雕与母版锁定闭环
1. **初始化与动态拆细（宁拆勿糊）**：复杂角色先调 `model_part_sculpt(op="init_plan", asset_kind="character")` 建有序分件清单；若某组部件合做导致品质下降，立即调 `split_part` 拆细单做，严禁单脚本凑圆球/圆柱积木。
2. **母版锁定与接缝传递**：Part 1 核心锚件经用户拍板后调 `model_part_sculpt(op="lock_part")` 冻结为不可篡改母版并记录 `seamAnchors`；后续部件只读参照接缝坐标，严禁篡改已锁定件。
3. **并排对比与批判**：每件必调 `model_part_sculpt(op="compare_sheet", ref_crop_box=...)` 输出「左效果图放大｜右单件多视角」，主动挑出 **≥ 3 处微观差距**，经 `ask_user` 确认后再锁定推进。

## 3. AI 坯体清洗、Blender 5.2+ 无头铁律与导出轴向
- **AI-Mesh Finisher 清洗流**：2D 转 3D 坯体一律当作脏坯回 Blender 清洗——校准 `~0.95` 缩放偏差、对齐正前向、**清除遮洞用的 `doubleSided`**、**重置无贴图的 `metallicFactor=1.0`**、显式封口并减面归底（`Z0=0`）后重烘 PBR；跨部件 UV 保持统一 **Texel Density**（像素密度一致，避免主体与配饰一糊一锐），硬表面倒角优先配合 **Weighted Normal** 消除着色黑边。
- **Blender 5.2+ Headless 避坑**：统一 `--factory-startup --python-exit-code 1` 单进程串行执行；`Auto Smooth` 已移除（改用 `shade_smooth()` + `Smooth by Angle`）；渲染引擎为 `BLENDER_EEVEE`；合成器用 `scene.compositing_node_group`；操作符上下文用 `bpy.context.temp_override(...)`；改变换后必调 `bpy.context.view_layer.update()`；严禁 headless 调交互雕刻笔刷。
- **跨引擎导出轴向**：Roblox `1u = 1 stud`、`-Z` 朝前、OpenGL `+Y` 法线；Unity / Godot `1u = 1m`、OpenGL `+Y`；Unreal `1cm`、DirectX `-Y`；导出前必做 `Apply All Transforms` 且原点归底面中心。

## 4. 导出回读硬门禁与停滞止损
- **导出必回读**：导出 `.glb/.fbx` 后需使用当前环境可用的离线几何检查能力（如 Blender `--factory-startup` 脚本回读或 GLB 预检；当前主链未内置自动网格质检工具）核验拓扑、法线、叠面、浮件与缩放归 `1.0`。缺乏对应自动检查能力时标为待人工核对/未自动验证。
- **停滞止损**：若连续 2 轮评分涨幅 `< 1.0` 或同一结构缺陷反复出现，立即停止参数微调，切换架构级重构（如分件拆细、换建模栈或拆独立 PBR 贴图套）。
- **实机光照终验**：离线棚拍仅作中间参考，进入目标引擎真实日照/夜景实机核验无贴图丢失、无缩放错位与碰撞穿帮才算完成。
