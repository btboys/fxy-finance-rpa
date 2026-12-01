; Inno Setup：把 dist\FxyBridge.exe 打成安装包（可选）
; AppId 沿用旧版 GUID，保证 JdyRpa 老安装可原地升级
#define AppName "纷析云旧账导入"
#define AppExe "FxyBridge.exe"
; 版本号由 CI 用 /DAppVer=<ver> 覆盖（取自 fxy_bridge.__version__），源码直接打包时用下面的默认值
#ifndef AppVer
  #define AppVer "0.6.2"
#endif

[Setup]
AppId={{7F1C3B52-2B7E-4A6E-9C1D-9A0B5E6C4D21}
AppName={#AppName}
AppVersion={#AppVer}
DefaultDirName={autopf}\FxyBridge
DefaultGroupName={#AppName}
OutputDir=..\dist
OutputBaseFilename=FxyBridge-Setup-{#AppVer}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64compatible
; 安装包与卸载入口图标
SetupIconFile=..\packaging\icon\icon.ico

[Files]
Source: "..\dist\{#AppExe}"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; Flags: unchecked