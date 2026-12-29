#ifndef Stage
  #error Use installer/build.py to export the public Git tree before compiling.
#endif
[Setup]
AppId=RhodesPilot.Blackflow
AppName=Rhodes Pilot
AppVersion=1.0.1
AppPublisher=Rhodes Pilot
AppPublisherURL=https://github.com/fcl45277-855/Rhodes-Pilot
AppSupportURL=https://github.com/fcl45277-855/Rhodes-Pilot/issues
DefaultDirName={localappdata}\Programs\Rhodes Pilot
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
DisableWelcomePage=yes
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
ShowLanguageDialog=no
WizardStyle=modern
OutputBaseFilename=Rhodes-Pilot-Setup-x64
Compression=lzma2/fast
SolidCompression=yes
CloseApplications=no
RestartApplications=no
UninstallDisplayIcon={app}\runtime\pythonw.exe
Uninstallable=not IsSandbox

[Languages]
Name: "zhcn"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Files]
Source: "{#Stage}\app\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs
Source: "{#Stage}\runtime\*"; DestDir: "{app}\runtime"; Flags: ignoreversion recursesubdirs

[Icons]
Name: "{autodesktop}\Rhodes Pilot"; Filename: "{app}\runtime\pythonw.exe"; Parameters: "-E -s -B -X utf8 ""{app}\installer\first_run.py"""; WorkingDir: "{app}"; Check: not IsSandbox
Name: "{autoprograms}\Rhodes Pilot\Rhodes Pilot"; Filename: "{app}\runtime\pythonw.exe"; Parameters: "-E -s -B -X utf8 ""{app}\installer\first_run.py"""; WorkingDir: "{app}"; Check: not IsSandbox
Name: "{autoprograms}\Rhodes Pilot\重新配置"; Filename: "{app}\runtime\pythonw.exe"; Parameters: "-E -s -B -X utf8 ""{app}\installer\first_run.py"" --repair"; WorkingDir: "{app}"; Check: not IsSandbox
Name: "{autoprograms}\Rhodes Pilot\攻略库"; Filename: "{app}\runtime\python.exe"; Parameters: "-E -s -B -X utf8 ""{app}\rhodes.py"" library"; WorkingDir: "{app}"; Check: not IsSandbox

[Run]
Filename: "{app}\runtime\pythonw.exe"; Parameters: "-E -s -B -X utf8 ""{app}\installer\first_run.py"""; WorkingDir: "{app}"; Description: "启动 Rhodes Pilot 并自动配置环境"; Flags: nowait postinstall skipifsilent; Check: not IsSandbox

[Code]
function IsSandbox: Boolean;
begin
  Result := ExpandConstant('{param:TESTINSTALL|0}') = '1';
end;
