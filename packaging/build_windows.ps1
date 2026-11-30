# Windows：产出 dist\JdyRpa.exe（单文件，双击即用）
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
python -m pip install -q -r requirements.txt pywebview pyinstaller pythonnet
python -m PyInstaller --noconfirm --clean --windowed --onefile `
  --name JdyRpa `
  --hidden-import webview.platforms.winforms `
  --add-data "jdy_rpa/static;jdy_rpa/static" `
  run_desktop.py
Write-Host "done: dist\JdyRpa.exe"
