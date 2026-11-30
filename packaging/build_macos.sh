#!/usr/bin/env bash
# macOS：产出 dist/JdyRpa.app（可再压成 zip 分发）
set -euo pipefail
cd "$(dirname "$0")/.."
python3 -m pip install -q -r requirements.txt pywebview pyinstaller
python3 -m PyInstaller --noconfirm --clean --windowed \
  --name JdyRpa \
  --osx-bundle-identifier cn.jdy.accset \
  --hidden-import webview.platforms.cocoa \
  --add-data "jdy_rpa/static:jdy_rpa/static" \
  run_desktop.py
echo "done: dist/JdyRpa.app"
