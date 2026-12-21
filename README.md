<p align="center"><img src="docs/images/gamecraft-zh.jpg" width="100%" alt="GameCraft · 把灵感变成能玩的世界。灯塔小岛为品牌概念插画。" /></p>

<p align="center"><strong>简体中文</strong> &nbsp; / &nbsp; <a href="README.en.md">English</a></p>

<p align="center"><strong>为 Roblox Studio 打造的开源桌面 AI 助手</strong><br/>选中物件，说出想法。先看预览，再放回场景。</p>

<p align="center"><a href="https://github.com/qjwyhdd1234/GameCraft/releases/download/v0.10.3/GameCraft-0.10.3-win64.zip"><strong>Windows x64 ↓</strong></a> &nbsp; · &nbsp; <a href="https://github.com/qjwyhdd1234/GameCraft/releases/download/v0.10.3/GameCraft-0.10.3-macOS-arm64.dmg"><strong>macOS arm64 ↓</strong></a><br/><sub><a href="https://github.com/qjwyhdd1234/GameCraft/releases/tag/v0.10.3">v0.10.3</a> &nbsp; / &nbsp; <a href="https://github.com/qjwyhdd1234/GameCraft/releases/latest">最新发布</a> &nbsp; / &nbsp; <a href="LICENSE">Apache-2.0</a></sub></p>

## 第一次试用，给树冠换个颜色

> 把选中的树冠调成偏青的绿色，树干保持原样。

打开测试场景，选一棵树冠和树干分开的树。把选中对象载入建模编辑器，输入这句话，或打开语音后直接说。核对树干没有变化，再选「仅替换当前物件」。如果预览不合适，可以先撤销。

![GameCraft 工作台实机截图。左侧是对话与场景快照，右侧是预览和参考图](docs/images/workspace-overview.png)

*上图为当前工作台界面。页顶灯塔小岛是品牌概念插画。*

## 第一次打开

1. **安装。** Windows x64 请完整解压 ZIP，再运行 `GameCraft/GameCraft.exe`。Apple Silicon Mac 请把应用拖进「应用程序」。也可下载 [macOS ZIP](https://github.com/qjwyhdd1234/GameCraft/releases/download/v0.10.3/GameCraft-0.10.3-macOS-arm64.zip)。
2. **配置模型。** 在设置中选择已登录的本地 CLI 或配置模型 API。使用远程模型时，服务商可能收取费用。首次体验可以只打字。
3. **连接 Studio。** 打开测试项目，确认 GameCraft 显示已连接。若没有连接，可先整理资产草稿或预览特效。写回场景需要可用的 Studio 连接。

## 从一件物品到一片场景

| 想做什么 | 从这里开始 |
| --- | --- |
| 看清要改的对象 | 在实时视口里定位目标，核对场景和选区 |
| 精修模型 | 在建模舞台选择独立部件，调整大小、方向、颜色或透明度 |
| 布置地图 | 选素材和区域，先估算数量与间距，再分批放置 |
| 调整特效 | 预览特效层，单独改颜色或启用状态 |
| 配置角色 | 读取实体已有属性，在允许范围内修改数值 |

**当前边界**　单个整体网格只能整体调整。部件超过 64 个导致预览截断，或存在重名部件时，工作台会限制原位写回。Unity、Godot 和 Unreal 的完整编辑流程尚未开放。

<details>
<summary>看设计画布、语音面板和方案预览</summary>

### 设计画布
![工作台里的参考图和方案卡片](docs/images/canvas-board.png)

### 语音面板
<img src="docs/images/dynamic-island-voice.png" width="360" alt="展开的语音控制面板" />

### 方案预览
![对照语音提出的多个方案](docs/images/voice-proposal-deck.png)

</details>

<details>
<summary>给开发者 · 运行源码与查看架构</summary>

使用 Python 3.11 或以上版本、Node.js 与 npm。以下命令适用于已激活的 Python 虚拟环境。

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

```mermaid
flowchart TD
    A["文字、语音或选区"] --> B["GameCraft 桌面工作台"]
    B --> C["主对话 Agent · 按需选用专项经验"]
    B --> D["编辑器 · 规划修改并预览"]
    C --> E["工具执行与结果检查"]
    D --> E
    E --> F["Roblox Studio 与 Open Cloud"]
    E --> G["Blender 或 Sculta"]
```

主对话可按任务从 7 个方向的 51 篇经验中选择内容。编辑器有独立的修改规划流程。浏览 [经验库](knowledge) 和 [版本记录](CHANGELOG.md)。

</details>

## 一起改进 GameCraft

[讨论创作方法](https://github.com/qjwyhdd1234/GameCraft/discussions) · [报告问题](https://github.com/qjwyhdd1234/GameCraft/issues/new/choose) · [贡献指南](CONTRIBUTING.md) · [安全反馈](SECURITY.md)

反馈时请附版本、平台、复现步骤和预期结果。请隐去密钥、个人信息及未公开的项目内容。
