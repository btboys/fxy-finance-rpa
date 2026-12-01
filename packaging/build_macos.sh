#!/usr/bin/env bash
# macOS：产出 dist/FxyBridge.app（可再压成 zip 分发）
set -euo pipefail
cd "$(dirname "$0")/.."
python3 -m pip install -q -r requirements.txt pywebview pyinstaller
python3 -m PyInstaller --noconfirm --clean --windowed \
  --name FxyBridge \
  --osx-bundle-identifier cn.fxy.bridge \
  --hidden-import webview.platforms.cocoa \
  --add-data "fxy_bridge/server/static:fxy_bridge/server/static" \
  run_desktop.py
echo "done: dist/FxyBridge.app"