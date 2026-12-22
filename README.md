<p align="center"><img src="docs/images/gamecraft-zh.jpg" width="100%" alt="GameCraft · 把灵感变成能玩的世界。灯塔小岛为品牌概念插画。" /></p>

<p align="center"><strong>简体中文</strong> &nbsp; / &nbsp; <a href="README.en.md">English</a></p>

<p align="center"><strong>GameCraft · 和 AI 一起做游戏的源码可获取桌面工作台</strong></p>

<p align="center"><a href="https://github.com/qjwyhdd1234/GameCraft/releases/latest"><strong>Windows x64 ↓</strong></a> &nbsp; · &nbsp; <a href="https://github.com/qjwyhdd1234/GameCraft/releases/latest"><strong>macOS arm64 ↓</strong></a><br/><sub><a href="https://github.com/qjwyhdd1234/GameCraft/releases/latest">v0.10.3</a> &nbsp; / &nbsp; <a href="https://github.com/qjwyhdd1234/GameCraft/releases/latest">最新发布</a> &nbsp; / &nbsp; <a href="LICENSE">MITNC-1.0（No Claude）</a></sub></p>

<p align="center"><a href="LICENSE"><img src="https://img.shields.io/badge/License-MITNC--1.0-red.svg" alt="License: MITNC-1.0" /></a> &nbsp; <a href="https://m8ven.ai/mcp/qjwyhdd1234-gamecraft-qwpaet?s=readme"><img src="https://m8ven.ai/badge/mcp/qjwyhdd1234-gamecraft-qwpaet?v=43cc37850e739dff280d106006ffdd74" alt="M8ven MCP Verified" /></a></p>

> 我想做一个雨夜里找路的游戏。玩家一开始看不见营地，只能听见远处的声音。等他终于点着火，才发现自己刚才绕了一大圈。

你已经想好了玩家要去哪儿、靠什么找到路、最后一刻会有什么感受。至于怎样写脚本、摆放声源、让火堆响应玩家，可以等到动手时再解决。

**GameCraft 想让普通玩家也能从这样一句话开始做游戏。** 你可以和 AI 讨论规则，给它看参考图，指着场景说「这盏灯太亮了」，也可以自己接手改模型、调特效、试手感。AI 助手（Agent）能调用工具查看项目、修改文件和操作已连接的编辑器。你可以查看它做过什么，再决定下一轮改哪里。

**目前主要支持 Roblox Studio。** v0.10.3 处于早期开发阶段，适合在项目副本里做原型、试局部改动。下面用内置的「雨夜找路」样板展开这个创意。开头的故事描述了想达到的效果，具体的场景和节奏还需要你来打磨。

[开始使用](#start) · [创作工作台](#workbench) · [Agent 如何工作](#agent) · [自进化](#evolution) · [支持范围](#support) · [源码运行](#source)

## 从一个念头到第一次试玩

### 先想清楚玩家要做什么

「做一片雨夜森林」可以得到一片好看的森林，但玩家走进去以后呢？试着把要求说成一件能亲自验证的事。

> 第一次来的人，能不能不看路标，靠声音找到营地？如果他一直在绕圈，再给一点光。

你可以在主对话里让 Agent 先列出第一次试玩必需的内容。把几张参考图放到设计画布，用标注和便利贴指出想保留的构图或光线，再把这些意见发给 Agent。方向还没定时，可以在支持的语音任务里比较多张方案卡，先选气氛，再细调雾和亮度。

### 尽早走一遍这条路

展开顶部灵动岛，进入 **创作工作台 → 更多 → 可玩样板 → 创建雨夜找路样板**。创建会话和「部署到测试场景」是两个步骤。部署时，请只连接一个 Roblox Studio 测试项目。

样板把出生点、声音引导、迷路提示、点火和重试串成一轮。进入 Studio 试玩，先试「稳重」，再试「灵敏」。同一段山路，走得慢可能让人紧张，也可能让人不耐烦。跑一遍，比猜步速应该填多少更有用。

### 找出破坏体验的那一处

假如玩家一出生就看见终点，先别急着重做森林。定格出生点的视野，在实时视口里点选露出树梢的灯，核对对象路径，再提出一条有边界的修改。

> 只改选中的路灯，让它照亮脚边。营地的火光和其他路灯保持原样。

回到同一机位比较前后画面，再从出生点走一次。**看不见终点，又能在岔路口判断方向**，才算这次修改有用。若依然迷路，下一轮可以只试声音提示，把其他条件留住。

<a id="workbench"></a>
## 创作工作台

**对话、画布和实时视口各有用处。** 对话里看计划、工具调用和文件变化。画布上放参考图与场景快照。实时视口跟随 Studio 窗口，可以定格、点选、检查轮廓，再把目标交给工作台。视口里看的是当前场景，编辑器里的独立 3D 舞台用来试改动。

| 工作区 | 可以试的事 | 本版边界 |
| --- | --- | --- |
| 地图编辑器 | 在同一片林地比较 12 棵和 48 棵树的分布。先看俯视草稿，再按批次写入 | 当前撒点面板使用 80×80 区域。可以调素材组合、数量、间距和种子，尚无通用地形笔刷 |
| 建模编辑器 | 载入 Studio 选区，按部件改色，切线框检查结构。也能先用内置森林树和风灯练习 | 手动缩放滑杆作用于整体。单个 MeshPart 不能直接拆成树干和树冠。UV 编辑与贴图烘焙需外部工具 |
| 特效编辑器 | 把风灯火焰单独拿出来看，先关掉烟，再调焰心、火星和光晕。切到黄昏检查可见度 | 本地粒子效果用于比较。实际挂载需要 Studio 目标和挂点，最终表现以引擎为准 |
| 实体角色配置器 | 读取选中对象可编辑的属性，改步速或跳跃，先在舞台上试跳 | 只能写入支持的字段。舞台试跳不能代替引擎里的碰撞和移动测试 |
| 可玩样板 | 用「雨夜找路」比较两种移动手感，试调步速与跳跃 | 目前提供这一条玩法样板。出生点、营地位置等结构调整留到下一轮部署 |

**已有作品也可以从中途开始。** 如果关卡已经搭好，只想换一个灯罩，就从 Studio 拉取当前选中物件，预览后选择「仅替换当前物件」。如果模型超过 64 个部件导致预览截断，或部件重名，工作台会限制原位写回。先缩小选区或整理命名，再重试。

### 用语音指挥，随时接回鼠标

场景占满屏幕时，可以从灵动岛查看连接状态、打开语音或进入工作台。可以按住快捷键说话，也可以选择「免开关」，回复过程中随时能打断。融合模式可使用本地语音检测、识别和声纹匹配，按需请求模型。Gemini Live 提供实时对话，可选发送视口关键帧。

「往左一点」很依赖上下文。**先点选目标，再说改动，最后看回执**，比反复描述对象名字更直接。声纹能辅助判断谁在说话，重要修改仍要核对目标和范围。

### 从素材到场景

可以从已有的 Studio 对象开始，也可以让 Agent 调用已安装的 **Blender** 或 **Sculta（原 Forma）** 制作资产。通过 Studio 提供的工具，还可以搜索创作者商店或库存，插入有权使用的素材。可用操作取决于当前账号和 Studio 授权。

上传自己的 GLB 前，GameCraft 会检查文件结构、三角形数量和场景尺寸等信息。Open Cloud 上传按创作者、资产类型和文件内容查重。若云端已返回操作 ID，本地等待超时后可以继续查询该次处理结果。文件尚未传完就断线时，仍可能需要重新上传。

<a id="agent"></a>
## Agent 如何决定下一步

**把营地改好，有时要调一个参数，有时要查一段脚本，还有时要撤回上一批改动。**

- **「火星太密了。」** 在特效编辑器里只调火星层，保留焰心与烟雾。编辑器会根据当前草稿校验 Agent 提出的修改，再更新预览。
- **「走到火堆边，按键却没有反应。」** 在主对话里请 Agent 检查交互脚本和触发条件，解释原因，再审阅文件差异。修完后回到 Studio 重试。
- **「撤掉这批树，保留我后来手动挪过的那几棵。」** 地图编辑器撤销批次时可以跳过有冲突的对象，保留后来的手动调整。支持[场景事务](backend/gas/engines/scene_transaction.py)的操作还会记录原值，用于读回核对与回滚。

主对话中的文件操作和部分 Studio 工具可以直接修改项目。需要先看方案时，明确要求「只读检查，先不要改」，并使用项目副本或版本控制。

### 让经验跟着任务走

[经验库](knowledge)按七个领域整理了 **51 篇专项经验**。例如，处理「玩家总在岔路走错」时，可以查[动线与引导](knowledge/level_design/spatial_flow_guiding_pacing.md)。处理「树挡住了灯」时，可以查[树木与植被](knowledge/modeling/trees_foliage.md)或[天气与雾](knowledge/lighting_atmosphere/weather_fog_volumetrics_mood.md)。

[建模 12 篇](knowledge/modeling) · [关卡 9 篇](knowledge/level_design) · [光照氛围 6 篇](knowledge/lighting_atmosphere) · [玩法 6 篇](knowledge/gameplay) · [动画特效 6 篇](knowledge/animation_vfx) · [界面 6 篇](knowledge/ui_hud) · [音频 6 篇](knowledge/audio)

主对话的[专项选择器](backend/gas/agent/domain_workflows.py)每轮最多选 3 篇。项目上下文、历史消息、画面和工具结果也会占用模型额度。

### 给不同模型不同程度的指导

[模型能力分级](backend/gas/agent/model_strength.py)从 S1 到 S5+，分别评估代码、空间推理、视觉理解和工具使用能力。需要更多指导时，保留分步流程和常见错误提醒。能力较强时，减少重复说明。最高档可以合并部分中间步骤，保留目标、约束和验收条件。模型能否一次做好，仍要看实际结果。

[运行策略](backend/gas/agent/runtime_policy.py)支持折叠长输出、短时复用只读查询、遇到限流后退避，以及限制单轮步数和 Token 用量。执行记录和用量估算有助于排查重复尝试。实际费用以服务商账单为准。

<a id="evolution"></a>
## GameCraft 说的「自进化」是什么

你可能希望它记住「这个项目尽量用声音引路」，也可能希望它本身多一个功能。这两种需求会改变不同的东西。

- **创作经验**可以保存偏好和复盘笔记，供后续任务参考。实验性的「M4 创意卡」还能记录玩家身份、核心玩法和约束，用来检查新提议是否偏离原意。
- **模型使用经验**记录任务表现和返工情况，帮助调整后续任务的指导力度。这个过程不会重新训练底层模型。
- **工具自身的升级（实验性 L3）**允许配置了源码环境和执行器的用户提出修改。进化控制台可以查看提案、确认策略、快照和恢复记录。源码修改涉及隔离工作区、路径检查和验证。启动异常时，恢复机制会尝试回到可用版本。

使用 L3 前请单独备份。**GameCraft 自身的恢复快照不覆盖你的全部游戏工程或已上传的云端资产。** 日常创作无需启用源码自修改。

<a id="start"></a>
## 开始使用

1. **安装桌面端。** Windows x64 解压完整 ZIP，运行 `GameCraft/GameCraft.exe`。Apple Silicon Mac 打开 DMG，将应用拖进「应用程序」，也可下载 [macOS ZIP](https://github.com/qjwyhdd1234/GameCraft/releases/latest)。
2. **先试本地预览。** 展开灵动岛，打开「创作工作台 → 建模编辑器 → 森林树」。选中 `CanopyLower`，用「部件/整体染色」给下层树冠换色。观察树干，再按「还原」。这一步无需连接 Studio 或调用付费模型。
3. **接入 AI。** 在设置中选择已安装并登录的 CLI，或配置模型 API。第一次可以要求「只读查看这个项目，告诉我玩家从哪里出生」，对照工具记录检查结果。
4. **连接真实项目。** 用 Roblox Studio 打开测试副本，启用 Studio MCP，保持窗口展开。在 GameCraft 确认连接和目标项目，先抓取快照，再试一次小范围修改。

<details>
<summary>连接、画面或语音有问题时</summary>

- **找不到 Studio**　先检查 Studio 的 MCP 设置。若自动发现失败，可用环境变量 `ROBLOX_STUDIO_MCP_EXE` 指向本机 StudioMCP 可执行文件，重启 GameCraft。
- **已连接但没有画面**　取消最小化。macOS 还需检查 GameCraft 的屏幕录制权限。控制连接和窗口捕获可以分别失败。
- **语音没有响应**　先检查麦克风权限、输入设备和语音模式。使用本地识别时检查模型资源，启用声纹后可重新录入。文字对话可独立使用。

</details>

### 本地数据与外部服务

桌面端在本机运行。默认数据目录为 Windows 的 `%LOCALAPPDATA%\GameAgentStudio` 或 macOS 的 `~/Library/Application Support/GameAgentStudio`。其中可能包含配置、会话、日志和快照。

所选 CLI、模型 API、实时语音或云端资产服务可能接收提示词、项目片段、画面、音频或上传的文件。使用私有项目时先检查服务和授权设置。分享日志前移除密钥、令牌、个人路径与未公开素材。

<a id="support"></a>
## 当前支持范围与方向

| 集成 | v0.10.3 的范围 |
| --- | --- |
| Roblox Studio | 主要接入目标。通过本机 Studio MCP 操作场景，结合窗口捕获、MobileSAM 轮廓与空间定位辅助选取 |
| Blender、Sculta | 可选的外部建模工具，需要单独安装 |
| Godot 4 | 实验性的 `.tscn` 文件操作，可验证部分 Node3D 的移动、读回和撤销。没有与 Studio 等同的实时工作台 |
| Unity、Unreal Engine | 尚未提供完整编辑流程 |
| AI 通道 | 可接入 Codex、Antigravity 等本地 CLI，或使用 OpenAI Chat Completions、Responses、Anthropic、Gemini 协议。各通道的工具、视觉和语音能力有差异 |

我们希望有一天，你说出一个玩法，Agent 就能根据模型能力和任务难度，决定是先做一个局部实验，还是直接交出一版能走、能玩、能继续改的样板。现阶段，可玩样板和模型分级只解决了其中一部分。衡量进展的标准很简单。**第一版能不能玩？不满意时能不能只改那一处？下一轮还能不能保留之前做对的部分？**

<a id="source"></a>
## 从源码运行

准备 Python 3.11 或更高版本、Node.js 和 npm。建议先激活独立的 Python 虚拟环境。

```shell
git clone https://github.com/qjwyhdd1234/GameCraft.git
cd GameCraft
cd frontend
npm ci
npm run build
cd ..
python -m pip install -e ./backend
python dreamcraft_entry.py
```

前端使用 React、TypeScript 和 Three.js。[桌面入口](backend/gas/desktop.py)通过 PyWebView 加载界面，[FastAPI 后端](backend/gas/app.py)连接 [Agent](backend/gas/agent/orchestrator.py)、[编辑器任务](backend/gas/agent/editor_tasks.py)和[引擎工具](backend/gas/engines)。桌面发行包使用 [PyInstaller](GameCraft.spec) 构建。

在 `frontend` 目录运行 `npm run typecheck` 检查前端。在仓库根目录用 `python -m pip install pytest` 安装测试工具，再运行 `python -m pytest backend/tests`。部分集成需要额外的模型、工具或引擎环境。

## 参与项目

如果一次修改偏离了你的想法，请告诉我们**原本想让玩家体验什么、你发出了什么指令、实际发生了什么**。附上版本、平台和可复现步骤，方便我们判断问题出在理解、执行还是结果检查。

[讨论创作方法](https://github.com/qjwyhdd1234/GameCraft/discussions) · [报告问题](https://github.com/qjwyhdd1234/GameCraft/issues/new/choose) · [贡献指南](CONTRIBUTING.md) · [安全反馈](SECURITY.md) · [更新记录](CHANGELOG.md) · [MITNC-1.0](LICENSE)
