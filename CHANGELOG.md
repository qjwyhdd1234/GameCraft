# Changelog

All notable changes to **GameCraft** are documented here.

> **Version numbering note**: Earlier releases used `v1.0.x` (up to `v1.0.9` during the Dreamcraft → GameCraft rebrand). Starting with `v0.10`, release numbering was normalized to `0.x` to accurately reflect active pre-1.0 development.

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
