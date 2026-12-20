; Inno Setup script for the wingcad installer. build.ps1 stages the files and runs this with
; /DAppVersion=<version> /DStage=<staging folder>, plus /DFull for the variant with STEP export.
;
; Installs for the current user only (no admin prompt) into %LOCALAPPDATA%\Programs\wingcad: a
; private Python with wingcad and the window (and STEP export in the full variant). Both variants
; are the same app, so either installs over the other. The Start menu shortcut opens the window
; in Documents\wingcad, which gets a copy of the examples; specs and builds go there, never into the
; install folder or a git clone.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef Stage
  #define Stage "stage"
#endif
#ifdef Full
  #define Setup "wingcad-setup-full"
  #define Variant "with STEP"
#else
  #define Setup "wingcad-setup"
  #define Variant "STL only"
#endif

[Setup]
AppId={{6F0C2B9E-4A3D-4E8B-9C51-7D2A1E5B3F48}
AppName=wingcad
AppVersion={#AppVersion}
AppVerName=wingcad {#AppVersion} ({#Variant})
AppPublisher=Ali Kishk
DefaultDirName={autopf}\wingcad
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputBaseFilename={#Setup}-{#AppVersion}
SetupIconFile={#Stage}\app\wingcad.ico
UninstallDisplayIcon={app}\wingcad.ico
UninstallDisplayName=wingcad
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
LicenseFile={#Stage}\app\LICENSE.txt
ChangesEnvironment=yes
CloseApplications=yes

[Tasks]
Name: desktopicon; Description: "Desktop shortcut"
Name: addtopath; Description: "Add the wingcad command to PATH (for PowerShell and cmd)"

[Dirs]
Name: "{userdocs}\wingcad"; Flags: uninsneveruninstall

[Files]
Source: "{#Stage}\app\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; the examples are the user's to edit: never overwritten by an update, never removed on uninstall
Source: "{#Stage}\examples\*"; DestDir: "{userdocs}\wingcad\examples"; Flags: onlyifdoesntexist uninsneveruninstall recursesubdirs createallsubdirs

[InstallDelete]
; an update replaces the whole Python, so packages dropped since the last version don't linger
Type: filesandordirs; Name: "{app}\python"

[UninstallDelete]
; __pycache__ folders Python wrote after the install
Type: filesandordirs; Name: "{app}\python"

[Icons]
Name: "{userprograms}\wingcad"; Filename: "{app}\python\pythonw.exe"; Parameters: "-m wingcad.gui"; WorkingDir: "{userdocs}\wingcad"; IconFilename: "{app}\wingcad.ico"; AppUserModelID: "wingcad.gui"; Comment: "Wing spec editor and vase-mode piece builder"
Name: "{userdesktop}\wingcad"; Filename: "{app}\python\pythonw.exe"; Parameters: "-m wingcad.gui"; WorkingDir: "{userdocs}\wingcad"; IconFilename: "{app}\wingcad.ico"; AppUserModelID: "wingcad.gui"; Comment: "Wing spec editor and vase-mode piece builder"; Tasks: desktopicon

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: "-m wingcad.gui"; WorkingDir: "{userdocs}\wingcad"; Description: "Open wingcad"; Flags: postinstall nowait skipifsilent

[Code]
const
  EnvKey = 'Environment';

{ position of Dir in the ;-separated Path (1-based, in Path itself), 0 if it isn't there }
function PathEntry(Path, Dir: string): Integer;
begin
  Result := Pos(';' + Uppercase(Dir) + ';', ';' + Uppercase(Path) + ';');
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Path, Dir: string;
begin
  if (CurStep = ssPostInstall) and WizardIsTaskSelected('addtopath') then
  begin
    Dir := ExpandConstant('{app}');
    if not RegQueryStringValue(HKCU, EnvKey, 'Path', Path) then
      Path := '';
    if PathEntry(Path, Dir) = 0 then
    begin
      if (Path <> '') and (Copy(Path, Length(Path), 1) <> ';') then
        Path := Path + ';';
      RegWriteExpandStringValue(HKCU, EnvKey, 'Path', Path + Dir);
    end;
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Path, Dir: string;
  P: Integer;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    Dir := ExpandConstant('{app}');
    if RegQueryStringValue(HKCU, EnvKey, 'Path', Path) then
    begin
      P := PathEntry(Path, Dir);
      if P > 0 then
      begin
        if P > 1 then
          Delete(Path, P - 1, Length(Dir) + 1)  { with the ; before it }
        else
          Delete(Path, P, Length(Dir) + 1);     { first entry: with the ; after it }
        RegWriteExpandStringValue(HKCU, EnvKey, 'Path', Path);
      end;
    end;
  end;
end;
