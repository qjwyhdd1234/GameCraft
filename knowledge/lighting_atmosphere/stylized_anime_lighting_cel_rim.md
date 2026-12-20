# 专项 Skill：风格化、二次元与非写实（NPR）光影氛围（Stylized, Anime & Cel/Rim Lighting）

> **适用场景**：二次元、赛璐璐（Cel-Shading）、吉卜力（Ghibli）、《旷野之息》/《原神》/《罪恶装备》等风格化与非写实（NPR）光影塑造。核心是将人类 TA 的**自定义法线、面部阴影 SDF、染色阴影与可控轮廓光**蒸馏为跨引擎可落地的执行规则。

## 1. 全流程步骤

1. **先做大块剪影与低噪点基底色，再谈着色器**：
   - 两阶/三阶赛璐璐着色会抹平微表面光影细节，因此建模阶段就必须把大结构、折面与衣褶剪影做干净。
   - 风格化场景反照率贴图保持 **`1–2` 种主色块**与极低粗糙度噪点（接近手绘平涂），绝不靠后期滤镜去遮掩脏乱的写实高频贴图。
2. **用自定义顶点法线与面部 SDF 接管阴影形状**：
   - **植被与场景**：将光滑球体/半球体法线传递到树叶插片（Blender *Data Transfer* / Maya *Transfer Attributes*），草片法线统一朝上，并用 `TwoSidedSign` 修正双面叶片背面受光，消除碎裂黑斑。
   - **角色身体（*Guilty Gear Xrd* 法）**：按美学分区统一/平均顶点法线，在顶点色通道写入逐顶点**阴影偏移阈值（`0–1`，默认 `0.5`）**——腋下与褶皱压低偏向常暗，眉骨与脸颊抬高偏向常亮，再与 `N·L` 比较。
   - **二次元面部（*Genshin Impact* 法）**：废弃原始几何 `N·L`，改用 **双通道面部阴影 SDF 贴图**（`R` 通道编码 `0°–180°` 光照方位角，`G` 通道编码 `180°–360°`），彻底消灭斜侧光下的难看鼻影与嘴角黑影。
3. **构建柔和阶梯赛璐璐色带与染色阴影**：
   - 不要用锯齿生硬的二值硬切，给 `N·L` 过渡带保留约 **`0.1`** 的微柔过渡宽度；在**艺术指定受光色与染色阴影色（偏冷蓝/青紫/暖棕）之间 `lerp`** 再乘底色，严禁让阴影向死黑衰减。
   - 进阶可叠加第二道略微偏移且更硬的外层阴影带（Outer Shadow）增强动漫明暗交界线层次。
4. **精准控制高光、头发各向异性、轮廓光与描边**：
   - **头发高光**：各向异性天使环严格限定在受光区并用 Fresnel 遮罩裁掉轮廓边缘，防止暗部发亮穿帮。
   - **轮廓光（Rim / Edge Highlight）**：优于噪点多、易漂浮的纯 Fresnel——在 Unity/UE 可用**深度缓冲 Sobel 边缘检测**在大深度一侧偏移画出干净锐利的动漫边光。
   - **描边（Outline）**：采用「深度+法线后处理描边」（面部需衰减深度敏感度防五官画花）或「反面膨胀壳（Inverted Hull）」（膨胀网格**必须使用平滑连续法线**，严禁沿硬边拆分法线导致撕裂破洞，线宽写入顶点色并随相机距离缩放）。
5. **按引擎落地风格化光影与 Tone Mapping 适配**：
   - **Unity URP**：优先选用保饱和度曲线（如 Gran Turismo Tonemapper），慎用默认 ACES（容易把鲜亮二次元色彩压灰脱饱和）。
   - **UE5**：开启锐利方向光阴影（如 `Shadow Filter Sharpen = 1`），用「冷蓝天光补光 + 暖色主光/边缘光 + 手绘视差天空球 + LUT 调色」营造吉卜力感。
   - **Roblox（无自定义 HLSL Shader Graph）**：严禁使用网络流传的 `FogColor > 100000` 溢出伪赛璐璐 Bug！改用官方稳定管线：`LightingStyle = Soft`（或调柔 `ShadowSoftness` 的 `Realistic`）+ `OutdoorAmbient`/`ColorShift_Top`/`ColorShift_Bottom` 拉开暖光冷影 + `ExposureCompensation` 提亮高光不发灰 + 克制 `ColorCorrectionEffect`（`Contrast ≈ 0.05`, `Saturation ≈ 0.1`）+ `Highlight` 描边 + 离线烘焙的自定义顶点法线模型。

## 2. 常青品质与审美标准

- **艺术意图高于物理真实**：面部与关键剪影的阴影必须由创作者主动分区控制，而不是任由原始三角面 `N·L` 随机切碎五官。
- **阴影必带色相，拒绝死黑泥灰**：阴影面必须有明确冷暖倾向（如晴天草地阴影偏青蓝、暖室内阴影偏紫褐），保证画面通透。
- **近景内描线清晰无马赛克**：拉直 UV 的内描线（Inline）贴图使用无过滤/最近邻采样，特写镜头下依然如手绘墨线般锐利。
- **强图底分离（Figure-Ground）**：低噪点环境明度衬托高清晰度角色剪影，任何角度都不把主角吞进背景树丛。

## 3. 量化参数与反模式

| 参数 / 技术杠杆 | 人类实测推荐值 / 区间 | 适用引擎与出处 |
| :--- | :--- | :--- |
| 赛璐璐明暗交界过渡宽度 | **`~0.1`** | *Genshin Impact* 风格柔硬平衡 `N·L` 过渡带（Unity URP） |
| 逐顶点阴影阈值（顶点色） | `0.0`（常暗）–`1.0`（常亮），默认 **`0.5`** | *Guilty Gear Xrd* GDC 2015 逐顶点阴影分区控制 |
| 面部阴影 SDF 双通道 | `R`: `0°–180°` 方位角 · `G`: `180°–360°` 方位角 | 彻底消除鼻梁/人中/下巴锯齿自阴影 |
| 风格化角色面数参考（GG Xrd 流） | 约 `20k` 三角面（头部加密以保法线插值平滑） | 保证平滑法线与干净剪影曲线 |
| UE 方向光锐利阴影 | `Shadow Filter Sharpen = 1` | 动画感干脆利落的动态树影与建筑投影 |
| Roblox 风格化提亮与微调 | `ExposureCompensation` 示例 `+0.5`（代替拉高 `Brightness`）；`ColorCorrectionEffect` 起步 `Contrast = 0.05, Saturation = 0.1` | 提亮亮部同时保住阴影饱和度与通透感 |

**反模式（Anti-Patterns）**：
- 直接拿写实原始法线算动漫角色面部 `N·L`，导致侧光时脸上出现畸形黑三角。
- 在 Roblox 中用 `FogColor = (250000, 250000, 250000)` + 超大 `FogStart/FogEnd` 制造假赛璐璐（跨 Vulkan/OpenGL/macOS 崩溃失效、破坏地形贴图且与 `Atmosphere` 冲突）。
- 在高饱和动漫风项目里无脑套用 ACES 1.X，导致皮肤与服装发灰偏暗。
- 用硬边拆分法线直接挤出反面描边壳，导致模型棱角裂开漏缝。

## 4. 当前阶段（S1–S3）避坑要点

- **Roblox 假赛璐璐幻觉拦截**：AI 极易背诵网传的 `FogColor` 超限偏方或幻想不存在的 Roblox Custom Shader。在 Roblox 工程中一律用受支持的 `Lighting`/`ColorCorrectionEffect`/`Highlight` 与 Blender 预编辑法线资产实现风格化。
- **法线编辑与反面描边冲突**：为平面化面部着色而拆分的硬边法线会让反面膨胀壳炸裂；描边壳必须使用独立平滑法线组（或写入切线/顶点色通道的平滑法线）或改走屏幕空间描边。
- **后处理描边糊脸**：未对面部做深度衰减的 Sobel 描边会在眼眶、鼻翼和远景草片上画满黑噪点；草叶必须配 `TwoSidedSign` 与平滑向上法线。
- **黄金脚本（Roblox 风格化暖光冷影 + 角色克制 Highlight 轮廓光，零 FogColor 溢出偏方）**：
```lua
local Lighting = game:GetService("Lighting")

Lighting.ShadowSoftness = 0.25
Lighting.ExposureCompensation = 0.45
Lighting.OutdoorAmbient = Color3.fromRGB(110, 128, 165) -- 冷蓝染色阴影，拒绝死黑
Lighting.ColorShift_Top = Color3.fromRGB(255, 244, 224)
Lighting.ColorShift_Bottom = Color3.fromRGB(92, 112, 150)

local function attachStylizedRimHighlight(character: Model)
	local hl = character:FindFirstChildOfClass("Highlight") or Instance.new("Highlight")
	hl.DepthMode = Enum.HighlightDepthMode.Occluded
	hl.FillTransparency = 1
	hl.OutlineColor = Color3.fromRGB(255, 246, 220)
	hl.OutlineTransparency = 0.45
	hl.Adornee = character
	hl.Parent = character
end
```

## 5. 专属实机验收红线

1. **面部 360° 旋光零脏影**：将主方向光绕角色头部水平旋转 `360°`，核查鼻梁、人中、眼窝与下巴 **0 畸形锯齿自阴影**。
2. **灰阶图底分离与保饱和校验**：切换灰阶视图确认角色剪影与背景植被/建筑清晰分离；对比色彩确认无 ACES 导致的肤色发灰或色相崩坏。
3. **描边与内线全距洁净**：从常规玩法距离推近至特写，确认反面描边壳 **0 棱角裂口**、五官无杂乱黑线、内描线无马赛克锯齿。
4. **Roblox 跨图形 API 稳定**：在 Direct3D / Metal / Vulkan 与移动端低画质下验证风格化光影一致，确认零依赖 `FogColor` 溢出漏洞。

## 6. 人类开发者教学与实战来源

- **Junya Christopher Motomura (Arc System Works, GDC 2015) — *GuiltyGearXrd's Art Style : The X Factor Between 2D and 3D***：https://www.gdcvault.com/play/1022031/GuiltyGearXrd-s-Art-Style-The
  - 蒸馏要点：奠基性 GDC 演讲，确立 3D 拟 2D 角色自定义法线、艺术家主导阴影区域与无过滤内描线管线。
- **Yann Lacour (Sketchfab Blog) — *Art Spotlight: Here, at Last***：https://sketchfab.com/blogs/community/art-spotlight-here-at-last/
  - 蒸馏要点：完整复现 GG Xrd 实操细节：`0–1` 顶点色阴影阈值、分区平均法线、拉直 UV 无过滤内线与平滑法线反面描边壳。
- **Adrian Mendez (ArtStation) — *Genshin Impact Character Shader Breakdown [Unity URP]***：https://adrianmendez.artstation.com/projects/wJZ4Gg
  - 蒸馏要点：拆解《原神》风格 URP 着色器：`~0.1` 柔硬赛璐璐过渡、染色阴影插值、`R/G` 双通道面部 SDF、深度 Sobel 轮廓光与 Gran Turismo Tonemapper。
- **David Holland (80 Level) — *Meadows: Creating Stylized Nature in UE4***：https://80.lv/articles/meadows-creating-stylized-nature-in-ue4
  - 蒸馏要点：分享 `1–2` 色低噪点手绘底色、球形法线传递树叶卡片、`TwoSidedSign` 修正、`Shadow Filter Sharpen = 1` 与 LUT 调色。
- **Ariel Adasme (80 Level) — *Creating a Ghibli-Inspired Island in Blender, UE5 & Substance 3D***：https://80.lv/articles/creating-a-ghibli-inspired-island-in-blender-ue5-substance-3d
  - 蒸馏要点：演示吉卜力风半球法线树冠、朝上草叶法线、手绘视差天空球，以及“冷蓝补光 + 暖色主光”搭配 Lumen。
- **Amber Rutherford / Jumpeter (80 Level) — *Tutorial: Physically-Based Cel Shading In Unreal Engine 5***：https://80.lv/articles/tutorial-physically-based-cel-shading-in-unreal-engine-5
  - 蒸馏要点：介绍在 UE5 物理光照框架内兼顾干净赛璐璐色带与清晰描边的现代工作流。
- **Roblox DevForum — *How To: Cel Shading Effect***：https://devforum.roblox.com/t/how-to-cel-shading-effect/1472627
  - 蒸馏要点：记录并实证 `FogColor` 超限伪赛璐璐在 Vulkan/OpenGL/macOS、贴图地形与 `Atmosphere` 下的全部失效问题。
- **Polycount Community — *Convincing 3d that looks like 2d.... Wow***：https://polycount.com/discussion/121144/convincing-3d-that-looks-like-2d-wow/p8
  - 蒸馏要点：汇聚技术美术对 Normal Thief 法线传递、顶点色线宽与三渲二演进的实战验证。
