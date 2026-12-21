# Changelog

All notable changes to **GameCraft** are documented here.

> **Version numbering note**: Earlier releases used `v1.0.x` (up to `v1.0.9` during the Dreamcraft → GameCraft rebrand). Starting with `v0.10`, release numbering was normalized to `0.x` to accurately reflect active pre-1.0 development.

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
