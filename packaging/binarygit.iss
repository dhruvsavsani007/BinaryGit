; BinaryGit Windows installer (Inno Setup 6).  Built by tools/build_installer.py:
;   ISCC /DAppVersion=0.4.0 /DSourceDir=dist\binarygit /DOutputDir=dist packaging\binarygit.iss
;
; Installs the standalone build (no Python needed) for the current user, without
; administrator rights (an all-users install can be chosen in the first dialog).

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\dist\binarygit"
#endif
#ifndef OutputDir
  #define OutputDir "..\dist"
#endif

[Setup]
AppId={{6B0F6E62-3A8F-4C59-9E35-2B1D3C9A7F41}
AppName=BinaryGit
AppVersion={#AppVersion}
AppVerName=BinaryGit {#AppVersion}
AppPublisher=BinaryGit
AppComments=Diff and three-way merge for Excel, Word, PowerPoint, SQLite, JSON and XML files in Git
DefaultDirName={autopf}\BinaryGit
DefaultGroupName=BinaryGit
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ChangesEnvironment=yes
OutputDir={#OutputDir}
OutputBaseFilename=binarygit-{#AppVersion}-setup
SetupIconFile=binarygit.ico
UninstallDisplayIcon={app}\binarygit.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
VersionInfoVersion={#AppVersion}
; signed by the release workflow when a certificate is configured (see docs)

[Tasks]
Name: "addtopath"; Description: "Add BinaryGit to PATH (use ""binarygit"" in any terminal)"
Name: "configuregit"; Description: "Set up Git to use BinaryGit for Excel, Word and PowerPoint files in all repositories"; Flags: unchecked
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "binarygit.ico"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
; "gui": runs in the background without a console window (tray icon: Open / Quit), one instance
Name: "{group}\BinaryGit"; Filename: "{app}\binarygit.exe"; Parameters: "gui"; WorkingDir: "{userdocs}"; IconFilename: "{app}\binarygit.ico"; Comment: "Open BinaryGit in your browser"; Flags: runminimized
Name: "{group}\Uninstall BinaryGit"; Filename: "{uninstallexe}"
Name: "{autodesktop}\BinaryGit"; Filename: "{app}\binarygit.exe"; Parameters: "gui"; WorkingDir: "{userdocs}"; IconFilename: "{app}\binarygit.ico"; Tasks: desktopicon; Flags: runminimized

[Run]
Filename: "{app}\binarygit.exe"; Parameters: "install --global"; StatusMsg: "Setting up Git..."; Tasks: configuregit; Flags: runhidden
Filename: "{app}\binarygit.exe"; Parameters: "gui"; Description: "Open BinaryGit now"; WorkingDir: "{userdocs}"; Flags: postinstall nowait skipifsilent unchecked runhidden

[UninstallRun]
; stop a BinaryGit running in the background first (its files are in use)
Filename: "{app}\binarygit.exe"; Parameters: "gui --quit"; Flags: runhidden; RunOnceId: "StopBinaryGit"
Filename: "{app}\binarygit.exe"; Parameters: "uninstall --global"; Tasks: configuregit; Flags: runhidden; RunOnceId: "GitConfig"

[Code]
const
  EnvKeyUser = 'Environment';
  EnvKeyMachine = 'SYSTEM\CurrentControlSet\Control\Session Manager\Environment';

function EnvRoot: Integer;
begin
  if IsAdminInstallMode then Result := HKEY_LOCAL_MACHINE else Result := HKEY_CURRENT_USER;
end;

function EnvKey: String;
begin
  if IsAdminInstallMode then Result := EnvKeyMachine else Result := EnvKeyUser;
end;

function PathContains(Paths, Dir: String): Boolean;
begin
  Result := Pos(';' + Uppercase(Dir) + ';', ';' + Uppercase(Paths) + ';') > 0;
end;

{ Add and remove are exact inverses: a PATH that ends with ';' keeps doing so. }
procedure AddToPath(Dir: String);
var
  Paths: String;
begin
  if not RegQueryStringValue(EnvRoot, EnvKey, 'Path', Paths) then Paths := '';
  if PathContains(Paths, Dir) then exit;
  if Paths = '' then
    Paths := Dir
  else if Copy(Paths, Length(Paths), 1) = ';' then
    Paths := Paths + Dir + ';'
  else
    Paths := Paths + ';' + Dir;
  RegWriteExpandStringValue(EnvRoot, EnvKey, 'Path', Paths);
end;

procedure RemoveFromPath(Dir: String);
var
  Paths: String;
  P, L: Integer;
begin
  if not RegQueryStringValue(EnvRoot, EnvKey, 'Path', Paths) then exit;
  { position of the entry in Paths (the search string has one extra leading ';') }
  P := Pos(';' + Uppercase(Dir) + ';', ';' + Uppercase(Paths) + ';');
  if P = 0 then exit;
  L := Length(Dir);
  if (P + L <= Length(Paths)) and (Copy(Paths, P + L, 1) = ';') then
    Delete(Paths, P, L + 1)          { the entry and the ';' after it }
  else if P > 1 then
    Delete(Paths, P - 1, L + 1)      { last entry: the ';' before it and the entry }
  else
    Delete(Paths, P, L);             { the only entry }
  RegWriteExpandStringValue(EnvRoot, EnvKey, 'Path', Paths);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep = ssPostInstall) and WizardIsTaskSelected('addtopath') then
    AddToPath(ExpandConstant('{app}'));
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
    RemoveFromPath(ExpandConstant('{app}'));
end;
