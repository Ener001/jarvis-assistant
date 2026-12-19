; KavSetup.exe (Inno Setup 6). Built by .github/workflows/release.yml:
;   iscc /DAppVersion=0.2.0 /DSource=<exported source> /DPythonSetup=<python-3.12.x-amd64.exe> packaging\kav.iss
; Installs for the current user only, without administrator rights. Your settings and data (config.yaml, .env, data, logs)
; are made by Kav, not by this setup, so updating or uninstalling leaves them alone.

#ifndef AppVersion
  #error Pass /DAppVersion=x.y.z
#endif

[Setup]
AppId={{6B1F3B52-6C0B-4C52-9F0E-4B4156A55157}
AppName=Kav
AppVersion={#AppVersion}
AppPublisher=Ener001
AppPublisherURL=https://github.com/Ener001/kav-assistant
DefaultDirName={localappdata}\Programs\Kav
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.19041
LicenseFile={#Source}\LICENSE
OutputDir=..\dist
OutputBaseFilename=KavSetup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayName=Kav
CloseApplications=no

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"
Name: "tr"; MessagesFile: "compiler:Languages\Turkish.isl"

[CustomMessages]
en.Startup=Start Kav when Windows starts
tr.Startup=Windows açılınca Kav'ı başlat
en.OpenKey=Open the file for your Claude API key (.env)
tr.OpenKey=Claude API anahtarını yazacağın dosyayı aç (.env)
en.Preparing=Preparing Kav (Python packages); see the other window for progress...
tr.Preparing=Kav hazırlanıyor (Python paketleri); ilerlemeyi diğer pencerede görebilirsin...
en.Running=Kav is running. Quit it (right-click the orb, Quit), then try again.
tr.Running=Kav açık. Önce kapat (küreye sağ tıkla, Quit), sonra tekrar dene.
en.Failed=Kav's files were copied, but its Python packages could not be installed. Check your internet connection and run this setup again.
tr.Failed=Kav'ın dosyaları kopyalandı ama Python paketleri kurulamadı. İnternet bağlantını kontrol edip kurulumu yeniden çalıştır.

[Tasks]
Name: "startup"; Description: "{cm:Startup}"; Flags: unchecked

[InstallDelete]
; old code that a newer version no longer has (never config, data or logs)
Type: filesandordirs; Name: "{app}\kav"

[Files]
Source: "{#Source}\kav\*"; DestDir: "{app}\kav"; Flags: recursesubdirs ignoreversion
Source: "{#Source}\browser_extension\*"; DestDir: "{app}\browser_extension"; Flags: recursesubdirs ignoreversion
Source: "{#Source}\packaging\setup.ps1"; DestDir: "{app}\packaging"; Flags: ignoreversion
Source: "{#Source}\Kav.pyw"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Source}\requirements.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Source}\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Source}\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Source}\.env.example"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#PythonSetup}"; DestDir: "{tmp}"; DestName: "python-setup.exe"; Flags: deleteafterinstall

[Icons]
Name: "{userprograms}\Kav"; Filename: "{app}\.venv\Scripts\pythonw.exe"; Parameters: """{app}\Kav.pyw"""; WorkingDir: "{app}"
Name: "{userstartup}\Kav"; Filename: "{app}\.venv\Scripts\pythonw.exe"; Parameters: """{app}\Kav.pyw"""; WorkingDir: "{app}"; Tasks: startup

[Run]
Filename: "{sys}\notepad.exe"; Parameters: """{app}\.env"""; Description: "{cm:OpenKey}"; Flags: postinstall nowait skipifsilent; Check: Ready
Filename: "{app}\.venv\Scripts\pythonw.exe"; Parameters: """{app}\Kav.pyw"""; WorkingDir: "{app}"; Description: "{cm:LaunchProgram,Kav}"; Flags: postinstall nowait skipifsilent unchecked; Check: Ready
; after an update Kav started itself
Filename: "{app}\.venv\Scripts\pythonw.exe"; Parameters: """{app}\Kav.pyw"""; WorkingDir: "{app}"; Flags: nowait; Check: Updated

[UninstallDelete]
Type: filesandordirs; Name: "{app}\.venv"
Type: filesandordirs; Name: "{app}\kav"
Type: files; Name: "{app}\installed.json"

[Code]
var
  SetupOk, WasInstalled: Boolean;

function Ready: Boolean;
begin
  Result := SetupOk;
end;

function Updated: Boolean;
begin
  { /SILENT is how Kav's own updater starts this; /VERYSILENT (automatic tests) doesn't open Kav }
  Result := SetupOk and WasInstalled and WizardSilent and (Pos('/VERYSILENT', Uppercase(GetCmdTail)) = 0);
end;

function KavClosed: Boolean;
var
  I: Integer;
begin
  for I := 1 to 40 do begin                      { the updater starts this while Kav is still closing }
    if not CheckForMutexes('KavAssistantSingleton') then break;
    Sleep(500);
  end;
  Result := not CheckForMutexes('KavAssistantSingleton');
end;

function InitializeSetup: Boolean;
begin
  Result := KavClosed;
  while not Result do begin
    if SuppressibleMsgBox(CustomMessage('Running'), mbError, MB_RETRYCANCEL, IDCANCEL) = IDCANCEL then exit;
    Result := not CheckForMutexes('KavAssistantSingleton');
  end;
end;

function InitializeUninstall: Boolean;
begin
  Result := not CheckForMutexes('KavAssistantSingleton');
  if not Result then SuppressibleMsgBox(CustomMessage('Running'), mbError, MB_OK, IDOK);
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Code, Show: Integer;
begin
  if CurStep = ssInstall then
    WasInstalled := FileExists(ExpandConstant('{app}\installed.json'));
  if CurStep = ssPostInstall then begin
    WizardForm.StatusLabel.Caption := CustomMessage('Preparing');
    Show := SW_SHOWNORMAL;
    if Pos('/VERYSILENT', Uppercase(GetCmdTail)) > 0 then Show := SW_HIDE;
    SetupOk := Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
      ExpandConstant('-NoProfile -ExecutionPolicy Bypass -File "{app}\packaging\setup.ps1" -App "{app}" -Version {#AppVersion} -PythonSetup "{tmp}\python-setup.exe"'),
      '', Show, ewWaitUntilTerminated, Code) and (Code = 0);
    if not SetupOk then SuppressibleMsgBox(CustomMessage('Failed'), mbError, MB_OK, IDOK);
  end;
end;

function GetCustomSetupExitCode: Integer;
begin
  if SetupOk then Result := 0 else Result := 9;
end;
