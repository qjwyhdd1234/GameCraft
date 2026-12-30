# Changelog

All notable changes to **GameCraft** are documented here.

> **Version numbering note**: Earlier releases used `v1.0.x` (up to `v1.0.9` during the Dreamcraft → GameCraft rebrand). Starting with `v0.10`, release numbering was normalized to `0.x` to accurately reflect active pre-1.0 development.

## [0.10.16] - 2026-12-30

### Added
- **全仓库三阶段工程体检（Wave 1–3）全面收口**：
  - **Wave 3 引擎与后端结构化治理（W3-C1 / W3-C2）**：统一多引擎 QA 失败诚实回报与资源生命周期保护，闭合 Godot 4 读回/校验链路；抽离共享文件持久化 `gas.engines._io`、Luau 公共转义 `gas.engines._luau` 与场景绑定抽象；拆分 `gas.routers`（`diagnostics` / `errors` / `multi_engine` / `network` / `sessions`）模块并移除已废弃的 `micro_ops.py`；Golden Eval 离线质量门禁扩展至 **26/26**（新增 `E23` 沙盒拒执、`E24` 四协议原生多模态透传、`E25` Godot 4 工程创建读回、`E26` 锁定文件防写拦截）。
  - **Wave 3 前端、CI 与构建卫生治理（W3-G1 / W3-G2）**：将 15,322 行 `frontend/src/styles.css` 按原始级联顺序拆分为 15 个可维护模块并清理 297 条死样式（构建产物 `index.css` 由 `351.43 kB` 降至 `318.49 kB`）；全站统一封装 `apiFetch` 收口 34 处裸 `fetch` 调用并移除死组件 `ModelPicker`；清理冗余图标与未引用文档图片（-3.4 MB）；`.github/workflows/windows-compat.yml` 补充 `push`/`pull_request` 自动门禁；`macos/build_mac_app.sh` 与 `build-macos.yml` 统一 `build_info.json` 身份契约并修复嵌套 venv 问题；`mcp_client/transport.py` 改为动态读取 `__version__`。
- **Wave 1–2 安全、稳定性与桌面端深度加固**：
  - 落地 17 项 P0 安全、更新器校验、沙盒边界与 CORS/Origin 隔离修复，以及 22 项 P1 运行时（Agent 并发/取消/账本）、SQLite/配置原子持久化、语音会话隔离与 Electron/WebView 桌面生命周期修复。

### Fixed
- 修复 `diagnostics_bundle.py` 在工程或数据目录位于用户 Home 目录之外（如 macOS `/var/folders/...` 或 Windows 非系统盘）时未脱敏 `<DATA_DIR>` / `<PROJECT_ROOT>` 的隐私边界问题。
- 双端 PyInstaller 打包配置（`release.yml` 与 `macos/build_mac_app.sh`）对称补齐 `gas.routers`、`gas.engines.adapters` 及 `gas.engines._io` / `_luau` 收集规则。
- 修复 `test_desktop_text_select.py` 在模块化 CSS 架构下仅扫描入口文件未解析 `@import` 的测试断言。

## [0.10.15] - 2026-12-30

### Added
- **Agent 核心运行时全面加固（Claude Code / Codex 架构对标）**：
  - 新增会话级抗断线流式中枢 `RunStreamHub`、`GET /api/chat/sessions/{id}/active-run` 与 WebSocket `attach`/`stream_attached` 无感重连续播协议，瞬时断线或页面刷新不再中断后台任务或误判 `unknown`。
  - 沙盒命令执行器支持实时增量 stdout/stderr 管道流式推送（`exec_output`）与 `godot4` 允许列表；`project.patch` 新增行号锚定编辑（CAS 保护）与失配附近带行号上下文诊断。
  - `native_loop.py` 彻底拉齐多模态视觉附件透传、`awaiting_approval` 暂停/恢复、上下文溢出自动压缩 + 会话重建重试，以及 `budget_report` / `suggestedEngine`。
  - 闭合 `operation.undo` 的 Godot 4 撤销链路，并将 `ReadOnlyWorkerPool` 正式接入双循环只读批次并发调度；前端新增一等 **Godot 4** 工程创建入口与视口支持。
- **Agent 排版与阅读体验重构**：统一语义时间线 `AgentTimeline` 与 3 层对话布局，修复 Vite CSS 级联顺序、macOS 字体抗锯齿、标题对比度与旧式 `【...】` 段落升级，支持 `+N -M` 文件 Diff 徽章。
- **电影级 J.A.R.V.I.S. 全息语音与唤醒体验**：
  - 采用 7 层 Three.js + 自定义 GLSL 着色器打造橙金色 3D 全息投影球体（熔金核心、5 层球面数据弧带、正交电路导管、2,600 粒子声波星云、96 柱 3D 音频均衡环与电影横向眩光），取代原 Emoji 图标并加入全息点火序幕过渡。
  - 默认升级为沉稳全息管家男声（`zh-CN-YunyangNeural` 调音 + Web Audio 全息声学 DSP 滤镜 + 5 档音色试听 + 后端 32 条 LRU 缓存），支持设置页随时重播引导。
  - 升级「贾维」本地唤醒与引导识别（短词 160ms 静音上下文填充、`language="zh"` 双通复核、SenseVoice 混码修复与自适应抗混叠 VAD），6 种男女音色 36 条实测召回率达 100%。

### Fixed
- 修复 `Stage4GodotAndHealth.test.tsx` 在 Node 22 CI 环境下向 `Response` 传入 jsdom `Blob` 触发 `object.stream is not a function` 的跨平台测试失败。
- 修复 `workspace_exec/runner.py` 在 Windows 下引用仅 POSIX 存在的 `signal.SIGKILL` 隐患。
- 修复 `sprite.build_map_assets` 精简 Schema 遗失 `grid?:int[][]` 嵌套整数数组类型与 `黑甲为主色` 唤醒词防误触边界。

## [0.10.14] - 2026-12-29

### Added
- **Agent 底层架构升级**：新增 Anthropic 3 断点滚动缓存（`system` / `tools` / `messages`）、续传动态上下文去重、`clear_tool_uses` 工具结果微压缩、Token 成本与用量账本全链路精准闭环（`knownTotalTokens` / `knownCacheSavedUsd`）、流式首字指标 `firstUserVisibleSec` 与批量域发现（`tools.describe(domains=[...])`）、跨会话长程进度续接，以及受控只读并发 Worker（`ReadOnlyWorkerPool` / `fanout_readonly`）。
- **AI 原生双模创意选项卡**：上线 `QuestionCard` 与原生 `user.ask` 双模工具闭环（含推荐项置顶、去重、`<think>` 剥离与密钥脱敏），支持空白会话一键「🎲 推荐创意」。
- **2D 精灵与音效创作闭环**：补齐确定性 `sprite2d` 图集生成与原位迭代、纯 Python/NumPy `sfx2d` 程序化音效合成、文件浏览器 WAV PCM 波形试听与版本历史，以及外部 MCP 生图落盘后一键去背/量化/切帧打包入库（`process_external_image_to_sprite`）。
- **桌面端可观测性与生态扩展**：新增特性进度账本面板、外部 MCP 可视化管理与 Godot 4 / 生图一键预设、微信/抖音小游戏 4MB 首包体积体检面板、内置混合 Godot 4 结构化引擎（`.tscn` CAS 编辑与静态断链体检 / 无头校验），以及 8 维度环境体检与一键脱敏诊断 ZIP 包（`build_redacted_diagnostics_zip`）。
- **质量与工程保障**：Golden Eval 硬门禁扩充至 16 项（新增 `E16_stage2_to_4_vertical_closure` 离线纵深核验 Stage 2–4 核心能力），并建立双 AI Worktree 零冲突协作规范 `AGENTS.md`。

## [0.10.3] — 2026-12-20

### Added
- **51 domain subtopic skills** across 7 disciplines (`modeling`, `level_design`, `gameplay`, `lighting_atmosphere`, `ui_hud`, `animation_vfx`, `audio`).
- **Model strength adaptation (`S1–S5+`)** routing and prompt trimming (`backend/gas/agent/model_strength.py`).
- **6-batch creator workbench**: `scene_transaction`, `map_editor`, `playable_template`, `asset_vfx_workbench`, `multi_engine_adapter`, `adaptive_builder`, plus `CreatorWorkbenchPane`, `EntityInspector`, and `RenderStage3D`.
- Independent macOS Apple Silicon (`arm64`) and Windows (`x64`) GitHub Release CI pipeline (`.github/workflows/release.yml`).

### Fixed
- Codex P0/P1 audit fixes: false promotion & rework tracking in evolution runner, map-to-modeling target lock & selector, `>64` part truncation guard, strict readback, targeted rollback, and negation routing false positives.
- Voice wake-to-first-command continuity, captions, confirmed navigation across engine switches, and workbench project isolation.
- YAML indentation in `.github/workflows/release.yml`.

## [0.10.2] — 2026-12-19

### Added
- L3 self-evolution workspace isolation, snapshot transactions, cold-boot recovery, and frontend rollback.
- Unified 4-protocol runtime policy (`OpenAI`, `Responses`, `Anthropic`, `Gemini`) with budget circuit breakers, 429 cooldowns, paired pruning, and per-model pricing.
- Open Cloud scope deduplication, resumable recovery, and GLB world bounding-box preflight validation.
- Legacy GitCode / `dreamcraft-studio` updater auto-migration to `github.com/qjwyhdd1234/GameCraft`.

## [0.10.1] & [0.10]

- Live 3D viewport streaming (`windows-capture` WGC on Windows, `Quartz` on macOS), semantic fly-to, and MobileSAM contour projection.
- Voiceprint-gated fused realtime voice engine (`Silero VAD` + `3D-Speaker` + `gemini-decision-2` + `Gemini Live`).
- Full macOS responsive HUD, WKWebView performance tuning, and GameCraft brand icon suite.

## [1.0.9] *(Legacy numbering)*

- Complete rebrand from Dreamcraft Studio to **GameCraft**, Liquid Glass UI refresh, and draggable Dynamic Island.
