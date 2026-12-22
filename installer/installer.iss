#define MyAppName "СвойСкан"
#define MyAppVersion "1.3.0"
#define MyAppPublisher "СвойСкан"
#define MyAppExeName "СвойСкан.exe"

[Setup]
AppId={{0C86E7DE-6F2F-48B0-A5BC-D7DF7AC0B772}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppComments=Бесплатная программа для планшетного сканера Mustek ScanExpress A3 USB
VersionInfoVersion=1.3.0.0
VersionInfoDescription=Установщик СвойСкан
VersionInfoProductName={#MyAppName}
VersionInfoProductVersion={#MyAppVersion}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=commandline
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputDir=output
OutputBaseFilename=СвойСкан-Установщик-{#MyAppVersion}
SetupIconFile=..\icon.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ShowLanguageDialog=no
SetupLogging=yes
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: checkedonce
Name: "install_driver"; Description: "Установить драйвер сканера Mustek ScanExpress A3 USB"; GroupDescription: "Сканер:"; Flags: checkedonce

[Files]
Source: "..\dist\СвойСкан\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\driver\scadrv60.inf"; DestDir: "{app}\driver"; Flags: ignoreversion
Source: "..\driver\scadrv60.cat"; DestDir: "{app}\driver"; Flags: ignoreversion
Source: "..\driver\install_driver.cmd"; DestDir: "{app}\driver"; Flags: ignoreversion
Source: "..\driver\README.txt"; DestDir: "{app}\driver"; Flags: ignoreversion
Source: "..\twain\svoiscan.ds"; DestDir: "{win}\twain_32\L3U16"; DestName: "scanobj.ds"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\README-перенос.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\icon.ico"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; IconFilename: "{app}\{#MyAppExeName}"
Name: "{group}\Удалить {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{group}\Инструкция"; Filename: "{app}\README-перенос.txt"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; IconFilename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent runasoriginaluser shellexec

[UninstallDelete]
Type: filesandordirs; Name: "{localappdata}\СвойСкан"
Type: files; Name: "{app}\last-error.log"

[Code]
var
  DriverInstallAttempted: Boolean;
  DriverInstallSuccess: Boolean;
  DriverInstallCode: Integer;

procedure BackupOldTwain;
var
  DsPath, BakPath: String;
begin
  DsPath := ExpandConstant('{win}\twain_32\L3U16\scanobj.ds');
  BakPath := DsPath + '.svoiscan-orig';
  if FileExists(DsPath) and (not FileExists(BakPath)) then
  begin
    if RenameFile(DsPath, BakPath) then
      Log('TWAIN: old scanobj.ds backed up to ' + BakPath)
    else
      Log('TWAIN: could not back up old scanobj.ds');
  end;
end;

procedure WriteTwainExePath;
begin
  if not SaveStringToFile(ExpandConstant('{win}\twain_32\L3U16\svoiscan_exe.txt'),
      ExpandConstant('{app}\{#MyAppExeName}'), False) then
    Log('TWAIN: could not write svoiscan_exe.txt');
end;

function RunDriverInstaller: Boolean;
var
  ExecOk: Boolean;
  Code: Integer;
begin
  ExecOk := Exec(ExpandConstant('{sys}\pnputil.exe'),
    '/add-driver "' + ExpandConstant('{app}\driver\scadrv60.inf') + '" /install',
    '', SW_HIDE, ewWaitUntilTerminated, Code);
  DriverInstallCode := Code;
  Log('Driver install exit code: ' + IntToStr(Code));
  Result := ExecOk and (Code = 0);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then
    BackupOldTwain;
  if CurStep = ssPostInstall then
  begin
    WriteTwainExePath;
    if WizardIsTaskSelected('install_driver') then
    begin
      DriverInstallAttempted := True;
      DriverInstallSuccess := RunDriverInstaller;
    end;
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DsPath, BakPath: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    DsPath := ExpandConstant('{win}\twain_32\L3U16\scanobj.ds');
    BakPath := DsPath + '.svoiscan-orig';
    if FileExists(BakPath) then
    begin
      DeleteFile(DsPath);
      RenameFile(BakPath, DsPath);
      DeleteFile(ExpandConstant('{win}\twain_32\L3U16\svoiscan_exe.txt'));
    end
    else if FileExists(DsPath) then
    begin
      DeleteFile(DsPath);
      DeleteFile(ExpandConstant('{win}\twain_32\L3U16\svoiscan_exe.txt'));
    end;
  end;
end;

procedure CurPageChanged(CurPageID: Integer);
var
  StatusText: String;
begin
  if (CurPageID = wpFinished) and DriverInstallAttempted then
  begin
    if DriverInstallSuccess then
      StatusText := 'Драйвер сканера установлен. Подключите сканер по USB и запустите программу.'
    else
      StatusText := 'Не удалось автоматически установить драйвер (код ' +
        IntToStr(DriverInstallCode) + '). Подключите сканер, отсоедините и снова ' +
        'подключите USB, затем запустите driver\install_driver.cmd от имени администратора.';
    WizardForm.FinishedLabel.Caption :=
      WizardForm.FinishedLabel.Caption + #13#10#13#10 + StatusText;
  end;
end;
