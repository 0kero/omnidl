; Inno Setup 6 Installer Script for OmniDL (Per-User Windows Installation, No Admin Required)
#ifndef MyAppVersion
  #define MyAppVersion "3.6.3"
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
function ParseVersionPart(var S: String): Integer;
var
  DotPos: Integer;
  Part: String;
begin
  DotPos := Pos('.', S);
  if DotPos > 0 then
  begin
    Part := Copy(S, 1, DotPos - 1);
    Delete(S, 1, DotPos);
  end
  else
  begin
    Part := S;
    S := '';
  end;
  Result := StrToIntDef(Part, 0);
end;

function CompareVersionStr(V1, V2: String): Integer;
var
  DashPos, N1, N2, I: Integer;
begin
  DashPos := Pos('-', V1);
  if DashPos > 0 then V1 := Copy(V1, 1, DashPos - 1);
  DashPos := Pos('-', V2);
  if DashPos > 0 then V2 := Copy(V2, 1, DashPos - 1);
  if (Length(V1) > 0) and ((V1[1] = 'v') or (V1[1] = 'V')) then Delete(V1, 1, 1);
  if (Length(V2) > 0) and ((V2[1] = 'v') or (V2[1] = 'V')) then Delete(V2, 1, 1);

  for I := 1 to 4 do
  begin
    N1 := ParseVersionPart(V1);
    N2 := ParseVersionPart(V2);
    if N1 < N2 then
    begin
      Result := -1;
      Exit;
    end;
    if N1 > N2 then
    begin
      Result := 1;
      Exit;
    end;
  end;
  Result := 0;
end;

function InitializeSetup(): Boolean;
var
  InstalledVer, UninstallKey: String;
  Cmp: Integer;
begin
  Result := True;
  if WizardSilent() then
    Exit;

  UninstallKey := 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{8D6B4F9A-5E3C-4A7B-9F2D-7C1E3B5A9D01}_is1';
  if RegQueryStringValue(HKCU, UninstallKey, 'DisplayVersion', InstalledVer) and (InstalledVer <> '') then
  begin
    Cmp := CompareVersionStr('{#MyAppVersion}', InstalledVer);
    if Cmp = 0 then
    begin
      if MsgBox(
        'OmniDL v' + InstalledVer + ' is already installed on this computer.' + #13#10 + #13#10 +
        'Would you like to reinstall or repair it?',
        mbConfirmation,
        MB_YESNO
      ) <> IDYES then
        Result := False;
    end
    else if Cmp < 0 then
    begin
      if MsgBox(
        'A newer version of OmniDL (v' + InstalledVer + ') is already installed.' + #13#10 + #13#10 +
        'Are you sure you want to downgrade to v{#MyAppVersion}?',
        mbConfirmation,
        MB_YESNO or MB_DEFBUTTON2
      ) <> IDYES then
        Result := False;
    end;
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then
  begin
    { Remove legacy non-Inno per-user Uninstall key if present so Installed Apps never duplicates OmniDL }
    RegDeleteKeyIncludingSubkeys(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Uninstall\OmniDL');
  end;
end;
