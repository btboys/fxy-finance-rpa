#!/usr/bin/env bash
# macOS：产出 dist/FxyBridge.app（可再压成 zip 分发）
set -euo pipefail
cd "$(dirname "$0")/.."
python3 -m pip install -q -r requirements.txt pywebview pyinstaller
python3 -m PyInstaller --noconfirm --clean --windowed \
  --name FxyBridge \
  --icon packaging/icon/icon.icns \
  --osx-bundle-identifier cn.fxy.bridge \
  --hidden-import webview.platforms.cocoa \
  --collect-submodules fxy_bridge \
  --add-data "fxy_bridge/server/static:fxy_bridge/server/static" \
  run_desktop.py

# 版本号写进 Info.plist（PyInstaller 默认是 0.0.0，Finder「显示简介」会不符）
ver="$(python3 -c "import re,pathlib;print(re.search(r'__version__ = \"([^\"]+)\"', pathlib.Path('fxy_bridge/__init__.py').read_text()).group(1))")"
for key in CFBundleShortVersionString CFBundleVersion; do
  /usr/libexec/PlistBuddy -c "Set :$key $ver" dist/FxyBridge.app/Contents/Info.plist 2>/dev/null \
    || /usr/libexec/PlistBuddy -c "Add :$key string $ver" dist/FxyBridge.app/Contents/Info.plist
done
# 改 Info.plist 会让 PyInstaller 的临时签名失效，重新做一次 ad-hoc 签名
/usr/bin/codesign --force --sign - dist/FxyBridge.app
echo "done: dist/FxyBridge.app (v$ver)"