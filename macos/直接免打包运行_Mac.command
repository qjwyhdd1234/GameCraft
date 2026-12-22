#!/usr/bin/env bash
set -euo pipefail

# 免打包直接启动 GameCraft（首次自动创建轻量 .venv-mac，后续秒开）
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
if [[ -f "$SCRIPT_DIR/gamecraft_entry.py" ]]; then
  ROOT_DIR="$SCRIPT_DIR"
else
  ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
fi
cd "$ROOT_DIR"

export PATH="/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin:$HOME/.local/bin:$PATH"

VENV_DIR="$ROOT_DIR/.venv-mac"
if [[ ! -x "$VENV_DIR/bin/python" ]]; then
  PYTHON_BIN=""
  for cand in \
    /opt/homebrew/bin/python3.13 \
    /opt/homebrew/bin/python3.12 \
    /opt/homebrew/bin/python3.11 \
    /usr/local/bin/python3.12 \
    "$(command -v python3.12 2>/dev/null || true)" \
    "$(command -v python3.11 2>/dev/null || true)" \
    "$(command -v python3 2>/dev/null || true)"; do
    if [[ -n "$cand" && -x "$cand" ]]; then
      VER="$("$cand" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")' 2>/dev/null || true)"
      case "$VER" in
        3.11|3.12|3.13)
          PYTHON_BIN="$cand"
          break
          ;;
      esac
    fi
  done

  if [[ -z "$PYTHON_BIN" ]]; then
    echo "[错误] 未找到 Python 3.11 ~ 3.13，请先运行: brew install python@3.12"
    read -n 1 -s -r -p "按任意键退出..." || true
    exit 1
  fi

  echo "[GameCraft] 首次初始化 macOS 运行环境 ($PYTHON_BIN)..."
  "$PYTHON_BIN" -m venv "$VENV_DIR"
  "$VENV_DIR/bin/python" -m pip install --upgrade pip wheel setuptools || \
    "$VENV_DIR/bin/python" -m pip install --upgrade pip wheel setuptools -i https://pypi.tuna.tsinghua.edu.cn/simple
  "$VENV_DIR/bin/pip" install -e "$ROOT_DIR/backend" || \
    "$VENV_DIR/bin/pip" install -e "$ROOT_DIR/backend" -i https://pypi.tuna.tsinghua.edu.cn/simple
fi

# 同步离线 MobileSAM 权重
APP_SUPPORT_ROOT="$HOME/Library/Application Support/GameCraft"
if [[ ! -f "$APP_SUPPORT_ROOT/config.json" && -d "$HOME/Library/Application Support/GameAgentStudio" ]]; then
  APP_SUPPORT_ROOT="$HOME/Library/Application Support/GameAgentStudio"
fi
APP_SUPPORT_MODELS="$APP_SUPPORT_ROOT/models/mobilesam"
if [[ ! -f "$APP_SUPPORT_MODELS/mobile_sam_image_encoder.onnx" && -f "$ROOT_DIR/models/mobilesam/mobile_sam_image_encoder.onnx" ]]; then
  mkdir -p "$APP_SUPPORT_MODELS"
  cp -f "$ROOT_DIR/models/mobilesam/"*.onnx "$APP_SUPPORT_MODELS/"
fi

echo "[GameCraft] 正在启动原生 macOS 桌面窗口 (Apple CoreML 轮廓引擎就绪)..."
exec "$VENV_DIR/bin/python" "$ROOT_DIR/gamecraft_entry.py"
