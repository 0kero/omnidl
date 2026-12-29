; Inno Setup 6 Installer Script for OmniDL (Per-User Windows Installation, No Admin Required)
#ifndef MyAppVersion
  #define MyAppVersion "3.6.1"
#endif

[Setup]
AppId={{8D6B4F9A-5E3C-4A7B-9F2D-7C1E3B5A9D01}
AppName=OmniDL
AppVersion={#MyAppVersion}
AppVerName=OmniDL v{#MyAppVersion}
AppPublisher=0kero
AppPublisherURL=https://github.com/0kero/omnidl
AppSupportURL=https://github.com/0kero/omnidl/issues
AppUpdatesURL=https://github.com/0kero/omnidl/releases
DefaultDirName={localappdata}\Programs\OmniDL
DefaultGroupName=OmniDL
DisableProgramGroupPage=yes
UsePreviousAppDir=yes
DirExistsWarning=no
DisableDirPage=auto
PrivilegesRequired=lowest
OutputDir=..\release_artifacts
OutputBaseFilename=OmniDL-v{#MyAppVersion}-Setup
SetupIconFile=..\assets\omnidl.ico
UninstallDisplayIcon={app}\OmniDL.exe
AppMutex=OmniDL_SingleInstance_Mutex_v3
CloseApplications=yes
RestartApplications=no
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\OmniDL\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\THIRD_PARTY_LICENSES.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\licenses\*"; DestDir: "{app}\licenses"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userprograms}\OmniDL"; Filename: "{app}\OmniDL.exe"; IconFilename: "{app}\OmniDL.exe"; Comment: "OmniDL — Universal Video, Audio & Image Downloader"
Name: "{userdesktop}\OmniDL"; Filename: "{app}\OmniDL.exe"; IconFilename: "{app}\OmniDL.exe"; Tasks: desktopicon; Comment: "OmniDL — Universal Video, Audio & Image Downloader"

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\App Paths\OmniDL.exe"; ValueType: string; ValueName: ""; ValueData: "{app}\OmniDL.exe"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\App Paths\OmniDL.exe"; ValueType: string; ValueName: "Path"; ValueData: "{app}"

[Run]
Filename: "{app}\OmniDL.exe"; Description: "Launch OmniDL"; Flags: nowait postinstall skipifsilent

[Code]
procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then
  begin
    { Remove legacy non-Inno per-user Uninstall key if present so Installed Apps never duplicates OmniDL }
    RegDeleteKeyIncludingSubkeys(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Uninstall\OmniDL');
  end;
end;
