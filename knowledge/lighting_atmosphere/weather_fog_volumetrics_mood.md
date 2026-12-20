# 专项 Skill：天气系统、雾效、体积光与情绪氛围（Weather, Fog, Volumetrics & Mood）

> **适用场景**：远景空气透视雾效、体积光/丁达尔光柱、雨雪/风暴/沙尘动态天气过渡、物理湿润材质（积水与变暗变滑）以及水下吸收/焦散氛围。目标是将物理大气与材质湿润公式转化为 AI 可量化配置且不拖垮帧率的执行规范。

## 1. 全流程步骤

1. **先立远景高度雾 / 大气层，拉开前中远三景明度**：
   - **UE5**：放置 `Exponential Height Fog`，依次设定 `Fog Density`、`Fog Height Falloff`（值越小垂直过渡越柔和）、`Start Distance`（保前景清晰，且经 Z-Buffer 剔除最高可省 **`50%`** 全屏雾 GPU 开销）与 `Fog Cutoff Distance`（避开自带雾效的天空盒）；需要山谷低矮晨雾时启用 `Second Fog Data` 第二层雾。
   - **Roblox**：在 `Lighting` 下使用 `Atmosphere`（注意：一旦添加 `Atmosphere`，旧版 `FogColor/FogStart/FogEnd` 会被隐藏失效）。先设 `StartDistance`（如 `250` studs）留白前景，再调 `Density` 与 `Offset`（`0` 融入天空 / `1` 锐利剪影），随后设 `Haze > 0` 以解锁 `Glare` 与 `Decay`。
2. **在中近景按需叠加体积散射与丁达尔光柱**：
   - **UE5 Volumetric Fog**：不要为了看清光柱而把全局雾浓度拉爆！保持全局 `Fog Density` 低值，提高主方向光的 `Volumetric Scattering Intensity`，并将 `Scattering Distribution` 推近 **`0.9`**（强前向迎光散射）；侧看光柱则用 `0.0`（各向同性）。局部雾团用 `Volume` 域粒子配 `SphereMask`。
   - **屏幕空间光柱（轻量化替代）**：UE5 可选 `Occlusion`（写实，受雾效约束且偏离太阳 90° 衰减）或 `Bloom`（风格化，配亮云防锯齿）；Roblox 直接在 `Lighting` 下启用 `SunRaysEffect`，由 `ClockTime` 与遮挡物实时塑形。
3. **联动云层与天色驱动天气情绪**：
   - Roblox 中用 `Terrain > Clouds` 的 `Cover`（`0` 晴空至 `1` 阴沉满云）和 `Density` 控制厚重度；`Clouds.Color` 会受 `Lighting` 与 `Atmosphere` 调制，日落与暴雨变色应由 `Lighting/Atmosphere` 主导而非单靠染云色。
4. **落地物理湿润材质与动态雨雪过渡（拒用全局粗糙度一刀切）**：
   - 遵循 Sébastien Lagarde 物理湿润模型与 *Gears Tactics* 实战经验：
     - **多孔非金属（沥青、岩石、木材、混凝土、泥沙）**：水分渗入孔隙→**压暗漫反射反照率**（线性系数 `0.2–1.0`，如磨损沥青 `0.12 → 0.08` 约乘 `0.68`），略微提饱和，同时大幅降低粗糙度变光滑。
     - **金属与致密光滑面**：**禁止压暗反照率**（按 `(1 - Metalness) * Porosity` 屏蔽），仅在掠射角叠加水膜 Fresnel 衰减彩色金属反射。
     - **水膜到水洼**：由宏观噪声 + 微观高度图驱动 `AccumulatedWater`，水洼区把底层法线平滑插值至平坦顶点法线并叠加雨滴涟漪。
     - **变干曲线**：游戏中禁止模拟现实 30 分钟慢干；把干燥插值压至 **`~1 min`** 保证玩家感知，且水洼消退慢于潮湿墙面、湿润高光消退快于变暗反照率。
5. **构建水下波长吸收、浑浊散射与焦散**：
   - **UE5 `Single Layer Water`**：按波长配置 RGB 吸收系数（**红光最先衰减，其次绿光，最后蓝光**；清澈水体示例 `R=0.0033, G=0.0016, B=0.0011`，单位 `1/m`），配合 `Scattering Coefficients` 与 `PhaseG`（`-0.75` 背散射至 `+0.5` 前散射）。
   - **潜入水下切换**：相机入水后立即启用高浓度冷青色高度雾（低 `Start Distance`）、青色调方向光配双尺度平移焦散 Light Function、微弱 RGB 色散与低压 SkyLight。

## 2. 常青品质与审美标准

- **雾效服务于可读性，绝不糊脸**：无论暴雨还是浓雾，玩家近身交互与战斗半径（`0–StartDistance`）必须保住清晰轮廓与明度分离。
- **材质感知型天气**：雨天不能让金属、塑料和石头用同一套变暗变亮公式，必须保留多孔石头深沉湿润 vs 金属冷硬反光的“黄金材质对比”。
- **天—雾—云三色统一**：远景雾的散射色必须严格贴合天际线颜色，确保远山与建筑轮廓平滑融进天空、无突兀深色硬边。

## 3. 量化参数与反模式

| 参数 / 效果项 | 人类实测推荐值 / 公式 | 典型反模式 |
| :--- | :--- | :--- |
| UE5 Volumetric Fog GPU 开销 | High 约 **`1 ms`**（PS4），Epic 约 **`3 ms`**（8× 体素）；Low/Medium 阴影档自动关闭 | 给多个 Point/Spot 光开 `Cast Volumetric Shadow`（每灯额外约 **`3×`** 开销） |
| UE5 `Scattering Distribution` | `0.0`（侧看各向同性）至 **`~0.9`**（迎光强丁达尔光柱） | 为看光柱盲目拉高全局 `Fog Density` 导致全图蒙白 |
| UE5 高度雾 `Start Distance` | 推远起始距离可借 Z-Buffer 剔除节省最高 **`50%`** 雾效开销 | 只需要远景空气透视却把 `Start Distance = 0` |
| Roblox `Atmosphere` 参考 | `Density` `0 → 0.35` · `Offset` `0`（融合）→`1`（剪影）· `Haze` `1 → 2.8` · `Glare` `0 → 1` · `StartDistance` 示例 `250` studs | `Haze = 0` 时强调 `Glare/Decay`（完全无视觉变化） |
| Roblox `Clouds.Cover` | `0.0`（晴疏）至 `1.0`（满天阴云） | 单独改 `Clouds.Color` 硬造日落而不同步 `Lighting` |
| 多孔材质湿润变暗公式 | 线性反照率系数 **`0.2–1.0`**（`lerp(1, 0.2, (1 - Metalness) * Porosity)`；沥青约 `0.68×`） | 对金属、玻璃和石材统一乘粗糙度与变暗系数 |
| 游戏内雨后变干时长 | **`~1 min`** 平滑插值（高光先干、暗色后干、水洼最慢） | 照搬现实 30 分钟变干导致玩家毫无察觉 |
| UE5 水体 RGB 吸收系数 | 清澈水体 **`R=0.0033, G=0.0016, B=0.0011`**（`1/m`）；`PhaseG` `-0.75` 至 `+0.5` | RGB 等值吸收（看起来像灰雾而非真实红光先消的水下） |

**反模式（Anti-Patterns）**：
- 把雾的起点贴在相机脸上，造成全图发灰、前景角色失去对比度。
- 给快速移动的光源（手电、枪口焰、高速火球）开启 UE5 Volumetric Fog 散射，留下严重时序重投影鬼影拖尾。
- 雨天仅做“天空变灰 + 挂雨滴粒子”，地表材质毫无湿润变暗与高光反射变化。

## 4. 当前阶段（S1–S3）避坑要点

- **UE5 体积雾拖尾与双雾不匹配**：快速移动灯务必设 `Volumetric Scattering Intensity = 0`；体积雾在远景无法与高度雾完全物理一致，且**无视** `Start Distance`/`Fog Cutoff Distance`/`Fog Max Opacity`；低细分半透明水面必须开启 `Compute Fog Per-Pixel` 消除顶点雾色带。
- **水下焦散单向盲区**：UE5 `Single Layer Water` 的 `Color Scale Behind Water` 焦散仅在**水面上方**可见，相机潜入水下后不会自动投射到海底，必须单独用 Light Function / Decal 补全水下焦散。
- **Roblox 新旧雾效互斥与低档回退**：插入 `Atmosphere` 后继续脚本修改 `Lighting.FogEnd` 毫无作用；`Atmosphere.StartDistance` 在 `Density = 0` 时无效且不影响云层；UE5 阴影画质切至 Low/Medium 时体积雾会完全关闭，必须确保底层的高度雾本身就能撑住氛围。
- **黄金脚本（Roblox 晴天/暴雨 `Atmosphere + Clouds + SunRays` 平滑天气过渡，联动 `DayNightConfig` 防回退）**：
```lua
local Lighting = game:GetService("Lighting")
local TweenService = game:GetService("TweenService")

local PRESETS = {
	Clear = { Density = 0.28, Offset = 0.25, Haze = 1.2, Glare = 0.35, Cover = 0.35, SunRays = 0.12 },
	Storm = { Density = 0.46, Offset = 0.65, Haze = 2.6, Glare = 0.0,  Cover = 0.92, SunRays = 0.0  },
}

local function transitionWeather(presetName: string, durationSec: number)
	local p = PRESETS[presetName]
	if not p then return end
	local info = TweenInfo.new(durationSec, Enum.EasingStyle.Sine, Enum.EasingDirection.InOut)
	local atmo = Lighting:FindFirstChildOfClass("Atmosphere") or Instance.new("Atmosphere", Lighting)
	local clouds = workspace.Terrain:FindFirstChildOfClass("Clouds") or Instance.new("Clouds", workspace.Terrain)
	local rays = Lighting:FindFirstChildOfClass("SunRaysEffect") or Instance.new("SunRaysEffect", Lighting)
	TweenService:Create(atmo, info, { Density = p.Density, Offset = p.Offset, Haze = p.Haze, Glare = p.Glare }):Play()
	TweenService:Create(clouds, info, { Cover = p.Cover }):Play()
	TweenService:Create(rays, info, { Intensity = p.SunRays }):Play()
end
```

## 5. 专属实机验收红线

1. **前景净空与三景层次**：晴天、阴天、暴雨三套预设下，前景 `0–StartDistance` 保持清晰无糊脸雾，中远景按距离呈现递进明度衰减。
2. **动态光源零鬼影与低档降级**：高速挥舞手电/火球确认体积雾 0 拖尾；将阴影画质切至 Low/Medium 确认高度雾无缝兜底氛围。
3. **湿润材质分组验收**：将石材/沥青、拉丝金属与玻璃并排对比 `WetLevel = 0` 与 `1`：多孔石材显著变暗且高光锐化，金属漫反射不变且掠射角出现水膜反射。
4. **水下入水瞬间连贯**：相机穿入水面立即呈现红→绿→蓝渐进衰减、海底焦散可读且无水上/水下硬切闪帧。

## 6. 人类开发者教学与实战来源

- **Epic Games (UE5 Docs) — *Exponential Height Fog* & *Volumetric Fog* & *Using Light Shafts***：https://dev.epicgames.com/documentation/unreal-engine/exponential-height-fog-in-unreal-engine 、https://dev.epicgames.com/documentation/unreal-engine/volumetric-fog-in-unreal-engine 、https://dev.epicgames.com/documentation/unreal-engine/using-light-shafts-in-unreal-engine
  - 蒸馏要点：详述高度雾 `Start Distance` 50% 剔除优化、体积雾 `1–3 ms` 预算与 `Scattering Distribution 0.9` 前向光柱、快灯拖尾规避及屏幕光柱两法。
- **Roblox Creator Hub — *Atmospheric effects* & *Clouds* & *Post-processing effects***：https://create.roblox.com/docs/environment/atmosphere 、https://create.roblox.com/docs/reference/engine/classes/Clouds 、https://create.roblox.com/docs/environment/post-processing-effects
  - 蒸馏要点：明确 `Atmosphere` 屏蔽旧雾属性、`Haze/Glare/Decay` 依赖链、`Clouds.Cover/Density` 调制与 `SunRaysEffect` 动态光柱。
- **Sébastien Lagarde — *Water drop 3b – Physically based wet surfaces***：https://seblagarde.wordpress.com/2013/04/14/water-drop-3b-physically-based-wet-surfaces/
  - 蒸馏要点：奠定游戏界物理湿润公式——多孔介质线性变暗 `0.2–1.0`、`(1-Metalness)*Porosity` 金属屏蔽、水洼法线拉平与 `~1 min` 变干曲线。
- **Splash Damage (80 Level) — *How Splash Damage Built Efficient Material Systems for Gears Tactics***：https://80.lv/articles/how-splash-damage-built-efficient-material-systems-for-gears-tactics
  - 蒸馏要点：实证为何禁止全局粗糙度乘法，展示按材质类别保留“黄金对比”与金属水膜 Fresnel 衰减的实战管线。
- **Epic Games (UE5 Docs) — *Single Layer Water Shading Model***：https://dev.epicgames.com/documentation/unreal-engine/single-layer-water-shading-model-in-unreal-engine
  - 蒸馏要点：提供按波长衰减的 RGB 吸收系数（`0.0033 / 0.0016 / 0.0011`）、`PhaseG` 散射与水上/水下焦散差异说明。
- **80 Level — *Look How You Can Set Up Underwater Lighting in Unreal Engine 5***：https://80.lv/articles/look-how-you-can-set-up-underwater-lighting-in-unreal-engine-5
  - 蒸馏要点：完整水下光影方案——近距青色高度雾、双尺度平移焦散 Light Function、微弱色散与低强度天光组合。
