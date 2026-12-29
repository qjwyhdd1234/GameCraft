# GameCraft · 2D 像素美术与精灵表生产规范

> 本指南适用于 Web、微信小游戏、抖音小游戏及 2D UI 图标/精灵开发；所有 2D 生成与后处理均由模型决策参数、由受控确定性工具执行并过硬 QA 门禁。

## 1. 声明式 `PixelSpec` 创作原则（省 Token 且高稳定）
- **优先图层化 + 对称镜像**：把角色拆分为 `plume/hair`、`head/helmet`、`torso/cape`、`weapon`、`legs` 等语义图层；对称躯干直接开 `mirrorX: true`，只需描述半边坐标。
- **动作动画用帧差量（`frames[].offsets`）**：同一角色待机/走/跑/攻击保持共享图层，每帧仅调整四肢或饰品位移与显隐（4–8 帧即可表达清晰循环），避免重复重写整套几何。
- **精细特征用 `pixel_stamp`**：眼睛、徽章、武器护手等 4×4–12×12 局部细节用字符点阵贴片表达，兼顾像素精度与低 Token 成本。
- **局部改稿优先同 `assetId` 原位迭代**：修改颜色、羽饰或某一条肢体时，传 `assetId` + `baseVersion` + `palette`/`layerPatches`，不要推倒新建重复草稿。

## 2. 像素风与精灵表硬指标
- **色板收敛**：单角色 16×16–64×64 像素精灵建议控制在 **8–24 色**（QA 硬上限默认 32 色），明暗遵循“暗部偏冷、亮部偏暖”的色相偏移。
- **二值透明与外描边**：像素模式严禁抗锯齿半透明晕边（`0 < alpha < 255`）；用 1px 深色外描边（非纯黑，推荐 `#1a1c2c` / `#221c2a`）保证在亮暗背景上都清晰可读。
- **脚底居中锚点（`bottom_center`）**：平台跳跃与俯视角色统一对齐脚底中线，防止切帧时角色左右飘移或上下抖动。

## 3. 外部原图 / 杂底帧后处理流（`sprite.process_sheet`）
1. 原图统一保留只读不覆写；背景去背优先 `keyBackground.mode = "corner_auto"`（边缘连通域抠图，不误伤角色内部同色高光）。
2. 多帧统一走共享调色板量化（`maxColors`）与 `alignAnchor = "bottom_center"`，确保帧间色彩一致且无跳动。
3. 导出 `web_atlas`（`sheet.png` + `animation.json`）供 Web/Phaser/Canvas 直接加载，按需加导出 `aseprite` 或 `godot`（`SpriteFrames` `.tres`）。

## 4. 可直接照搬的 `PixelSpec` 动画与原位改色范式
- **首次生成动画精灵**：同时提供 `palette`、`layers`（每个图层含 `name` + `ops`）与 `frames`（每帧用 `offsets: {layerName: [dx, dy]}` / `hideLayers` / `showLayers` 驱动位移，`layerName` 必须与 `layers[].name` 一致）；≥2 帧时会自动打包 `sheet.png` 与 `animation.json`。
- **原位改色或局部修改（2 步闭环）**：
  1. 若忘记 `assetId`/`versionId`/`palette`，直接调 `sprite.qa(path="assets/.../sheet.png")` 或 `sprite.qa(assetId="...")`，回执直接返回 `assetId`、`versionId`、`layerNames`、`frameNames`、`palette`。
  2. 调 `sprite.render_spec(assetId, baseVersion=versionId, palette={"plume": "#ffd700"}, layerPatches=[...])` 原位生成新版本，无需重建或扫描整目录。
