#!/usr/bin/env bash
set -euo pipefail

# GameCraft — macOS Apple Silicon (M1/M2/M3/M4) 原生 .app + .dmg 构建脚本

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT_DIR"

export PATH="/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin:$HOME/.local/bin:$PATH"
export COPYFILE_DISABLE=1

echo "============================================================"
echo "  GameCraft (macOS Apple Silicon 打包)"
echo "============================================================"
echo "[1/6] 检测系统环境..."
ARCH="$(uname -m)"
echo "  架构: $ARCH  |  目录: $ROOT_DIR"
if [[ "$ARCH" != "arm64" ]]; then
  echo "  [提示] 当前终端为 ${ARCH}；若在 Apple Silicon Mac 上运行，请勿用 Rosetta 终端打开。"
fi

# 查找 Python 3.11 ~ 3.13 基础解释器（优先 3.12，避免在已激活或 CI 虚拟环境内嵌套创建 .venv-mac）
_resolve_base_python() {
  local cand="$1"
  [[ -n "$cand" && -x "$cand" ]] || return 1
  "$cand" -c '
import os, pathlib, sys
ver = (sys.version_info.major, sys.version_info.minor)
if ver not in ((3, 11), (3, 12), (3, 13)):
    raise SystemExit(1)
if sys.prefix != sys.base_prefix:
    base = getattr(sys, "_base_executable", "") or ""
    if base and os.access(base, os.X_OK):
        print(base)
        raise SystemExit(0)
    alt = pathlib.Path(sys.base_prefix) / "bin" / f"python{ver[0]}.{ver[1]}"
    if alt.is_file() and os.access(alt, os.X_OK):
        print(str(alt))
        raise SystemExit(0)
    raise SystemExit(1)
print(os.path.realpath(sys.executable))
' 2>/dev/null
}

PYTHON_BIN=""
for cand in \
  "${GAMECRAFT_BASE_PYTHON:-}" \
  "$(command -v python3.12 2>/dev/null || true)" \
  /opt/homebrew/bin/python3.12 \
  /usr/local/bin/python3.12 \
  "$(command -v python3.11 2>/dev/null || true)" \
  /opt/homebrew/bin/python3.11 \
  /usr/local/bin/python3.11 \
  "$(command -v python3.13 2>/dev/null || true)" \
  /opt/homebrew/bin/python3.13 \
  /usr/local/bin/python3.13 \
  "$(command -v python3 2>/dev/null || true)"; do
  if RESOLVED_PY="$(_resolve_base_python "$cand")"; then
    if [[ -n "$RESOLVED_PY" && -x "$RESOLVED_PY" ]]; then
      PYTHON_BIN="$RESOLVED_PY"
      break
    fi
  fi
done

if [[ -z "$PYTHON_BIN" ]]; then
  echo "[错误] 未找到 Python 3.11 ~ 3.13 基础解释器。"
  echo "请先在终端执行：brew install python@3.12"
  echo "（如未安装 Homebrew，可访问 https://brew.sh 或官网安装 Python 3.12）"
  exit 1
fi
echo "  使用基础 Python: $PYTHON_BIN ($("$PYTHON_BIN" --version))"

echo "[2/6] 准备隔离虚拟环境 (.venv-mac) 并安装原生依赖..."
VENV_DIR="$ROOT_DIR/.venv-mac"
if [[ ! -x "$VENV_DIR/bin/python" ]]; then
  "$PYTHON_BIN" -m venv "$VENV_DIR"
fi
VENV_PY="$VENV_DIR/bin/python"
VENV_PIP="$VENV_DIR/bin/pip"

PIP_EXTRA_ARGS=()
if [[ -n "${PIP_INDEX_URL:-}" ]]; then
  PIP_EXTRA_ARGS+=(-i "$PIP_INDEX_URL")
fi

if "$VENV_PY" -c "import webview, onnxruntime, cv2, fastapi, uvicorn, mcp, socksio, certifi, PyInstaller" >/dev/null 2>&1; then
  echo "  核心依赖与 PyInstaller 已就绪，跳过联网安装。"
else
  "$VENV_PY" -m pip install --upgrade pip wheel setuptools ${PIP_EXTRA_ARGS[@]+"${PIP_EXTRA_ARGS[@]}"} || \
    "$VENV_PY" -m pip install --upgrade pip wheel setuptools -i https://pypi.tuna.tsinghua.edu.cn/simple

  if ! "$VENV_PIP" install -e "$ROOT_DIR/backend" "pyinstaller>=6.10" ${PIP_EXTRA_ARGS[@]+"${PIP_EXTRA_ARGS[@]}"}; then
    echo "  [提示] 默认源安装较慢或受阻，自动切换清华镜像源重试..."
    "$VENV_PIP" install -e "$ROOT_DIR/backend" "pyinstaller>=6.10" -i https://pypi.tuna.tsinghua.edu.cn/simple
  fi
  "$VENV_PIP" install sherpa-onnx ${PIP_EXTRA_ARGS[@]+"${PIP_EXTRA_ARGS[@]}"} || true
fi

echo "  校验核心运行库与 Apple CoreML 加速..."
"$VENV_PY" -c "
import webview, onnxruntime as ort, cv2, fastapi, uvicorn, mcp
print('  ONNX Runtime:', ort.__version__, '| Providers:', ort.get_available_providers())
"

echo "[3/6] 预置 MobileSAM 本地轮廓识别模型..."
APP_SUPPORT_ROOT="$HOME/Library/Application Support/GameCraft"
if [[ ! -f "$APP_SUPPORT_ROOT/config.json" && -d "$HOME/Library/Application Support/GameAgentStudio" ]]; then
  APP_SUPPORT_ROOT="$HOME/Library/Application Support/GameAgentStudio"
fi
APP_SUPPORT_MODELS="$APP_SUPPORT_ROOT/models/mobilesam"
if [[ -f "$ROOT_DIR/models/mobilesam/mobile_sam_image_encoder.onnx" && -f "$ROOT_DIR/models/mobilesam/sam_mask_decoder_multi.onnx" ]]; then
  mkdir -p "$APP_SUPPORT_MODELS"
  cp -f "$ROOT_DIR/models/mobilesam/mobile_sam_image_encoder.onnx" "$APP_SUPPORT_MODELS/"
  cp -f "$ROOT_DIR/models/mobilesam/sam_mask_decoder_multi.onnx" "$APP_SUPPORT_MODELS/"
  echo "  已同步离线 MobileSAM 权重到: $APP_SUPPORT_MODELS"
else
  echo "  [提示] 未发现随包 models/mobilesam，首次点击识别时会自动在线下载。"
fi

echo "[4/6] 检查前端构建产物 (frontend/dist)..."
if [[ -x "$ROOT_DIR/frontend/node_modules/.bin/vite" ]] && command -v npm >/dev/null 2>&1; then
  echo "  用当前源码重新编译 React 前端..."
  npm --prefix "$ROOT_DIR/frontend" run build
elif [[ ! -f "$ROOT_DIR/frontend/dist/index.html" ]]; then
  if ! command -v npm >/dev/null 2>&1; then
    echo "[错误] 缺少 frontend/dist 且未安装 Node.js/npm，无法编译前端。"
    exit 1
  fi
  echo "  正在编译 React 前端..."
  npm --prefix "$ROOT_DIR/frontend" ci
  npm --prefix "$ROOT_DIR/frontend" run build
else
  echo "  已检测到预编译 frontend/dist（免 Node.js，直接打包）"
fi

if [[ ! -f "$ROOT_DIR/assets/gamecraft.icns" && -f "$ROOT_DIR/assets/gamecraft_app.png" ]]; then
  echo "  生成 Apple .icns 图标..."
  "$VENV_PY" "$ROOT_DIR/macos/make_icns.py"
fi

echo "[5/6] 使用 PyInstaller 构建原生 GameCraft.app..."
rm -rf "$ROOT_DIR/build" "$ROOT_DIR/dist/GameCraft" "$ROOT_DIR/dist/GameCraft.app"

ADD_DATA_ARGS=(
  --add-data "$ROOT_DIR/frontend/dist:frontend/dist"
  --add-data "$ROOT_DIR/knowledge:knowledge"
  --add-data "$ROOT_DIR/assets:assets"
)
if [[ -f "$ROOT_DIR/version.json" ]]; then
  ADD_DATA_ARGS+=(--add-data "$ROOT_DIR/version.json:.")
fi
GIT_SHA="$(git -C "$ROOT_DIR" rev-parse HEAD 2>/dev/null || echo 'unknown')"
GIT_DIRTY="$(git -C "$ROOT_DIR" status --porcelain -uno 2>/dev/null | wc -l | tr -d ' ')"
BUILD_TIME="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
mkdir -p "$ROOT_DIR/build"
"$VENV_PY" -c "
import json, pathlib, sys
root = pathlib.Path(sys.argv[1])
p = root / 'build' / 'build_info.json'
sha = sys.argv[2]
dirty = int(sys.argv[3]) > 0
build_time = sys.argv[4]
version = '0.10.15'
vfile = root / 'version.json'
if vfile.is_file():
    try:
        version = str(json.loads(vfile.read_text(encoding='utf-8')).get('version') or version).strip() or version
    except Exception:
        pass
p.write_text(json.dumps({
    'version': version,
    'buildSha': sha,
    'buildDirty': dirty,
    'buildTime': build_time,
    'builtAt': build_time,
    'gitSha': sha,
    'gitDirty': dirty,
}, ensure_ascii=False, indent=2), encoding='utf-8')
" "$ROOT_DIR" "$GIT_SHA" "$GIT_DIRTY" "$BUILD_TIME"
ADD_DATA_ARGS+=(--add-data "$ROOT_DIR/build/build_info.json:.")
if [[ -f "$ROOT_DIR/evolution/agent_runtime_policy.json" ]]; then
  ADD_DATA_ARGS+=(--add-data "$ROOT_DIR/evolution/agent_runtime_policy.json:evolution")
fi
SENSEVOICE="sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"
VOICE_BUNDLED=0
VOICE_MISSING=()
for model in silero_vad.onnx 3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx \
             "$SENSEVOICE/model.int8.onnx" "$SENSEVOICE/tokens.txt"; do
  if [[ -f "$ROOT_DIR/models/voice/$model" ]]; then
    MODEL_DIR="$(dirname "$model")"
    if [[ "$MODEL_DIR" == "." ]]; then
      ADD_DATA_ARGS+=(--add-data "$ROOT_DIR/models/voice/$model:models/voice")
    else
      ADD_DATA_ARGS+=(--add-data "$ROOT_DIR/models/voice/$model:models/voice/$MODEL_DIR")
    fi
    VOICE_BUNDLED=$((VOICE_BUNDLED + 1))
  else
    VOICE_MISSING+=("$model")
  fi
done
if [[ "$VOICE_BUNDLED" -eq 4 ]]; then
  echo "  [语音资源] 已随包内置全部 4 个本地语音模型文件 (models/voice/)。"
else
  echo "  [语音资源] 已随包内置 ${VOICE_BUNDLED}/4 个文件；缺失: ${VOICE_MISSING[*]}"
  echo "             运行时将从官方 k2-fsa/sherpa-onnx Release 源按需下载至应用数据目录。"
fi
if [[ -f "$ROOT_DIR/models/mobilesam/mobile_sam_image_encoder.onnx" ]]; then
  ADD_DATA_ARGS+=(--add-data "$ROOT_DIR/models/mobilesam:models/mobilesam")
fi

ICON_ARGS=()
if [[ -f "$ROOT_DIR/assets/gamecraft.icns" ]]; then
  ICON_ARGS+=(--icon "$ROOT_DIR/assets/gamecraft.icns")
fi

SHERPA_ARGS=()
if "$VENV_PY" -c "import sherpa_onnx" >/dev/null 2>&1; then
  SHERPA_ARGS+=(--collect-all sherpa_onnx)
fi

"$VENV_PY" -m PyInstaller \
  --noconfirm \
  --clean \
  --windowed \
  --onedir \
  --name "GameCraft" \
  --osx-bundle-identifier "com.gamecraft.studio" \
  --paths "$ROOT_DIR/backend" \
  ${ICON_ARGS[@]+"${ICON_ARGS[@]}"} \
  ${ADD_DATA_ARGS[@]+"${ADD_DATA_ARGS[@]}"} \
  --collect-all onnxruntime \
  --collect-all certifi \
  ${SHERPA_ARGS[@]+"${SHERPA_ARGS[@]}"} \
  --collect-submodules webview \
  --collect-submodules mcp.client \
  --collect-submodules mcp.shared \
  --collect-submodules uvicorn \
  --collect-submodules websockets \
  --collect-submodules gas.agent.runtime \
  --collect-submodules gas.engines.sprite2d \
  --collect-submodules gas.engines.mcp_client \
  --collect-submodules gas.engines.progress_ledger \
  --collect-submodules gas.engines.sfx2d \
  --collect-submodules gas.engines.workspace_exec \
  --collect-submodules gas.engines.godot4 \
  --collect-submodules gas.engines.adapters \
  --collect-submodules gas.routers \
  --hidden-import socksio \
  --hidden-import objc \
  --hidden-import Foundation \
  --hidden-import AppKit \
  --hidden-import WebKit \
  --hidden-import UniformTypeIdentifiers \
  --hidden-import PyObjCTools.AppHelper \
  --hidden-import multipart \
  --hidden-import cv2 \
  --hidden-import PIL \
  --hidden-import sqlite3 \
  --hidden-import gas.voice_mcp_stdio \
  --hidden-import gas.engines.voice_adapter \
  --hidden-import gas.engines.voice_intent_engine \
  --hidden-import gas.engines.voice_realtime \
  --hidden-import gas.engines.cockpit_tools \
  --hidden-import gas.engines.open_cloud \
  --hidden-import gas.engines.viewport_stream \
  --hidden-import gas.engines.evolution_watchdog \
  --hidden-import gas.engines.local_fleet \
  --hidden-import gas.engines.control_plane \
  --hidden-import gas.engines.evolution_runner \
  --hidden-import gas.engines.overlay_loader \
  --hidden-import gas.engines.base_upgrader \
  --hidden-import gas.engines.scene_transaction \
  --hidden-import gas.engines.map_editor \
  --hidden-import gas.engines.playable_template \
  --hidden-import gas.engines.asset_vfx_workbench \
  --hidden-import gas.engines.canvas_assets \
  --hidden-import gas.engines.multi_engine_adapter \
  --hidden-import gas.engines.adaptive_builder \
  --hidden-import gas.engines.intent_resolution \
  --hidden-import gas.engines.creation_flow \
  --hidden-import gas.engines.entity_inspector \
  --hidden-import gas.engines.forest \
  --hidden-import gas.engines.run_stream_hub \
  --hidden-import gas.engines.diagnostics_bundle \
  --hidden-import gas.engines._io \
  --hidden-import gas.engines._luau \
  --hidden-import gas.agent.creator_workbench_tools \
  --hidden-import gas.agent.editor_tasks \
  --hidden-import gas.agent.model_strength \
  --hidden-import Quartz \
  --hidden-import edge_tts \
  --exclude-module mcp.cli \
  --exclude-module typer \
  --exclude-module pytest \
  --exclude-module tkinter \
  "$ROOT_DIR/gamecraft_entry.py"

APP_PATH="$ROOT_DIR/dist/GameCraft.app"
PLIST="$APP_PATH/Contents/Info.plist"
if [[ -f "$PLIST" ]]; then
  /usr/libexec/PlistBuddy -c "Delete :NSHighResolutionCapable" "$PLIST" >/dev/null 2>&1 || true
  /usr/libexec/PlistBuddy -c "Add :NSHighResolutionCapable bool true" "$PLIST"
  /usr/libexec/PlistBuddy -c "Delete :CFBundleDisplayName" "$PLIST" >/dev/null 2>&1 || true
  /usr/libexec/PlistBuddy -c "Add :CFBundleDisplayName string GameCraft" "$PLIST"
  APP_VER="$("$VENV_PY" -c "import json; print(json.load(open('$ROOT_DIR/version.json', encoding='utf-8')).get('version', '0.10.15'))" 2>/dev/null || echo '0.10.15')"
  APP_BUILD_VER="$("$VENV_PY" -c "
import re, sys
v = sys.argv[1].strip().lstrip('vV')
m = re.match(r'^(\d+(?:\.\d+){0,2})(?:[-.]r(\d+))?', v, flags=re.I)
if m:
    base = m.group(1)
    rev = m.group(2)
    print(f'{base}.{rev}' if rev else base)
else:
    nums = re.findall(r'\d+', v)
    print('.'.join(nums[:4]) if nums else '0.10.15')
" "$APP_VER")"
  echo "  Info.plist 版本: CFBundleShortVersionString=$APP_VER | CFBundleVersion=$APP_BUILD_VER"
  /usr/libexec/PlistBuddy -c "Delete :CFBundleShortVersionString" "$PLIST" >/dev/null 2>&1 || true
  /usr/libexec/PlistBuddy -c "Add :CFBundleShortVersionString string $APP_VER" "$PLIST"
  /usr/libexec/PlistBuddy -c "Delete :CFBundleVersion" "$PLIST" >/dev/null 2>&1 || true
  /usr/libexec/PlistBuddy -c "Add :CFBundleVersion string $APP_BUILD_VER" "$PLIST"
  /usr/libexec/PlistBuddy -c "Delete :LSMinimumSystemVersion" "$PLIST" >/dev/null 2>&1 || true
  /usr/libexec/PlistBuddy -c "Add :LSMinimumSystemVersion string 13.0" "$PLIST"
  /usr/libexec/PlistBuddy -c "Delete :NSLocalNetworkUsageDescription" "$PLIST" >/dev/null 2>&1 || true
  /usr/libexec/PlistBuddy -c "Add :NSLocalNetworkUsageDescription string GameCraft 需要访问本机 127.0.0.1 服务及 Roblox Studio 本地通信端口。" "$PLIST"
  /usr/libexec/PlistBuddy -c "Delete :NSMicrophoneUsageDescription" "$PLIST" >/dev/null 2>&1 || true
  /usr/libexec/PlistBuddy -c "Add :NSMicrophoneUsageDescription string GameCraft 需要访问麦克风以启用本地声纹门控与实时语音操控。" "$PLIST"
fi

echo "  执行 Apple Silicon 必需的本地 Ad-Hoc 代码签名..."
xattr -cr "$APP_PATH" || true
codesign --force --deep --sign - "$APP_PATH"

echo "[6/6] 生成 GameCraft-macOS-${ARCH}.dmg 安装镜像..."
DMG_PATH="$ROOT_DIR/dist/GameCraft-macOS-${ARCH}.dmg"
DMG_STAGE="$ROOT_DIR/build/dmg_stage"
rm -rf "$DMG_STAGE" "$DMG_PATH"
mkdir -p "$DMG_STAGE"
cp -R "$APP_PATH" "$DMG_STAGE/"
ln -s /Applications "$DMG_STAGE/Applications"

DMG_OK=0
for attempt in 1 2 3; do
  rm -f "$DMG_PATH"
  sync
  if hdiutil create \
    -volname "GameCraft" \
    -srcfolder "$DMG_STAGE" \
    -ov \
    -format UDZO \
    "$DMG_PATH"; then
    DMG_OK=1
    break
  fi
  echo "  [警告] hdiutil create 第 ${attempt} 次失败，等待后重试..."
  sleep 3
done
if [[ "$DMG_OK" -ne 1 ]]; then
  echo "[错误] hdiutil create 连续 3 次失败，终止打包。"
  rm -rf "$DMG_STAGE"
  exit 1
fi

rm -rf "$DMG_STAGE"

echo ""
echo "============================================================"
echo "  打包完成！"
echo "  独立应用: $APP_PATH"
echo "  安装镜像: $DMG_PATH"
echo "  将「GameCraft.app」拖入「应用程序 (Applications)」即可使用。"
echo "============================================================"
