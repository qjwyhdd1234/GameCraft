# 风格化特效材质、溶解/能量盾、水波地面印记与高亮反馈（Stylized VFX Materials, Decals & Highlights）

本指南聚焦无需手写复杂 HLSL 也能在 Roblox Studio 落地的风格化特效材质craft：硬切剪影 vs 柔边透明、网格 UV 滚屏、溶解暗边防过曝、地面焦痕/水波印记、`EmissiveMask` 局部自发光、以及 `Highlight` 受击闪白池化方案。

## 1. 全流程步骤

1. **优先用“网格 + 滚屏纹理”替代重度粒子云**：
   - 能量护盾、地面魔法阵、水流波纹与冲击波环，优先用低面数自定义网格配 `Texture`（设置 `StudsPerTileU/V`，客户端用 `TweenService` 驱动 `OffsetStudsU/V` 循环滚动）或 `Beam`（`TextureSpeed` + `FaceCamera`），比堆叠大量半透明粒子更锐利且大幅降低 GPU 过绘。
2. **区分锐利硬切（Cutout）与柔边混合（Alpha-Blend）**：
   - 在 Roblox `SurfaceAppearance` 中，将 `AlphaMode = Enum.AlphaMode.Transparency` 时：
     - **`MeshPart.Transparency == 0`**：`ColorMap` 中不透明像素走深度写入遮挡路径，适合风格化锐利剪影、硬边溶解与植被。
     - **`MeshPart.Transparency >= 0.02`**：切换至平滑半透明混合路径，适合柔和渐变能量罩，但会损失精确遮挡与部分深度效果。
3. **采用灰度遮罩复用与通道思维（防重复上传多色贴图）**：
   - 绝不为红/蓝/绿技能分别上传 3 张彩色特效贴图；上传 **1 张灰度遮罩图**，运行时通过 `Color3` 或 `SurfaceAppearance.Color` 染色，最大化合批并省显存。
   - 风格化溶解与能量边缘不要单靠强 Bloom 堆亮度：配合**深色暗边轮廓（Dark Rim Gradient）+ 清晰噪点侵蚀**，确保在强光雪地与暗黑地牢下都保持高辨识度。
4. **地面打击印记与水波纹（`Decal` vs `Texture`）**：
   - 径向焦痕、裂纹、弹坑用 **`Decal`**（1:1 贴合部件面，配合 `Transparency` 淡出）。
   - 扩散水波、能量蜂窝护盾用 **`Texture`**（平铺 + UV 偏移滚动）。像素风格若启用 `ResampleMode = Enum.ResamplerMode.Pixelated`，务必按原生像素分辨率上传（该模式不压缩且不降采样，切忌预先放大上传）。
5. **精细校准局部自发光、`BloomEffect` 与 `Highlight` 受击闪白**：
   - 局部发光优先用 `SurfaceAppearance.EmissiveMaskContent`（黑无白满）配合 `EmissiveTint` 与 `EmissiveStrength`，避免整块部件改 `Neon` 造成大面积糊光。
   - 调整 `BloomEffect.Threshold`（`0` 全屏泛光，`1` 仅纯白泛光）、`Intensity` 与 `Size`，保证只让能量焦点泛光而不洗白天空与白色 UI。
   - 受击闪白、交互高亮、敌方轮廓使用 `Highlight` 池化复用（切换 `Adornee`），避免常驻禁用占用名额。

## 2. 常青品质与审美标准

- **跨光照环境稳定可读**：溶解特效、能量护盾与受击闪白在正午室外与午夜室内同样清晰，不因环境过亮“消失”或过暗“瞎眼”。
- **克制的泛光与局部高光**：`BloomEffect` 只点亮最核心的 5%–10% 能量高光，绝不让白墙、水面和 UI 文字集体发虚。
- **贴图轻量化与高复用**：标准 VFX 贴图控制在 `≤ 512×512`，次要贴图 `< 256×256`（`1024×1024` 占用的 GPU 显存是 `512×512` 的 **4 倍**），灰度图染色复用。
- **瞬时视觉反馈干净利落**：受击闪白（Hit-Flash）在 0.08–0.15 s 内干脆淡出，地面焦痕/裂纹按周期淡出回收，不无限堆积污染场景。

## 3. 量化参数与反模式

| 资源 / 参数 | 量化上限 / 阈值 | 行为与工程说明 |
| :--- | :--- | :--- |
| `Highlight` 客户端同时上限 | **255 个**（2025 年 11 月起从旧版 GLES2 的 **31 个**升级） | 超出部分静默不渲染；**`Enabled = false` 依然占用 1 个名额**，且每个高亮对象都增加独立 Draw Call |
| `SurfaceAppearance` 透明路径分界 | `MeshPart.Transparency == 0` vs `>= 0.02` | `0` 为硬切/深度遮挡路径；`>= 0.02` 为柔边混合路径 |
| VFX 贴图显存建议 | 常规 **≤ 512×512**；次要 **< 256×256** | `1024×1024` 显存开销 = `512×512` 的 **4×**（与 PNG 文件体积无关） |
| `BloomEffect.Threshold` | `0.0`（全泛光）– `1.0`（仅纯白泛光） | 挂在 `Lighting` 或 `CurrentCamera`，多个 `BloomEffect` 会叠加 |
| `EmissiveStrength` | 适度倍率 | 过高会钳位超出动态范围，色彩退化为惨白 |
| 技能地面预警时长 | **0.5 s – 2.0 s** | 依设计难度配置，随后在 `HIT` 帧切入高对比爆发 |

**常见反模式**：
- **把所有敌人/可交互物都预挂 `Highlight` 并设 `Enabled = false`**：即使关闭也会占满 255（或旧认知 31）槽位，导致真正需要高亮的 Boss 或受击闪白静默失效。
- **运行时试图修改 `SurfaceAppearance.ColorMap` / `EmissiveMaskContent`**：这些贴图属性受限或重建昂贵，应改为动画化 `Color`、`EmissiveStrength`、`EmissiveTint` 或切换预制好的 `SurfaceAppearance`。
- **把不相关的多张 VFX 贴图硬塞进一张大合图**：开启 Texture Streaming 时，只要屏幕用到其中一小块高清图，引擎就会被迫把整张大合图以最高分辨率加载进显存。

## 4. 当前阶段（S1–S3）避坑要点

- **S1 — `Highlight` 池化而非满图常驻**：全客户端维护一个固定小型池（如 16–32 个 `Highlight` 实例），受击闪白或瞄准高亮时借用并绑定 `Adornee`，淡出完毕立刻清空 `Adornee = nil` 归还池中（如长期不用可直接销毁）。
- **S1 — `BloomEffect` 低阈值洗白战斗画面**：`Threshold` 过低（如 `< 0.85`）且 `Intensity` 过高会导致 `Neon` 护盾和亮地面糊成一团白光；务必在白天强光场景下校准 `Threshold` 与 `Size`。
- **S2 — 同款特效重复上传多色贴图**：导致合批失效、显存翻倍；一律使用白/灰底 PNG 配合 `Color3` 染色。
- **S2 — 客户端做 UV 滚屏**：`Texture.OffsetStudsU/V` 的 `TweenService` 必须在**客户端**执行，严禁服务端驱动造成逐帧网络同步垃圾流量。
- **S3 — `ResampleMode.Pixelated` 误放大上传**：像素风格特效贴图必须以原生小尺寸（如 32×32、64×64）上传，因为 Pixelated 模式不压缩且不参与降采样流式加载。

**黄金代码片段（Luau — 客户端 `Highlight` 池化受击闪白 + `Texture` UV 滚屏能量盾）**：
```luau
local TweenService = game:GetService("TweenService")

-- 1) 池化 Highlight 受击闪白（绝不在所有怪物身上常驻 Enabled=false 的 Highlight）
local highlightPool: { Highlight } = {}
local function acquireHighlight(parent: Instance): Highlight
	local h = table.remove(highlightPool)
	if h then
		h.Parent = parent
		return h
	end
	local created = Instance.new("Highlight")
	created.DepthMode = Enum.HighlightDepthMode.Occluded
	created.Parent = parent
	return created
end

local function playHitFlash(target: Model, color: Color3, duration: number)
	local h = acquireHighlight(target)
	h.Adornee = target
	h.FillColor = color
	h.OutlineColor = color
	h.FillTransparency = 0.2
	h.OutlineTransparency = 0.0
	h.Enabled = true

	local tw = TweenService:Create(h, TweenInfo.new(duration, Enum.EasingStyle.Quad, Enum.EasingDirection.Out), {
		FillTransparency = 1,
		OutlineTransparency = 1,
	})
	tw:Play()
	tw.Completed:Once(function()
		h.Adornee = nil
		h.Enabled = false
		h.Parent = nil -- 移出渲染树并回收到池
		table.insert(highlightPool, h)
	end)
end

-- 2) 客户端 UV 滚屏能量护盾 / 水波纹
local function startScrollingTexture(tex: Texture, tileStuds: number, periodSec: number): Tween
	tex.StudsPerTileU = tileStuds
	tex.StudsPerTileV = tileStuds
	tex.OffsetStudsU = 0
	tex.OffsetStudsV = 0
	local tw = TweenService:Create(
		tex,
		TweenInfo.new(periodSec, Enum.EasingStyle.Linear, Enum.EasingDirection.InOut, -1),
		{ OffsetStudsU = tileStuds, OffsetStudsV = tileStuds }
	)
	tw:Play()
	return tw
end
```

## 5. 专属实机验收红线

1. **受击闪白稳定触发且零槽位泄漏**：同屏高频连击 50 次以上后，受击闪白每次必现；检查 `Workspace` 中无残留无主 `Highlight` 实例。
2. **明暗场景溶解与护盾清晰**：能量盾/溶解边缘在白天与夜间场景均有明确轮廓，不因 `BloomEffect` 过曝成纯白块。
3. **UV 滚屏流畅无网络带宽抖动**：护盾与地面水波纹在客户端丝滑循环滚动，服务端网络发送率不随特效数量飙升。
4. **贴图复用与尺寸合规**：检查 VFX 贴图以灰度染色为主，单张尺寸控制在 `≤ 512×512`（关键大阵 ≤ 1024²）。

## 6. 人类开发者教学与实战来源

- https://create.roblox.com/docs/reference/engine/classes/Highlight — Roblox 官方 `Highlight` API（255 客户端上限、`Enabled=false` 仍占槽位、`DepthMode`、`Fill/OutlineTransparency`）
- https://devforum.roblox.com/t/lights-camera-more-highlights/4061534?page=3 — Roblox 工程团队（2025 年 11 月）将 `Highlight` 上限从 31（GLES2 限制）提升至 255 的技术公告
- https://create.roblox.com/docs/reference/engine/classes/SurfaceAppearance — Roblox 官方 `SurfaceAppearance`（`AlphaMode` 在 `Transparency=0` vs `>=0.02` 的渲染路径差异、`EmissiveMaskContent`/`EmissiveStrength`/`EmissiveTint`）
- https://create.roblox.com/docs/parts/textures-decals — Roblox 官方 `Decal`/`Texture`、`OffsetStudsU/V` UV 滚屏、`ResampleMode.Pixelated` 与 Texture Streaming 指南
- https://create.roblox.com/docs/reference/engine/classes/BloomEffect — Roblox 官方 `BloomEffect`（`Threshold`、`Intensity`、`Size`）API
- https://create.roblox.com/docs/reference/engine/classes/Beam — Roblox 官方 `Beam`（`TextureSpeed`、`TextureMode`、`FaceCamera`、`LightEmission`）API
- https://create.roblox.com/docs/performance-optimization/improve — Roblox 官方贴图显存优化（1024² = 4× 512²、灰度染色合批）
- https://80.lv/articles/vfx-staples-shape-color-and-motion — 80 Level / Nordeus 风格化 VFX 拆解（三段式、通道打包、硬切 vs 混色、网格滚屏替代粒子云）
- https://realtimevfx.com/t/official-league-of-legends-vfx-style-guide/3392 — RealtimeVFX 收录的《英雄联盟》官方风格化 VFX 规范
- https://realtimevfx.com/t/hello-community-keeping-stylized-dissolve-shaders-readable-across-different-lighting/32340 — RealtimeVFX 跨光照风格化溶解可读性实战（暗边轮廓 + 噪点侵蚀替代纯 Bloom）
