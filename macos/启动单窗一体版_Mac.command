#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/electron"
export ELECTRON_MIRROR="${ELECTRON_MIRROR:-https://npmmirror.com/mirrors/electron/}"
if [ ! -d "node_modules/electron" ]; then
  echo "[GameCraft] 首次启动，正在安装 Electron 单窗口一体壳依赖..."
  npm install --no-audit --no-fund
fi
exec npx electron .
