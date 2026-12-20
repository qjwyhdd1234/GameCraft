# 骨骼绑定、蒙皮权重、SkinnedMesh 与 Motor6D/非人骨架（Rigging, Skinning & Non-Humanoid Rigs）

本指南面向游戏角色、生物、机械与可动道具的骨骼绑定与蒙皮全流程，聚焦 Roblox Studio（`SkinnedMesh`、`Bone`、`Motor6D`、`AnimationConstraint`）与 Blender 导出管线。

## 1. 全流程步骤

1. **按用途选定骨架形态（R1 / R15 / R15+ / Custom）**：
   - **R1 单网格蒙皮（`SkinnedMesh`）**：单 `MeshPart` 内部挂 `Bone` 层级，适合自定义生物、怪兽、柔性植被或饰品，不支持标准 R15 商店换装。
   - **R15 / R15+ 玩家化身**：15 个分体 `MeshPart` 一一映射关节（R15+ 可追加最多 37 根可选骨骼，如手指、锁骨、额外脊柱），兼容分层服装（`_InnerCage` / `_OuterCage`）。
   - **非人 / 机械自定义骨架（Custom）**：门、炮塔、载具、四足/多足生物或机甲，不受 R15 命名束缚；刚体机械优先使用 `Motor6D`（无物理模拟）驱动分体部件，柔性生物使用 `SkinnedMesh` + `Bone`。
2. **绑定前拓扑与姿态冻结（Rest / Bind Pose）**：
   - 确认肩、肘、膝、腰等高形变关节两侧各有至少 2 圈连续四边形支撑环线（Supporting Edge Loops），避免在弯折线中心放置 N-gon 或 5 边以上星点（Poles）。
   - 角色统一摆成 **I-Pose、A-Pose 或 T-Pose**，将 `Root` 骨骼置于世界原点 `(0, 0, 0)`，并执行全变换冻结（Blender：`Ctrl+A > Apply All Transforms`，确保缩放 `(1,1,1)`、旋转 `(0,0,0)`）。
3. **区分刚体权重与有机平滑权重**：
   - **硬表面盔甲 / 机械板件 / 机器人**：采用 **Rigid 刚体蒙皮（单一骨骼权重 `1.0`）**，防止金属护甲在弯折时像橡胶一样拉伸。
   - **有机躯干与关节**：采用线性混合蒙皮（LBS），开启 `Auto Normalize` 保证每顶点权重总和恒为 `1.0`；前臂与肩部大角度扭转区域优先加装 Twist 辅助骨以缓解“糖果纸拧紧（Candy-Wrapper）”塌陷。
   - **强制清理 4 骨骼上限**：在 Blender 权重绘制模式下依次执行 `Weights > Limit Total (4)` → `Weights > Normalize All` → `Weights > Clean`，并确认 `Root` 骨骼对任意顶点的权重均为 `0`。
4. **规范化导出（Blender → Roblox Studio 3D Importer）**：
   - Blender 场景设为 `Unit System = None`、`Rotation = Degrees`（Blender 为 Z-up，Roblox 为 Y-up）。
   - **FBX 导出检查表**：勾选 `Selected Objects`，`Path Mode = Copy`（可嵌贴图），`Apply Scalings = FBX Unit Scale`，`Forward = Z Forward`，`Up = Y Up`，**关闭** `Armature > Add Leaf Bones`，动画导出时 `Simplify = 0.0` 且关闭 `NLA Strips` / `All Actions` / `Force Start/End Keyframes`（每个 `.fbx` 仅导出 **1 条**动画轨）。如需规避 FBX `100×` 单位缩放意外，可改用 **glTF 2.0 (`.glb`)**。
   - Studio `Import 3D` 设置：`World Forward = Front`、`World Up = Top`、`Scale Unit = Stud`、`Rig Type = R15` 或 `Custom`（绝不选 `No Rig`）。
5. **运行时驱动与碰撞解耦**：
   - 非 Humanoid 骨架在根 Model 下挂载 `AnimationController` + 子级 `Animator`。
   - 需要用程序化叠加偏移时，写入 `Motor6D.Transform` 或 `Bone.Transform`（切忌每帧改 `Motor6D.C0`/`C1`）。
   - 牢记 **`Bone` 形变仅作用于视觉渲染，不会移动物理碰撞盒**；武器挂点或攻击判定盒必须读取 `Bone.TransformedWorldCFrame` 或绑定独立碰撞体。

## 2. 常青品质与审美标准

- **关节弯折保体积（Volume Preservation）**：肘部、膝盖与肩部在 90°–135° 极端姿态下无塌陷、无自穿插、无尖刺顶点；硬甲板件保持绝对刚性不发生橡胶形变。
- **骨架层级极简且语义清晰**：仅保留驱动形变与挂点所需的骨骼，杜绝导出端多余 Leaf Bones；群集 NPC 或远景生物应控制骨骼总数与每顶点影响数以服务帧率。
- **视觉形变与逻辑碰撞严格解耦**：`SkinnedMesh` 负责丝滑形变，逻辑判定盒（Hitbox/Hurtbox）与物理根部保持稳定、可预测的几何边界。
- **面向多版本化身兼容**：现代 Roblox R15 玩家角色在启用 `AvatarJointUpgrade` 时默认使用 `AnimationConstraint` 替代 `Motor6D`，代码严禁写死假设玩家角色全身都是 `Motor6D`。

## 3. 量化参数与反模式

| 约束 / 规格项 | 量化标准 / 引擎上限 | 适用范围与说明 |
| :--- | :--- | :--- |
| 每顶点最大骨骼影响数 | **≤ 4 根骨骼**（GPU 硬上限） | 英雄角色 ≤4，群集/远景 LOD 建议 ≤2 |
| 每顶点权重总和 | **精确等于 `1.0`** | 偏差会导致缩放/体积漂移 |
| 单 `MeshPart` 三角面预算 | **≤ 20,000 tris**（~65,535 顶点） | 超出会在导入时被自动减面破坏拓扑 |
| R15 玩家化身总面数预算 | **≤ 10,742 tris** | Head 4,000；Torso 1,750；单臂/单腿各 1,248 |
| R15+ 可选扩展骨骼 | **最多 37 根** | 手指、锁骨、额外脊柱等 |
| 单 `MeshPart` 最大尺寸 | **2,048 studs** | 超出会被自动等比缩小 |
| 化身贴图分辨率上限 | **2048 × 2048** | 超出会被引擎自动降采样 |
| `Root` 骨骼变换与权重 | 位置/旋转 `(0,0,0)`，缩放 `(1,1,1)`，权重 **`0`** | 禁止把任何网格顶点绑到 `Root` |
| 单 `.fbx` 动画轨数量 | **1 条** | 多段动作必须拆分为多个 `.fbx` 文件 |
| 关节支撑环线 | 弯折线两侧各 **≥ 2 圈**四边形环线 | 肘、膝、肩、腰防止塌陷 |

**常见反模式**：
- **仅开 `Auto Normalize` 却不限制骨骼数**：5 根以上骨骼权重之和仍为 `1.0`，导入后 GPU 强制截断多余骨骼，播放动画时顶点瞬间拉丝飞出。
- **骨名与网格名完全重名**：Roblox 导入器在 `Bone` 与导出的 `Mesh` 同名时会删除该骨骼。
- **未应用变换或开启 `Add Leaf Bones` 导出**：导致导入模型放大/缩小 100 倍、动作炸裂或充斥无用末端骨。

## 4. 当前阶段（S1–S3）避坑要点

- **S1 — 玩家 R15 关节不再保证是 `Motor6D`**：开启 `AvatarJointUpgrade`（新体验默认开启）后，玩家化身关节为 `AnimationConstraint`，直接调用 `character:FindFirstChildOfClass("Motor6D")` 会返回 `nil`；机械门/炮塔等非化身刚体仍可安全使用 `Motor6D`。
- **S1 — 忽视 4 骨骼 GPU 截断**：导出前务必用 Blender Python 或 Weight Paint 菜单强制执行 `Limit Total = 4` + `Normalize All`。
- **S2 — 每帧修改 `Motor6D.C0`/`C1`**：会绕过引擎在 `RunService.PreSimulation` 之后的并行批处理（且引发 `FastCluster` 重建卡顿）；动态偏移必须写入 `Motor6D.Transform`（注意 `Animator` 会在 `PreAnimation` 与 `PreSimulation` 之间覆盖 `Transform`，程序化叠加应在 `RunService.Stepped` / `PreSimulation` 时序处理）。
- **S2 — 用 `SkinnedMesh` 自身做近战/受击碰撞**：`Bone.Transform` 不会更新物理碰撞体，必须显式读取 `Bone.TransformedWorldCFrame` 同步判定盒或武器挂点。
- **S3 — 零权重骨骼被优化剔除**：专门用于挂点（如 `WeaponSocket`）的骨骼若权重为 0 可能被导入器优化掉，建议确认导入后骨骼树完整或改用 `Attachment` / `RigidConstraint`。

**黄金代码片段（Luau — 实时同步蒙皮骨骼挂点与碰撞盒）**：
```luau
-- SkinnedMesh 的 Bone 形变不更新物理碰撞，必须通过 TransformedWorldCFrame 读取实时世界坐标
local RunService = game:GetService("RunService")

local function bindHitboxToBone(meshPart: MeshPart, boneName: string, hitbox: BasePart): RBXScriptConnection?
	local bone = meshPart:FindFirstChild(boneName, true)
	if not (bone and bone:IsA("Bone")) then
		return nil
	end
	return RunService.Heartbeat:Connect(function()
		hitbox.CFrame = bone.TransformedWorldCFrame
	end)
end
```

**黄金脚本片段（Blender Python — 导出前一键清洗 4 骨骼上限与归一化）**：
```python
import bpy

def sanitize_rig_weights_for_roblox(mesh_obj, root_bone_name="Root", max_influences=4):
    bpy.ops.object.mode_set(mode="OBJECT")
    bpy.ops.object.select_all(action="DESELECT")
    mesh_obj.select_set(True)
    bpy.context.view_layer.objects.active = mesh_obj
    # 1) 清空 Root 顶点组权重
    root_vg = mesh_obj.vertex_groups.get(root_bone_name)
    if root_vg:
        all_verts = [v.index for v in mesh_obj.data.vertices]
        root_vg.remove(all_verts)
    # 2) 限制每顶点 <= 4 根骨骼并归一化到 1.0
    bpy.ops.object.mode_set(mode="WEIGHT_PAINT")
    bpy.ops.object.vertex_group_limit_total(group_select_mode="ALL", limit=max_influences)
    bpy.ops.object.vertex_group_normalize_all(group_select_mode="ALL", lock_active=False)
    bpy.ops.object.vertex_group_clean(group_select_mode="ALL", limit=0.001)
    bpy.ops.object.mode_set(mode="OBJECT")
```

## 5. 专属实机验收红线

1. **导入后骨架完整无缩爆**：Studio 实机中模型尺寸与基准人物（~5–6 studs 高）比例正确，无 100× 缩放异常，无多余 `*_end` 末端叶骨，且 `MeshPart.HasSkinnedMesh` 符合预期。
2. **极端姿态无拉丝/橡胶甲**：在 Animation Editor 或实机中测试肩/肘/膝/腰极限动作，硬甲板件无弯曲变形，有机关节无顶点尖刺（说明无 >4 骨骼截断）。
3. **碰撞与视觉同步**：移动或挥砍时，通过 `TransformedWorldCFrame` 同步的武器或判定盒与蒙皮手部严格贴合，无漂移脱节。
4. **R15 化身与非人骨架双兼容**：玩家角色在启用 `AvatarJointUpgrade` 时脚本无 `nil` 报错；非人生物通过 `AnimationController` + `Animator` 正常播放动画。

## 6. 人类开发者教学与实战来源

- https://create.roblox.com/docs/art/modeling/rigging — Roblox 官方 `R1`/`R15` 骨架、`Bone` 视觉形变与碰撞解耦说明
- https://create.roblox.com/docs/art/modeling/specifications — Roblox 官方硬指标（20,000 tris、每顶点 ≤4 骨骼、`Root` 零权重、单 FBX 单动画轨）
- https://create.roblox.com/docs/avatar/character-bodies/specifications — Roblox 官方 R15 化身面数预算（10,742 tris）、2048×2048 贴图上限与姿态规范
- https://create.roblox.com/docs/art/blender — Roblox 官方 Blender 单位映射、Z-up 转 Y-up、FBX 缩放与 glTF 2.0 替代方案
- https://create.roblox.com/docs/avatar/character-bodies/export — Roblox 官方 Blender FBX 导出检查表（`Path Mode=Copy`、关闭 `Add Leaf Bones`、`Simplify=0.0`）
- https://create.roblox.com/docs/reference/engine/classes/Bone — Roblox `Bone.Transform`、`TransformedCFrame`、`TransformedWorldCFrame` 官方 API
- https://create.roblox.com/docs/reference/engine/classes/Motor6D — Roblox `Motor6D.Transform` 延迟批处理与 `AvatarJointUpgrade` / `AnimationConstraint` 替代说明
- https://create.roblox.com/docs/onboarding/artists — Roblox 艺术家入门规范（R15+ 37 根可选骨骼、65,535 顶点、2,048 studs 尺寸上限）
- https://create.roblox.com/docs/art/modeling/skin-a-humanoid-model — Roblox 官方 Blender `Auto Normalize` 权重绘制流程
- https://game-ace.com/blog/game-character-skinning/ — 游戏角色蒙皮技术对比（Rigid 1.0、LBS、DQS、PSD 及 4 骨骼/2 骨骼 LOD 策略）
- https://nilo.io/articles/export-skinned-mesh-roblox-studio — Blender 到 Roblox 蒙皮网格实战避坑（`Limit Total=4`、`Normalize All`、骨名/网格名冲突）
- https://thundercloud-studio.com/article/topology-for-low-poly-game-characters/ — 低模游戏角色肘/膝/肩部形变环线拓扑指南
- http://wiki.polycount.com/wiki/Topology — Polycount 行业标准高形变关节拓扑百科
