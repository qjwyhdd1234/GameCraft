# GameCraft（macOS Apple Silicon / M4 版）

本压缩包已预编译完整前端（无需安装 Node.js）并内置 **MobileSAM ONNX 离线权重**（约 45 MB，Mac mini M4 自动启用 **Apple CoreML** 硬件加速），只需两步即可在 Mac 上运行或生成独立 `.app` / `.dmg`。

## 前置条件（仅需一次）

Mac 上已安装 Python 3.11 / 3.12 / 3.13（推荐 Homebrew 安装）：

```bash
brew install python@3.12
```

> 若通过隔空投送 / 微信 / 网盘传入 Mac 后双击被系统拦截，先在终端对解压后的文件夹执行一次解除隔离属性：
> ```bash
> xattr -cr /你的解压路径/GameCraft-macOS-M4
> ```

## 使用方式（任选其一）

### 方式一：一键打包成独立 `GameCraft.app` 和 `.dmg`（推荐）

1. 直接双击解压目录里的 **`双击一键生成Mac版.command`**（或在终端执行 `bash macos/build_mac_app.sh`）。
2. 等待约 1~2 分钟，自动生成：
   - `dist/GameCraft.app`（原生 Apple Silicon 应用，Retina 高清 + 原生红绿灯窗口 + 已签名）
   - `dist/GameCraft-macOS-arm64.dmg`（可直接拖进 `/Applications` 安装）
3. 之后即可像普通 Mac 软件一样从「启动台 / 程序坞」直接打开，不需要留着源码文件夹。

### 方式二：免打包直接运行

直接双击解压目录里的 **`直接免打包运行_Mac.command`**（首次自动建轻量 `.venv-mac`，后续秒开）。

## macOS 专属适配清单

- **数据目录**：`~/Library/Application Support/GameAgentStudio`
- **轮廓识别加速**：`onnxruntime` 自动优先 `CoreMLExecutionProvider`（Apple Neural Engine / GPU），离线加载随包权重。
- **原生窗口体验**：保留 macOS 原生标题栏与红绿灯控制，支持 `⌘K` / `⌘B` / `⌘\` / `⌘N` 快捷键，自动跟随系统浅色/深色外观。
- **工具链自动发现**：自动补齐 `/opt/homebrew/bin`、`~/.local/bin` PATH，自动探测 `/Applications/RobloxStudio.app`、`/Applications/Blender.app`、`sculta-3d`、`agy`、`codex`、`claude` 与 `CC Switch` 数据库。
