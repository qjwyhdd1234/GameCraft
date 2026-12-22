# GameCraft · 制作完检验截图、玩法与动态动作硬门禁

> 本规则对**地图场景、3D 建模、模型动作/特效、玩法逻辑与 UI 交互**统一生效，交付必带可复查证据，严禁未核验盲夸完成。

## 1. 通用红线与一票打回
- **未框选局部轮廓 = 默认整个板块**：未框选局部小轮廓或选区 ≥42% 画面时，目标一律为整个板块，严禁缩小成中心单个小部件。
- **清场与自检**：截屏无杂乱线框，锁定参考机位优先用 `preset="reference_match"`。出图/动图后必须自检：无 `>0.75 stud` 悬空漏底、无穿模白模/反法线、无死黑或溢白；玩法/UI 须 **0 Error / 0 Infinite yield** 且无遮挡；动作过渡自然无反折穿胸。有硬伤先修再交卷。
- **停滞止损**：冷眼视觉评审连续 2 轮涨幅 `<1.0` 或同一缺陷未愈时，停止微调，切架构重构或弹 `ask_user` 拍板。

## 2. 四类交付必拍检验套装
- **A. 地图与场景**：必调 `studio_capture_snapshot(multi_angle=True, scope="sector")` 走统一复杂地形 4 视角环拍（`0°/+90°/+180°/+270°`，后端自动处理海岛/大陆/室内/盆地与防遮挡）；锁定参考机位补 `reference_match`，必要时补 `eye_level` / `closeup` 与 `studio_audit_scene`。
- **B. 静态 3D 模型**：离线导出必跑 `qa_check_model(path=..., deep_audit=True)` 干净回读（0 破洞/反法线/浮件）+ 左参考右多视角对比图（兜帽/长裙补低角仰拍）；Studio 内必调 `studio_isolate_render_model` 棚拍四视图 + 实景尺度图。
- **C. 动作 / 动画 / 特效**：禁止仅用 1 张静止图验收！画布仅支持 `.png/.webp/.gif/.mp4/.glb`，**严禁放 `.html`**。Studio 实机动态必调 `studio_capture_motion_preview` 输出循环动图（WebP）+ 2×4 关键帧条图。
- **D. 玩法与 UI**：禁止仅静读脚本宣称完成！Edit 模式读热更 `ModuleScript` 必用 `local tmp = mod:Clone(); local m = require(tmp); tmp:Destroy()` 绕过缓存。完成后必调 `studio_verify_gameplay` 进真实 Playtest 验证首屏排版、交互动作对比与 **0 控制台报错**。
