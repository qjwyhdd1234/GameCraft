#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
if [[ -f "$SCRIPT_DIR/dreamcraft_entry.py" ]]; then
  ROOT_DIR="$SCRIPT_DIR"
else
  ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
fi
bash "$ROOT_DIR/macos/build_mac_app.sh"

echo ""
echo "正在访达 (Finder) 中打开输出目录..."
open "$ROOT_DIR/dist"
read -n 1 -s -r -p "按任意键关闭终端窗口..." || true
echo ""
