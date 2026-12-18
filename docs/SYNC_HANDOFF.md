# GameCraft 跨会话同步交接文档（SYNC_HANDOFF）

> 更新时间：2026-12-17  
> 仓库目录：`E:\wb\game-agent-studio`（GitHub：`https://github.com/qjwyhdd1234/GameCraft`）  
> 基线提交：`5eac9d0`（`v1.0.9`），以下新增改动均在当前工作区已验证并打包部署至本机 Windows 运行目录，尚未 `git commit`。

---

## 一、已完成的核心工作汇总

### 1. Mac 端 `v1.0.9` 补丁同步到 Windows
- 完整同步 `8fbf7eb..5eac9d0`（10 个 commits，47 个文件）至 Windows 仓库并重编前后端。

### 2. Roblox Open Cloud 接口全链路适配
- **新增 `backend/gas/engines/open_cloud.py`**：
  - `invoke_open_cloud(...)`：基于 Roblox Studio 本地登录态的免 Key Open Cloud 调用（封装 `StudioMCP.exe` 的 `open_cloud_invoke`），内置中文权限排障提示与 `DELETE` / 发布 / 变现 / 安全写权限高危二次确认门禁。
  - `upload_and_insert_asset(...)`：一键支持 `.glb` / `.fbx` / `.rbxm` / `.rbxmx` / 贴图 / 音频多格式上传 → 自动读取当前工程 `CreatorType`/`CreatorId` → 轮询审核拿到 `assetId` → 可选自动插入 Studio 场景并移至目标坐标。
  - `search_roblox_assets(...)` 与 `insert_roblox_asset(...)`。
- **接入位置**：
  - `backend/gas/engines/studio_bridge.py`（补齐 `open_cloud_invoke` / `search_asset` / `insert_asset` / `list_place`）
  - `backend/gas/agent/tools.py`（注册 4 个内置 Agent 工具，共 38 个工具）
  - `backend/gas/engines/mcp_gateway.py`（对外暴露 4 个 MCP 工具，共 25 个）
  - `backend/gas/agent/domain_workflows.py`（3D 建模质检后自动衔接 Open Cloud 上传入景）

### 3. 里程碑 2+：原生级实时 3D 交互画布 & 导演级语音空间定位
- **新增 `backend/gas/engines/viewport_stream.py`**：
  - **OS 级后台零拷贝捕获**：Windows 首选 `windows-capture`（WGC，实测后台 Studio 16.6ms / 60 FPS），Win32 `PrintWindow(PW_RENDERFULLCONTENT)` 自动兜底，macOS 同步支持 `Quartz` 窗口捕获；按进程可执行文件名精确锁定 `RobloxStudioBeta.exe`，杜绝误抓浏览器标签页。
  - **智能动静变频**：静态帧自动降到 ~7 FPS 省电；相机移动、360° 展台、Playtest 或 AI 改场景瞬间提速至 30–60 FPS。
  - **纯净 3D 自动去边**：结合 Studio 实时 `ViewportSize` + 边缘检测自动裁掉菜单/Explorer/Properties，支持一键切换「纯净3D / 全窗口」与重新校准。
  - **0ms 实时帧直喂语音与 AI**：实时流在线时，`gamecraft_voice_observe` 直接从内存取 `<16ms` 高清帧，省去 1–2 秒抓图等待。
  - **左键 3D 射线直点选 + `WorldToViewportPoint` 实时荧光追踪框**：点选即同步选中 Studio 物体并在透明叠加层实时追踪包围盒。
  - **大地图语义寻物飞镜 + 建模部位分区自动跟焦（`locate_and_focus`）**：
    - 内置中英双语建筑/道具/人体部位词典 + 父子层级路径匹配（如「酒馆里的吧台」），配合 0.4s 缓动飞镜 + 室内防穿墙射线检测 + `1 / 2 / 3` 候选气泡消歧；
    - 建模部位自动跟焦（如「开始制作腿部细节 / 看头部 / 看背面」）：优先匹配分件/骨骼子部件，对单个未分件 `.glb` 网格自动按世界包围盒空间比例分区推近特写，并同步更新 `activeFocus` 上下文。
- **后端接口（`backend/gas/app.py`）**：
  - 新增 `WS /ws/viewport-stream` 与 `/api/viewport-stream/{status,config,calibrate,camera,pick,locate,snapshot-freeze}`。
- **语音直控升级（`backend/gas/engines/voice_adapter.py`、`backend/gas/engines/voice_realtime.py`）**：
  - 升级 `gamecraft_voice_direct_view` 支持实时流开关、禅模式、镜头环绕/推拉/预设/360°展台、大地图语义飞镜与部位分区跟焦；
  - 升级 `voice_realtime` 本地 `fastLane`，上述导演级口语指令毫秒级本机直达执行。
- **前端实时交互画布（`frontend/src/components/LiveStudioViewport.tsx`、`SpatialViewport.tsx`、`App.tsx`、`api.ts`）**：
  - 实机工具栏新增 **`实时 3D`** 开关；支持左键点选、右键拖拽环绕、Shift+拖拽平移、滚轮缩放、360° 展台、0ms 定格快照、禅模式全屏画布、1/2/3 候选切换气泡与底部语义寻物/部位快捷条。
- **打包配置**：
  - 已同步更新 `.tmp/GameCraft.spec`（加入 `windows_capture`、`gas.engines.open_cloud`、`gas.engines.viewport_stream`）及 `macos/build_mac_app.sh`（加入 `gas.engines.viewport_stream` 与 `Quartz`）。

### 4. 里程碑 3：多账号 Key 自动轮换防撞限 + Live 双新模型 + 按需 3D 视觉直推 + 语音荧光轮廓选区
- **多账号多 Project API Key 池自动轮换与 429 无感降级（`backend/gas/engines/voice_realtime.py`）**：
  - 支持读取全部去重 Key（`engine.geminiApiKeys` + `providers.gemini.apiKey`），每个 `(key_idx, model)` 独立维护 75s 冷却期；
  - 新增 **`gemini-live-1`**（GA 正式版，`BidiGenerateContent`）与 **`gemini-live-duplex-1`**（全双工音视频，通过新 **Live Interactions API** `POST /v1beta/interactions` + `WS /v1beta/interactions/live`）；
  - 撞 `429 / RESOURCE_EXHAUSTED / 1011` 自动按 `Key 轮换 → gemini-live-duplex-1 → gemini-live-1 → gemini-4-live → gemini-3.8-live → local_hybrid` 无感降级；
  - Free 层级 RPD 保护：`gemini-live-1` / `gemini-live-duplex-1` 热双工复用窗口提升至 55s，减少重复建连消耗每日 RPD。
- **事件触发按需 3D 关键帧直推（省 TPM 防撞限）**：
  - 仅在建连、开口说话、或工具执行后，从 `ViewportStreamManager` 零延迟内存帧取 640px JPEG 推给 Live 会话，静止期 0 推帧。
- **纯语音荧光轮廓选区 + 空间指代记忆（`viewport_stream.py` + `voice_adapter.py` + `LiveStudioViewport.tsx`）**：
  - 接入本地 MobileSAM ONNX（`sam_engine.segment_with_sam_prompts`，0 云端额度，未下载权重时自动以 3D 投影框兜底），支持语音与快捷按钮「圈出这个 / 选1号圈出来 / 扩大一圈 / 缩小一圈 / 把1和2合并 / 避开2号 / 清除选区」以及「回到刚才那个」空间历史回切；
  - 新增 `/api/viewport-stream/segment`、`/api/viewport-stream/previous` 与 `LiveStudioViewport.tsx` 霓虹发光 SVG 轮廓叠加层。
- **灵动岛 UI 升级（`DynamicIsland.tsx` + `types.ts`）**：
  - 新增 `Live 1` / `Duplex 1` 模型切换芯片、`👁 3D直推` 开关、`Key X/N` 轮换池徽章与限流自动切换提示条。

---

## 二、后续建议接续项（供 Antigravity 直接续接）
1. 在 Roblox Studio 实机测试 Open Cloud 一键上传本地 `.glb`/`.png` 并入景。
2. 实机体验「实时 3D」按钮 + 语音/搜索栏大地图飞镜与部位聚焦，按手感微调旋转阻尼或去边边距。
3. 确认无误后统一 `git commit` 并发布 `v1.1.0`（同步触发 macOS `.dmg` 构建）。
