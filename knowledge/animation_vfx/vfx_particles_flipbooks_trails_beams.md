# 技能特效三层结构、ParticleEmitter、刀光 Trail/Beam 与序列帧 Flipbook（VFX Timing, Particles, Trails & Flipbooks）

本指南沉淀自 Riot Games《英雄联盟》官方 VFX 美术规范、实时特效经典设计原则以及 Roblox Studio `ParticleEmitter`、`Trail`、`Beam` 与序列帧 `Flipbook` 的工程实践。

## 1. 全流程步骤

1. **按三段式节奏（“快入慢出”）拆解技能生命周期**：
   - **前摇蓄力（Anticipation / Charge，0%–30%）**：范围预警、向内聚能或逐渐点亮，给玩家清晰读条提示（瞬发普攻可为 0%）。
   - **峰值爆发（Peak / Impact / Burst，10%–20%，约 0.05 s / 2 帧）**：最大轮廓、最亮焦点核心、最锐利可读形态；绝不做对称渐入渐出（会导致软绵绵无打击感）。
   - **消散余韵（Dissipation / Follow-through，50%–80%，约 0.5 s）**：通过明度、饱和度、透明度、尺寸与色相偏移逐步淡出，不遮挡后续战斗视线。
2. **先剪影后配色，建立主/次/微三层结构（Shape-Before-Color）**：
   - 先用单色平涂验证形状语义：尖锐/三角/碎片 = 危险与伤害；圆润/云团 = 治疗与柔和魔法；线形弧光 = 速度与方向。
   - 严格区分三层：**Primary 主层**（决定 AoE 范围与轮廓）、**Secondary 次层**（火花/环波丰富质感，尺寸绝不超过主层）、**Tertiary 微层**（点缀余烬/星点）。
3. **校准明度与饱和度层级（Visual Hierarchy）**：
   - 战斗特效的明度与饱和度应**高于角色与场景背景，但略低于 UI**。
   - 光效核心遵循 **近白焦点核 → 高饱和中间调 → 较暗外缘**，避免大面积 100% 纯白或 0% 纯黑导致团战过曝糊成一片，避免次层使用高不透明度互补色打架。
4. **精准选用 Roblox 发射模式与序列帧 Flipbook**：
   - **瞬发爆发**：将 `ParticleEmitter.Enabled = false`、`Rate = 0`，在命中/施法帧调用 `emitter:Emit(n)`（不传参默认发 16 颗）。
   - **序列帧贴图**：依据特效时长选用 `Grid2x2` / `Grid4x4` / `Grid8x8` 或 `Custom`（`FlipbookSizeX/Y` 支持 `1–64` 非正方形贴图），**每格四周必须留透明 Padding** 防止 Mipmap 采样串帧。爆炸/瞬发用 `OneShot`（帧率自动按 `Lifetime / 帧数` 覆盖），持续能量用 `Loop`，呼吸闪烁用 `PingPong`。
5. **配置武器刀光 `Trail` 与能量光束 `Beam`**：
   - **`Trail` 刀光**：`Attachment0` 挂刀柄/护手，`Attachment1` 挂刀尖；设合理 `Lifetime`（挥砍常用 `0.12–0.28 s`）与 `MinLength` 消除静止退化面片；按需选择 `TextureMode`（`Stretch` 拉伸、`Wrap` 平铺、`Static` 世界印记）。
   - **`Beam` 射线/弧光**：通过 `CurveSize0`/`CurveSize1` 沿挂点 `RightVector` 塑形三次贝塞尔曲线；确保 `Beam.Segments >= keypoints - 1`；同挂点叠多层光束时用微小 `ZOffset`（如 `0`、`0.01`、`0.02`）防止 Z-Fighting 闪烁。

## 2. 常青品质与审美标准

- **0.2 秒可读性（Instant Gameplay Readability）**：哪怕关闭所有贴图只看黑白剪影，玩家也能立刻分辨技能范围边界、飞行方向与危险等级。
- **快入慢出有爆发力**：爆发帧干脆利落，消散拖尾轻盈通透，不在屏幕中央留下一团发白的雾霾遮挡角色动作。
- **叠加光与暗烟各司其职**：电弧/火焰核心用高 `LightEmission` 发光，烟雾/灰尘/暗影锚点保持 `LightEmission = 0` 压住对比度，在白天亮地图依然清晰可见。
- **序列帧丝滑无串边**：透明边距充足、纹理分辨率克制，低内存移动设备上即便序列帧自动退化也有基础粒子轮廓兜底。

## 3. 量化参数与反模式

**技能特效三段式时长分配**：

| 阶段 | 占总时长比例 | 典型时长 | 视觉职责 |
| :--- | :--- | :--- | :--- |
| 前摇 / 蓄力（Anticipation） | **0%–30%** | 0 s（瞬发）或 0.3–1.5 s | 预警范围、向内聚能 |
| 爆发 / 峰值（Peak / Impact） | **10%–20%** | **~0.05 s**（约 2 帧） | 最大剪影、最亮焦点核、最锐利对比 |
| 消散 / 余韵（Dissipation） | **50%–80%** | **~0.5 s** | 明度/饱和/尺寸/透明度协同衰减 |

**Roblox Flipbook 网格与引擎硬上限**：

| 参数 / 网格类型 | 量化规范 / 上限 | 推荐场景与说明 |
| :--- | :--- | :--- |
| `Grid2x2`（4 帧） | 特效时长 **≤ 0.2 s** | 微型火花、极速命中闪光 |
| `Grid4x4`（16 帧） | 特效时长 **≤ 0.75 s**（1024² 下 256 px/帧） | 近景清晰爆炸、斩击冲击波 |
| `Grid8x8`（64 帧） | 特效时长 **> 0.75 s**（1024² 下 128 px/帧） | 丝滑烟雾循环、长效魔法消散 |
| `Custom`（`FlipbookSizeX/Y`） | 行列 `1–64`，支持非正方形/非 2 次幂 | 省显存矩形图集（如 4×8、16×4） |
| `FlipbookFramerate` 上限 | **≤ 30 FPS** | `OneShot` 模式下自动忽略，改由 `Lifetime` 决定 |
| 单张 Flipbook 贴图上限 | **≤ 1024 × 1024**（推荐 512 / 256） | 保护移动端显存，防低内存自动禁用 Flipbook |
| `ParticleEmitter.Rate` 上限 | 桌面 **400/s**；移动 **100/s** | 单发射器上限；`Lifetime` 引擎封顶 **20 s** |
| `Trail.Lifetime` / `Brightness` | `0.01–20 s`（默认 `2 s`）/ `0–10000` | 近战刀光建议 `0.12–0.28 s`，默认 2 s 过长 |
| `Beam.Segments` | 默认 `10`（必须 `>= 关键点数量 - 1`） | 关键点过多而段数不足会丢失颜色/透明度过渡 |

**常见反模式**：
- **无脑把所有粒子设为 `LightEmission = 1`**：叠加混合会把白天亮地图上的特效直接洗成一片惨白，且让黑色烟雾/暗影核心**完全隐形**。
- **Flipbook 贴图不留 Padding**：远距离 Mipmap 采样会把相邻帧的边缘像素渗入当前帧，产生难看的细线边框。
- **忽略 `LightInfluence` 的创建方式差异**：Studio 工具栏插入的 `ParticleEmitter` 默认 `LightInfluence = 1`，而代码 `Instance.new("ParticleEmitter")` 默认为 **`0`**（且 `Brightness` 仅在 `LightInfluence == 0` 时生效）。

## 4. 当前阶段（S1–S3）避坑要点

- **S1 — `LightEmission = 1` 惨白过曝与暗烟隐形**：烟雾、尘土、焦黑碎片必须用 `LightEmission = 0`（正常混合），仅火芯/电光/能量核使用高 `LightEmission` 并配暗色底层烟雾托底。
- **S1 — `Trail` / `Beam` 挂点缺失或不在 `Workspace`**：`Attachment0`/`Attachment1` 任一缺失即彻底不渲染；挥砍中途更换 `Trail.Attachment0/1` 会立刻清空现有拖尾；`Beam` 及其两个挂点必须全部位于 `Workspace` 内。
- **S2 — 移动端低内存自动关闭 Flipbook**：低端手机在内存吃紧时会自动停用 Flipbook，务必复用共享贴图、把单张控制在 512²–1024² 以内，避免每个技能独享一张 1024² 图集。
- **S2 — 用 `Enabled = true` 代替 `Emit(n)` 做瞬发打击**：依赖 `task.wait(0.05)` 再关 `Enabled` 会受帧率波动影响导致每次发射数量不均；瞬发技能一律用 `emitter:Emit(count)`。
- **S3 — 忘记显式设置 `LightInfluence`**：脚本 `Instance.new("ParticleEmitter")` 时务必显式写明 `LightInfluence` 与 `Brightness`，不要依赖默认值。

**黄金代码片段（Luau — 三层结构瞬发技能爆发 + 武器刀光控制）**：
```luau
-- 瞬发打击特效：主层闪光（叠加）+ 次层暗烟（正常混合防过曝）+ 飞溅火花
local function emitImpactThreeLayer(anchorPart: BasePart)
	local core = anchorPart:FindFirstChild("CoreBurst") :: ParticleEmitter?
	local smoke = anchorPart:FindFirstChild("DarkSmoke") :: ParticleEmitter?
	local sparks = anchorPart:FindFirstChild("Sparks") :: ParticleEmitter?

	if core then
		core.LightInfluence = 0
		core.LightEmission = 0.85
		core:Emit(1)
	end
	if smoke then
		-- 暗烟必须 LightEmission = 0，否则在叠加模式下会完全隐形
		smoke.LightEmission = 0
		smoke.LightInfluence = 0.5
		smoke:Emit(6)
	end
	if sparks then
		sparks.LightInfluence = 0
		sparks.LightEmission = 1
		sparks:Emit(10)
	end
end

-- 仅在武器挥砍有效帧窗口开启 Trail，并限制短拖尾避免遮挡视线
local function setSlashTrailActive(trail: Trail, active: boolean)
	trail.Lifetime = 0.18
	trail.MinLength = 0.05
	trail.Enabled = active
end
```

## 5. 专属实机验收红线

1. **明暗场景双清晰**：在白天强光草地与夜晚暗场景下分别释放技能，轮廓清晰可辨、无大面积死白过曝，暗色烟雾正常可见。
2. **三段节奏分明**：慢放检查爆发帧干脆（≤2–3 帧达到峰值）、余韵轻盈散去，且次层粒子尺寸不盖过主层 AoE 轮廓。
3. **刀光与光束无穿帮**：`Trail` 仅在挥砍窗口开启、无残留拖线或断裂；多层 `Beam` 无 Z-Fighting 闪烁。
4. **Flipbook 无串帧**：近景与远景观察序列帧边缘无相邻格线条渗出，帧率顺滑（≤30 FPS）。

## 6. 人类开发者教学与实战来源

- https://create.roblox.com/docs/reference/engine/classes/ParticleEmitter — Roblox 官方 `ParticleEmitter`（`Emit()`、`LightInfluence` 默认值差异、`Brightness`、`FlipbookFramerate` 30 FPS）API
- https://create.roblox.com/docs/effects/particle-emitters — Roblox 官方粒子与 Flipbook 指南（桌面 400/s 与移动 100/s 上限、20 s 寿命封顶、透明 Padding 与低内存自动停用）
- https://create.roblox.com/docs/reference/engine/enums/ParticleFlipbookLayout — Roblox 官方 `Grid2x2`/`Grid4x4`/`Grid8x8`/`Custom` 布局枚举
- https://devforum.roblox.com/t/client-beta-optimize-your-particle-animations-with-custom-flipbook-layouts/4005128 — Roblox 官方 `Custom` 非正方形 Flipbook（1–64 行列）优化发布帖
- https://devforum.roblox.com/t/particles%E2%80%99-flipbook-release/2029388 — Roblox 官方粒子序列帧发布说明与显存建议
- https://create.roblox.com/docs/reference/engine/classes/Trail — Roblox 官方 `Trail`（`Lifetime`、`MinLength`、`MaxLength`、`TextureMode` 及切换挂点清空行为）API
- https://create.roblox.com/docs/effects/trails — Roblox 官方刀光/拖尾制作指南与挂点缺失注意事项
- https://create.roblox.com/docs/reference/engine/classes/Beam — Roblox 官方 `Beam`（三次贝塞尔 `CurveSize0/1`、`Segments >= keypoints - 1`、`ZOffset` 防闪烁）API
- https://www.merustack.com/en/blog/vfx-principles — 实时 VFX 核心原则（快入慢出 0–30%/10–20%/50–80%、先形状后颜色、防 `LightEmission=1` 过曝）
- https://www.scribd.com/document/384307037/LoL-Guide — Riot Games《英雄联盟》官方 VFX 美术规范（三层结构、明度饱和度层级与焦核对比）
- https://www.artstation.com/blogs/vfxapprentice/0l6e/how-style-guides-help-define-the-look-of-your-game-and-fx — VFX Apprentice 风格规范拆解（色彩明度层级与团战可读性）
- https://particlefx.studio/engines/roblox — Roblox Flipbook 网格选型对照（2×2/4×4/8×8 时长与单帧像素预算、暗烟 `LightEmission=0` 实践）
