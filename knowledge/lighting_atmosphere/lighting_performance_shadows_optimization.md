# 专项 Skill：光影性能预算、阴影剔除与多端降级（Lighting Performance, Shadows & Multi-Tier Scaling）

> **适用场景**：大场景/多光源下的 GPU 帧耗时压榨、动态阴影与级联（CSM/VSM）裁剪、点光源重叠消峰、Roblox/UE5/Unity 移动端与低端机平滑降级，以及光影专项性能剖析。目标是让 AI 在布光阶段就守住硬预算，不把帧率炸到不可玩。

## 1. 全流程步骤

1. **先锁定渲染路径与平台光影分级策略**：
   - **Roblox**：使用新版 `Lighting.LightingStyle`（`Realistic` / `Soft`，旧 `Technology` 枚举已逐步废弃）；若画质氛围优先于远景视距则设 `PrioritizeLightingQuality = true`，否则设为 `false` 优先保视距；默认接受低端手机会自动从 `Realistic` 回退至 `Soft`。
   - **Unity URP**：按目标端选定 **Forward**（移动端省开销，但受单物体/单相机灯数硬上限）或 **Forward+**（Tile-based 解除单物体灯数上限，且忽略 URP Asset 中 `Per Object Limit` 等旧项）。
   - **UE5**：先定死帧预算——`1080p` 内部分辨率 + TSR 下，Lumen GI + 反射 + 体积雾总耗时在 30 fps 档不超 **`8 ms`**，60 fps 档不超 **`4 ms`**；硬件光追超预算时切至 Software Ray Tracing（Global Distance Field）。
2. **实施严格的阴影投射剔除与光源重叠治理**：
   - **关掉非必要 `CastShadow`**：所有细碎装饰道具、草叶、密集灌木与远景填充件一律关闭动态阴影投射；草地改用屏幕空间**接触阴影（Contact Shadows）**（如 *Fortnite* 第 4 章实装方案），避免爆炸级阴影光栅化开销。
   - **压缩点光源（PointLight）与重叠半径**：
     - Roblox 中优先用 `SpotLight`/`SurfaceLight` 替代全向 `PointLight`，相邻多根蜡烛/灯笼合并为 **1 盏**共享光源，避免每根小灯单独开阴影。
     - Unity URP 中牢记 **1 盏带阴影 PointLight = 6 张阴影贴图（Cubemap）**，而 1 盏 SpotLight 仅占 **1 张**！务必按公式算清 Additional Light Shadow Atlas 容量。
     - UE5 Static/Stationary 管线中，单纹素最多允许 **`4` 盏重叠 Stationary 光源**；超限灯光会自动降级为昂贵的 `Movable`（在 *Stationary Light Overlap* 视图中标红叉）。
   - **UE5 VSM（Virtual Shadow Maps）提速**：开启 `r.Shadow.Virtual.OnePassProjection 1`（*Fortnite* 实测局域光耗时从 `1.56 ms` 降至 `1.08 ms`）与 `r.Shadow.Virtual.DistantLightMode 1`（远距灯限每帧更新 `1` 盏）。
3. **调优级联阴影（CSM）、阴影图集与静态缓存**：
   - **Unity URP**：收紧 Main Light `Max Distance`（距离越大每米像素越糊），按平台选 `Cascades`（移动端常用 `None` 或 `2`，PC/主机用 `4`），避免 Shadow Atlas 分辨率被几盏点光撑爆。
   - **UE5 Lumen / VSM**：确保静止建筑保持 `Static`（移动静态物体会令 Global Distance Field 静态缓存失效，可用 `r.GlobalDistanceField.Debug.LogModifiedPrimitives` 抓元凶）；用 `r.Shadow.Virtual.NonNanite.NumPageAreaDiagSlots -1` 排查占页过多的非 Nanite 阴影大户。
4. **配置多档位设备降级与亮度对齐**：
   - **UE5 设备分级**：`Epic`（30 fps）→ `High`（`sg.GlobalIlluminationQuality=2, sg.ReflectionQuality=2`，60 fps）→ `Medium`（`=1`，切 Irradiance Field Gather `r.Lumen.FinalGatherMethod 0` + SSR）→ `Low`（关 Lumen 退回无阴影天光，配 `r.SkylightIntensityMultiplier=0.8` 保持画面整体亮度一致）；植被设 `r.Lumen.Reflections.MaxRoughnessToTraceForFoliage 0` 跳过无效反射射线。
   - **Roblox 多端兼容**：在 `Realistic` 与 `Soft` 两档下都必须保证核心道路、门洞与角色轮廓可读，不可把所有照明唯一押宝在高端局部动态阴影上。
5. **先确定性剖析（Profile），再动手砍效果**：
   - UE5 测光影耗时前必须关闭 VSync（`-novsync`）、帧率平滑（`bSmoothFrameRate=false`）与异步计算（`r.Lumen.AsyncCompute 0`）才能准确归因；用 `stat unit`、`stat gpu`、`ProfileGPU`、Unreal Insights 或 RenderDoc / AMD RGP 定位瓶颈（RGP 测时设 `r.ShowMaterialDrawEvents 0`）。

## 2. 常青品质与审美标准

- **低画质降级不换“气氛”**：多档位降级应尽量保持整体明度与冷暖基调一致（如无遮蔽天光乘 `0.8` 补偿），而不是切到低画质瞬间全图惨白或全黑。
- **阴影算力只花在玩法锚点上**：把宝贵的阴影贴图纹素留给角色、主建筑与英雄光源，碎草与装饰小件交给接触阴影或 AO 烘托。

## 3. 量化参数与反模式

| 引擎 / 性能指标 | 人类实测上限 / 预算 / 关键指令 | 说明 |
| :--- | :--- | :--- |
| Unity URP Forward 单物体光数上限 | 最多 **`9`** 盏（`1` 主光 + `8` 附加光） | 超限光源直接静默丢失或切换顶点光照 |
| Unity URP Forward 单相机附加光上限 | PC/主机 **`256`** · 移动端 **`32`** · OpenGL ES 3.0 及以下 **`16`** | 超出请切 Forward+ 或合并烘焙 |
| Unity URP 每盏阴影光占图集数 | 方向光 `1/级联`（`0/2/4`）· 聚光 `1` · 点光 **`6`**（立方体贴图） | `1024×1024` 图集最多装 `4` 张 `512²` 或 `16` 张 `256²`（4 聚光 + 1 点光 = `10` 张，至少需 `1024²`） |
| UE5 Stationary 重叠光源上限 | 单纹素最多 **`4`** 盏 | 第 5 盏自动降级为高开销 `Movable` |
| UE5 Lumen 帧预算（1080p + TSR） | 30 fps 档 **`≤ 8 ms`**（Epic）· 60 fps 档 **`≤ 4 ms`**（High） | 含 Lumen GI、反射与体积雾总开销 |
| UE5 硬件光追场景实例上限（主机） | 剔除后 **`< 100,000`** 实例（`r.RayTracing.Culling=3`, `Radius=15000`, `Angle=0.5`） | 超标将拖垮 BVH 重建与光追遍历 |
| UE5 Lumen 反射粗糙度阈值 | 默认 **`0.4`**（低于此值发专用射线）；植被设 `MaxRoughnessToTraceForFoliage 0` | 弱主机可设 `r.Lumen.Reflections.Allow=0` 省约 `1 ms` |
| UE5 AMD GPUOpen 实测提速项 | `r.Lumen.ScreenProbeGather.StochasticInterpolation 1`（提速 **`~30%`**）；`SpatialFilterNumPasses` `3→1–2`；`SMRT.SamplesPerRayLocal < 8`；`r.TSR.History.ScreenPercentage=100`（4K 省 **`~1.2 ms`**） | 在画质几乎无损前提下显著压低 GPU 耗时 |
| Roblox 室内防漏光与体素网格 | 光照体素 `4×4×4` studs；MeshPart 外墙背后需实心 `Part` 遮挡（官方示例 `2.5` studs，严格防漏见室内篇 `≥ 6` studs） | 兼顾性能与防漏光 |

**反模式（Anti-Patterns）**：
- 给每根蜡烛、路灯、装饰水晶各塞一盏 `Shadows = true` 的 `PointLight`（移动端帧率雪崩）。
- 对满地草丛、树叶、小碎石或非 Nanite 高模保留 `CastShadow = true`。
- UE5 硬件光追下让巨型天空盒、密集草片或拼装碎件保持 `Visible In Ray Tracing = true`。
- 开启 `r.Lumen.AsyncCompute 1` 时看 `stat gpu` 误判光影耗时（异步队列重叠会扭曲单 Pass 读数）。

## 4. 当前阶段（S1–S3）避坑要点

- **AI 批量铺灯不收半径**：程序化批量生成路灯/火把时，AI 常把 `Range` 统一设成 `60` 且全开阴影，导致一条街重叠 10+ 盏阴影灯直接把手机端卡成 PPT。批量生成脚本必须强制限制 `Range` 贴合间距，且按“主节点开阴影、其余关阴影或合灯”分级。
- **Roblox 旧枚举与画质回退漏检**：AI 常写废弃的 `Lighting.Technology = Enum.Technology.Compatibility`（已移除）或只看 Studio 最高画质；必须使用 `LightingStyle` 并在 Studio 切低画质/移动端模拟复检。
- **Unity URP 点光撑爆图集**：未算 `1 PointLight = 6 Shadow Maps` 导致运行期阴影分辨率被引擎静默压到糊成马赛克甚至丢阴影。
- **黄金脚本（Roblox 场景装饰件阴影剔除 + 局域阴影灯预算审计）**：
```lua
local CollectionService = game:GetService("CollectionService")

-- 1) 批量关闭草丛/碎石/纯装饰微件的动态阴影投射
for _, deco in CollectionService:GetTagged("SmallDecor") do
	for _, d in deco:GetDescendants() do
		if d:IsA("BasePart") then
			d.CastShadow = false
		end
	end
end

-- 2) 审计全图带阴影 PointLight 数量与超标 Range
local shadowPointLights = 0
for _, d in workspace:GetDescendants() do
	if d:IsA("PointLight") and d.Shadows then
		shadowPointLights += 1
		if d.Range > 32 then
			warn(("[LightAudit] PointLight %s Range=%.1f 过大，建议收窄或合灯"):format(d:GetFullName(), d.Range))
		end
	end
end
print("[LightAudit] Shadow PointLights =", shadowPointLights)
```

## 5. 专属实机验收红线

1. **装饰与草叶零冗余阴影**：审计全场景树叶、草丛、小道具清单，确认纯装饰微件 `CastShadow == false`（或切接触阴影），无非必要动态阴影源。
2. **阴影光源重叠清零**：UE5 在 *Stationary Light Overlap* 视图 **0 红叉**；Roblox/Unity 单屏幕可见 `Shadows = true` 局域点光严控在平台预算内，相邻小灯已合并。
3. **帧耗时与 Draw Call 实测达标**：实机 Profile 确认光影+阴影+后处理总 GPU 耗时落在目标帧率预算内（如 60 fps 档 Lumen `≤ 4 ms`），且无静态缓存频繁失效。
4. **多档画质平滑降级**：在最高档与最低档（Roblox `Realistic` vs `Soft`；UE5 `Epic` vs `Low`）分别截屏对照，确认无画面过暗/死白崩坏与导航失明。

## 6. 人类开发者教学与实战来源

- **Roblox Creator Hub — *Global lighting*, *Lighting*, *Onboarding for artists* & *Enhance indoor environments***：https://create.roblox.com/docs/environment/lighting 、https://create.roblox.com/docs/reference/engine/classes/Lighting 、https://create.roblox.com/docs/onboarding/artists 、https://create.roblox.com/docs/tutorials/use-case-tutorials/lighting/enhance-indoor-environments
  - 蒸馏要点：规范 `LightingStyle`（`Realistic`/`Soft`）取代旧 `Technology`、`PrioritizeLightingQuality` 权衡、移动端自动回退、合灯与聚光优先原则。
- **Unity Manual — *Forward and Forward+ rendering paths in URP*, *Light limits in URP* & *Shadows in URP***：https://docs.unity3d.com/6000.2/Documentation/Manual/urp/rendering/forward-rendering-paths.html 、https://docs.unity3d.com/6000.2/Documentation/Manual/urp/lighting/light-limits-in-urp.html 、https://docs.unity3d.com/Packages/com.unity.render-pipelines.universal@11.0/manual/urp-shadows.html
  - 蒸馏要点：明确 Forward 9 光/物体与 256/32/16 相机上限、Forward+ 差异，以及 Spot=1 / Point=6 阴影图集精确换算。
- **Epic Games (UE5 Docs) — *Lumen Performance Guide for Unreal Engine***：https://dev.epicgames.com/documentation/unreal-engine/lumen-performance-guide-for-unreal-engine?lang=en-US
  - 蒸馏要点：确立 `8 ms`（30 fps）/`4 ms`（60 fps）预算、`< 100,000` 光追实例上限、四档画质回退与 `r.SkylightIntensityMultiplier=0.8` 亮度对齐。
- **AMD GPUOpen — *Unreal Engine Performance Guide***：https://gpuopen.com/learn/unreal-engine-performance-guide/
  - 蒸馏要点：总结 Stationary 4 重叠红线、Lumen `StochasticInterpolation` 提速 ~30%、TSR 省 1.2 ms 及 RGP/ProfileGPU 确定性测时规范。
- **Epic Games Tech Blog — *Virtual Shadow Maps in Fortnite Battle Royale Chapter 4***：https://www.unrealengine.com/tech-blog/virtual-shadow-maps-in-fortnite-battle-royale-chapter-4
  - 蒸馏要点：分享草地改用接触阴影、`OnePassProjection`（`1.56 ms → 1.08 ms`）、`DistantLightMode` 与非 Nanite 阴影大户诊断指令。
