; Inno Setup 6 script for the Ferry Windows installer.
;
; Build (from the repo root, after `python packaging\build.py`):
;   iscc /DAppVersion=0.9.0 packaging\windows\ferry.iss
; Output: dist\Ferry-Setup-<version>-x64.exe
;
; Per-user install, no administrator rights: %LOCALAPPDATA%\Programs\Ferry.

#ifndef AppVersion
  #error Pass the version: iscc /DAppVersion=X.Y.Z packaging\windows\ferry.iss
#endif
#ifndef SourceDir
  #define SourceDir "..\..\dist\Ferry"
#endif
#ifndef OutputDir
  #define OutputDir "..\..\dist"
#endif

#define AppName "Ferry"
#define AppExe "Ferry.exe"
#define AppPublisher "Satwik Basu"
#define AppURL "https://satwikbasu.github.io/ferry"
#define RepoURL "https://github.com/satwikbasu/ferry"
; Native messaging host the app registers for the browser extension (HKCU).
#define HostName "io.github.satwikbasu.ferry"
; User data folder (%USERPROFILE%\.ferry). Kept on uninstall unless the user asks.
#define DataDirName ".ferry"

[Setup]
; Never change AppId: it is how Windows and Setup recognise an existing install
; for upgrades and uninstall.
AppId={{281C7DE7-4475-4446-AD6A-8372AAAEC01F}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL={#AppURL}
AppSupportURL={#RepoURL}/issues
AppUpdatesURL={#RepoURL}/releases
AppCopyright=Copyright (c) 2026 {#AppPublisher}
VersionInfoVersion={#AppVersion}
VersionInfoProductName={#AppName}
VersionInfoDescription={#AppName} Setup
VersionInfoCompany={#AppPublisher}
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DisableDirPage=yes
UsePreviousAppDir=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
LicenseFile=..\..\LICENSE
SetupIconFile=..\..\assets\brand\ferry.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
OutputDir={#OutputDir}
OutputBaseFilename=Ferry-Setup-{#AppVersion}-x64
; Files in {app} that are in use (Ferry.exe and its window client) are closed
; through the Restart Manager; see PrepareToInstall below for the fallback.
CloseApplications=yes
RestartApplications=no
SetupLogging=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[InstallDelete]
; Upgrades: drop the previous bundle so files removed in a newer version do not linger.
Type: filesandordirs; Name: "{app}\_internal"
Type: filesandordirs; Name: "{app}\extension"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; Comment: "Move your Spotify playlists to YouTube Music"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Launcher files the app writes for the browser (recreated on next start if reinstalled).
Type: filesandordirs; Name: "{%USERPROFILE}\{#DataDirName}\native_hosts"

[Code]
const
  HostKeyPrefixes = 'Software\Google\Chrome|Software\Microsoft\Edge|Software\BraveSoftware\Brave-Browser|Software\Chromium|Software\Vivaldi|Software\Mozilla';

function PowerShellExe(): String;
begin
  Result := ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe');
end;

{ PowerShell pipeline listing processes whose executable is inside AppDir. }
function InAppDirFilter(const AppDir: String): String;
var
  Quoted: String;
begin
  Quoted := AppDir + '\';
  StringChangeEx(Quoted, '''', '''''', True);  { PowerShell single-quote escaping }
  Result := 'Get-Process | Where-Object { $_.Path -and $_.Path.StartsWith(''' + Quoted +
            ''', [StringComparison]::OrdinalIgnoreCase) }';
end;

{ True when a process started from the install folder is running. }
function AppIsRunning(const AppDir: String): Boolean;
var
  ResultCode: Integer;
begin
  Result := False;
  if Exec(PowerShellExe(),
      '-NoProfile -NonInteractive -Command "if (' + InAppDirFilter(AppDir) + ') { exit 0 } else { exit 1 }"',
      '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
    Result := (ResultCode = 0);
end;

{ Stops only processes whose executable is inside the install folder: Ferry.exe
  and its bundled window client. Other Flet apps (also flet.exe) are untouched. }
procedure StopApp(const AppDir: String);
var
  ResultCode: Integer;
begin
  Exec(PowerShellExe(),
    '-NoProfile -NonInteractive -Command "' + InAppDirFilter(AppDir) +
    ' | Stop-Process -Force; Start-Sleep -Milliseconds 800"',
    '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
end;

function CloseRunningFerry(const AppDir: String; Silent: Boolean): Boolean;
begin
  Result := True;
  if (AppDir = '') or not DirExists(AppDir) or not AppIsRunning(AppDir) then
    exit;
  if not Silent then
    if MsgBox('Ferry is running and needs to close first.' + #13#10#13#10 +
              'A move in progress will pause and carry on the next time you open Ferry.' + #13#10#13#10 +
              'Close Ferry now?', mbConfirmation, MB_OKCANCEL) <> IDOK then
    begin
      Result := False;
      exit;
    end;
  StopApp(AppDir);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if not CloseRunningFerry(ExpandConstant('{app}'), WizardSilent()) then
    Result := 'Ferry is still running. Close it (tray icon > Quit) and run Setup again.';
end;

function InitializeUninstall(): Boolean;
begin
  Result := CloseRunningFerry(ExpandConstant('{app}'), UninstallSilent());
end;

procedure RemoveNativeHostKeys();
var
  Rest, Prefix: String;
  P: Integer;
begin
  Rest := HostKeyPrefixes;
  while Rest <> '' do
  begin
    P := Pos('|', Rest);
    if P > 0 then
    begin
      Prefix := Copy(Rest, 1, P - 1);
      Delete(Rest, 1, P);
    end
    else
    begin
      Prefix := Rest;
      Rest := '';
    end;
    RegDeleteKeyIncludingSubkeys(HKCU, Prefix + '\NativeMessagingHosts\{#HostName}');
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: String;
begin
  if CurUninstallStep = usUninstall then
    RemoveNativeHostKeys();
  if CurUninstallStep = usPostUninstall then
  begin
    DataDir := ExpandConstant('{%USERPROFILE}\{#DataDirName}');
    if DirExists(DataDir) and not UninstallSilent() then
      if MsgBox('Also delete your Ferry data on this computer?' + #13#10#13#10 +
                'This removes your settings, saved sign-ins and move history (' + DataDir + ').' + #13#10 +
                'Your playlists on Spotify and YouTube Music are not affected.' + #13#10#13#10 +
                'Choose No to keep it for a later reinstall.',
                mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
        DelTree(DataDir, True, True, True);
  end;
end;
