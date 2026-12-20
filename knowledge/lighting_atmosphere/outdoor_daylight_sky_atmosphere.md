# 专项 Skill：户外自然光、天空盒、大气散射与昼夜循环（Outdoor Daylight, Sky & Atmosphere）

> **适用场景**：户外大地图、海岛/城郊/野外场景的太阳光、天空盒、大气散射、动态云层与昼夜循环布光。目标是将人类灯光师的“自然光层次与昼夜节奏”蒸馏为 **AI 可直接落盘执行的引擎参数、双写同步规则与量化对照红线**。

## 1. 全流程步骤

1. **先锁定物理渲染管线与环境反射开关**：
   - **Roblox Studio**：将 `Lighting.LightingStyle` 设为 `Enum.LightingStyle.Realistic`（替代默认 `Soft`），把 `EnvironmentDiffuseScale = 1` 与 `EnvironmentSpecularScale = 1` 打开，使 `SurfaceAppearance` / `MaterialVariant` 真实反射天空与环境；当画质优先于视距时开启 `PrioritizeLightingQuality = true`。
   - **UE5**：按顺序放置 `SkyAtmosphere`、`DirectionalLight`（开启 `Atmosphere Sun Light`，太阳设 `Index = 0`、月亮设 `Index = 1`）与捕捉大气的 `SkyLight`。
   - **Unity URP**：先锁定 `1 Unity unit = 1 m` 尺度，再启用 Physical Light Units（PLU），保证平方反比衰减与曝光一致。
2. **先调主天体主光（Sun/Moon），再调天空补光与大气**：
   - 遵循电影灯光顺序：先单独确立太阳/月亮高度角与方位角，用斜射光雕刻建筑与地形的明暗投影轮廓，严禁一上来全开补光把明暗拍扁。
   - Roblox 中通过 `Lighting.ClockTime`（`0–24`，如黄昏黄金时刻 `17`）配 `Lighting.GeographicLatitude` 调整太阳方位角与倾斜角；借助 `Terrain > Clouds` 或 UE5 `Volumetric Cloud (Cast Cloud Shadows)` 制造云影明暗交替，打破正午平光。
3. **构建天空盒与地面反射基底**：
   - 在 Roblox `Lighting` 下配置 `Sky` 六面体贴图：下球面（`SkyboxDn`）颜色必须贴近地表平均色调且**明显暗于上半球**，避免金属与水面反射出悬浮的“死白地底”。若已启用动态 `Clouds`，天空盒内不要再画静态厚云以免穿帮。
   - 若采用 HDRI 照明，必须将 HDRI 方位与主方向光对齐，并抹除 HDRI 内部极亮太阳小圆点（改由引擎原生方向光投射阴影），避免双重太阳与噪点。
4. **拆分天空可见区与遮蔽区的环境光**：
   - Roblox 中明确区分 `Lighting.OutdoorAmbient`（可见天空处）与 `Lighting.Ambient`（树冠/檐下/室内），严禁留在默认死灰 `(70, 70, 70)`，应按天空主色调染色（如傍晚偏淡紫 `(156, 136, 176)`）。
   - 配合 `ColorShift_Top`（向阳面暖/冷反射）与 `ColorShift_Bottom`（背光阴影冷暖补色）拉开冷暖对比。
5. **叠加物理大气散射与空气透视**：
   - **Roblox**：在 `Lighting` 下仅放 **1 个** `Atmosphere`，先设 `StartDistance`（如 `250` studs）保前景清晰，再配 `Density`（`0.272–0.391`）、`Offset`（`0` 融入天际线 / `1` 强剪影）、`Haze`（必须 `> 0` 才能让 `Glare` 与 `Decay` 生效）、`Glare`（迎光前向散射光晕）、`Color`（环境均值色）与 `Decay`（背光远景偏色）。
   - **UE5**：调节 Rayleigh 散射（地球默认 `Scale Height = 8 km`，决定蓝天与红霞）与 Mie 散射（默认 `Anisotropy = 0.8`，决定太阳前向光晕与雾霭）；保持 `Multiscattering = 1` 与 `Ground Albedo = 0.4`（线性）。若联动 `Exponential Height Fog`，开启 *Support Sky Atmosphere Affecting Height Fog* 并将雾的 `Inscattering Color` 与 `Directional Inscattering Color` 均设为**纯黑**，防双重着色发灰。
6. **编写平滑昼夜循环并保证夜景可读性**：
   - Roblox 的 `ClockTime` 不会自动流逝，必须在脚本中以曲线插值同步驱动 `ClockTime`、`OutdoorAmbient`、`Ambient`、`Brightness`、`ExposureCompensation` 与 `Atmosphere` 属性，且**双写同步 `DayNightConfig`** 防 Playtest 回退。
   - **夜景铁律**：利用浦肯野效应（Purkinje Effect，弱光下人眼对低饱和偏冷波长更敏感）做克制的低饱和冷调夜色，同时牢记真实月光实为约 `4000 K` 的太阳反射光；用低强度独立轮廓方向光（“双太阳”技巧）或温和天空底光保住前景剪影与材质层次，严禁死黑或高饱和“蓝精灵蓝”。

## 2. 常青品质与审美标准

- **自然主义核心是“多源合一的幻觉”**：即便为了可读性加入了辅助补光或夜景轮廓光，也绝不能在地面投射出互相交叉的硬阴影。
- **空气透视服务于空间纵深**：近景实、中景清、远景融；近景主体（`0–StartDistance`）保持干净对比度，远景山体与地标通过大气衰减自然退后。
- **反射与天空严格自洽**：金属、水面、光滑石面的高光与环境反射必须与可见天空盒/云层一致，下半球反射必须压暗接地。
- **跨屏明暗稳健性**：黄昏蓝调时刻与夜景必须在至少两种亮度/色域校准视角下都能看清可行走道路与交互目标。

## 3. 量化参数与反模式

| 光照工况 / 参数项 | 人类实测推荐值 / 区间 | 引擎说明与依据 |
| :--- | :--- | :--- |
| 正午天顶太阳照度（UE5 / Unity） | `100,000–120,000 lux`（含天空总漫反射 ≈ `150,000 lux`，天空约占 `20%`） | UE5 太阳角直径 `0.545°`；Unity URP High/Bright/Very Bright Sun 对应 `100k–120k lux` |
| 低太阳 / 黄金时刻（Unity PLU） | `5,000 lux`，曝光 `EV 7` | 太阳高度角低、大气穿透路径长，蓝光散射后呈暖橙色且阴影拉长变柔 |
| 晴天蓝天 / 阴天正午（Unity PLU） | 蓝天 `20,000 lux`；厚阴 `1,000–2,000 lux`（`Cloudy` 预设 `20,000 lux`, `EV 10`） | 阴天易扁平，需靠建筑/地形负补光与方向性恢复立体感 |
| 月光 / 星空夜（UE5 / Unity） | UE5 满月天顶 `0.26 lux`（角直径 `0.568°`）；Unity 月光 `0.5 lux`（`EV 1.5`）；星空 `0.002 lux`（`EV -2.5`） | 真实月光色温约 `4,000 K`，夜景冷感来自低饱和视觉适应而非纯蓝光 |
| 物理色温基准（Kelvin） | 烛火 `1,900 K` · 白炽灯 `3,000 K` · 月光/日光灯 `4,000 K` · 直射阳光 `5,500–5,800 K` · 阴天天光 `6,500 K` · 晴天阴影 `8,000 K` · 晴朗蓝天 `15,000 K` | 大气层外太阳恒为 `~5,800 K`，日落暖色来自 Rayleigh 与臭氧层散射 |
| UE5 `SkyAtmosphere` 默认基准 | `Ground Radius = 6360 km`、`Atmosphere Height = 100 km`、`Rayleigh = 8 km`、`Mie Anisotropy = 0.8`、`Multiscattering = 1`、`Ground Albedo = 0.4` | 需清晰体积云阴影时将 `FastSkyLUT` 分辨率提至 `256` |
| Roblox 黄金时刻参考组 | `LightingStyle = Realistic`、`EnvironmentDiffuse/SpecularScale = 1`、`ClockTime = 17`、`OutdoorAmbient = (156, 136, 176)`、`Density = 0.272–0.391`、`StartDistance = 250`、`Haze = 1.0–2.8`、`Glare = 0–1` | `Clouds` 放 `Terrain` 下：`Cover = 0.65–0.8`、`Density = 0.1–0.3` |

**反模式（Anti-Patterns）**：
- `OutdoorAmbient` / `Ambient` 保留默认 `(70, 70, 70)` 中性灰，导致全图阴影发脏发泥。
- `Atmosphere.Haze = 0` 时狂调 `Glare` 或 `Decay`（完全无视觉输出）。
- 天空盒里保留手绘白云的同时开启 `Terrain > Clouds`（出现双层穿帮云）。
- 天空盒下球面刷成纯白或亮蓝，导致金属和湿润地表倒影漂浮失真。
- UE5 联动 `Exponential Height Fog` 时未把雾 `Inscattering Color` 归黑，导致远景灰白发脏。

## 4. 当前阶段（S1–S3）避坑要点

- **Roblox 层级与隐性依赖坑**：
  - `Lighting` 下重复塞入多个 `Atmosphere` 时，引擎静默忽略多余实例；改光前务必先查并复用唯一 `Atmosphere`。
  - `Glare` 依赖 `Haze > 0`；`Decay` 同时依赖 `Haze > 0` 且 `Glare > 0`；`Clouds` 必须挂在 `Workspace.Terrain` 下（挂在 `Lighting` 下完全不渲染）。
  - 改完场景光影后若项目存在 `DayNightConfig` 或昼夜脚本，务必同步写入配置表，否则一进 Playtest 就被脚本覆盖回退。
- **UE5 双天体与曝光溢出坑**：
  - `Atmosphere Sun Light Index = 1`（月亮）不计算多重散射；无地形或高度雾兜底时下球面会发黑。
  - `100,000+ lux` 物理太阳若未放宽自动曝光 `Max EV100`，会引发过曝或高光反射面 `SceneColor` 溢出黑斑。
  - 低分辨率 `FastSkyViewLUT` / `AerialPerspectiveLUT` 在近地处易出现环形色带，按需提高 LUT 尺寸与采样数。

**黄金 Luau 实操片段（Roblox 户外自然光 + 唯一 `Atmosphere` 去重与 `Haze/Glare` 依赖保护）**：
```lua
-- 原子初始化 Realistic 户外光影与唯一 Atmosphere（自动清理重复实例并确保 Haze > 0）
local Lighting = game:GetService("Lighting")
Lighting.LightingStyle = Enum.LightingStyle.Realistic
Lighting.EnvironmentDiffuseScale = 1
Lighting.EnvironmentSpecularScale = 1
Lighting.ClockTime = 17.0
Lighting.OutdoorAmbient = Color3.fromRGB(156, 136, 176)
Lighting.Ambient = Color3.fromRGB(72, 68, 86)

local atmo: Atmosphere? = nil
for _, child in ipairs(Lighting:GetChildren()) do
    if child:IsA("Atmosphere") then
        if not atmo then atmo = child else child:Destroy() end
    end
end
atmo = atmo or Instance.new("Atmosphere", Lighting)
atmo.Density = 0.32
atmo.Offset = 0.25
atmo.Haze = math.max(1.2, atmo.Haze) -- Glare/Decay 必须依赖 Haze > 0
atmo.Glare = 0.45
```

## 5. 专属实机验收红线

1. **五时段巡检零破功**：在 `ClockTime = 0`（午夜）、`6.3`（日出）、`12`（正午）、`17`（黄金时刻）、`19`（蓝调时刻）逐帧联拍：任何时段不得出现可玩地面过曝死白、正午阴影发灰发平、或夜景前景轮廓不可辨认。
2. **太阳/天空能量比校验**：正午无遮挡漫反射白球上，天空间接光贡献约占总照度的 `20%`，阴影面保留清晰冷色调而非死黑。
3. **Roblox 结构与依赖自检**：确认 `Lighting` 下仅 1 个 `Atmosphere`、`Clouds` 位于 `Terrain` 下、`LightingStyle == Realistic`、`EnvironmentDiffuseScale == 1`、`EnvironmentSpecularScale == 1`，且凡设置 `Glare/Decay` 时必有 `Haze > 0`。
4. **金属球反射接地验收**：在玩家眼高放置 `Metalness = 1, Roughness = 0` 测试球，确认上半球反射天空与云层，下半球反射与地形同色且更暗的地面遮蔽。

## 6. 人类开发者教学与实战来源

- **Roblox Creator Hub — *Global lighting***：https://create.roblox.com/docs/environment/lighting
  - 蒸馏要点：官方规范 `Ambient`/`OutdoorAmbient`、`ColorShift_Top/Bottom`、`Brightness`、`ExposureCompensation`、`LightingStyle`、`ClockTime` 与 `EnvironmentDiffuse/SpecularScale`。
- **Roblox Creator Hub — *Atmospheric effects***：https://create.roblox.com/docs/environment/atmosphere
  - 蒸馏要点：定义 `Density`、`StartDistance`、`Offset`、`Haze`、`Color`、`Glare`、`Decay` 及其严格的跨属性生效依赖。
- **Roblox Creator Hub — *Enhance outdoor environments with realistic lighting***：https://create.roblox.com/docs/tutorials/use-case-tutorials/lighting/enhance-outdoor-environments
  - 蒸馏要点：从 `Soft` 升级至 `Realistic` 黄金时刻营地实战，给出具体 `ClockTime=17`、紫色环境补光 RGB、`Density` 与 `Haze` 实测值。
- **Roblox Creator Hub — *Dynamic clouds* & *Skyboxes***：https://create.roblox.com/docs/environment/clouds 、https://create.roblox.com/docs/environment/skybox
  - 蒸馏要点：明确 `Clouds` 必须挂在 `Terrain` 下、`Cover`/`Density` 调控，以及 `Sky` 六面体下球面接地反射原则。
- **Epic Games (UE5.9 Docs) — *Sky Atmosphere Component in Unreal Engine***：https://dev.epicgames.com/documentation/unreal-engine/sky-atmosphere-component-in-unreal-engine
  - 蒸馏要点：权威拆解 Rayleigh/Mie 散射、臭氧吸收、LUT 精度、与高度雾联动归黑规则，以及 `120,000 lux` 太阳与 `0.26 lux` 月亮标定。
- **Unity Manual — *Understand physical light units in URP***：https://docs.unity3d.com/7000.0/Documentation/Manual/urp/lighting/physical-light-units-in-urp.html
  - 蒸馏要点：整理黄金时刻/晴天/阴天/月光/星空的物理照度（lux）、曝光 EV100 与 `1,900 K–15,000 K` 色温对照表。
- **Chris Brejon — *Chapter 4: Light Categories (CG Cinematography)***：https://chrisbrejon.com/cg-cinematography/chapter-4-light-categories/
  - 蒸馏要点：将光源划分为自然光/实用光/戏剧光，提出“先太阳后天光”、“多源合一”、`4000 K` 月光与浦肯野效应夜景法。
- **Hugo Lafont (80 Level) — *UE5 Abandoned Observatory Cinematic Relighting Studies***：https://80.lv/articles/breakdown-ue5-abandoned-observatory-cinematic-relighting-studies
  - 蒸馏要点：多时段电影级重打光实录，涵盖蓝调与夜景“双太阳”轮廓塑造、云影冻结与跨屏校色经验。
