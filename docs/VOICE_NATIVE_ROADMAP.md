# GameCraft「AI 原生语音直控、实时实机画布与零模式共驾」三里程碑蓝图

> 面向未来无鼠键实时语音交互时代的 GameCraft 核心演进蓝图。核心思想：**双接口架构（人看纯净画布，AI 走毫秒语义快车道）+ 唯一耳朵与嘴巴（外部 Skydive / Freefall 连入时内置麦自动静音退让，无外接时内置麦无缝顶上）+ 零模式无感体验（无护盾开关，靠本地声纹分离 + 旁人语境对照每句独立判定）**。

---

## 终极产品形态

1. **只留纯净实时画布 + 顶部透明液态玻璃灵动岛**：右侧（或禅模式全屏）直接看见 30–60 FPS 纯净 Roblox Studio 3D 实机世界（无杂乱菜单/Explorer 边框，Studio 藏在后台即可），画布正上方可无遮挡叠画语音分割荧光轮廓、1/2/3 编号框与 A/B/C 方案台。
2. **动嘴即可完成「模糊想法 → 视觉/实机发散 → 语音分割选区 → 拍板开发 → 实时插话/撤回」全闭环**：不必切回鼠标点击按钮或画轮廓，鼠标保留为可选兜底。
3. **唯一语音总控仲裁（绝不“语音操控语音”）**：
   - 外部实时语音软件（Skydive / Freefall / Opensky / Open-Skydive / localdive）连入 `/mcp-voice` 或 `/ws/voice-agent` 时，GameCraft **自动静音隐藏内置麦克风**，把耳朵和嘴巴 100% 交给外部总控，自己专注提供毫秒级游戏开发大脑、方案台与实时画布投影。
   - 无外部语音端在线时，GameCraft 灵动岛内置语音自动顶上，**底层调用完全同一套 9 原语大脑与画布投影**。

---

## 里程碑 1：语音直控大脑 + 模糊意图方案台 + 三通道接入（当前实施）

### 1.1 三通道统一接入（零影响现有 Gemini 网页 MCP 与常驻隧道）
- **通道 A｜精简 Voice MCP**：`http://127.0.0.1:47891/mcp-voice/{token}`
  - 同跑在 `47891` 隔离端口，免公网隧道即可本机常开，仅暴露 **9 个高度凝练语义原语（Schema < 2.5k tokens）**，附带禁用鼠标点屏的 `VOICE_MCP_INSTRUCTIONS`。
- **通道 B｜本地 HTTP + 实时双向 WebSocket 总线**：`http://127.0.0.1:47890/api/voice-agent/*` + `ws://127.0.0.1:47890/ws/voice-agent`
  - 供自研 Python/Swift/Node 客户端及里程碑 3 内置语音直连，支持事件主动推送（方案就绪、用户手点卡片回执、任务进度、急停广播）。
- **通道 C｜跨平台 Stdio 桥接**：`GameCraft.exe --voice-mcp-stdio`（及 macOS `GameCraft --voice-mcp-stdio`）
  - 在 `dreamcraft_entry.py` 顶层毫秒级拦截（纯 stdlib，零 WebView/FastAPI 启动开销），自动读取本机 `mcp_gateway_secret.json`，兼容所有仅支持 stdio 的 MCP 客户端。

### 1.2 9 大语音语义原语（快慢双速 + 双轨回包）
所有接口统一返回双轨结构：`spokenSummary`（1~2 句自然口语 ≤ 70 字，无文件路径/代码/Markdown）+ `spokenChoices` + `uiProjection` + `cursor`。

1. `gamecraft_voice_observe` — 极简态势快照（项目/会话/Studio 在线/运行任务/待选方案/当前光影与可调参数，可选附带 768px 实机 JPEG）
2. `gamecraft_voice_explore_intent` — **混合模糊意图启发引擎**：
   - 支持**外部语音自带 `custom_options` 透传展示**，也支持**只传模糊口语由 GameCraft 自动生成 3 套方案**；
   - **极速分层**：光影/氛围类 `<150ms` 合成 3 组可直接在 Studio 试看且自动留基线的光影预设（零生图额度）；玩法/造型/布局类先生成 3 张结构化方案卡（优先调用已配快速模型结合实景，超时或离线自动回退专业模板），仅当 `want_images=true` 或用户点击“生图看看”时才并发生成概念缩略图。
3. `gamecraft_voice_refine_or_commit` — 对方案卡执行 `preview`（Studio 秒切光影 + 快帧 Before/After 对比）、`refine`（口语微调/补生概念图）或 `commit`（编译 `CompiledGameSpec` 投递主会话执行）
4. `gamecraft_voice_dispatch` — 明确需求直发（主会话正忙时默认自动转入 `steer_broker` 实时插话，避免并发写冲突；写前自动建检查点）
5. `gamecraft_voice_tune_live` — 毫秒级实机/Config 热调（支持绝对值与口语相对增量如 `clockTime_delta`、`atmoDensity_scale`、`scale_mult`、`warmth`、`snap_ground`，首次修改压入基线栈，一键撤回）
6. `gamecraft_voice_direct_view` — 纯界面导演（切 `[实机 | 画布]` 滑块、开关对比拉杆、聚焦快照/方案卡、抓拍新视角，完全替代点鼠标）
7. `gamecraft_voice_steer_or_stop` — 实时插话（`steer_broker`）、真急停（`op_registry.cancel_all()`）、秒撤回（调参基线/自动检查点）、以及语音审批（`approve` / `reject`）
8. `gamecraft_voice_request_human` — 精确手操交接与回执回传（框选轮廓 / 手选方案 / 滑块微调）
9. `gamecraft_voice_poll_status` — 支持 `0..4000ms` 长轮询的环形事件同步接口

### 1.3 安全策略、外部互斥与透明液态玻璃投影
- **三档安全策略**（默认「协作保护」）：
  - 读状态 / 切视图 / 发散方案 / 带基线回滚的实时调参自动放行；
  - 代码与场景写入走待确认单，支持**全语音确认（`approve`）或点击灵动岛放行**，并在每次变更前**强制创建自动检查点**，喊一声“撤回”即可完整恢复；
  - 面板支持随时切换「协作保护 / 全速共驾 / 严格审批」。
- **外部语音互斥仲裁**：维护外部客户端心跳（TTL 90s），暴露 `externalVoiceActive` 状态供未来内置麦克风自动退让。
- **前端透明液态玻璃体验**：
  - `VoiceProposalDeck.tsx`：悬浮在右侧工作区底部的 A/B/C 玻璃方案台（支持实机试看、复原、按需生图、选用并执行，与外部语音 `<100ms` 双向同步）。
  - `DynamicIsland.tsx`：语音协作态脉冲徽章 + 副胶囊快捷 `[放行]` `[拒绝]` `[急停]` `[交回语音]` + 展开面板策略切换。
  - `McpGatewayPopover.tsx`：新增「语音直控」分页，一键复制 HTTP MCP JSON、Stdio MCP JSON、免点屏提示词与查看实时调用耗时。

---

## 里程碑 2：右侧画布「实时实机视口流」（视觉质变）

- **OS 级后台零拷贝捕获（避开原生窗口 Airspace 遮挡死穴）**：
  - Windows 采用 **Windows Graphics Capture (WGC)**、macOS 采用 **ScreenCaptureKit**，直接锁定 Roblox Studio 窗口（后台非最小化亦可 30–60 FPS 捕获，Studio 藏在 GameCraft 背后即可）。
  - 结合 Companion 插件回传精确 `ViewportSize` 与窗口区域探测，自动裁净四周菜单栏/Explorer/属性栏，只把纯净 3D 游戏世界以 `<35ms` 延迟推入右侧 `<canvas>/<video>`。
- **画面正上方全透明叠加**：完美支持在实时运动的 3D 画面上叠加发光轮廓、1/2/3 选区编号、透明液态玻璃 A/B/C 方案台与灵动岛。
- **纯语音控镜头**：打通 Companion 实时 `Camera.CFrame` 控制（环绕、拉近、俯视、试玩第一人称漫游）。

---

## 里程碑 3：灵动岛内置实时语音 + 纯语音分割轮廓 + 零模式语境判别（终极闭环）

- **开源积木 + 自研大脑**：
  - 底层音频复用 `WebRTC AEC` + 本地 `Silero VAD` (~2MB) + `Smart Turn` (`pipecat-ai/smart-turn`, BSD-2) + 本地声纹分离 (`Sherpa-ONNX / WeSpeaker`, ~15MB)；
  - 直连 Gemini Live / OpenAI Realtime 全双工音频流，底层复用里程碑 1 的 9 原语大脑；当里程碑 1 的 `externalVoiceActive=true` 时自动静音退让。
- **零模式「旁人语境对照判别」（无开关、无通话护盾、手机免提中英混聊不误触）**：
  - 本地声纹给每句贴隐形标签 `[主人]` vs `[旁人/手机外放]`，保留最近 10 秒对话缓冲用于判定话轮衔接：正在回应 `[旁人]` 的聊天（即便含游戏词或中英混说）自动静默；面向画布的祈使指令直接执行；拿不准的擦边自言自语绝不抢嘴、不改场景，仅在灵动岛安静漂浮 5 秒透明玻璃无声建议。
  - 可选开启纯本地 ~1MB 头部视线朝向感知（Look-to-Talk，绝不上传云端）。
- **纯语音分割轮廓选区 & 纯画布禅模式**：
  - 结合 3D 包围盒投影 + 多模态定位/Grounded-SAM 预分割，在实时画面叠出荧光轮廓与 `1/2/3` 编号，支持纯口语扩缩/避让/合并选区并锁定修改；一键进入收起聊天的纯画布语音禅模式。
