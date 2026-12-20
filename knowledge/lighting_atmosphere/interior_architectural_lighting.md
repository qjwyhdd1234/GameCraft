# 专项 Skill：室内空间、地下城与建筑布光（Interior & Architectural Lighting）

> **适用场景**：室内建筑、地下城、洞穴、神殿、酒馆与密闭走廊布光。核心是将影视级**动机光（Motivated Lighting）、实用光源（Practicals）与防漏光工程规范**转化为 AI 可量化执行的墙厚封边、光源分组与冷暖分层方案。

## 1. 全流程步骤

1. **先封严建筑漏光，再摆第一盏灯**：
   - 严禁使用单面纸片墙体；所有外墙与楼板必须具备实体厚度，且场景道具不得穿出墙缝或地板接缝。
   - **Roblox 体素网格铁律**：Roblox 光照体素网格为 `4×4×4` studs，**`4` studs 墙体依然会漏室外天光**！室内/地牢外墙实测需至少 **`6` studs 厚**，或在室内转角沿全长补一根 **`2×2` studs 的 45° 倒角楔块（Wedge）** 阻断体素漏光。
   - 拆分室内外环境光：独立压低 `Lighting.Ambient`（室内遮蔽区），与 `Lighting.OutdoorAmbient`（室外天空区）解耦；在 UE5/Unity 中利用 Trigger Volume 或 Rendering Layers 隔离室内外探针与曝光。
2. **以可见实用光源（Practicals）锚定布光动机**：
   - 先沿功能点与路径布置玩家看得见的光源载体：火把、壁灯、吊灯、窗洞、发光符文、控制台屏幕。实用光源的首要任务是打破死黑背景并为戏剧主光提供“合理出处”。
   - **Roblox 光源选型对齐几何**：
     - `PointLight`（必须挂在精确定位的 `Attachment` 上，禁挂在大块 `BasePart` 几何中心）：用于火把、灯泡、火盆。
     - `SpotLight`（设 `Face` 与 `Angle` `0–180°` 锥角）：用于聚光灯、天窗光柱、廊灯、手电。
     - `SurfaceLight`（设 `Face` 与 `Angle` `0°` 直射至 `180°` 半球）：用于灯箱、屏幕、发光窗格、长条灯带。
   - 牢记 Roblox 中 `Brightness` 只提高中心亮度**不扩大 `Range`**；务必先按房间尺寸定 `Range` 防止穿透隔壁房间，再微调 `Brightness`。
3. **分层叠加主光 / 补光 / 轮廓光 / 反弹光角色**：
   - **主光（Key）**：确立空间方向与明暗节奏（如窗口斜射光、营火/壁炉主火光）。
   - **补光（Fill）**：对侧极低亮度冷色柔光，托起暗部层次防死黑。
   - **轮廓光（Rim / Kicker）**：勾勒角色、NPC 与关键交互物边缘，使其从深色石墙/木墙中跳出。
   - **反弹光（Bounce）**：在缺少实时全局光照时，用柔和二次光模拟地板与墙面漫反射。
4. **按引擎落地全局光照（GI）或低成本反弹光**：
   - **UE5 Lumen**：Lumen 自动解算无限漫反射与天空遮蔽，但极小极亮的自发光面会引发严重噪点——关键照亮区域务必使用显式 `Point`/`Spot`/`Rect` 光源；洞穴/大殿需调大 `Max Trace Distance` 防天光漏入，小幅启用 `Skylight Leaking` 托底暗部，并保持 `Diffuse Color Boost < 2.0`。
   - **Unity Baked / APV**：保障 Lightmap UV 不重叠且留足 Mipmap 边距；使用 Adaptive Probe Volumes（APV）时，用 `Rendering Layers` 分离室内外探针，调节 `Normal Bias`/`View Bias`、开启 `Leak Reduction Mode`，并在薄墙处放 `Probe Adjustment Volume (Invalidate Probes)`。
   - **Roblox（无实时多反弹 GI）**：用 **低 `Brightness`、宽 `Range`、`Shadows = false`** 的染色辅助光模拟墙地反弹，放置位置略微离开墙面法线，避免穿墙溢染隔壁或把走近的玩家照成白板。
5. **拉大冷暖色温对比并引导玩家视线**：
   - 用**暖色实用光池（`1,900–3,000 K`）**点亮门洞、宝箱、交战焦点与路径节点，周围用**冷色暗部/间接补光（`6,500–8,000 K` 低饱和灰蓝/黛紫）**包裹；拒绝把每个房间照成均匀惨白的超市日光灯。
6. **校准阴影偏移（Shadow Bias）与局部阴影预算**：
   - UE5 中微调 `Shadow Bias`、`Shadow Slope Bias` 与 `Ray End Bias` 消除灯罩自遮挡与悬浮阴影脱节。
   - 仅对英雄光源/主交战区光源开启 `Shadows = true`，小蜡烛/装饰灯关闭阴影或合并成单灯，保护移动端帧率。

## 2. 常青品质与审美标准

- **暗部与亮部同等重要**：光的职责是引导视线，暗的职责是保留张力与主次层级——绝不把室内所有角落平均打亮。
- **每束强光皆有视觉动机**：避免在空无一物的天花板中央悬空打强聚光灯；强光池旁必须可见窗洞、天窗、灯具或发光体。
- **角色走入灯光不溢染、不死白**：严控局域光 `Brightness` 与饱和度峰值，确保玩家角色站在火把或霓虹灯正下方时，皮肤与盔甲质感依然清晰、不丢失明暗立体感。

## 3. 量化参数与反模式

| 参数 / 场景指标 | 人类实测推荐值 / 区间 | 说明与来源依据 |
| :--- | :--- | :--- |
| 建筑室内物理照度（Unity PLU） | 卧室 `150–300 lux` · 书房/教室 `300–500 lux` · 厨房 `300–750 lux` · 浴室 `100–300 lux` · 商超 `750–1,000 lux`（固定曝光 `EV 4.5`） | 灯具流明预设：蜡烛 `12.5 lm`、装饰灯 `100 lm`、室内顶灯 `400–1,200 lm`（默认 `1,000 lm`） |
| 暖实用光 vs 冷暗部色温对比 | 烛火/火把 `1,900 K` · 白炽灯 `3,000 K` vs 阴天窗光/冷补光 `6,500–8,000 K` | 经典地牢/室内纵深对比，消除灰蒙泥泞感 |
| Roblox 室内防体素漏光墙厚 | **实测 ≥ `6` studs**（绝非流传的 `4` studs），或室内转角加 **`2×2` studs 45° 楔块** | 针对 `4×4×4` studs 体素光照网格，在 `Soft` 与 `Realistic` 下均有效 |
| Roblox 局域光参数参考 | 营火/壁炉示例：`Range = 48`、`Brightness = 2`、`Color = (255, 179, 73)`、`Shadows = true`；普通室内灯建议 `Brightness = 0.8–1.8`、`Range` 严格贴合房间半径 | `SpotLight.Angle` 最大 `180°`；`SurfaceLight.Angle` `0°–180°`；用 `Attachment` 精准偏移灯芯 |
| UE5 Lumen 室内约束 | `Diffuse Color Boost < 2.0`、`Ambient Occlusion Intensity = 0–1`、`Skylight Leaking` 仅作微弱兜底 | 洞穴/深室内调大 `Max Trace Distance` 防止天空光穿透 |

**反模式（Anti-Patterns）**：
- 在 Roblox 中用 `1–4` studs 薄墙搭建密闭地下城，导致室外正午阳光沿墙缝渗入发亮。
- 在 Unity/UE5 中使用单面墙或重叠 Lightmap UV，造成严重光斑渗透与接缝黑线。
- 给室内每根小蜡烛、小灯笼全开 `Shadows = true` 与高 `Brightness`，引发严重掉帧与角色过曝溢染。
- 把所有室内角落用高亮度 `Ambient` 拉平，彻底丧失立体感与方向引导。

## 4. 当前阶段（S1–S3）避坑要点

- **Roblox 光源挂错父级与穿墙溢出**：AI 常直接把 `PointLight` 塞进整面墙或巨大吊灯的 `BasePart` 中心，导致灯光被自身模型遮挡或穿透外墙。必须先建 `Attachment` 放在灯罩外 `0.3–0.5` studs 处再挂光源，并让 `Range` 小于房间到隔壁墙体的距离。
- **高饱和局域光染毁角色衣着**：AI 容易把火把/魔法灯设为纯红 `(255, 0, 0)` 或 `Brightness >= 4`，导致玩家走过时全身被染成一片死红/死白。局域光色相务必降低饱和度（偏向暖杏/淡冰蓝），`Brightness` 克制在 `0.8–2.2`。
- **Lumen / APV 漏光排查顺序错乱**：遇到漏光不要盲目调暗环境光，先查几何厚度、单面体与探针/体素边界。

**黄金 Luau 实操片段（Roblox 室内 `< 6 studs` 漏光墙厚巡检 + 局域光过曝/阴影预算审计）**：
```lua
-- 扫描室内建筑体块薄墙（<6 studs 易触发 4x4x4 体素漏光）与超标局域光源
local function auditInteriorLighting(root: Instance)
    local thinWalls, hotLights, shadowLights = 0, 0, 0
    for _, inst in ipairs(root:GetDescendants()) do
        if inst:IsA("BasePart") and inst.CanCollide and inst.Size.Y >= 8 then
            if math.min(inst.Size.X, inst.Size.Z) < 6 then thinWalls += 1 end
        elseif inst:IsA("PointLight") or inst:IsA("SpotLight") or inst:IsA("SurfaceLight") then
            if inst.Brightness > 2.5 or inst.Range > 56 then hotLights += 1 end
            if inst.Shadows then shadowLights += 1 end
        end
    end
    print(string.format("[InteriorAudit] ThinWalls(<6)=%d | HotLights=%d | ShadowLights=%d", thinWalls, hotLights, shadowLights))
end
```

## 5. 专属实机验收红线

1. **零体素/接缝漏光**：将室外调至正午强光（`ClockTime = 12`），关掉室内全部灯光后进入房间与地牢转角巡视，墙缝、天花板交界与地面边缘 **0 室外天光渗漏**。
2. **角色近灯不溢染**：操控穿浅色/金属盔甲的角色贴近最亮的火把/壁灯/屏幕，核查皮肤与盔甲高光无大面积死白裁切、衣着本色未被高饱和灯光完全吞噬。
3. **明暗层次与导视清晰**：开启灰阶/眯眼审图，确认出口门洞、关键机关与可通行路径位于清晰光池或高对比轮廓区，无“全屋一样亮”或“全黑找不到门”。
4. **阴影光源预算达标**：统计单视锥内同时可见的 `Shadows = true` 局域光源数量（移动端友好场景严格克制，小光源合并或关阴影），确保低画质回退到 `Soft` 时室内依然可读。

## 6. 人类开发者教学与实战来源

- **Chris Brejon — *Chapter 4: Light Categories (CG Cinematography)***：https://chrisbrejon.com/cg-cinematography/chapter-4-light-categories/
  - 蒸馏要点：界定 Practical Lights（实用光源）与 Key/Fill/Rim/Bounce 戏剧分工，强调光暗留白与动机布光。
- **Roblox DevForum (Elttob & Roblox Engineer zeuxcg) — *PSA: The common advice about light leaking is incorrect***：https://devforum.roblox.com/t/psa-the-common-advice-about-light-leaking-is-incorrect/429796
  - 蒸馏要点：实证 Roblox `4×4×4` studs 体素网格下 `4` studs 墙仍会漏光，给出 `≥ 6` studs 墙厚与 `2×2` studs 45° 转角楔块两种根治法。
- **Roblox Creator Hub — *Light sources* & *Global lighting***：https://create.roblox.com/docs/effects/light-sources 、https://create.roblox.com/docs/environment/lighting
  - 蒸馏要点：明确 `PointLight`/`SpotLight`/`SurfaceLight` 的 `Attachment` 挂载、`Angle` 锥角、`Brightness` 不扩 `Range` 特性及 `Ambient` vs `OutdoorAmbient` 分离。
- **Unity Manual — *Troubleshoot light leaking* & *Troubleshoot light leaks in Adaptive Probe Volumes***：https://docs.unity3d.com/6000.2/Documentation/Manual/troubleshooting-lightmapping-leaking.html 、https://docs.unity3d.com/6000.1/Documentation/Manual/urp/probevolumes-troubleshoot-light-leaks.html
  - 蒸馏要点：禁止单面墙与穿墙道具，规范 Lightmap UV 边距、APV `Rendering Layers` 隔离与 `Probe Adjustment Volume` 排错。
- **Epic Games (UE5 Docs) — *Lumen Global Illumination and Reflections* & *Directional Lights***：https://dev.epicgames.com/documentation/unreal-engine/lumen-global-illumination-and-reflections-in-unreal-engine 、https://dev.epicgames.com/documentation/unreal-engine/directional-lights-in-unreal-engine
  - 蒸馏要点：Lumen 室内 `Max Trace Distance` 防漏天光、`Diffuse Color Boost < 2.0`、`Skylight Leaking` 与阴影偏移（Shadow/Slope/Ray End Bias）调优。
- **Anton Yudintsev (GDC 2019) — *Scalable Real-Time Global Illumination for Large Scenes (PDF)***：https://media.gdcvault.com/gdc2019/presentations/Yudintsev_Anton_Scalable_Realtime_Global.pdf
  - 蒸馏要点：大规模实时 GI 中室内外辐照度体积分离与防漏光工程架构。
- **Game Developer / 80 Level — *Ghost of Tsushima Level Design Breakdown* & *The Plague-Master's Crypt***：https://www.gamedeveloper.com/design/level-design-breakdown-ghost-of-tsushima-gameplay-trailer 、https://80.lv/articles/the-plague-master-s-crypt-creating-a-stylized-environment-in-ue4
  - 蒸馏要点：用暖色光池与冷色暗部塑造地下城/室内导视焦点与空间叙事层次。
