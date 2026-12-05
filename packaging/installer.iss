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
OutputDir={#OutputDir}
OutputBaseFilename=LocalSTTBridge-Setup
SetupIconFile=app.ico
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ShowLanguageDialog=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=admin
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "japanese"; MessagesFile: "compiler:Languages\Japanese.isl"; LicenseFile: "LICENSE_ja.txt"
Name: "english"; MessagesFile: "compiler:Default.isl"; LicenseFile: "..\LICENSE"

[CustomMessages]
japanese.TaskGroup=追加オプション:
japanese.TaskStartup=Windows 起動時に LocalSTTBridge を自動起動する
japanese.TaskFirewall=LAN 内からの接続を許可する (Windows ファイアウォール: 8081/TCP プライベートネットワーク)
japanese.TaskDesktop=デスクトップにショートカットを作成する
japanese.UninstallName=LocalSTTBridge のアンインストール
japanese.LaunchNow=LocalSTTBridge を今すぐ起動する

english.TaskGroup=Additional options:
english.TaskStartup=Start LocalSTTBridge automatically when Windows starts
english.TaskFirewall=Allow connections from LAN (Windows Firewall: 8081/TCP Private network)
english.TaskDesktop=Create a desktop shortcut
english.UninstallName=Uninstall LocalSTTBridge
english.LaunchNow=Launch LocalSTTBridge now

[Tasks]
Name: "startup"; Description: "{cm:TaskStartup}"; GroupDescription: "{cm:TaskGroup}"
Name: "firewall"; Description: "{cm:TaskFirewall}"; GroupDescription: "{cm:TaskGroup}"
Name: "desktopicon"; Description: "{cm:TaskDesktop}"; GroupDescription: "{cm:TaskGroup}"; Flags: unchecked

[Files]
Source: "{#DistDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\LocalSTTBridge"; Filename: "{app}\LocalSTTBridge.exe"
Name: "{group}\{cm:UninstallName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\LocalSTTBridge"; Filename: "{app}\LocalSTTBridge.exe"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "LocalSTTBridge"; ValueData: """{app}\LocalSTTBridge.exe"""; Flags: uninsdeletevalue; Tasks: startup

[Run]
; Add Windows Firewall inbound rule for 8081/TCP on Private network if selected
Filename: "netsh"; Parameters: "advfirewall firewall add rule name=""LocalSTTBridge (TCP 8081)"" dir=in action=allow protocol=TCP localport=8081 profile=private"; Flags: runhidden waituntilterminated; Tasks: firewall
; Launch LocalSTTBridge after install (skipped in silent mode)
Filename: "{app}\LocalSTTBridge.exe"; Description: "{cm:LaunchNow}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
; Terminate running process and remove firewall rule on uninstall
Filename: "taskkill"; Parameters: "/F /IM LocalSTTBridge.exe"; Flags: runhidden waituntilterminated; RunOnceId: "KillLocalSTTBridge"
Filename: "netsh"; Parameters: "advfirewall firewall delete rule name=""LocalSTTBridge (TCP 8081)"""; Flags: runhidden waituntilterminated; RunOnceId: "RemoveFirewallRule"
