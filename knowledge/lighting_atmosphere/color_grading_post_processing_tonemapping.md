# 专项 Skill：色彩管理、调色、后处理与 Tone Mapping（Color Grading, Post-Processing & Tonemapping）

> **适用场景**：全项目色彩空间锁定、Tone Mapping 选型、自动/手动曝光防闪烁、场景线性调色（Color Grading）以及 Bloom/DoF/Vignette 等后处理克制调优。目标是将电影级色彩科学转化为 AI 可稳定执行的配置顺序与量化门槛。

## 1. 全流程步骤

1. **先锁定色彩管理与线性工作空间（在画第一张贴图和打第一盏灯之前）**：
   - 所有光照与渲染计算必须在**场景线性空间（Scene-Linear）**执行，绝不在显示态 sRGB 空间直接打光。
   - 若走 ACES 管线，渲染与合成工作空间必须选 **`ACEScg`（AP1 线性）**，严禁在 `ACES2065-1`（AP0）内渲染（会破坏能量守恒且极难调色）。
   - 正确标记输入色彩变换（IDT）：颜色贴图（Albedo/Emissive）标为 `sRGB`，HDR/EXR 标为 `Linear Rec.709`，数据贴图（Roughness/Normal/Metallic/AO/Mask）严格标为 `Raw / Non-Color`。
2. **先稳住曝光（Exposure / EV100），再动灯光与调色**：
   - 任何调色前先锁定相机曝光。UE5 常规用 64-bin **Auto Exposure Histogram**，但在灯光 Look-dev 阶段把 `Min Brightness = Max Brightness` 锁定手动曝光，彻底消除自动曝光拉锯干扰。
   - Roblox 中通过 `Lighting.ExposureCompensation`（范围 `-5` 至 `5`，对数档位：`+1` = 2× 曝光，`-1` = 0.5× 曝光）在 Tone Mapping 之前调节整体曝光，不要用后处理的 `ColorCorrectionEffect.Brightness` 硬拉亮度。
3. **全局一次性选定 Tone Mapper（严禁按镜头乱换）**：
   - **ACES Filmic**（UE5 默认 / Unity URP `ACES`）：高对比电影 S 曲线，高光滚落自然；但注意 ACES 1.X 下高饱和蓝光易偏紫/品红（需开启 UE5 `Blue Correction`）。
   - **AgX**（Blender 4.0+ 默认，Troy Sobotka）：对数空间内嵌收缩矩阵，极亮纯色平滑退饱和向白色过渡，避免 ACES 1.X 的剧烈色相偏移。
   - **Neutral**（Unity URP）：对色相与饱和度干扰最小，适合强自定义调色或高饱和风格化项目。
   - **Roblox `ColorGradingEffect.TonemapperPreset`**：`Default`（高对比鲜明风格）或 `Retro`（低饱和柔和复古，搭配主光亮度上限 `1.0`）。
4. **按“白平衡 → 全局 → 暗/中/亮分区”在线性空间调色**：
   - 在 **Tone Mapper 之前（Scene-Linear）** 完成艺术调色，保证 SDR 与 HDR 输出一致：
     1. 先校 **白平衡**（色温 `Temp` + 青品 `Tint`）。
     2. **80% 以上调整在 Global（全局）** 完成（`Saturation`、`Contrast`、`Gamma`、`Gain`、`Offset`），再微调 `Shadows / Mid-tones / Highlights` 分区。
     3. 严禁用 `Gain` 补救曝光错误；`Offset` 仅用于轻微抬升或压实黑位。
   - Roblox 中在 `Lighting` 下挂全局 `ColorCorrectionEffect`（低血量/受击等个人反馈则挂在本地 `Camera` 下），微调 `Contrast`、`Saturation`、`TintColor`。
5. **LUT 仅作快速定调原型，不作最终唯一载体**：
   - 传统 LUT 运行在 Tone Mapper 之后的 LDR sRGB 空间，会裁切 `> 1.0` 的高光动态范围。用 LUT 快速找感觉后，应翻译回参数化的线性 Color Grading 控件。
6. **最后一步克制叠加镜头后处理**：
   - **Bloom**：UE5 游戏实机首选 `Standard`（5 级高斯模糊 `1/2` 至 `1/32` 分辨率），`Convolution`（FFT 卷积）仅用于过场/高端 GPU。提高 `Threshold` 确保只让真正高亮光源与自发光泛光，绝不让普通漫反射墙面发糊。
   - **DoF / Blur / Vignette / Chromatic Aberration**：Roblox 中 `DepthOfFieldEffect` 仅用于远景柔焦或商店特写，`BlurEffect` 仅用于全屏弹窗背景；暗角保持轻微，色差（Chromatic Aberration）默认关闭或提供开关以防眼疲劳和文字发虚。

## 2. 常青品质与审美标准

- **绝不在无 S 曲线显示变换下评审画面**：纯 Gamma 曲线会把中灰拉得过亮、高光硬切，诱使创作者堆出几十盏冗余灯光去硬补立体感。
- **跨部门统一 View Transform**：材质、特效、灯光与场景必须在同一套 Tone Mapper 与曝光基准下协同，避免“单独看好看、进图全发灰或过曝”。
- **高光自然滚落而非霓虹死切**：极亮火焰、法阵与太阳高光应像胶片一样平滑向白色退饱和，保留体积梯度。
- **线性中灰明度纪律**：牢记场景线性中灰是 **`0.18`**（而非 sRGB 的 `0.5`），先用灰阶图核查明度分离，再推色彩饱和度。

## 3. 量化参数与反模式

| 参数 / 系统项 | 人类实测推荐值 / 默认基准 | 典型反模式 |
| :--- | :--- | :--- |
| 场景线性中灰基准 | **`0.18`**（sRGB 对应约 `0.5`） | 按 `0.5` 在线性空间配中灰，导致全局光照发白发虚 |
| UE5 Filmic Tone Mapper 默认曲线 | `Slope = 0.88` · `Toe = 0.55` · `Shoulder = 0.26` · `Black Clip = 0.0` · `White Clip = 0.04`（范围 `0–1`） | 逐镜头改动 Film 曲线，或把 `Black Clip > 0` 碾死暗部细节 |
| UE5 Auto-Exposure Histogram | `Low Percent = 70–80` · `High Percent = 80–95` · `Max Brightness` 起步 `2`；Look-dev 时 `Min = Max` | `Min/Max` 区间过宽导致进出门洞剧烈明暗呼吸闪烁 |
| UE5 Local Exposure | `Contrast Scale = 0.6–1.0` · `Blurred Luminance Blend = 0.4–0.6` · `Detail Strength = 1.0` | 随意改乱 `Detail Strength` 破坏局部微对比 |
| UE5 Bloom 阈值与强度 | `Threshold` 设为高于普通受光漫反射（`-1` 会全屏泛光）；`Intensity` 常规 `0.0–1.0` | 把 `Threshold` 设为 `-1` 或 `0.0` 造成全图蒙雾死白 |
| Roblox `ExposureCompensation` | `-5` 至 `5`（默认 `0`；`+1` = 2× 曝光，`-1` = 0.5× 曝光） | 用 `ColorCorrectionEffect.Brightness` 替代曝光补偿硬提亮 |
| 离线路径追踪间接光钳制（Clamp） | `10–50`（常用 `30–50`，底线 `10`） | 钳制过低直接杀死 HDR 高光反射与 Bloom 动态范围 |

**反模式（Anti-Patterns）**：
- 把高光过曝、暗部死黑寄希望于后期拉 `ColorCorrectionEffect` 救场，而不是先修曝光与主光能量比。
- 全图叠加高强度 Bloom + 强色差 + 厚暗角，导致画面油腻、文字糊眼、辨识度暴跌。
- 在没有启用 `Blue Correction` 或 AgX 的 ACES 1.X 下大量堆砌纯蓝/纯红高强度自发光，导致色相崩成品红/荧光粉。

## 4. 当前阶段（S1–S3）避坑要点

- **ACES 蓝光偏紫暗坑**：在 UE5/Unity 使用 ACES 1.X 时，强蓝色魔法特效或蓝霓虹灯会剧烈偏向紫红/品红；务必启用 UE5 `Blue Correction`，或在风格化项目切至 AgX / Neutral / 自定义保饱和曲线。
- **LDR LUT 与 Bloom Dirt Mask 限制**：仅靠后置 LUT 定调会在 HDR 屏幕崩坏；UE5 的 `Bloom Dirt Mask` 无法在 Post Process Volume 间混合，且贴图必须设为 `No Mipmaps` + `Never Stream`。
- **多端画质回退差异**：Unity URP 的 **ACES HDR Tonemapping 在 Android Adreno 300 GPU 上不受支持**；Roblox Studio 在低 `Editor Quality Level` 下部分后处理会自动关闭，调试与验收必须切换最低与最高画质档双检。
- **黄金脚本（Roblox 线性曝光 + 克制后处理基线配置，零泛白发糊）**：
```lua
local Lighting = game:GetService("Lighting")

Lighting.ExposureCompensation = 0.15 -- 曝光在 Tone Mapping 前调节，不用 ColorCorrection.Brightness 硬拉
local grading = Lighting:FindFirstChildOfClass("ColorGradingEffect") or Instance.new("ColorGradingEffect", Lighting)
grading.TonemapperPreset = Enum.TonemapperPreset.Default

local bloom = Lighting:FindFirstChildOfClass("BloomEffect") or Instance.new("BloomEffect", Lighting)
bloom.Threshold = 1.6 -- 仅真正高亮光源/自发光泛光，不让白墙发糊
bloom.Intensity = 0.35
bloom.Size = 20

local cc = Lighting:FindFirstChildOfClass("ColorCorrectionEffect") or Instance.new("ColorCorrectionEffect", Lighting)
cc.Brightness = 0
cc.Contrast = 0.06
cc.Saturation = 0.08
cc.TintColor = Color3.fromRGB(255, 250, 244)
```

## 5. 专属实机验收红线

1. **零曝光抽搐验收**：从明亮室外步行穿入深室内再退回室外，确认无剧烈明暗闪烁或数秒黑屏/白屏适应延迟（锁定 EV 或校准 64-bin 区间）。
2. **三原色高光压力测试**：放置 `1×` 至 `10×` 亮度梯度的纯红、纯绿、纯蓝自发光测试块，确认高亮蓝光平滑向白滚落、不异变成荧光品红。
3. **Bloom 边界洁净**：确保常规受光白墙、云层边缘与 UI 白色图标均**不触发**泛光发糊，仅真正高亮光源/特效带克制光晕。
4. **去 LUT 与双画质档回退校验**：临时关闭后置 LUT 确认线性调色本身成立；在 Roblox 最低与最高画质档分别截屏，确认明暗层次与可读性均达标。

## 6. 人类开发者教学与实战来源

- **Chris Brejon — *Chapter 1: Color Management (CG Cinematography)***：https://chrisbrejon.com/cg-cinematography/chapter-1-color-management/
  - 蒸馏要点：厘清色彩空间三要素（基色/白点/传递函数）、`0.18` 场景线性中灰基准与 S 曲线显示的必要性。
- **Chris Brejon — *Chapter 1.5: Academy Color Encoding System (ACES)***：https://chrisbrejon.com/cg-cinematography/chapter-1-5-academy-color-encoding-system-aces/
  - 蒸馏要点：明确 `ACEScg`（AP1）vs `ACES2065-1`（AP0）区别、IDT 贴图空间标注与 ACES 1.X 色相偏移缺陷。
- **Epic Games (UE5.9 Docs) — *Color Grading and the Filmic Tonemapper in Unreal Engine***：https://dev.epicgames.com/documentation/unreal-engine/color-grading-and-the-filmic-tonemapper-in-unreal-engine
  - 蒸馏要点：给出 Filmic 默认参数（`Slope 0.88 / Toe 0.55 / Shoulder 0.26`）、线性调色顺序、`Blue Correction` 及 LUT 局限。
- **Epic Games (UE5.9 Docs) — *Bloom in Unreal Engine***：https://dev.epicgames.com/documentation/unreal-engine/bloom-in-unreal-engine
  - 蒸馏要点：对比 Standard 5 级高斯 Bloom 与 FFT Convolution Bloom，明确 `Threshold` 语义与 `Dirt Mask` 贴图限制。
- **Roblox Creator Hub — *Post-processing effects* & *Lighting***：https://create.roblox.com/docs/environment/post-processing-effects 、https://create.roblox.com/docs/reference/engine/classes/Lighting
  - 蒸馏要点：规范 `BloomEffect`/`ColorCorrectionEffect`/`DepthOfFieldEffect`/`SunRaysEffect`、`ColorGradingEffect.TonemapperPreset` 与 `ExposureCompensation`（`-5..5`）。
- **Unity Manual — *Tonemapping | Universal RP 16.0***：https://docs.unity3d.com/Packages/com.unity.render-pipelines.universal@16.0/manual/post-processing-tonemapping.html
  - 蒸馏要点：对比 `None`/`Neutral`/`ACES` 适用场景并标注 Android Adreno 300 兼容限制。
- **Epic Games — *Using the Lumen Exposure Manager in UEFN***：https://dev.epicgames.com/documentation/fortnite/using-the-lumen-exposure-manager-in-unreal-editor-for-fortnite
  - 蒸馏要点：提供 64-bin 自动曝光直方图 `Low 70–80%`、`High 80–95%` 与 `Max Brightness` 起点参数。
- **Hypercho — *AgX Tone Mapping***：https://hypercho.com/dictionary/games/agx-tone-mapping
  - 蒸馏要点：解析 AgX 对数内嵌矩阵退饱和机制，说明其替代 ACES 1.X 避免高光色偏的原理。
