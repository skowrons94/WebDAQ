; The Windows installer of WebDAQ (Inno Setup 6).
;
;   iscc /DVersion=v6.1.0 /DTree=C:\path\to\dist\webdaq-v6.1.0 /DOutput=C:\path\to\dist packaging\windows\webdaq.iss
;
; (the release workflow does; /DFast=1 packs quickly and badly, for the CI's
; installation test). Tree is what scripts\build_release.py made: WebDAQ with
; its own Python, complete. The installer only copies it and then runs, with
; that Python,
;
;   scripts\standalone.py installed --root <program folder> --version <v> ...
;
; which does everything that is the same on every system and is tested there
; (scripts\webdaq_installed.py): the data folders, the service, the firewall
; rule, the files the Start menu opens. Nothing clever is written in this file.
;
; Where things go:
;   {app}                       C:\Program Files\WebDAQ          the program; read-only for users
;   {app}\versions\<version>    one folder per installed version: an upgrade
;                               copies the new one NEXT to the old one, so no
;                               file in use is ever replaced
;   {app}\current               a junction to the version in use
;   <data>\home                 C:\ProgramData\WebDAQ\home        accounts, settings (WEBDAQ_HOME)
;   <experiments>               C:\ProgramData\WebDAQ\experiments by default; asked
;
; Unattended:
;   webdaq-<v>-windows-x64-setup.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART
;        [/PORT=5001] [/EXPERIMENTS="D:\experiments"] [/DATA="C:\ProgramData\WebDAQ"] [/LAN=1]
;        [/LOG="C:\install.log"]
;   "C:\Program Files\WebDAQ\uninstall\unins000.exe" /VERYSILENT /SUPPRESSMSGBOXES [/PURGE=1]
; An upgrade without parameters keeps what the installation was told before.
;
; Not code-signed: Windows shows "unknown publisher" (doc\installation.md says
; how to check the file instead).

#ifndef Version
  #error Give the version: /DVersion=v6.1.0
#endif
#ifndef Tree
  #error Give the built tree: /DTree=...\dist\webdaq-<version>
#endif
#ifndef Output
  #define Output "."
#endif

[Setup]
AppId={{6F0B3C1E-52A7-4E0B-9C1D-7A5E2D8B4F31}
AppName=WebDAQ
AppVersion={#Version}
AppVerName=WebDAQ {#Version}
AppPublisher=WebDAQ
DefaultDirName={autopf}\WebDAQ
DefaultGroupName=WebDAQ
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=admin
#if Ver >= EncodeVer(6,3,0)
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
#else
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64
#endif
MinVersion=10.0
OutputDir={#Output}
OutputBaseFilename=webdaq-{#Version}-windows-x64-setup
#ifdef Fast
Compression=zip/1
SolidCompression=no
#else
Compression=lzma2/normal
SolidCompression=yes
#endif
WizardStyle=modern
LicenseFile={#Tree}\LICENSE
UninstallDisplayName=WebDAQ
UninstallFilesDir={app}\uninstall
SetupLogging=yes
; The server is stopped by its own command (it closes a run first), not by
; the installer ending processes.
CloseApplications=no
RestartApplications=no
UsePreviousAppDir=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "{#Tree}\*"; DestDir: "{app}\versions\{#Version}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{group}\Open WebDAQ"; Filename: "{app}\Open WebDAQ.url"
Name: "{group}\Start WebDAQ service"; Filename: "{app}\Start WebDAQ service.cmd"
Name: "{group}\Stop WebDAQ service"; Filename: "{app}\Stop WebDAQ service.cmd"
Name: "{group}\Documentation"; Filename: "{app}\WebDAQ documentation.url"
Name: "{group}\Uninstall WebDAQ"; Filename: "{uninstallexe}"

[Run]
Filename: "{code:Address}"; Description: "Open WebDAQ in the browser"; Flags: postinstall shellexec nowait skipifsilent

[UninstallDelete]
; What the installer did not copy itself: older versions, compiled files,
; what was built on this computer. Never anything under ProgramData.
Type: filesandordirs; Name: "{app}\versions"
Type: filesandordirs; Name: "{app}\local"
Type: files; Name: "{app}\webdaq.json"
Type: files; Name: "{app}\install.log"
Type: dirifempty; Name: "{app}"

[Code]
var
  PortPage: TInputQueryWizardPage;
  ExperimentsPage: TInputDirWizardPage;
  NetworkPage: TInputOptionWizardPage;
  SetupFailed: Boolean;

function Param(const Name, Default: String): String;
begin
  Result := ExpandConstant('{param:' + Name + '|' + Default + '}');
end;

function DataDir(Unused: String): String;
begin
  Result := Param('DATA', GetPreviousData('Data', ExpandConstant('{commonappdata}\WebDAQ')));
end;

function Port(Unused: String): String;
begin
  Result := Trim(PortPage.Values[0]);
end;

function Address(Unused: String): String;
begin
  Result := 'http://localhost:' + Port('');
end;

function ExperimentsDir(Unused: String): String;
begin
  Result := ExperimentsPage.Values[0];
end;

function Lan: Boolean;
begin
  Result := NetworkPage.Values[0];
end;

{ One argument for python.exe. Backslashes just before the closing quote are
  doubled, as the Windows rules for command lines ask: "D:\" would otherwise
  read as an escaped quote and swallow the options after it. }
function Quoted(const Text: String): String;
var
  Tail: String;
  I: Integer;
begin
  Tail := '';
  I := Length(Text);
  while (I > 0) and (Text[I] = '\') do
  begin
    Tail := Tail + '\';
    I := I - 1;
  end;
  Result := '"' + Text + Tail + '"';
end;

{ Before any file is copied: a WebDAQ that is running here is stopped by its
  own command, which closes a run in progress and releases the hardware. An
  upgrade is then: stop, copy the new version next to the old one, switch,
  bring the databases to the new version (the server does at its start),
  start. Installing the same version again replaces its files, which is why
  nothing of it may be running. }
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  App: String;
  ResultCode: Integer;
begin
  Result := '';
  App := ExpandConstant('{app}');
  if FileExists(App + '\current\python\python.exe') then
  begin
    Log('Stopping the running WebDAQ service');
    Exec(App + '\current\python\python.exe',
      '-X utf8 ' + Quoted(App + '\current\scripts\standalone.py') + ' service stop --timeout 120',
      ExpandConstant('{tmp}'), SW_HIDE, ewWaitUntilTerminated, ResultCode);
    Log('service stop ended with code ' + IntToStr(ResultCode));
    Sleep(3000);
  end;
end;

procedure InitializeWizard;
var
  LanBefore: String;
begin
  PortPage := CreateInputQueryPage(wpSelectDir, 'Port',
    'Which port do the pages of WebDAQ use?',
    'WebDAQ is opened in a browser at http://localhost:<port>. Keep 5001 unless another program uses it.');
  PortPage.Add('Port:', False);
  PortPage.Values[0] := Param('PORT', GetPreviousData('Port', '5001'));

  ExperimentsPage := CreateInputDirPage(PortPage.ID, 'Experiments',
    'Where are experiments kept?',
    'Each experiment is a folder with its settings, its logbook and its data. Choose a disk with room for the data. ' +
    'Nothing is ever written into the program folder.',
    False, '');
  ExperimentsPage.Add('');
  ExperimentsPage.Values[0] := Param('EXPERIMENTS', GetPreviousData('Experiments', DataDir('') + '\experiments'));

  NetworkPage := CreateInputOptionPage(ExperimentsPage.ID, 'Network',
    'Who may open WebDAQ?',
    'Without the tick, WebDAQ answers only on this computer. With it, other computers on the network can open ' +
    'it too (they log in with an account), and a rule for the port is added to the Windows firewall for private ' +
    'and domain networks.',
    False, False);
  NetworkPage.Add('Reachable from other computers');
  LanBefore := Param('LAN', GetPreviousData('Lan', '0'));
  NetworkPage.Values[0] := (LanBefore = '1') or (CompareText(LanBefore, 'yes') = 0) or (CompareText(LanBefore, 'true') = 0);
end;

function ValidPort: Boolean;
var
  Number: Integer;
begin
  Number := StrToIntDef(Port(''), 0);
  Result := (Number >= 1) and (Number <= 65535);
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if (CurPageID = PortPage.ID) and not ValidPort then
  begin
    MsgBox('The port is a number between 1 and 65535.', mbError, MB_OK);
    Result := False;
  end;
end;

function InitializeSetup: Boolean;
begin
  SetupFailed := False;
  Result := True;
end;

procedure RegisterPreviousData(PreviousDataKey: Integer);
begin
  SetPreviousData(PreviousDataKey, 'Port', Port(''));
  SetPreviousData(PreviousDataKey, 'Experiments', ExperimentsDir(''));
  SetPreviousData(PreviousDataKey, 'Data', DataDir(''));
  if Lan then
    SetPreviousData(PreviousDataKey, 'Lan', '1')
  else
    SetPreviousData(PreviousDataKey, 'Lan', '0');
end;

{ Everything after the copying: one command, the same on every system. Its
  output goes to <program folder>\install.log. }
procedure Configure;
var
  Tree, Arguments: String;
  ResultCode: Integer;
begin
  Tree := ExpandConstant('{app}\versions\{#Version}');
  if not ValidPort then
    PortPage.Values[0] := '5001';
  Arguments := '-X utf8 ' + Quoted(Tree + '\scripts\standalone.py') + ' installed' +
    ' --root ' + Quoted(ExpandConstant('{app}')) +
    ' --version {#Version} --kind windows-installer' +
    ' --home ' + Quoted(DataDir('') + '\home') +
    ' --experiments ' + Quoted(ExperimentsDir('')) +
    ' --port ' + Port('') +
    ' --log ' + Quoted(ExpandConstant('{app}\install.log'));
  if Lan then
    Arguments := Arguments + ' --lan';
  Log('Running: python.exe ' + Arguments);
  if not Exec(Tree + '\python\python.exe', Arguments, '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
  begin
    SetupFailed := True;
    Log('The set-up command could not be started: ' + SysErrorMessage(ResultCode));
  end
  else if ResultCode <> 0 then
  begin
    SetupFailed := True;
    Log('The set-up command ended with code ' + IntToStr(ResultCode));
  end;
  if SetupFailed then
    MsgBox('WebDAQ was copied, but its service could not be set up. The reason is in ' +
      ExpandConstant('{app}\install.log') + '.', mbError, MB_OK);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
  begin
    WizardForm.StatusLabel.Caption := 'Setting up the WebDAQ service...';
    Configure;
  end;
end;

{ The value of "key": "value" in a small JSON file this project wrote itself. }
function JsonText(const Content, Key: String): String;
var
  Start: Integer;
  Rest: String;
begin
  Result := '';
  Start := Pos('"' + Key + '": "', Content);
  if Start = 0 then
    exit;
  Rest := Copy(Content, Start + Length(Key) + 5, 200);
  if Pos('"', Rest) > 0 then
    Result := Copy(Rest, 1, Pos('"', Rest) - 1);
end;

procedure CurPageChanged(CurPageID: Integer);
var
  Content: AnsiString;
  Code, Text: String;
begin
  if CurPageID <> wpFinished then
    exit;
  if SetupFailed then
  begin
    WizardForm.FinishedLabel.Caption := 'WebDAQ was copied, but its service could not be set up. ' +
      'The reason is in ' + ExpandConstant('{app}\install.log') + '.';
    exit;
  end;
  Text := 'WebDAQ runs as a service and starts with Windows. Open ' + Address('') +
    ' on this computer; the first visit creates the administrator.';
  Code := '';
  if LoadStringFromFile(DataDir('') + '\home\install-result.json', Content) then
    Code := JsonText(String(Content), 'setup_code');
  if Lan and (Code <> '') then
    Text := Text + #13#10#13#10 + 'From another computer the first visit asks for the setup code: ' + Code;
  Text := Text + #13#10#13#10 + 'Start menu, WebDAQ: open it, stop or start the service, the documentation.';
  WizardForm.FinishedLabel.Caption := Text;
end;

{ Uninstalling: the service and the firewall rule go first, by the program's
  own command, while the program is still there. The experiments are never
  deleted; the accounts and settings only when asked for by name. }
function UninstallParam(const Name: String): String;
var
  I: Integer;
  Prefix: String;
begin
  Result := '';
  Prefix := '/' + Uppercase(Name) + '=';
  for I := 1 to ParamCount do
    if Pos(Prefix, Uppercase(ParamStr(I))) = 1 then
      Result := Copy(ParamStr(I), Length(Prefix) + 1, 1000);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  App, Arguments: String;
  Purge: Boolean;
  ResultCode: Integer;
begin
  if CurUninstallStep <> usUninstall then
    exit;
  App := ExpandConstant('{app}');
  Purge := UninstallParam('PURGE') = '1';
  if (not Purge) and (not UninstallSilent) then
    Purge := MsgBox('Also delete the accounts and the settings of this installation?' + #13#10#13#10 +
      'No keeps them: installing WebDAQ again finds everything as it was.' + #13#10 +
      'The experiments (the measured data) are never deleted by the uninstaller.',
      mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES;
  Arguments := '-X utf8 ' + Quoted(App + '\current\scripts\standalone.py') + ' uninstall --root ' + Quoted(App);
  if Purge then
    Arguments := Arguments + ' --purge';
  if FileExists(App + '\current\python\python.exe') then
    Exec(App + '\current\python\python.exe', Arguments, ExpandConstant('{tmp}'), SW_HIDE, ewWaitUntilTerminated, ResultCode);
  { Should the command have failed before removing it: the junction itself,
    never what it points at. }
  RemoveDir(App + '\current');
end;
