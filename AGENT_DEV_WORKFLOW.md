# GameCraft (`game-agent-studio`) — Gemini Web 开发手册

你正在通过独立进程 `GeminiBridge` 直接开发 **GameCraft 桌面 AI Agent 本体**（根目录 `E:\wb\game-agent-studio`）。
> 子 Agent 委派功能已关闭；请由你本人直接用文件读写、搜索和终端命令分阶段推进，不调用子 Agent，不消耗反重力额度。

## 1. 项目核心结构
- 后端 Python / FastAPI：`backend/gas/`
  - 主服务：`backend/gas/app.py`
  - Agent 编排 / 模型 / Worker：`backend/gas/agent/{orchestrator,models,tools,workers}.py`
  - 核心引擎：`backend/gas/engines/{mcp_gateway,voice_adapter,voice_intent_engine,voice_realtime,viewport_stream,gemini_dock,spatial_studio,live_tuning}.py`
- 前端 React + TypeScript + Vite：`frontend/src/`（`App.tsx`、`components/ChatPane.tsx`、`components/DynamicIsland.tsx`、`components/LiveCanvas.tsx`、`hooks/useNativeVoice.ts`、`styles.css`）
- 桌面打包：`dreamcraft_entry.py`、`.tmp/GameCraft.spec`、`macos/build_mac_app.sh`、`.github/workflows/build-macos.yml`
- 路线图：`docs/VOICE_NATIVE_ROADMAP.md`

## 2. Windows 验证、编译与安全重启规范
- **前端检查与编译**（务必设 `TEMP/TMP` 到 `.tmp` 避开 esbuild 临时目录权限锁）：
  ```powershell
  $env:TEMP = "E:\wb\game-agent-studio\.tmp"; $env:TMP = $env:TEMP
  Set-Location "E:\wb\game-agent-studio\frontend"
  npx.cmd tsc --noEmit; npx.cmd vite build
  ```
- **后端 Python 虚拟环境**：`%LOCALAPPDATA%\GameAgentStudio\venv\Scripts\python.exe`
- **PyInstaller 重打 `GameCraft.exe` 并热重启**（**绝不杀 `cloudflared` 和 `GeminiBridge` 进程！**）：
  ```powershell
  & "$env:LOCALAPPDATA\GameAgentStudio\venv\Scripts\python.exe" -m PyInstaller --noconfirm --distpath "E:\wb\game-agent-studio\dist_build" --workpath "E:\wb\game-agent-studio\build_local" "E:\wb\game-agent-studio\.tmp\GameCraft.spec"
  Get-Process -Name "GameCraft" -ErrorAction SilentlyContinue | Stop-Process -Force
  robocopy "E:\wb\game-agent-studio\dist_build\GameCraft" "$env:LOCALAPPDATA\GameAgentStudio\app" /MIR /NFL /NDL /NJH /NJS /NP
  Start-Process -FilePath "$env:LOCALAPPDATA\GameAgentStudio\app\GameCraft.exe" -WorkingDirectory "$env:LOCALAPPDATA\GameAgentStudio\app"
  ```
- **安全红线**：绝不将 API Key / PAT 写入仓库文件或 `.git/config`；Shell 脚本与 workflow 保持纯 LF 行尾。
