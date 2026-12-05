; Inno Setup 6 script for LocalSTTBridge Windows standalone installer
; Supports /VERYSILENT and /SILENT for unattended installation.

#ifndef AppVersion
  #define AppVersion "0.2.0"
#endif

#ifndef DistDir
  #define DistDir "..\dist\LocalSTTBridge"
#endif

#ifndef OutputDir
  #define OutputDir "..\dist\installer"
#endif

[Setup]
AppId={{8F6C2B3D-9E14-4C7A-A2C1-5F71A3C8B901}
AppName=LocalSTTBridge
AppVersion={#AppVersion}
AppPublisher=mowthow-works
AppPublisherURL=https://github.com/mowthow-works/LocalSTTBridge
AppSupportURL=https://github.com/mowthow-works/LocalSTTBridge/issues
DefaultDirName={autopf}\LocalSTTBridge
DefaultGroupName=LocalSTTBridge
DisableProgramGroupPage=yes
LicenseFile=..\LICENSE
OutputDir={#OutputDir}
OutputBaseFilename=LocalSTTBridge-Setup
SetupIconFile=app.ico
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=admin
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "japanese"; MessagesFile: "compiler:Languages\Japanese.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "startup"; Description: "Windows 起動時に LocalSTTBridge を自動起動する"; GroupDescription: "追加オプション:"
Name: "firewall"; Description: "LAN 内からの接続を許可する (Windows ファイアウォール: 8081/TCP プライベートネットワーク)"; GroupDescription: "追加オプション:"
Name: "desktopicon"; Description: "デスクトップにショートカットを作成する"; GroupDescription: "追加オプション:"; Flags: unchecked

[Files]
Source: "{#DistDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\LocalSTTBridge"; Filename: "{app}\LocalSTTBridge.exe"
Name: "{group}\LocalSTTBridge のアンインストール"; Filename: "{uninstallexe}"
Name: "{autodesktop}\LocalSTTBridge"; Filename: "{app}\LocalSTTBridge.exe"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "LocalSTTBridge"; ValueData: """{app}\LocalSTTBridge.exe"""; Flags: uninsdeletevalue; Tasks: startup

[Run]
; Add Windows Firewall inbound rule for 8081/TCP on Private network if selected
Filename: "netsh"; Parameters: "advfirewall firewall add rule name=""LocalSTTBridge (TCP 8081)"" dir=in action=allow protocol=TCP localport=8081 profile=private"; Flags: runhidden waituntilterminated; Tasks: firewall
; Launch LocalSTTBridge after install (skipped in silent mode)
Filename: "{app}\LocalSTTBridge.exe"; Description: "LocalSTTBridge を今すぐ起動する"; Flags: nowait postinstall skipifsilent

[UninstallRun]
; Terminate running process and remove firewall rule on uninstall
Filename: "taskkill"; Parameters: "/F /IM LocalSTTBridge.exe"; Flags: runhidden waituntilterminated; RunOnceId: "KillLocalSTTBridge"
Filename: "netsh"; Parameters: "advfirewall firewall delete rule name=""LocalSTTBridge (TCP 8081)"""; Flags: runhidden waituntilterminated; RunOnceId: "RemoveFirewallRule"
