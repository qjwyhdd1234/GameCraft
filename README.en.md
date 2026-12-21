<div align="center">

<img src="docs/images/hero-banner.png" alt="GameCraft — Cross-Platform AI 3D Game-Dev Director Console" width="100%" />

<br />

<p>
  <a href="https://github.com/qjwyhdd1234/GameCraft/releases/latest">
    <img src="https://img.shields.io/github/v/release/qjwyhdd1234/GameCraft?style=flat-square&color=3b82f6&label=Release" alt="Latest Release" />
  </a>
  <a href="https://github.com/qjwyhdd1234/GameCraft/actions">
    <img src="https://img.shields.io/github/actions/workflow/status/qjwyhdd1234/GameCraft/release.yml?style=flat-square&label=CI" alt="CI Status" />
  </a>
  <img src="https://img.shields.io/badge/macOS-Apple%20Silicon%20M1--M4-000000?style=flat-square&logo=apple&logoColor=white" alt="macOS Apple Silicon" />
  <img src="https://img.shields.io/badge/Windows-10%2F11%20x64-0078D6?style=flat-square&logo=windows&logoColor=white" alt="Windows x64" />
  <a href="LICENSE">
    <img src="https://img.shields.io/badge/License-Apache--2.0-22c55e?style=flat-square" alt="Apache-2.0 License" />
  </a>
  <a href="https://github.com/qjwyhdd1234/GameCraft/stargazers">
    <img src="https://img.shields.io/github/stars/qjwyhdd1234/GameCraft?style=flat-square&color=f59e0b" alt="GitHub Stars" />
  </a>
</p>

<p>
  <a href="README.md">简体中文</a> &nbsp;|&nbsp; <strong>English</strong>
</p>

<p>
  <strong>Cross-Platform AI Director Console for Roblox Studio · Blender 5.2 · Forma (Sculta) · Open Cloud</strong><br />
  Unifying live 3D viewport streaming, MobileSAM pixel-to-3D spatial grounding, voiceprint-gated realtime voice, and 51 domain skills inside one translucent Liquid Glass desktop studio.
</p>

<p>
  <a href="https://github.com/qjwyhdd1234/GameCraft/releases/latest"><strong>Download v0.10.3</strong></a>
  &nbsp;·&nbsp;
  <a href="#quick-start">Quick Start</a>
  &nbsp;·&nbsp;
  <a href="#screenshots">Screenshots</a>
  &nbsp;·&nbsp;
  <a href="CHANGELOG.md">Changelog</a>
  &nbsp;·&nbsp;
  <a href="https://github.com/qjwyhdd1234/GameCraft/issues">Issues</a>
</p>

</div>

---

## Why GameCraft?

| Capability | In-Engine Assistants | General IDE + MCP | **GameCraft** |
| :--- | :---: | :---: | :---: |
| Unified Roblox + Blender + Forma pipeline | Single engine | Manual glue | **Built-in** |
| Background live 3D viewport stream | Engine-only | None | **WGC / Quartz 30–60 FPS** |
| Pixel contour → 3D world-space grounding | None | None | **Local MobileSAM ONNX** |
| Voiceprint-gated full-duplex voice directing | None | None | **VAD + 3D-Speaker + Decision-2 + Gemini Live** |
| Keyless Open Cloud upload & scene transactions | Partial | Manual setup | **Transactional rollback + dedup** |
| Model-strength adaptive domain knowledge | None | Hand-written prompts | **51 subtopic skills (S1–S5+)** |

---

## Screenshots

<table>
  <tr>
    <td width="50%">
      <img src="docs/images/workspace-overview.png" alt="GameCraft Workspace Overview" />
      <p align="center"><sub><b>Unified Timeline + Live Viewport</b>: Real-time tool traces, file diffs, and one-click spatial snapshot grounding.</sub></p>
    </td>
    <td width="50%">
      <img src="docs/images/voice-proposal-deck.png" alt="Liquid Glass Voice Proposal Deck" />
      <p align="center"><sub><b>Liquid Glass A/B/C Proposal Deck</b>: Turn fuzzy spoken ideas into 3 live-previewable options with instant revert.</sub></p>
    </td>
  </tr>
  <tr>
    <td width="50%">
      <img src="docs/images/canvas-board.png" alt="Infinite Asset Board & Dynamic Island" />
      <p align="center"><sub><b>Infinite Asset Board</b>: Organize concept art, 4-view turntables, and reference sheets with one-click follow-up edits.</sub></p>
    </td>
    <td width="50%" align="center">
      <img src="docs/images/dynamic-island-voice.png" alt="Draggable Dynamic Island Voice Console" width="68%" />
      <p align="center"><sub><b>Dynamic Island Voice Engine</b>: Switch between Hybrid / Local / Live modes and hot-swap <code>4 Live / 3.8 Live / 3.1 Live</code>.</sub></p>
    </td>
  </tr>
</table>

---

## Key Features (v0.10.3)

- **Live 3D Viewport Stream & Spatial Grounding**: Background capture via `windows-capture` (WGC) on Windows and `Quartz` on macOS, auto-cropped to the pure 3D viewport with local **MobileSAM ONNX** (DirectML / CoreML) contour picking, 3D raycast projection, and semantic camera fly-to.
- **Zero-False-Trigger Realtime Voice**: `Silero VAD` + `3D-Speaker` owner voiceprint + `gemini-decision-2` gate ignores bystander chatter, executes short commands locally, and escalates creative direction to `Gemini Live`. Automatically yields when an external voice controller connects via `/mcp-voice`.
- **Keyless Roblox Open Cloud Pipeline**: Upload `.glb`, `.fbx`, `.rbxm`, images, and audio directly through Roblox Studio's local login session with polling, auto-insertion, deduplication, and high-risk confirmation gates.
- **51 Domain Subtopic Skills & S1–S5+ Model Adaptation**: Covers modeling, level design, gameplay, lighting/atmosphere, UI/HUD, animation/VFX, and audio—automatically routed and trimmed based on active model strength.
- **6-Batch Creator Workbench**: Includes `scene_transaction` (>64-part truncation protection, strict readback, targeted rollback), `map_editor`, `playable_template`, `asset_vfx_workbench`, `multi_engine_adapter`, and `adaptive_builder`.
- **Multi-Provider & MCP Gateway**: Works with Antigravity CLI, Codex CLI, Claude Code, CC Switch, OpenAI/Anthropic/Gemini-compatible APIs, and local MCP bridging to Gemini Web.

---

## Architecture

```mermaid
flowchart LR
    U["Creator (Voice / Contour Pick / Chat)"] --> UI["React Liquid Glass Studio & Dynamic Island"]
    UI --> VS["Live 3D Viewport Stream<br/>WGC / Quartz + MobileSAM ONNX"]
    UI --> VR["Fused Realtime Voice<br/>VAD · 3D-Speaker · Decision-2 · Live"]
    UI --> CP["FastAPI Control Plane & Router<br/>S1–S5+ · 51 Domain Skills"]
    VR --> VA["9 Voice Semantic Primitives<br/>/mcp-voice · /ws/voice-agent"]
    VA --> CP
    CP --> TX["Scene Transactions & Guardrails<br/>Checkpoints · Diff · Rollback"]
    TX --> RS["Roblox Studio MCP<br/>& Open Cloud"]
    TX --> BL["Blender 5.2 Headless"]
    TX --> FM["Forma / Sculta 3D"]
```

---

## Quick Start

### Prebuilt Releases (Recommended)

Download the latest build from [**GitHub Releases (v0.10.3)**](https://github.com/qjwyhdd1234/GameCraft/releases/latest):

| Platform | Asset | Notes |
| :--- | :--- | :--- |
| **macOS (Apple Silicon M1–M4)** | `GameCraft-0.10.3-macOS-arm64.dmg` | Drag into `Applications`; `.zip` archive also provided |
| **Windows 10/11 (x64)** | `GameCraft-0.10.3-win64.zip` | Extract and launch `GameCraft/GameCraft.exe` |

<details>
<summary><strong>macOS Gatekeeper notice on first launch</strong></summary>

Builds are locally ad-hoc signed. If macOS reports the app as damaged or unverified, run once in Terminal:

```bash
xattr -cr /Applications/GameCraft.app
```

Grant **Microphone** and **Local Network** permissions when prompted for live voice and local Studio communication.

</details>

### Run From Source

#### Windows (PowerShell)

```powershell
git clone https://github.com/qjwyhdd1234/GameCraft.git
cd GameCraft
cd frontend; npm ci; npm run build; cd ..
pip install -e ./backend
python dreamcraft_entry.py
```

#### macOS (Apple Silicon)

```bash
brew install python@3.12
git clone https://github.com/qjwyhdd1234/GameCraft.git
cd GameCraft
bash macos/build_mac_app.sh
```

---

## Roadmap

- [x] **M1 · AI-Native Voice Port**: 9 semantic primitives across HTTP MCP, WebSocket, and stdio with Liquid Glass A/B/C proposal deck
- [x] **M2 · Live 3D Viewport Stream**: WGC / Quartz background capture, 3D raycast picking, and semantic camera focus
- [x] **M3 · Fused Realtime Voice**: Voiceprint gating + `gemini-decision-2` + `Gemini Live` multi-key failover
- [x] **6-Batch Workbench + 51 Adaptive Skills**: Scene transactions, map editor, playable templates, VFX/asset workbench, S1–S5+ routing
- [ ] **macOS ScreenCaptureKit** upgrade & signed release verification
- [ ] Deeper **Godot / Unity** live viewport & automated playtest adapters

---

## Contributing & Security

- Bug reports & ideas: [GitHub Issues](https://github.com/qjwyhdd1234/GameCraft/issues) · PR guide: [CONTRIBUTING.md](CONTRIBUTING.md)
- Never commit API keys, PATs, or OAuth tokens. See [SECURITY.md](SECURITY.md).

## License

Licensed under the [**Apache License 2.0**](LICENSE).
