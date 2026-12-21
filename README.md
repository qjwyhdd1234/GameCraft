<div align="center">

<img src="docs/images/hero-banner.png" alt="GameCraft — 跨平台 AI 3D 游戏开发导演台" width="100%" />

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
  <strong>简体中文</strong> &nbsp;|&nbsp; <a href="README.en.md">English</a>
</p>

<p>
  <strong>面向 Roblox Studio · Blender 5.2 · Forma(Sculta) · Open Cloud 的跨平台桌面 AI 导演台</strong><br />
  把「实时 3D 视口流」「MobileSAM 轮廓指哪改哪」「零误触声纹语音控场」与「51 个实战领域 Skill」融进一个透明液态玻璃工作台。
</p>

<p>
  <a href="https://github.com/qjwyhdd1234/GameCraft/releases/latest"><strong>下载最新版 v0.10.3</strong></a>
  &nbsp;·&nbsp;
  <a href="#快速安装与运行">快速上手</a>
  &nbsp;·&nbsp;
  <a href="#实机界面预览">界面预览</a>
  &nbsp;·&nbsp;
  <a href="CHANGELOG.md">更新日志</a>
  &nbsp;·&nbsp;
  <a href="https://github.com/qjwyhdd1234/GameCraft/issues">反馈问题</a>
</p>

</div>

---

## 为什么做 GameCraft？

现有的 AI 游戏开发工具通常只解决了拼图中的一块：

| 对比维度 | 引擎内置助手 (如 Roblox Assistant) | 通用 IDE + MCP (Cursor / Claude Code) | **GameCraft** |
| :--- | :---: | :---: | :---: |
| 跨引擎统一管线 (Roblox + Blender + Forma) | 单一引擎 | 需手动拼装 | **原生打通** |
| 实时 3D 视口流 (后台免切窗捕获) | 仅引擎内 | 无 | **WGC / Quartz 30–60 FPS** |
| 像素级轮廓点选 → 3D 坐标反投影 | 无 | 无 | **MobileSAM ONNX 本地推理** |
| 声纹门控 + 实时全双工语音控场 | 无 | 无 | **VAD + 3D-Speaker + Decision-2 + Gemini Live** |
| Open Cloud 免 Key 上云与场景事务回滚 | 部分 | 需手配 | **内置事务回滚 + 去重幂等** |
| 领域知识与模型强度自适应 | 无 | 靠手写 Prompt | **7 大领域 51 个子主题 Skill (S1–S5+)** |

---

## 实机界面预览

<table>
  <tr>
    <td width="50%">
      <img src="docs/images/workspace-overview.png" alt="GameCraft 主工作台" />
      <p align="center"><sub><b>统一时间轴 + 实机视口</b>：左侧实时记录每一步工具与文件改动，右侧随时点选、框选、对比并一键发给 AI。</sub></p>
    </td>
    <td width="50%">
      <img src="docs/images/voice-proposal-deck.png" alt="透明液态玻璃 A/B/C 语音方案台" />
      <p align="center"><sub><b>透明液态玻璃 A/B/C 方案台</b>：说出模糊想法即可生成 3 套可实机试看的方案，支持口语微调与秒级复原。</sub></p>
    </td>
  </tr>
  <tr>
    <td width="50%">
      <img src="docs/images/canvas-board.png" alt="无限资产看板与四视图" />
      <p align="center"><sub><b>无限资产看板 + 灵动岛</b>：集中管理概念图、四视图汇总板、拆解参考与进度帧，支持一键引用续改。</sub></p>
    </td>
    <td width="50%" align="center">
      <img src="docs/images/dynamic-island-voice.png" alt="可拖拽灵动岛与原生实时语音" width="68%" />
      <p align="center"><sub><b>可拖拽灵动岛 + 融合语音引擎</b>：支持「融合全速 / 纯本地 / 纯 Live」与 <code>4 Live / 3.8 Live / 3.1 Live</code> 热切换。</sub></p>
    </td>
  </tr>
</table>

---

## 核心能力（v0.10.3）

- **实时 3D 视口流与空间锚定**：Windows 采用 `windows-capture`（WGC）、macOS 采用 `Quartz` 后台直捕 Roblox Studio；自动裁切纯净 3D 画面，叠加 **MobileSAM ONNX**（DirectML / CoreML 本地加速）实现单击/框选轮廓反投影 3D 世界坐标与语义飞镜。
- **零误触声纹实时语音**：`Silero VAD` + `3D-Speaker` 主人声纹分离 + `gemini-decision-2` 零输出门控（旁人闲聊自动静默），短指令本地毫秒级直控，复杂创作无缝切换 `Gemini Live` 全双工热窗；外部语音端连入 `/mcp-voice` 时内置麦自动退让。
- **Open Cloud 免 Key 上云**：依托 Studio 本地登录态直接调用 Open Cloud 资产上传（`.glb` / `.fbx` / `.rbxm` / 贴图 / 音频）、审核轮询与自动入景，内置作用域去重、断点恢复与高危操作二次确认。
- **51 个领域实战 Skill + 模型强度自适应**：覆盖建模、关卡设计、玩法逻辑、光影氛围、UI/HUD、动画 VFX、音频 7 大领域 51 个子主题 Skill，按当前模型能力自动执行 `S1–S5+` 路由与提示词裁剪。
- **6 批次创作者工作台**：内置 `scene_transaction`（含 >64 部件截断保护、严苛回读与定向回滚）、`map_editor`、`playable_template`、`asset_vfx_workbench`、`multi_engine_adapter` 与 `adaptive_builder` 全套模块化工作台。
- **多通道模型与 MCP 网关**：支持 Antigravity CLI、Codex CLI、Claude Code、CC Switch 自动同步、OpenAI / Anthropic / Gemini 兼容 API 以及独立本地 MCP 网关直连 Gemini 网页端。

---

## 系统架构

```mermaid
flowchart LR
    U["创作者（语音 / 点击轮廓 / 对话）"] --> UI["React 液态玻璃工作台 & 灵动岛"]
    UI --> VS["实时 3D 视口流<br/>WGC / Quartz + MobileSAM ONNX"]
    UI --> VR["融合实时语音引擎<br/>VAD · 3D-Speaker · Decision-2 · Live"]
    UI --> CP["FastAPI 控制面 & 自适应路由<br/>S1–S5+ · 51 Domain Skills"]
    VR --> VA["9 大语音语义原语<br/>/mcp-voice · /ws/voice-agent"]
    VA --> CP
    CP --> TX["场景事务 & 自进化护栏<br/>Checkpoints · Diff · Rollback"]
    TX --> RS["Roblox Studio MCP<br/>& Open Cloud"]
    TX --> BL["Blender 5.2 无头管线"]
    TX --> FM["Forma / Sculta 3D"]
```

---

## 快速安装与运行

### 方式一：下载开箱即用安装包（推荐）

前往 [**GitHub Releases (v0.10.3)**](https://github.com/qjwyhdd1234/GameCraft/releases/latest) 下载对应平台产物：

| 平台 | 文件 | 说明 |
| :--- | :--- | :--- |
| **macOS (Apple Silicon M1–M4)** | `GameCraft-0.10.3-macOS-arm64.dmg` | 拖入 `Applications` 即可；也提供 `.zip` 免镜像包 |
| **Windows 10/11 (x64)** | `GameCraft-0.10.3-win64.zip` | 解压后运行 `GameCraft/GameCraft.exe` |

<details>
<summary><strong>macOS 首次打开提示「已损坏」或「无法验证开发者」？</strong></summary>

当前构建采用本地 Ad-Hoc 签名，未购买 Apple 公证证书。首次拖入 `Applications` 后在终端执行一次即可正常打开：

```bash
xattr -cr /Applications/GameCraft.app
```

若系统询问「麦克风」或「本地网络」权限，请点击允许以启用语音控场与 Studio 本地通信。

</details>

### 方式二：开发者源码运行

#### Windows (PowerShell)

```powershell
# 1. 克隆仓库
git clone https://github.com/qjwyhdd1234/GameCraft.git
cd GameCraft

# 2. 编译前端
cd frontend
npm ci
npm run build
cd ..

# 3. 安装后端依赖并启动
pip install -e ./backend
python dreamcraft_entry.py
```

#### macOS (Apple Silicon / M4)

```bash
brew install python@3.12
git clone https://github.com/qjwyhdd1234/GameCraft.git
cd GameCraft

# 一键打包原生 GameCraft.app + .dmg
bash macos/build_mac_app.sh

# 或免打包直接运行
bash macos/直接免打包运行_Mac.command
```

<details>
<summary><strong>目录结构速览</strong></summary>

```text
GameCraft/
├── backend/gas/          # FastAPI 后端、Agent 编排、语音/视口/事务/Open Cloud 引擎
├── backend/tests/        # 领域 Skill、事务回滚、语音与工作台回归测试
├── frontend/src/         # React + TypeScript + Vite 液态玻璃工作台与灵动岛
├── knowledge/            # 7 大领域 51 个子主题实战经验 Skill
├── evolution/            # 运行时策略与自进化护栏配置
├── macos/                # macOS Apple Silicon 打包与启动脚本
├── .github/workflows/    # macOS arm64 + Windows x64 双端自动发布 CI
└── docs/                 # 路线图、交接文档与界面图集
```

</details>

---

## 路线图

- [x] **M1 · AI 原生语音直控端口**：9 大语义原语、3 通道接入（HTTP MCP / WS / Stdio）、A/B/C 液态玻璃方案台与外部语音互斥
- [x] **M2 · 实时 3D 视口流**：WGC / Quartz 后台免切窗捕获、3D 射线点选、语义飞镜与部位聚焦
- [x] **M3 · 融合实时语音引擎**：本地声纹门控 + `gemini-decision-2` 零误触判别 + `Gemini Live` 热窗与多 Key 轮换
- [x] **6 批次工作台 + 51 Skill 自适应**：场景事务、地图编辑器、可玩模板、VFX/资产工作台、S1–S5+ 模型强度路由
- [ ] **macOS ScreenCaptureKit 全帧率升级** 与跨端自更新校验签名增强
- [ ] **多引擎深水区扩展**：进一步打通 Godot / Unity 实机视口与自动化验证闭环

---

## 参与贡献与安全

- 欢迎通过 [Issues](https://github.com/qjwyhdd1234/GameCraft/issues) 反馈 Bug 或提出功能建议，提 PR 前请先阅读 [CONTRIBUTING.md](CONTRIBUTING.md)。
- **安全声明**：请勿在 Issue / PR / 配置中上传任何 API Key、PAT、OAuth Token 或私有凭证。详见 [SECURITY.md](SECURITY.md)。

## 开源协议

本项目基于 [**Apache License 2.0**](LICENSE) 开源。

<div align="center">
  <sub>Made for creators building living 3D worlds faster with AI. 如果这个项目对你有帮助，欢迎点一颗 ⭐ Star！</sub>
</div>
