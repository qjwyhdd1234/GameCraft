# Skill: 关卡性能优化、流式加载与碰撞导航（Optimization, Streaming & Collision）

> **适用场景**：大地图/开放区域、多房间室内场景、Roblox `StreamingEnabled` 与碰撞性能批量治理、UE5 World Partition/HLOD 分层规划、Unity 遮挡剔除与 NavMesh/PathfindingService 导航安全校验。

## 1. 全流程步骤（Full Workflow）

1. **开启并校准流式分区（Streaming）**：在 Roblox Studio 开启 `Workspace.StreamingEnabled`，按推荐基线设置 `StreamingMinRadius=64`、`StreamingTargetRadius=1024`、`StreamOutBehavior=Opportunistic`、`ModelStreamingBehavior=Improved`、`StreamingIntegrityMode=PauseOutsideLoadedArea`；在 UE5 使用 World Partition 搭配 HLOD Layer（Instancing / Merged / Simplified / Approximated）与预热 CVars。
2. **批量治理碰撞与查询开关（Collision Proxy 分离）**：对所有装饰性/远景/非交互 `BasePart` 强制设 `CanCollide=false`、`CanTouch=false`、`CanQuery=false`；大型复杂 `MeshPart` 改为 `CollisionFidelity=Box/Hull` 或关闭自身碰撞并铺设不可见简化碰撞盒（Invisible Proxy）。
3. **最大化实例化（Instancing）与 Draw Call 瘦身**：复用单一资产 ID（禁止整张场景一次性导入导致重复网格产生不同 `MeshId`）；保持相同 `MeshContent` + `SurfaceAppearance`/`TextureContent`/`Material` 以合并 Draw Call；关闭小物体与移动物体的 `CastShadow`。
4. **配置遮挡剔除与 LOD/SLIM**：室内采用实心墙分隔房间与走廊以发挥引擎遮挡剔除（Occlusion Culling）收益（避免动态物体充当遮挡体）；远景 Model 启用 `Model.LevelOfDetail=SLIM` 与 `Workspace.EnableSLIMAvatars`，静态 NPC 改用 `AnimationController` 替代完整 `Humanoid`。
5. **校核导航网格（NavMesh）与出生点安全**：对齐 `PathfindingService` 的 `AgentRadius/AgentHeight/WaypointSpacing` 与关卡走廊、门洞净宽；确保所有 `SpawnLocation` 周边位于最小流式半径内且无悬空/穿模碰撞，并在传送前预流式加载目标区域（`RequestStreamAroundAsync`）。

## 2. 常青品质与审美标准（S4/S5-Ready）

- **低端机无闪退、高端机高保真**：通过 `Opportunistic` 回收与 SLIM/HLOD 代理，保证远景轮廓完整且低内存移动设备不因 OOM 闪退。
- **视觉与物理彻底解耦**：玩家看到的雕刻细节网格不承担复杂物理计算；所有可走面、台阶与护栏均由干净、规则、无卡脚缝隙的简化代理体承载。
- **零穿模、零鬼影弹窗（Pop-in）**：跨区域传送/重生时利用 `PredictiveStreamingMode=Enabled` 或 `RequestStreamAroundAsync` 提前拉取目标地块，配合 UE5 HLOD 预热帧杜绝地面突然消失或玩家坠入虚空。
- **性能预算可观测**：所有优化均能通过引擎分析器（Roblox `Shift+F2` Render Stats / `Shift+Ctrl+F3` Streaming Debug / MicroProfiler）量化前后差异，严禁盲目“猜瓶颈”。

## 3. 量化参数与反模式（Quantitative Specs & Anti-Patterns）

| 指标/配置项 | Roblox 推荐值（Studs / 属性） | 米制换算 / UE5 & Unity 参考 | 优化作用与约束 |
| :--- | :--- | :--- | :--- |
| `StreamingMinRadius` | `64 studs`（默认推荐） | `17.92 m` | 核心永不卸载缓冲圈；勿盲目调大 |
| `StreamingTargetRadius` | `1024 studs`（默认推荐） | `286.72 m` | 须明显大于 `MinRadius` 形成缓冲带 |
| `StreamOutBehavior` | `Opportunistic` | — | 无内存压力时也回收远景，防 OOM |
| `ModelStreamingBehavior` | `Improved` | — | 非原子模型仅在含 `BasePart` 进入时加载 |
| `StreamingIntegrityMode` | `PauseOutsideLoadedArea` | — | 防止玩家跑入未加载地块跌落虚空 |
| `PredictiveStreamingMode` | `Enabled` | — | 自动预拉取重生点与 CFrame 返回区 |
| `CollisionFidelity` | 小件/装饰用 `Box`，中型用 `Hull` | 大型复杂体自建不可见 Box 代理 | `PreciseConvexDecomposition` 内存/耗时最高 |
| 碰撞/查询/触摸三件套 | 装饰件全 `false` | — | **须先 `CanCollide=false`，`CanQuery` 才生效** |
| 贴图分辨率上限 | 大表面 `≤ 512×512`，小件 `< 256×256` | `1024×1024` 显存 = `512×512` 的 `4×` | 用 `SurfaceAppearance.Color` 染色复用单贴图 |
| UE5 HLOD 预热帧 | — | `wp.Runtime.HLOD.WarmupNumFrames=5` | 延迟源单元格卸载，确保 HLOD 就绪 |
| 物理步进模式 | `Adaptive`（`60/120/240 Hz`） | 避免全局强制固定 `240 Hz` | 降低静态/简单装配体每帧物理开销 |
| 导航代理参数 | `Radius=2`, `Height=5`, `Step=4` | `0.56 m` / `1.40 m` / `1.12 m` | 门洞/走廊净宽须 `≥ 2.5 × AgentRadius` |

**反模式（Anti-Patterns）**：
- **整张地图一次性导入（Whole-Map Import）**：导入器不去重，100 块相同地板生成 100 个不同 `MeshId`，彻底破坏 GPU Instancing。
- **滥用 `ModelStreamingMode.Persistent`**：把大区域标为 `Persistent` 绕过流式加载，直接拖垮首进时间与移动端内存。
- **给每个玩家挂过多 `ReplicationFocus`**：官方文档警示，单名玩家挂 `9` 个额外移动焦点 ≈ `10` 名玩家的服务器流式开销。
- **高频服务端 `TweenService` 与静态 `Humanoid`**：前者每帧全员同步造成抖动与带宽浪费；后者产生高额 `stepHumanoid` 与 `updateInvalidatedFastClusters`（`> 4 ms` 即预警）。
- **在动态物体上依赖遮挡剔除**：Unity 明确指出动态物体可被遮挡，但**不能作为遮挡体（Occluder）**。

## 4. 当前阶段（S1–S3）避坑要点

- **S1 批量审计脚本先行**：搭建完白盒与首批资产后，立即运行 Luau 脚本扫描：(1) 同名不同 `MeshId` 的重复网格；(2) `CollisionFidelity == PreciseConvexDecomposition` 清单；(3) 无交互且仍开启 `CanTouch/CanQuery/CastShadow` 的装饰件。
- **S2 客户端脚本兼容流式加载**：开启 `StreamingEnabled` 后，客户端严禁对 `Workspace` 子节点直接用 `.` 索引，统一改为 `WaitForChild(name, timeout)` 或将常驻逻辑放至服务端；`ReplicatedStorage` 仅保留首进必需模块。
- **S3 传送与出生点预热**：凡含 `CFrame` 远距离传送或大厅跳关卡逻辑，服务端必须先调用 `player:RequestStreamAroundAsync(targetPos)`；物理静态物体全部 `Anchored = true`。

**黄金 Luau 实操片段（批量清理纯装饰件碰撞/射线/阴影开销 + 审计 `PreciseConvexDecomposition`）**：
```lua
-- 对纯装饰文件夹（如 Foliage/Decor）一键关闭 CanCollide/CanTouch/CanQuery/CastShadow
local function optimizeDecorFolder(folder: Instance)
    local fixed, preciseCount = 0, 0
    for _, inst in ipairs(folder:GetDescendants()) do
        if inst:IsA("BasePart") then
            inst.CanCollide = false
            inst.CanTouch = false
            inst.CanQuery = false
            inst.CastShadow = false
            fixed += 1
            if inst:IsA("MeshPart") and inst.CollisionFidelity == Enum.CollisionFidelity.PreciseConvexDecomposition then
                preciseCount += 1
            end
        end
    end
    print(string.format("[LevelOpt] Optimized %d decor parts | PreciseConvex offenders=%d", fixed, preciseCount))
end
```

## 5. 专属实机验收红线（QA & Studio Verification）

- [ ] **Streaming 属性达标**：`StreamingEnabled=true`、`StreamingMinRadius=64`、`StreamingTargetRadius > MinRadius`、`StreamOutBehavior=Opportunistic`，无大面积滥用 `Persistent`。
- [ ] **碰撞与查询清洁**：全场景无多余 `PreciseConvexDecomposition`；所有纯装饰/特效件均已设 `Anchored=true`、`CanCollide=false`、`CanTouch=false`、`CanQuery=false`、`CastShadow=false`。
- [ ] **Instancing 与贴图合规**：重复场景件共享同一 `MeshId`；无非必要的 `1024×1024+` 小道具贴图；无未清理的导入动画 rig 冗余数据。
- [ ] **分析器红线（MicroProfiler）**：`updateInvalidatedFastClusters` 无持续 `> 4 ms` 尖峰；`Shift+F2` Render Stats 中 Draw Calls 在目标视角可控；`Shift+Ctrl+F3` → `Shift+1`（第 4 面板）验证流式加载圈正常回收。
- [ ] **导航与出生安全**：主要路径与门洞宽度满足 `≥ 5 studs`（`≥ 2.5 × AgentRadius`），出生点与传送落点无跌落虚空或卡墙。

## 6. 人类开发者教学与实战来源

- **Roblox Creator Hub** — *Instance streaming*：https://create.roblox.com/docs/workspace/streaming
  - 蒸馏要点：官方推荐 `StreamingMinRadius=64`、`StreamingTargetRadius=1024`、`StreamOutBehavior=Opportunistic`、`ModelStreamingBehavior=Improved`、`StreamingIntegrityMode=PauseOutsideLoadedArea`、`PredictiveStreamingMode=Enabled`；警示 `9` 个额外焦点≈`10` 玩家开销；提供 `Shift+Ctrl+F3` 第 4 面板调试路径。
- **Roblox Creator Hub** — *Improve performance*：https://create.roblox.com/docs/performance-optimization/improve
  - 蒸馏要点：明确 Instancing 合并条件、重复导入导致 `MeshId` 分裂脚本审计法、`CollisionFidelity` 内存层级（Box < Hull < Default < Precise）、贴图分辨率与 4× 显存关系、`Adaptive` 物理步进、`AnimationController` 替代静态 `Humanoid` 及 `updateInvalidatedFastClusters`（`> 4 ms`）告警。
- **Roblox Creator Hub** — *BasePart.CanQuery* & *Collisions* & *BasePart.CanTouch*：https://create.roblox.com/docs/reference/engine/classes/BasePart/CanQuery 、https://create.roblox.com/docs/workspace/collisions 、https://create.roblox.com/docs/reference/engine/classes/BasePart/CanTouch
  - 蒸馏要点：核验 `CanCollide` 必须为 `false` 时 `CanQuery` 才生效；`CanTouch=false` 关闭 `Touched/TouchEnded` 计算；碰撞组与 `NoCollisionConstraint` 隔离及 Debounce 防抖。
- **Epic Games（Unreal Engine 5 Docs）** — *World Partition - Hierarchical Level of Detail in Unreal Engine*：https://dev.epicgames.com/documentation/unreal-engine/world-partition-hierarchical-level-of-detail-in-unreal-engine
  - 蒸馏要点：HLOD Layer 六大类型（Instancing/Merged/Simplified/Approximated 等）、最小尺寸/面积/体积过滤，以及 `wp.Runtime.HLOD.WarmupEnabled=1`、`WarmupNumFrames=5` 等平滑卸载预热 CVar。
- **Unity 6 User Manual** — *Occlusion culling*：https://docs.unity3d.com/6000.1/Documentation/Manual/OcclusionCulling.html
  - 蒸馏要点：区分视锥剔除与遮挡剔除；明确 CPU 查询开销与 GPU Overdraw 收益权衡（最适合 GPU 受限、实心墙分隔的小型房间/走廊场景），以及动态物体不可充当遮挡体。
- **Roblox Creator Hub** — *PathfindingService*：https://create.roblox.com/docs/reference/engine/classes/PathfindingService
  - 蒸馏要点：默认导航代理参数 `AgentRadius=2`、`AgentHeight=5`、`AgentCanJump=true`、`AgentCanClimb=false`、`WaypointSpacing=4`、`Costs` 材质/区域权重及 `OnPathBlocked` 重算机制。
