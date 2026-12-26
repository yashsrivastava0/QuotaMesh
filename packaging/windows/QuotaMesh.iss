; Inno Setup recipe for the Windows installer. Build it with packaging/windows/build.ps1.
; It installs for the current user only, so it asks for no administrator password.

[Setup]
AppId={{6C0F5B0B-3B8D-4C5F-9C1E-7D5B1C7E2A41}
AppName=QuotaMesh
AppVersion={#Version}
AppPublisher=Yash Srivastava
AppPublisherURL=https://github.com/yashsrivastava0/QuotaMesh
VersionInfoVersion={#Version}
DefaultDirName={localappdata}\Programs\QuotaMesh
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
CloseApplications=no
ChangesAssociations=yes
WizardStyle=modern
SetupIconFile=QuotaMesh.ico
UninstallDisplayIcon={app}\QuotaMesh.exe
Compression=lzma2
SolidCompression=yes
OutputDir=..\..\dist
OutputBaseFilename=QuotaMesh-{#Version}-setup

[InstallDelete]
; Libraries of the version before, which the new one may no longer have.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\..\dist\QuotaMesh\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs
Source: "..\..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\THIRD_PARTY_NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{userprograms}\QuotaMesh"; Filename: "{app}\QuotaMesh.exe"

[Registry]
; "Start with Windows" in Settings writes this entry; it goes when QuotaMesh goes.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "QuotaMesh"; Flags: uninsdeletevalue
; Double-clicking a .qms share file opens it in QuotaMesh, for this user only.
Root: HKCU; Subkey: "Software\Classes\.qms"; ValueType: string; ValueName: ""; ValueData: "QuotaMesh.share"; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.qms\OpenWithProgids"; ValueType: string; ValueName: "QuotaMesh.share"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\QuotaMesh.share"; ValueType: string; ValueName: ""; ValueData: "QuotaMesh share file"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\QuotaMesh.share\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\QuotaMesh.exe,0"
Root: HKCU; Subkey: "Software\Classes\QuotaMesh.share\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\QuotaMesh.exe"" ""%1"""

[Run]
Filename: "{app}\QuotaMesh.exe"; Description: "Open QuotaMesh"; Flags: nowait postinstall skipifsilent

[Messages]
ConfirmUninstall=Projects that are connected to QuotaMesh stop working without it. Choose Undo for them in QuotaMesh first.%n%nDo you want to remove %1 now? Your saved keys stay on this computer.

[Code]
function StopRunning(): Boolean;
var
  Code: Integer;
  Name: String;
begin
  Name := ExpandConstant('{app}\QuotaMesh.exe');
  Result := True;
  if FileExists(Name) then
    Result := Exec(Name, '--quit', '', SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 0);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if not StopRunning() then
    Result := 'QuotaMesh is still running. Quit it from its icon next to the clock, then try again.';
end;

procedure CurUninstallStepChanged(Step: TUninstallStep);
begin
  if Step = usUninstall then
    StopRunning();
end;
