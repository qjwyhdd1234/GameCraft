<p align="center"><img src="docs/images/gamecraft-zh.jpg" width="100%" alt="GameCraft · 把灵感变成能玩的世界。灯塔小岛为品牌概念插画。" /></p>

<p align="center"><strong>GameCraft · 把灵感变成能玩的世界。</strong></p>

<p align="center">一个为热爱游戏的人而打造的 AI 游戏创作助手。</p>

<p align="center"><a href="LICENSE"><img src="https://img.shields.io/badge/License-MITNC--1.0-red.svg" alt="License: MITNC-1.0" /></a> &nbsp; <a href="https://github.com/qjwyhdd1234/GameCraft/releases/tag/v0.10.16"><img src="https://img.shields.io/badge/Version-v0.10.16-blue.svg" alt="Version: v0.10.16" /></a> &nbsp; <a href="https://m8ven.ai/mcp/qjwyhdd1234-gamecraft-qwpaet?s=readme"><img src="https://m8ven.ai/badge/mcp/qjwyhdd1234-gamecraft-qwpaet?v=43cc37850e739dff280d106006ffdd74" alt="M8ven MCP Verified" /></a></p>

<p align="center"><a href="https://github.com/qjwyhdd1234/GameCraft/releases/latest"><strong>下载 GameCraft</strong></a> · <a href="#features">核心功能</a> · <a href="#start">快速开始</a> · <a href="#future">未来展望</a> · <a href="#source">开发指南</a> · <a href="README.en.md">English</a></p>

## 致每一个有游戏陪伴的童年

从小时候的俄罗斯方块掌机，到 GBA、街机、PSP，再到手机、电脑、Xbox 和 PlayStation。一路走来，我已经记不清自己究竟玩过多少款游戏了。

我们曾幻想过生活在宝可梦的世界里，曾憧憬过《刀剑神域》里的冒险，也曾在第一次接触《我的世界》时，因为能够亲手改变眼前的一切而两眼放光。

我始终认为，**每一个玩家的游戏存档，都是一份无比珍贵的精神财产。** 那里记录着我们付出的时间、做过的选择，以及我们亲手改变过的世界。

我相信，每一个玩家心里，也都藏着一个属于自己的游戏世界。也许你有一个想要讲述的故事，一个等待实现的创意，或者一款等了很多年，却始终没有人做出来的游戏。

这就是我制作 GameCraft 的初衷。**我想为每一个热爱游戏的人，建造一座属于普通玩家的造梦工厂。**

哪怕最终只有你自己玩过这款游戏，也没有关系。创作不必先找到意义，创作本身就是意义。

### 罗马不是一天建成的

我们不承诺一键生成一款优秀的游戏，也不愿看到 GameCraft 成为批量生产粗制滥造游戏的流水线。

我尊重每一位认真使用 AI 创作的人。工具进步了，创作者的思考、审美、取舍，以及为了一个细节反复修改的无数次尝试，依然值得尊重。

如果过去制作一个场景需要一个月，而现在只需要一天，我们当然可以用一个月制作三十个场景。也可以用剩下的二十九天，把这一个场景打磨到过去从未有机会达到的程度。

**我更期待看到后者。**

> 一键生成可以是创作的起点，但不应该成为创作的终点。
>
> **降低游戏创作的门槛，永远不降低作品的质量标准。**

[阅读完整的创作宣言《致每一个有游戏陪伴的童年》 →](MANIFESTO.md)

## 认识 GameCraft

GameCraft 是一款运行在本地桌面端的 AI 游戏开发助手，将自然语言交互、实时语音、游戏引擎操作、视觉感知、资产制作和创作编辑器整合在同一个工作环境中。

你可以从一句简单的想法开始，也可以接着制作一个已经开发了很久的项目。用文字描述需求，用语音交流，用图片表达审美，或者直接指着游戏画面告诉 AI 你想改变什么。

你可以把复杂的技术工作交给 Agent，也可以随时接手，亲自调整自己在意的细节。

当前主要支持 **Roblox Studio**（实时联动），并已接入 **Web（HTML5 / Three.js）**、**微信 / 抖音小游戏**（含 4MB 首包体积检查）与 **Godot 4**（一等工程创建、`.tscn` 结构化编辑与安全撤销）。项目仍处于早期开发阶段（当前基线 **`v0.10.16`**），建议先在测试项目或工程副本里体验。

<a id="features"></a>
## 核心功能

### 01 · 让 AI 看见你正在创造的世界

> 「看到前面那棵树了吗？把它往左移一点，让阳光能够照到这条小路上。」

GameCraft 将游戏引擎的实时画面带入创作工作台。你可以定格画面、选取目标、检查对象信息，让 Agent 结合当前场景理解你的需求。

- **实时视口**　查看 Studio 窗口，用 MobileSAM 辅助选取物件轮廓，结合 3D 射线和对象路径核对目标。
- **设计画布**　把参考图片和场景快照放在一起，标出希望保留的构图、光线或材质，再把意见交给 Agent。

### 02 · 用最自然的方式交流（J.A.R.V.I.S. 全息语音）

想到什么，就说出来。你可以随时补充要求、打断对话、修改方向。顶部灵动岛提供快捷控制，让你在专注于游戏画面时也能快速调用助手。

- **J.A.R.V.I.S. 3D 全息语音**　内置 7 层 Three.js + GLSL 橙金色 3D 全息投影球体、沉稳全息管家男声（Web Audio DSP 声学滤镜 + 5 档音色试听）与「贾维」本地双通唤醒词。按键说话或开启免开关模式，融合模式支持本地语音检测、识别和声纹匹配，Gemini Live 可选发送视口关键帧。
- **方案讨论与原生提问**　支持的语音任务可以展示多张方案卡。文字对话内置 `QuestionCard` / `user.ask` 创意选项卡，并支持查看语义时间线、文件 `+N -M` Diff 徽章和实时命令输出。

<a id="workbench"></a>
### 03 · 一座属于你的创作工作台

从一件道具，到一个可以亲自走进去的世界。你可以让 AI 参与制作，也可以随时接过鼠标，亲手调整。

| 创作工作区 | 当前主要能力 |
| --- | --- |
| **建模编辑器** | 参数化模型、单部件精修、形状与材质调整、草稿版本、场景实例写回 |
| **地图编辑器** | 素材布置、批量撒点、间距控制、地形雕刻、地表绘制、道路编辑与批次撤销 |
| **特效编辑器** | 分层粒子、火焰、烟雾、火星、光晕、特效预览与实例挂载 |
| **实体角色配置器** | 对象属性读取、移动速度、跳跃参数与基础动作预览 |
| **设计画布** | 参考图、场景快照、标注、创意整理与需求传递 |
| **可玩样板** | 「雨夜找路」样板部署、移动手感比较、选择性参数保留 |
| **素材管理** | 草稿保存、素材复用、场景实例关联、局部替换与版本管理 |

例如，你可以先在建模编辑器里制作一棵树，保存为素材，再通过地图编辑器布置一片森林。

如果其中一棵树挡住了玩家的视线，可以单独选中它，回到建模编辑器精修，选择「仅替换当前物件」，再从玩家的位置看一遍。

工作台的独立 3D 舞台适合比较草稿。碰撞、交互和移动手感，请回到引擎里实际试玩。

<a id="support"></a>
### 04 · 连接更广阔的创作生态

| 集成 | 用途 |
| --- | --- |
| **Roblox Studio** | 实时场景操作、对象读取、脚本开发、空间检测与试玩 |
| **Web（HTML5 / Three.js）** | 网页端可玩项目构建、实时预览与资源打包 |
| **微信 / 抖音小游戏** | 小游戏工程适配、4MB 首包体积检查与导出辅助 |
| **Godot 4** | 一等工程创建、`.tscn` 结构化 CAS 编辑、静态断链体检、读回与撤销 |
| **Blender** | 外部建模、模型处理与资产制作 |
| **Sculta（原 Forma）** | 外部模型生成与资产工作流 |
| **Roblox Creator Store** | 通过 Studio 提供的工具搜索创作者商店或库存，插入有权使用的素材 |
| **Roblox Open Cloud** | 云端资产上传、内容去重与处理结果查询 |

Blender 和 Sculta 需要单独安装。上传 GLB 模型前，GameCraft 可以检查文件结构、三角形数量和场景尺寸。Open Cloud 返回操作 ID 后，本地等待超时可以继续查询处理进度。传输中断时可能需要重新上传。

<a id="agent"></a>
### 05 · 一个真正参与开发过程的 AI Agent

GameCraft Agent 可以读取项目、编写代码、调用工具、操作连接的游戏引擎，并对支持验证的操作检查执行结果。

| 你想做什么 | Agent 可以怎样参与 |
| --- | --- |
| 「帮我搭建一个森林营地。」 | 规划场景布局，调用素材和地图工具 |
| 「为什么这扇门打不开？」 | 检查脚本、对象结构和交互条件 |
| 「这个地方太空旷了。」 | 分析场景信息，提出布置方案 |
| 「只修改这一棵树。」 | 结合选区、实例和草稿进行局部编辑 |
| 「保留我刚才手动调整的部分。」 | 在支持的流程中检查修改范围与冲突 |
| 「让我先试试这个玩法。」 | 使用已有样板部署到测试场景，比较实际体验 |

<details>
<summary>一次试玩反馈，怎样变成下一轮修改？</summary>

> 「朋友马上就要找到营地了，方向提示却抢先把答案告诉了他。游戏是怎么判断他迷路的？」

先请 Agent 只读检查[「雨夜找路」的脚本](backend/gas/engines/playable_template.py)。默认提示由计时器触发。一轮开始 15 秒后，如果火堆还没点燃，提示就会出现。哪怕玩家已经走到了营地附近。

接下来，可以让 Agent 尝试一条具体的改动。

> 「如果玩家正在靠近营地，先别打断他。保留点火和重试的规则。」

看过脚本差异后，回到 Studio 走两遍。一次径直走向营地，一次在原地绕圈。两次提示出现的时机，能帮你判断这次修改有没有用。

</details>

## 智能、经验与自进化

### 一个拥有游戏开发经验的助手

[经验库](knowledge)覆盖七大创作领域，共有 **52 篇专项经验**（另含 2D 美术与根目录综合经验指南）。例如，处理「玩家总在岔路走错」时，可以查阅[动线与引导](knowledge/level_design/spatial_flow_guiding_pacing.md)。

| 创作领域 | 专项经验 | 创作领域 | 专项经验 |
| --- | ---: | --- | ---: |
| [3D 建模与资产制作](knowledge/modeling) | 12 | [地图与关卡设计](knowledge/level_design) | 9 |
| [玩法与游戏系统](knowledge/gameplay) | 6 | [光照与环境氛围](knowledge/lighting_atmosphere) | 6 |
| [动画与视觉特效](knowledge/animation_vfx) | 6 | [UI 与交互设计](knowledge/ui_hud) | 6 |
| [音频与声音设计](knowledge/audio) | 7 | **合计** | **52** |

主对话的[专项选择器](backend/gas/agent/domain_workflows.py)每轮最多选择 3 篇，减少无关内容对上下文和模型额度的占用。

### 随着模型的进步，改变自己的工作方式

GameCraft 的 [S1–S5+ 模型能力分级](backend/gas/agent/model_strength.py)参考代码、视觉理解、空间推理和工具使用能力。需要更多帮助的模型可以获得分步指导。能力较强的模型可以精简重复说明，保留目标、约束和验收条件。

[运行策略](backend/gas/agent/runtime_policy.py)支持折叠长输出、短时复用只读查询、遇到限流后退避、限制任务步数和 Token 用量，并结合 `RunStreamHub` 抗断线流式重连续播、沙盒命令实时 `exec_output` 推送、`project.patch` 行号锚定 CAS 编辑与只读并发池 `ReadOnlyWorkerPool`。

<a id="evolution"></a>
### 一个能够积累经验、持续改善的 Agent

- **了解创作者**　保存项目偏好、创意约束与复盘经验。实验性的创意卡可以记录玩家身份、核心玩法和希望保留的设计。
- **改善工作方式**　结合任务表现、返工记录和模型能力调整指导力度。这个过程不会重新训练底层模型。
- **完善自身能力**　实验性的 L3 自进化允许配置源码环境和执行器的用户审阅 GameCraft 自身的修改提案、验证结果和[恢复记录](backend/gas/engines/evolution_watchdog.py)。日常创作无需启用。

### 尊重你的每一次创作

我们允许 AI 对创意存在不同的理解，也要求工程执行尽可能准确、可靠、可恢复。

GameCraft 正在持续完善目标对象与项目身份核对、创意约束检查、草稿版本、修改结果读回和局部撤销。支持[场景事务](backend/gas/engines/scene_transaction.py)的操作会记录原值。地图批次撤销可以跳过发生冲突的物件。

你可以改变主意，也可以拒绝 AI 提出的方案。**无论 AI 变得多么强大，作品最终的决定权都应该属于你。**

<a id="start"></a>
## 快速开始

1. **下载桌面端。** 在[最新发布页](https://github.com/qjwyhdd1234/GameCraft/releases/latest)查看可用安装包。Windows x64 请完整解压 ZIP，运行 `GameCraft/GameCraft.exe`。Apple Silicon Mac 用户可在[历史版本](https://github.com/qjwyhdd1234/GameCraft/releases)查找提供 arm64 安装包的版本。
2. **先试本地编辑。** 展开灵动岛，打开「创作工作台 → 建模编辑器 → 森林树」。选中树冠，试试「部件/整体染色」，看看树干是否保留原色。这一步无需连接 Studio 或调用模型。
3. **接入 AI。** 在设置里选择已安装并登录的命令行助手，或配置模型 API。第一次可以让 Agent 只读查看脚本，解释玩家从哪里出生。
4. **跑一轮样板。** 用 Roblox Studio 打开一个空白测试项目，启用 Studio MCP，保持窗口展开。确认连接目标后，进入「创作工作台 → 更多 → 可玩样板」，点击「创建雨夜找路样板」，再点「部署到测试场景」。回到 Studio 开始试玩。

> 部分工具会直接修改文件或场景。请先在项目副本中试用并保留备份。撤销只覆盖部分操作。GameCraft 自身的恢复快照无法代替游戏工程和云端资产的备份。

<details>
<summary>连接、画面或语音有问题时</summary>

- **找不到 Studio**　先检查 Studio 的 MCP 设置。若自动发现失败，可用环境变量 `ROBLOX_STUDIO_MCP_EXE` 指向本机 StudioMCP 可执行文件，重启 GameCraft。
- **已连接但没有画面**　取消最小化。macOS 还需检查 GameCraft 的屏幕录制权限。控制连接和窗口捕获可以分别失败。
- **语音没有响应**　先检查麦克风权限、输入设备和语音模式。使用本地识别时检查模型资源，启用声纹后可重新录入。文字对话可独立使用。

</details>

### 本地数据与外部服务

桌面端在本机运行，默认绑定 `127.0.0.1` 并启用本地高熵令牌鉴权与 `Host`/`Origin` 边界校验。桌面端自动更新器采用 **fail-closed SHA-256 校验**（缺失或不一致时拒绝安装），一键诊断 ZIP 导出会自动脱敏密钥与令牌。默认数据目录为 Windows 的 `%LOCALAPPDATA%\GameCraft` 或 macOS 的 `~/Library/Application Support/GameCraft`。已有安装会沿用原数据目录，保留配置、会话、日志和快照。

所选 CLI、模型 API、实时语音或云端资产服务可能接收提示词、项目片段、画面、音频或上传的文件。使用私有项目时先检查服务和授权设置。分享日志前移除密钥、令牌、个人路径与未公开素材。

可接入已配置的本地 CLI，或使用 OpenAI Chat Completions、Responses、Anthropic、Gemini 协议。各通道的工具、视觉和语音能力有差异。

<a id="future"></a>
## 未来展望

### 我们想让 GameCraft 成为什么？

想象一下，未来的某一天，你打开 GameCraft，对它说。

> 我想做一个漂浮在天空中的群岛世界。
>
> 玩家可以驾驶自己组装的飞船，在不同岛屿之间旅行，寻找失落文明留下的遗迹。
>
> 我希望这个世界有些孤独，但又让人充满探索的欲望。

GameCraft 会和你讨论这个世界的规则，理解你希望玩家获得的体验，根据当前 AI 模型的能力，决定怎样开始构建这个世界。

它可以先制作一座岛屿和一艘能够驾驶的飞船，让你试试飞行的感觉。也可以在具备足够能力时，直接搭建一个包含探索、飞行、资源和基础交互的可玩样板。

你可以随时进入这个世界。告诉它岛屿之间的距离太近，飞船转向不够自然，遗迹缺少神秘感，或者你突然想在云层下面藏一座颠倒的城市。

它会理解你的新想法，调整已有内容，并尽可能保留之前满意的部分。你也可以随时接过鼠标，亲手完成自己最在意的细节。

这是我们希望逐渐实现的创作体验。

### 接下来的探索方向

以下是长期发展方向。部分能力已有早期实现，其余仍处于规划和探索阶段。

| 未来方向 | 我们希望实现的能力 |
| --- | --- |
| **更深入的空间理解** | 理解场景结构、距离、遮挡、构图、动线以及不同物件之间的关系 |
| **统一创作工作台** | 共享实时视口，贯通建模、地图、特效、动作和角色编辑 |
| **统一素材生态** | 打通本地资产、AI 生成资产、云端素材、用户作品与跨项目复用 |
| **AI 动作工作台** | 视频动作捕捉、快速绑骨、动作重定向、动作库与角色试播 |
| **自适应游戏构建** | 根据模型能力和需求复杂程度，自动选择局部实验、分步构建或完整样板 |
| **自主试玩与质量评估** | 检查玩法流程、交互反馈、性能和异常，根据实际证据提出改进建议 |
| **长期创作记忆** | 理解创作者的审美、设计偏好、项目历史与世界观约束 |
| **多引擎创作** | 逐步完善 Godot 支持，探索 Unity、Unreal Engine 等更多引擎 |
| **持续自进化** | 学习新的开发经验与技术，发现自身不足，改善工具和执行能力 |
| **自主智能创作平台** | 逐步具备从创意理解、规划、制作、测试到持续优化的完整协作能力 |

### GameCraft 的成长路线

```mermaid
flowchart LR
    A["M1<br/>技术可行"] --> B["M2<br/>可靠的创作助手"]
    B --> C["M3<br/>一体化创作平台"]
    C --> D["M4<br/>自主智能创作平台"]

    style A fill:#174735,stroke:#4ade80,color:#ffffff
    style B fill:#183b60,stroke:#60a5fa,color:#ffffff
    style C fill:#382b59,stroke:#a78bfa,color:#ffffff
    style D fill:#49381d,stroke:#fbbf24,color:#ffffff
```

| 阶段 | 主要目标 | 进展 |
| --- | --- | --- |
| M1 | AI 调用工具，操作真实游戏引擎 | 基础已建立 |
| M2 | 理解需求、可靠执行、验证结果、保护创作成果 | 持续完善 |
| M3 | 多编辑器、统一素材生态、多引擎协作 | 部分能力已落地 |
| M4 | 自主规划、创作、试玩、学习和持续改善 | 长期愿景 |

与此同时，我们希望 GameCraft Agent 沿着五个方向持续成长。

**会执行 → 会理解 → 会验证 → 会学习 → 会进化**

<a id="source"></a>
## 开发指南

<details>
<summary>技术架构、源码运行与测试</summary>

从旧版源码升级时，请将自定义快捷方式、启动脚本和语音 MCP 的 stdio 配置中的 Python 入口更新为 `gamecraft_entry.py`。

准备 Python 3.11 或更高版本、Node.js 和 npm。建议先激活独立的 Python 虚拟环境。

```shell
git clone https://github.com/qjwyhdd1234/GameCraft.git
cd GameCraft
cd frontend
npm ci
npm run build
cd ..
python -m pip install -e ./backend
python gamecraft_entry.py
```

前端使用 React、TypeScript 和 Three.js。[桌面入口](backend/gas/desktop.py)通过 PyWebView 加载界面，[FastAPI 后端](backend/gas/app.py)连接 [Agent](backend/gas/agent/orchestrator.py)、[编辑器任务](backend/gas/agent/editor_tasks.py)和[引擎工具](backend/gas/engines)。[桌面发布工作流](.github/workflows/release.yml)使用 PyInstaller 构建发行包。

在 `frontend` 目录运行 `npm run typecheck` 检查前端。在仓库根目录用 `python -m pip install pytest` 安装测试工具，再运行 `python -m pytest backend/tests`。部分集成需要额外的模型、工具或引擎环境。

</details>

## 参与项目

如果一次修改偏离了你的想法，请告诉我们**原本想让玩家体验什么、你发出了什么指令、实际发生了什么**。附上版本、平台和可复现步骤，方便我们判断问题出在理解、执行还是结果检查。

[讨论创作方法](https://github.com/qjwyhdd1234/GameCraft/discussions) · [报告问题](https://github.com/qjwyhdd1234/GameCraft/issues/new/choose) · [贡献指南](CONTRIBUTING.md) · [安全反馈](SECURITY.md) · [版本记录](https://github.com/qjwyhdd1234/GameCraft/releases) · [许可协议 MITNC-1.0（No Claude）](LICENSE)

## 写在最后

我们不知道人工智能最终会发展到什么程度。

但我希望，当那些曾经热爱游戏的孩子长大以后，依然能够拥有创造世界的热情。

也希望未来的孩子，在玩完一款游戏，兴奋地对朋友说出那句话时……

> 「如果让我来做，我一定会……」

他可以立刻打开 GameCraft。

然后，真的把它做出来。

也许多年以后，有人会给他发来这样一条消息。

**「昨天那个存档还在吗？今晚接着玩。」**

---

<p align="center"><strong>GameCraft</strong><br/><em>把灵感变成能玩的世界。</em><br/><a href="MANIFESTO.md">献给每一个有游戏陪伴的童年。</a></p>
