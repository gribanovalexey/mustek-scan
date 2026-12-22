#define MyAppName "СвойСкан"
#define MyAppVersion "1.1.4"
#define MyAppPublisher "СвойСкан"
#define MyAppExeName "СвойСкан.exe"

[Setup]
AppId={{0C86E7DE-6F2F-48B0-A5BC-D7DF7AC0B772}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion} (Windows 7 x64)
AppPublisher={#MyAppPublisher}
AppComments=Бесплатная программа для планшетного сканера Mustek ScanExpress A3 USB
VersionInfoVersion=1.1.4.0
VersionInfoDescription=Установщик СвойСкан для Windows 7 x64
VersionInfoProductName={#MyAppName}
VersionInfoProductVersion={#MyAppVersion}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=commandline
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=6.1sp1
OutputDir=output
OutputBaseFilename=СвойСкан-Установщик-{#MyAppVersion}-Win7-x64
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
Name: "install_driver"; Description: "Установить драйвер сканера Mustek ScanExpress A3 USB"; GroupDescription: "Сканер:"

[Files]
Source: "..\win7\dist\СвойСкан\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\win7\driver\scadrv60.inf"; DestDir: "{app}\driver"; Flags: ignoreversion
Source: "..\win7\driver\scadrv60.cat"; DestDir: "{app}\driver"; Flags: ignoreversion
Source: "..\win7\driver\install_driver.cmd"; DestDir: "{app}\driver"; Flags: ignoreversion
Source: "..\driver\README.txt"; DestDir: "{app}\driver"; Flags: ignoreversion
Source: "..\twain\svoiscan.ds"; DestDir: "{win}\twain_32\L3U16"; DestName: "scanobj.ds"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\README-WIN7.txt"; DestDir: "{app}"; Flags: ignoreversion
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
  PnputilPath: String;
begin
  (* Inno Setup is a 32-bit process: its System directory maps to SysWOW64,
     where Windows 7 has no pnputil.exe. Use the 64-bit System32 explicitly. *)
  PnputilPath := ExpandConstant('{sysnative}\pnputil.exe');
  if not FileExists(PnputilPath) then
    PnputilPath := ExpandConstant('{sys}\pnputil.exe');
  Log('pnputil: ' + PnputilPath + ', exists=' + IntToStr(Ord(FileExists(PnputilPath))));
  ExecOk := Exec(PnputilPath,
    '-i -a "' + ExpandConstant('{app}\driver\scadrv60.inf') + '"',
    '', SW_HIDE, ewWaitUntilTerminated, Code);
  DriverInstallCode := Code;
  Log('Driver install exec ok: ' + IntToStr(Ord(ExecOk)) + ', exit code: ' + IntToStr(Code));
  (* ERROR_NO_MORE_ITEMS (259) on pnputil -i means the scanner already uses
     this or a better driver, or no matching device was connected. *)
  Result := ExecOk and ((Code = 0) or (Code = 259));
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
      MsgBox('Windows 7 может показать предупреждение «Не удалось проверить издателя этих драйверов».' + #13#10 +
        'Выберите «Всё равно установить этот драйвер» — это драйвер Hamrick Software из комплекта СвойСкан.',
        mbInformation, MB_OK);
      DriverInstallSuccess := RunDriverInstaller;
      if DriverInstallSuccess then
        MsgBox('Драйвер сканера установлен (или уже был установлен ранее).', mbInformation, MB_OK)
      else
        MsgBox('Не удалось автоматически установить драйвер (код ' +
          IntToStr(DriverInstallCode) + ').' + #13#10 +
          'Подключите сканер, отсоедините и снова подключите USB, затем запустите ' +
          'driver\install_driver.cmd от имени администратора.',
          mbError, MB_OK);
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
