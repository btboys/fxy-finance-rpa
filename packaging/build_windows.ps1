# Windows：产出 dist\FxyBridge.exe（单文件，双击即用）
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
python -m pip install -q -r requirements.txt pywebview pyinstaller pythonnet
python -m PyInstaller --noconfirm --clean --windowed --onefile `
  --name FxyBridge `
  --icon packaging\icon\icon.ico `
  --hidden-import webview.platforms.winforms `
  --collect-submodules fxy_bridge `
  --add-data "fxy_bridge/server/static;fxy_bridge/server/static" `
  run_desktop.py
Write-Host "done: dist\FxyBridge.exe"