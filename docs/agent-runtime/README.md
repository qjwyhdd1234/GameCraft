# GameCraft Agent 架构审计与重设计

2026-12-22 · 本机 0.10.9 · 基线为 `f8d35ff` 加审计开始前的 62 项本地变更。本文记录改造前状态。当前实现见 [本地迁移和实测](ROLLOUT.md)。单独检出该提交无法复现整个工作树。

**决策建议**　保留 FastAPI、React、SQLite、现有编辑器和 Studio 连接。用一个后台任务循环统一文字、语音、画布和后台工作任务。凡是自然语言创作，必须由用户选择的模型决定要做什么和调用哪些工具。GameCraft 提供上下文、工具执行、权限检查、结果回读与撤销。模型没有返回有效决定时，创作写入次数必须为零。

[复现脚本](audit.py) · [当前基线输出](baseline.json) · [运行接口、迁移顺序与验收](implementation.md)

## 先回答模型到底有没有被调用

| 本机记录 | 能确认的事实 | 不能从记录推出的结论 |
|---|---|---|
| 19:16 · `turn_0c50b11f80` | 用户要求树模型，实际为 `workbench_direct / micro_direct`，0.02 秒，外层 CLI 和内部模型计数均为 0。历史提交的快速树分支直接调用参数化生成器 | 该分支已从当前本地源码移除。不能据此推断今天所有请求都绕过模型 |
| 20:20 · `turn_cf89b03a70` | 0.04 秒返回文件或目录不存在，未见推理完成证据 | 单凭此错误不能确定缺的是哪个路径，也不能判定模型离线 |
| 20:48 · `turn_baa02c5182` | 童话森林进入玩法分类，486.41 秒后取消。上轮排查查到 CLI 访问 GameCraft 服务失败 | 用量为 0 不能证明没有启动 CLI，也不能当成 Studio 成功凭据 |
| 上轮隔离工程 · `turn_4b42c5c1082f` | 指定 Codex / GPT-6.3-Astra，专用地图流程收到模型输出，5 棵写入后回读并撤回，47.59 秒 | 不能外推至普通 CLI 任意工具调用、所有地图或在线语音。未单独验证服务端实际模型标识 |

本轮只检查本机现有日志、工作树、CLI 登录和参数，运行离线回归与解析探针。没有新发付费请求，没有修改 Studio 或安装应用。历史记录来自本机 `GameAgentStudio/logs/turns.jsonl` 和前次隔离测试的 `GameCraft-Studio-Live/run.json`，不在仓库复制原始对话或配置。

## 当前请求为什么表现不一致

```text
文字 HTTP / WebSocket → app.py 做意图分流 → run_turn
    ├─ 普通 CLI → 命令行子进程自行选择可见工具 → 解析进程输出
    ├─ 普通 API → 各供应商循环 → LocalToolExecutor
    ├─ 基础建模 / 指定 Codex 森林 → 只读模型输出 JSON → 专用执行代码
    └─ 已选中物件的部分短指令 → 解析器直接写 Studio
语音 → voice_adapter
    ├─ 打开界面等导航
    ├─ 部分工作台动作 → UI 执行
    ├─ 编辑或森林任务 → 单独的编辑规划与执行
    └─ 普通任务 → run_turn
```

同一个输入可能先被决定为“快捷编辑”“建模草稿”“专用森林”或“普通 CLI”，之后才轮到模型；部分路径完全跳过模型。不同入口使用不同的工具、历史、验收逻辑和状态。这是本轮优先处理的架构问题。

### P0 · 必须先阻断的两类误操作

**1. 自然语言可以直接变成 Studio 写入。** 用单个虚构选择对象、无保护冲突、自动速度，分别运行当前意图判断、速度判断和微操作解析器，得到下表。未调用执行器，未删除或修改真实对象。

| 原话 | 意图与速度 | 解析器返回 | 期望 |
|---|---|---|---|
| 不要改成红色 | 低风险，快速 | 改红 | 保留颜色 |
| 先不要往右移3格 | 同上 | 右移 3 格 | 不移动 |
| 不用把它移到(1,2,3) | 同上 | 移动到该坐标 | 不移动 |
| 往右移3格可以吗 | 同上 | 右移 3 格 | 有歧义时先回答或澄清 |
| 删除这个模型？ | 同上 | 删除 | 先核实意图，禁止直接删除 |
| 请把它改成红色 | 同上 | 改红 | 模型选择目标和工具，后台校验后执行 |

[快捷分支](../../backend/gas/agent/orchestrator.py#L2969)在 Agent、快速、有选择、允许 Studio、未附文件且非隔离渲染等条件下调用[短语解析器](../../backend/gas/agent/micro_ops.py#L101)。成功会跳过模型。执行时[未指定 Studio ID](../../backend/gas/agent/micro_ops.py#L376)，[桥接层](../../backend/gas/engines/studio_bridge.py#L620)缺少明确绑定时可能选择第一个可用实例。多目标部分成功又返回失败时，还存在进入后续模型流程重复操作的风险。

首个改动应撤销自然语言直达写权限。保留变换算法供工具调用，问句和否定句用作回归样例。增加否定词表无法覆盖用户的表达方式。写入前再次校验项目、实例、场景、对象稳定标识和版本，删除等不可恢复操作必须先确认。

**2. 工具文本可能被误当成写入或验收证据。** [事件推断](../../backend/gas/agent/workflow.py#L1054)对构造的成功事件做字符串匹配。只读的 `return 2+2` 和仅打印命令名称的事件都会触发 `studio_touched`，仅打印 snapshot 会触发 `visual_verified`。探针没有执行这些命令。[快速路径](../../backend/gas/agent/orchestrator.py#L3559)将 touched 提升为 mutated；[自动保存](../../backend/gas/agent/orchestrator.py#L3645)允许该标志满足变更条件。其他条件也满足时存在误保存风险，本轮未触发实机保存。

立即将推断值降级为排查线索。只有绑定到本次写入、与变更目标一致的回读结果可以建立变更事实。把“已尝试”“已验证修改”“已保存”“已视觉验收”分别记录。关闭自动保存时不得保存。写入后失联时先回读，不重发写请求。

### P1 · 为什么模型、工具和结果对不上

| 发现 | 源码与实测依据 | 应作的改变 |
|---|---|---|
| 用户的模型选择可能发生变化 | [前端](../../frontend/src/App.tsx#L1995)发 provider、model、effort，[编辑规划](../../backend/gas/agent/orchestrator.py#L874)可重读全局配置。[快速调用](../../backend/gas/agent/orchestrator.py#L1046)降低 effort。[AGY 参数函数](../../backend/gas/agent/models.py#L1317)在 micro_fast 下把 gemini-4-neon-high 变成 gemini-4-neon-low，纯函数已复现 | 每个任务锁定模型、强度和配置版本。速度只调预算和反馈节奏。替换模型需用户同意 |
| 模型目录的 ready 不能证明模型能执行任务 | [目录接口](../../backend/gas/app.py#L1357)检查本机程序或登录。Codex 列表可来自本地配置和缓存。AGY 无列表时还会填默认候选 | 单独显示已安装、已登录、该模型上次有效响应、当前目标可读和写入条件。最后一次验证带时间 |
| 调用统计可能少报或多报 | [用量统计](../../backend/gas/agent/telemetry.py#L342)只在有 token 时加一。[CLI 适配器](../../backend/gas/agent/models.py#L1732)以请求模型初始化 resolved_model，[返回值](../../backend/gas/agent/models.py#L2309)缺内部计数时填 1。[编排器](../../backend/gas/agent/orchestrator.py#L1090)部分指标逐次覆盖 | 区分请求、启动、响应、用量和服务端报告的模型。不可观测字段留空。每次调用单独记账 |
| 模型与工具之间存在断层 | [通用 Codex 提示](../../backend/gas/agent/orchestrator.py#L1015)要求使用可用工具，但 CLI 进程没有自动继承 Python 工具。API 循环有 [LocalToolExecutor](../../backend/gas/agent/tools.py#L2093)。编辑规划又要求模型只输出 JSON | 让宿主统一执行工具。CLI 和 API 都必须能收到上一次执行结果并继续决策 |
| 分类决定可用能力 | [工具过滤](../../backend/gas/agent/tools.py#L1529)默认参数下地图有 45 项，玩法有 35 项，后者缺地图、建模和特效工作台入口。这是 API 工具表差异，不能据此认定其导致了历史 CLI 连接失败 | 分类只排序。提供按需查工具契约的能力。真正的限制来自用户授权、当前模式和工具可用性 |
| 物件名决定执行路径 | [基础建模](../../backend/gas/agent/basic_models.py#L20)识别“做一个木桶”却不识别“做一个日晷”，补“的模型”又匹配。森林与村庄在[专用路径](../../backend/gas/agent/orchestrator.py#L2179)分流，森林仅走指定 Codex 条件。匹配失败仅说明落入其他流程 | 合并建模、地图入口，保留部件校验、碰撞、贴地、散布算法。取消按名词注册任务流程 |
| 语音仍能直接改内容 | [导航表](../../backend/gas/engines/voice_navigation.py#L58)与内容动作有 8 项交集。“复制当前部件”匹配 model_duplicate_part。[语音调度](../../backend/gas/engines/voice_adapter.py#L1657)可转到确定性任务，[编辑和通用任务](../../backend/gas/engines/voice_adapter.py#L2065)也分流 | 语音只导航、提交、转述进度、传递用户确认和中断。复制、镜像、改值等转后台。按钮操作保留 |
| 回执混合了执行与交付 | [回执构造](../../backend/gas/app.py#L2005)允许从成功工具名推断修改，正常返回可进入 committed。[取消路径](../../backend/gas/app.py#L2528)写 mutated=false，无法表达已落地的部分改变 | 任务终态与各次写入状态独立。只读问答可成功但没有写入；取消后仍能列出已回读的对象并撤回 |

### 验证范围

在仓库根目录用本机环境运行以下检查。探针只调用现有解析、参数和统计函数，构造输入，不连接模型或 Studio。输出旨在复现当前缺陷，不可把旧的错误输出当未来验收标准。

```sh
.venv-mac/bin/python -B docs/agent-runtime/audit.py
bash ~/.codex/skills/gamecraft-agent/scripts/check.sh
PYTHONPATH="$PWD:$PWD/backend" GAMECRAFT_NATIVE_CODEX=1 .venv-mac/bin/python -B -m unittest \
  backend.tests.test_codex_native_cli backend.tests.test_basic_model_chat backend.tests.test_studio_scene_chat
```

本轮技能脚本的 94 项后端检查、前端类型检查、唤醒、灵动岛和限定的建模导航脚本通过。额外 21 项专项通过，含本机 Codex 登录、参数解析与使用替身的编辑器测试。它们没有验证云端推理、语音收音或 Studio 写入。此前绿色的测试也没有排除上面的风险。
