; Inno Setup：把 dist\JdyRpa.exe 打成安装包（可选）
#define AppName "纷析云旧账导入"
#define AppExe "JdyRpa.exe"
#define AppVer "0.3.2"

[Setup]
AppId={{7F1C3B52-2B7E-4A6E-9C1D-9A0B5E6C4D21}
AppName={#AppName}
AppVersion={#AppVer}
DefaultDirName={autopf}\JdyRpa
DefaultGroupName={#AppName}
OutputDir=..\dist
OutputBaseFilename=JdyRpa-Setup-{#AppVer}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64compatible

[Files]
Source: "..\dist\{#AppExe}"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; Flags: unchecked
