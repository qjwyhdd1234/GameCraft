# GameCraft

跨平台本地游戏开发 AI 工作台（支持 **Windows 10/11** 与 **macOS Apple Silicon M1–M4**），面向 Roblox Studio / Blender 5.2 / Sculta(Forma) 提供可视化空间锚定、MobileSAM 轮廓识别、双速 Agent 运作流与 GitCode 自动更新。

## 核心能力

- **精准空间轮廓识别（方案 D）**：本地 MobileSAM ONNX（Windows DirectML / macOS Apple CoreML）+ Roblox Studio 自适应射线缓冲，单击贴合局部轮廓、框选贴合整体轮廓、彩色流动光带与 3D 坐标反投影。
- **双速 AI 运作流**：自动 / 快速 / 持续三档模式，内置硬验收门禁、Git + Studio 安全存档点、中途纠偏与独立视觉复审。
- **多模型统一调度**：无缝接入 Antigravity CLI、Codex CLI、Claude Code、CC Switch 自动同步与任意 OpenAI / Anthropic / Gemini 兼容 API。
- **GitCode 自动更新**：启动自动检查新版本（支持 GitCode Releases、Raw `version.json` 清单及源码 `git pull`），一键下载并重启生效。

## 快速运行

### Windows

```powershell
# 1. 构建前端
cd frontend
npm install
npm run build

# 2. 启动桌面工作台
cd ..
python dreamcraft_entry.py
```

### macOS (Apple Silicon / M4)

```bash
# 安装 Python 3.12（如未安装）
brew install python@3.12

# 方式一：一键打包原生 GameCraft.app + .dmg
bash macos/build_mac_app.sh

# 方式二：免打包直接运行
bash macos/直接免打包运行_Mac.command
```

## 自动更新发布流程（GitCode）

1. 更新 `version.json` 与 `backend/gas/__init__.py`、`backend/pyproject.toml` 中的版本号（例如 `1.0.1`）。
2. 提交并打标签推送到 GitCode：
   ```bash
   git add -A
   git commit -m "release: v1.0.1"
   git tag v1.0.1
   git push origin main --tags
   ```
3. 在 GitCode / GitHub 仓库的 **发行版 (Releases)** 页面创建对应 `v1.0.9` 发布，上传 `GameCraft-win64.zip` / `GameCraft-macOS-arm64.dmg`（或仅更新 `version.json`），客户端即自动收到更新提示并一键升级。
