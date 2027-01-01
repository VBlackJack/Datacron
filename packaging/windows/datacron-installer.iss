; Copyright 2026 Julien Bombled
;
; Licensed under the Apache License, Version 2.0 (the "License");
; you may not use this file except in compliance with the License.
; You may obtain a copy of the License at
;
;     http://www.apache.org/licenses/LICENSE-2.0
;
; Unless required by applicable law or agreed to in writing, software
; distributed under the License is distributed on an "AS IS" BASIS,
; WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
; See the License for the specific language governing permissions and
; limitations under the License.

#ifndef AppVersion
  #error AppVersion must be provided with ISCC /DAppVersion=<version>
#endif
#ifndef PayloadVersionVerified
  #error Compile through build_installer.py to validate dist/datacron/datacron.exe first
#endif
#if !SameStr(AppVersion, PayloadVersionVerified)
  #error AppVersion does not match the validated dist/datacron/datacron.exe version
#endif
#ifndef PayloadPath
  #define PayloadPath "..\..\dist\datacron\datacron.exe"
#endif
; The payload is a one-folder build. Its runtime folder is named after the version,
; so that an update never writes into a folder a running program uses.
#define RuntimeDirName "_internal-" + AppVersion
#ifndef RuntimeFileCount
  #error Compile through build_installer.py to count the files of the runtime folder
#endif
#ifdef RehearseRejection
  ; Test builds only: one file more than the runtime folder holds, so that the
  ; check of the new program fails and setup puts the previous one back.
  #define RuntimeFileCount Int(RuntimeFileCount) + 1
#endif
#ifndef RuntimePath
  #define RuntimePath ExtractFilePath(PayloadPath) + RuntimeDirName
#endif
; Optional bundled ripgrep: build_installer.py defines both symbols together
; after validating rg.exe --version and SHA-256 against packaging/windows/ripgrep.lock.
#ifdef RipgrepPath
  #ifndef RipgrepVersionVerified
    #error Compile through build_installer.py to validate rg.exe first
  #endif
  #ifndef RipgrepNoticesPath
    #define RipgrepNoticesPath "ripgrep-notices.txt"
  #endif
#endif

; Direct ISCC compilation is intentionally blocked above. The shared local and
; CI wrapper validates dist/datacron/datacron.exe --version before supplying the proof.

[Setup]
AppId=Datacron
AppName=Datacron
AppPublisher=Julien Bombled
AppVersion={#AppVersion}
AppVerName=Datacron {#AppVersion}
DefaultDirName={localappdata}\Programs\Datacron
DefaultGroupName=Datacron
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
ChangesEnvironment=yes
UninstallDisplayName=Datacron
UninstallDisplayIcon={app}\datacron.exe
SetupIconFile=datacron.ico
; The application icon on a plain background, at several sizes for scaled screens.
WizardImageFile=wizard-164x314.bmp,wizard-246x471.bmp,wizard-328x628.bmp
WizardSmallImageFile=wizard-small-58.bmp,wizard-small-87.bmp,wizard-small-124.bmp,wizard-small-159.bmp
OutputDir=..\..\dist-installer
OutputBaseFilename=Datacron-Setup
Compression=lzma2/max
SolidCompression=yes
; File dates are compared for the runtime folder: a clock change must not distort them.
TimeStampsInUTC=yes
WizardStyle=modern
SetupLogging=yes
CloseApplications=force
#ifdef RipgrepPath
CloseApplicationsFilter=datacron.exe,rg.exe
#else
CloseApplicationsFilter=datacron.exe
#endif
RestartApplications=no
#ifdef InstallerSignTool
SignTool={#InstallerSignTool}
SignedUninstaller=yes
#endif

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "french"; MessagesFile: "compiler:Languages\French.isl,datacron-french.isl"

[Messages]
english.FinishedLabel=Datacron is ready. Close your AI assistant completely, then open it again.%n%nThe control panel is in the Start menu: Datacron Companion.
english.ApplicationsFound=Datacron is in use: by your AI assistant, its control panel or a backup in progress. It must be closed to be updated. Your notes are not affected. Open your AI assistant again after the installation.
english.ConfirmUninstall=Remove %1 from this computer? Your notes, their history and your backups stay where they are. The scheduled backup, if you set one, stops.
english.UninstalledAll=%1 was removed. Your notes are still in their folder.
english.UninstalledMost=%1 was removed, but some files could not be deleted: you can delete them by hand. Your notes are still in their folder.
english.FinishedLabelNoIcons=Datacron is ready. Close your AI assistant completely, then open it again.%n%nThe control panel is in the Start menu: Datacron Companion.
english.ApplicationsFound2=Datacron is in use: by your AI assistant, its control panel or a backup in progress. It must be closed to be updated. Your notes are not affected. Open your AI assistant again after the installation.

[CustomMessages]
english.ReinstallCaption=Existing Datacron configuration
english.ReinstallDescription=Choose what this installation should do with the settings Datacron already has.
english.ReinstallSubCaption=Keep erases none of the settings Datacron keeps for your notes. Reset erases them, including your synonyms and folder rules, and starts again from the default ones. Your notes stay unchanged in both cases.
english.KeepConfig=Keep my current Datacron configuration (recommended)
english.ResetConfig=Reset these settings to the default ones
english.VaultPageCaption=Where are your notes?
english.VaultPageDescription=Choose the folder of your notes.
english.VaultPageSubCaption=Already have notes (Obsidian, .md files)? Choose their folder: Datacron does not change them, but may add folders of its own (.datacron, and _memory, _drafts, _journal if you allow writing). No notes yet? Keep the proposed folder. The two folder boxes below are optional. On a first install, leaving them unticked keeps everything in this one folder.
english.PrimaryVaultLabel=Your notes folder:
english.MemoryCheck=Keep the memory in a separate folder
english.MemoryPageCaption=Memory folder
english.MemoryPageDescription=Choose where Datacron keeps its memory.
english.MemoryPageSubCaption=Datacron keeps its memory (_memory) there. Your notes stay in their own folder. Choose a folder outside the notes folder.
english.MemoryVaultLabel=Memory folder:
english.RunbookCheck=Use a dedicated runbooks folder
english.RunbookPageCaption=Runbooks folder
english.RunbookPageDescription=Choose where your runbooks live.
english.RunbookPageSubCaption=Choose a folder inside the notes folder, or _runbooks in the memory folder. Without a dedicated folder, runbooks go to _runbooks beside _memory.
english.RunbookVaultLabel=Runbooks folder:
english.FolderProfileRoot=Choose a folder of your own, not your whole user folder.
english.MemoryOverlap=The memory folder must be outside the notes folder.%n%nNotes: %1%nMemory: %2
english.RunbookOutside=The runbooks folder must be inside the notes folder, or be _runbooks in the memory folder or a folder under it.%n%nRunbooks: %1%nNotes: %2%nMemory: %3
english.RunbookOutsideNotes=The runbooks folder must be inside the notes folder. To put it in a separate memory folder, tick the memory box on the first page.%n%nRunbooks: %1%nNotes: %2
english.RunbookReserved=Datacron cannot serve runbooks from this folder. Choose another one: not .git or a Confluence export folder, and, with a separate memory, not _memory or _runbooks in the notes folder.%n%nRunbooks: %1
english.IndexNow=Index my notes now (recommended)
english.WritePageCaption=Allow note writing
english.WritePageDescription=Choose whether your AI assistants can create notes.
english.WriteIntro=Your AI assistants can read your notes. Tick the first box to let them also create and update notes, only in _memory, _drafts and _journal (and the runbooks folder, if you use one).
english.WriteBoxCurrent=The box shows the current permission when Datacron can read it, otherwise your last choice here. Leaving it as it is keeps the permission; unchecking it removes it.
english.WriteFolderChanging=You are changing the notes folder: tick the box to allow writing in the new one.
english.WriteFolderKeepTicked=You are changing the notes folder: leave the box ticked to allow writing in the new one.
english.WritePolicyMayRefuse=A policy of this computer may refuse it.
english.WritePermissionsDiffer=Your AI assistants do not all have the same permission today.
english.WritePermissionsKept=Leaving the box as it is changes none of them; changing it applies to all of them.
english.EnableWriteTools=Let my AI assistants write notes (in 3 dedicated subfolders only)
english.MachineWideWrite=Remember this permission for AI assistants installed later
english.VaultRequiredSilent=/VAULT=<path> is required for a silent Datacron installation.
english.VaultQuoteRejected=The vault path must not contain a double quote character; such a path cannot be passed safely to a command line.
english.SetupFailed=Datacron was installed, but the automatic setup did not finish. Close your AI assistants completely, then run this installer again.
english.SetupLogLocation=Installer log: %1
english.SetupRefused=Nothing was installed. Correct the problem above, then run the installer again.
english.ProgramRejected=The new Datacron program was not installed completely, or does not start. The installation was not finished.
english.ProgramRejectedNext=Close your AI assistants completely, then run this installer again and do not skip any file. An antivirus may be blocking one of them.
english.SetupOutputTail=Last lines reported by datacron:
english.OpenCompanion=Open Datacron Companion
english.PathFailed=Datacron could not add its application folder to your user PATH.
english.DirectoryFailed=Datacron could not create the selected vault folder:
english.RegistryFailed=Datacron could not save the selected vault for reinstall and uninstall.
english.ProbeCaption=Checking which folder your AI assistants use
english.ProbeDescription=Datacron only reads their configuration.
english.ProbeQuestion=Your AI assistants use %1, not %2.%n%nKeep %1?
english.ProbeMemoryQuestion=Your AI assistants keep their memory in %1, not in %2.%n%nKeep %1?
english.ReadOnlyQuestion=Your assistants are in read-only mode. Allow them to write notes?
english.ReadOnlyKept=Your assistants are still in read-only mode: saving notes stays blocked.
english.ReadyNotes=Your notes:
english.ReadyMemory=Memory folder:
english.ReadyRunbooks=Runbooks folder:
english.ReadyWriteYes=AI assistants can write: yes
english.ReadyWriteNewFolder=AI assistants can write: yes, in the new folder
english.ReadyWriteNo=AI assistants can write: no
english.ReadyWriteUnchanged=AI assistants can write: unchanged
english.ReadyWriteNotAllowedYet=AI assistants can write: no, unless you already allowed it in this folder
english.ReadyWriteReadOnly=AI assistants can write: no (read-only mode)
english.ReadyReset=Your synonyms and folder rules will be erased. Your notes stay.
english.WriteEnvRemoved=The permission to write that was remembered for AI assistants installed later named the previous notes folder, so it was removed.
english.ResetFailed=The reset or the setup did not finish. The reason is below. If a file is in use, close your AI assistants and run the installer again.
english.UnregisterFailed=Datacron reported an error while removing its entries from your AI assistants. The operation will continue; check the settings of your AI assistants.
english.UnregisterNotRun=Datacron could not be started to remove its entries from your AI assistants, so they were not removed. The operation will continue; check the settings of your AI assistants.
english.OldFilesNotRemoved=Datacron could not be started to clean up the previous notes folder, so old Datacron files may remain there: %1
english.OldFilesCleanupFailed=Datacron reported an error while cleaning up the previous notes folder, so old Datacron files may remain there: %1
english.ProtocolRemoveNotRun=Datacron could not be started to remove its memory-instruction blocks, so they were not removed. The operation will continue; check the settings of your AI assistants.
english.ProtocolFailed=Datacron is set up, but its memory instructions could not be written for every AI assistant. To add them later, run "datacron protocol install --client all".
english.ProtocolRemoveFailed=Datacron reported an error while removing the memory-instruction blocks. The operation will continue; check the settings of your AI assistants.
english.SetupStartFailed=Could not start datacron.exe.
english.SetupExitCode=datacron setup returned exit code %1.
english.WriteSwitchConflict=/ENABLEWRITE and /DISABLEWRITE cannot be combined.
english.SingleVaultConflict=/SINGLEVAULT and /MEMORYVAULT= cannot be combined.
english.PresetPageCaption=Type of use
english.PresetPageDescription=Most people keep the first choice.
english.PresetPageSubCaption=If you install for yourself, keep the first choice: the next page asks whether your AI assistants may write. The two others are for companies and teams; both record changes more durably.
english.PresetCustom=Standard (recommended for most people)
english.PresetEnterpriseReadOnly=Company, read-only (Enterprise Read-Only): assistants never write
english.PresetTeamRunbook=Team (Team Runbook): shared runbooks, writing allowed
english.PresetInvalidSilent=Unknown /PRESET= value. Expected 'enterprise-readonly' or 'team-runbook'.
english.PresetWriteConflict=/PRESET=enterprise-readonly cannot be combined with /ENABLEWRITE or /MACHINEWIDEWRITE.
english.PresetRunbookWriteConflict=/PRESET=team-runbook cannot be combined with /DISABLEWRITE.
english.PresetReadOnlyRunbookDrop=The runbooks folder you entered will be ignored: a company, read-only installation does not use runbooks. Continue with this type of use?
english.PresetReadOnlyRunbookConflict=/PRESET=enterprise-readonly cannot be combined with /RUNBOOKVAULT=. The Enterprise Read-Only preset does not use a runbooks folder.
english.WriteStillWaiting=You asked for this before an AI assistant was installed: leave the box ticked to allow it now.
english.FirstInstallNoMemory=While writing is not allowed, Datacron remembers nothing from one conversation to the next.
english.ProgressNotes=Connecting your AI assistants and reading your notes. This can take several minutes.
english.ProgressConnect=Connecting your AI assistants.
english.ProgressInstructions=Writing the memory instructions for your AI assistants.
english.MemoryHidden=Your AI assistants do not see some memory notes written earlier: those notes are not in the memory folder they use. Nothing was deleted. The installer log names the folders: %1
english.FinishedFailed=Datacron is installed, but its setup did not finish. Close your AI assistants completely, then run this installer again.
english.FinishedProgramRejected=The new Datacron program could not be installed. Close your AI assistants completely, then run this installer again and do not skip any file.
english.FinishedNoAssistant=Datacron is installed, but no AI assistant was found on this computer. Install one, then connect it in Datacron Companion, on the MCP Clients page.
english.FinishedNoInstructions=Close your AI assistant completely, then open it again.%n%nThe memory instructions could not be written for every assistant. To add them, run "datacron protocol install --client all".
english.CloseBeforeRemoval=Datacron is still running. Close your AI assistants and the Datacron control panel, then click OK. If they stay open, some files may stay on this computer.

#ifndef RipgrepPath
[InstallDelete]
; A build without the bundled ripgrep must not leave one behind from an earlier install.
Type: files; Name: "{app}\ripgrep\rg.exe"
Type: files; Name: "{app}\ripgrep\THIRD-PARTY-NOTICES.txt"
Type: dirifempty; Name: "{app}\ripgrep"
#endif

[UninstallDelete]
; What an interrupted update may leave. The runtime folders themselves are removed
; through the uninstall log, which accumulates across versions.
Type: files; Name: "{app}\datacron.exe.setup-old*"
Type: filesandordirs; Name: "{app}\_internal-????.????.??.old"

[Files]
; Order matters: datacron.exe comes last, so that the installed version stays
; complete until everything the new one needs is on the disk. A same-version
; reinstall skips identical runtime files, which a running program may hold. A file
; damaged without a date change is therefore not repaired: the installation page of
; the documentation gives the remedy.
Source: "{#RuntimePath}\*"; DestDir: "{app}\{#RuntimeDirName}"; Flags: ignoreversion comparetimestamp recursesubdirs createallsubdirs
Source: "..\..\LICENSE"; DestDir: "{app}"; DestName: "LICENSE.txt"; Flags: ignoreversion
Source: "..\THIRD-PARTY-NOTICES.txt"; DestDir: "{app}"; DestName: "THIRD-PARTY-NOTICES.txt"; Flags: ignoreversion
#ifdef RipgrepPath
; rg.exe lives in its own folder: AddAppToUserPath appends {app} to the user PATH.
Source: "{#RipgrepPath}"; DestDir: "{app}\ripgrep"; DestName: "rg.exe"; Flags: ignoreversion
Source: "{#RipgrepNoticesPath}"; DestDir: "{app}\ripgrep"; DestName: "THIRD-PARTY-NOTICES.txt"; Flags: ignoreversion
#endif
; The installer keeps a copy of itself: the emergency copy puts it on the disk, for a computer
; with no network. The uninstaller removes it with the other files.
Source: "{srcexe}"; DestDir: "{app}"; DestName: "Datacron-Setup.exe"; Flags: external ignoreversion; Check: InstallerRunsFromElsewhere
Source: "{#PayloadPath}"; DestDir: "{app}"; DestName: "datacron.exe"; Flags: ignoreversion; BeforeInstall: SetAsideInstalledProgram
#ifdef RehearseFailure
; Test builds only: a folder of this name in {app} makes the copy fail after
; datacron.exe, which is how the validator rehearses an update that aborts.
Source: "..\..\LICENSE"; DestDir: "{app}"; DestName: "rehearsal-failure"; Flags: ignoreversion
#endif

[Icons]
Name: "{group}\Datacron Companion"; Filename: "{app}\datacron.exe"; Parameters: "{code:CompanionShortcutParameters}"
Name: "{group}\Datacron Status"; Filename: "{cmd}"; Parameters: "{code:StatusShortcutParameters}"; IconFilename: "{app}\datacron.exe"
Name: "{group}\Datacron Setup"; Filename: "{cmd}"; Parameters: "{code:SetupShortcutParameters}"; IconFilename: "{app}\datacron.exe"

[Run]
; Offered on the last page, unchecked, and only after a setup that succeeded.
Filename: "{app}\datacron.exe"; Parameters: "{code:CompanionShortcutParameters} --switch-to-preset"; Description: "{cm:OpenCompanion}"; Flags: postinstall nowait skipifsilent unchecked; Check: CompanionCanBeOpened

[Code]
const
  InstallerStateKey = 'Software\Datacron';
  InstallerVaultValue = 'VaultRoot';
  InstallerMemoryVaultValue = 'MemoryVaultRoot';
  InstallerRunbookVaultValue = 'RunbookVaultRoot';
  InstallerWriteValue = 'WriteToolsEnabled';
  { Writing was asked for while no assistant was there to be given it. }
  InstallerWritePending = 'pending';
  InstallerWriteEnvValue = 'WriteEnvAdded';
  InstallerPresetValue = 'Preset';
  PolicyFileVariable = 'DATACRON_POLICY_FILE';
  SystemPolicyFile = '{commonappdata}\Datacron\policy.yaml';
  UserEnvironmentKey = 'Environment';
  WriteEnvName = 'DATACRON_WRITE_PATHS';
  WriteChoiceKeep = 0;
  WriteChoiceEnable = 1;
  WriteChoiceDisable = 2;
  PresetNameEnterpriseReadOnly = 'enterprise-readonly';
  PresetNameTeamRunbook = 'team-runbook';
  SetupOutputTailLines = 8;
  SetupOutputLineChars = 200;
  { The fixed lines setup prints for this installer, and the hidden option that
    asks for them. An older datacron refuses the option as a usage error. }
  SetupMarkerPrefix = '@@datacron:';
  MarkerOption = '--installer-markers';
  MarkerEntriesWritten = '@@datacron:entries_written';
  MarkerReadOnlyKept = '@@datacron:read_only_kept';
  MarkerNoClients = '@@datacron:no_clients';
  MarkerMemoryHidden = '@@datacron:memory_hidden';
  { The program speaks English unless this variable names another language. }
  FrenchShortcutPrefix = 'set "DATACRON_LANG=fr"&& ';
  GenericWrite = $40000000;
  UsageExitCode = 2;
  { The folder probe runs under its own name, so that a run that never answers
    can be ended without touching any other datacron. }
  ProbeExecutable = 'datacron-folder-probe.exe';
  { The installed program is renamed aside during an update. The suffix is one
    nobody types by hand: these files are deleted without asking. }
  SetAsideSuffix = '.setup-old';
  SetAsideNames = 9;
  SetAsideAttempts = 10;
  SetAsideRetryMs = 300;
  TerminateWaitMs = 5000;
  { How long the new program has to answer with its version. }
  ProgramCheckLimitMs = 120000;
  SnapshotProcesses = $00000002;
  ProcessTerminateAccess = $00000001;
  ProcessQueryLimitedAccess = $00001000;
  SynchronizeAccess = $00100000;
  LongPathChars = 1024;
  { _internal-YYYY.MMDD.XX }
  RuntimePrefix = '_internal-';
  RuntimeNameChars = 22;
  RetiredSuffix = '.old';
  ReparsePointAttribute = $400;
  ProbeTimeoutMs = 30000;
  ProbePollMs = 100;
  RunbooksSubfolder = '_runbooks';
  MemorySubfolder = '_memory';
  VaultRootVariable = 'DATACRON_VAULT_ROOT';
  MemoryRootVariable = 'DATACRON_MEMORY_ROOT';
  { Win32 values used to name a folder whatever way it is spelled. }
  FileShareAll = 7;
  OpenExistingFile = 3;
  BackupSemantics = $02000000;
  InvalidHandle = -1;
  FinalPathChars = 1024;

type
  TSetupProcessEntry = record
    dwSize: DWORD;
    cntUsage: DWORD;
    th32ProcessID: DWORD;
    th32DefaultHeapID: DWORD;
    th32ModuleID: DWORD;
    cntThreads: DWORD;
    th32ParentProcessID: DWORD;
    pcPriClassBase: Longint;
    dwFlags: DWORD;
    szExeFile: array[0..259] of Char;
  end;

var
  { Full paths, filled only once the installed program was renamed aside. }
  ProgramPath: String;
  SetAsidePath: String;
  PostInstallReached: Boolean;
  { The new program is being asked for its version, under a timer. }
  ProgramCheckRunning: Boolean;
  { A file of the new program was skipped, or the program does not start. }
  ProgramRejected: Boolean;
  VaultPage: TInputDirWizardPage;
  MemoryPage: TInputDirWizardPage;
  RunbookPage: TInputDirWizardPage;
  ProbePage: TOutputMarqueeProgressWizardPage;
  AssistantsProbed: Boolean;
  AssistantVaultPath: String;
  AssistantWrite: String;
  ReadOnlyRemovalAccepted: Boolean;
  ReadOnlyRemovalDeclined: Boolean;
  { The memory box was ticked by this installer, so unticking it is a choice. }
  AssistantMemoryShown: Boolean;
  { The person kept the folders of the assistants, so the boxes show theirs. }
  AssistantFoldersAdopted: Boolean;
  MemoryCheckBox: TNewCheckBox;
  RunbookCheckBox: TNewCheckBox;
  ReinstallPage: TInputOptionWizardPage;
  PresetPage: TInputOptionWizardPage;
  WritePage: TInputOptionWizardPage;
  IndexNowCheckBox: TNewCheckBox;
  PreviousVaultPath: String;
  PreviousMemoryVaultPath: String;
  PreviousRunbookVaultPath: String;
  LastDetectedVaultPath: String;
  VaultPath: String;
  MemoryVaultPath: String;
  RunbookVaultPath: String;
  SelectedPresetValue: String;
  ExistingConfigDetected: Boolean;
  SetupFailed: Boolean;
  { Only the memory instructions failed: exit 20 all the same. }
  ProtocolFailed: Boolean;
  NoAssistantFound: Boolean;
  PathsPrepared: Boolean;
  UnregisterWarning: Boolean;
  ResetSwitchDefault: Integer;
  InitialWriteEnabled: Boolean;
  WriteRequestPending: Boolean;
  SetupOutputTail: TStringList;
  SetupMarkers: TStringList;
  MarkerOptionRefused: Boolean;

function CreateFileW(
  FileName: String; DesiredAccess, ShareMode: DWORD; SecurityAttributes: THandle;
  CreationDisposition, FlagsAndAttributes: DWORD; TemplateFile: THandle
): THandle;
  external 'CreateFileW@kernel32.dll stdcall';

function GetFinalPathNameByHandleW(
  FileHandle: THandle; FinalPath: String; FinalPathLength, Flags: DWORD
): DWORD;
  external 'GetFinalPathNameByHandleW@kernel32.dll stdcall';

function CloseHandle(ObjectHandle: THandle): BOOL;
  external 'CloseHandle@kernel32.dll stdcall';

function CreateToolhelp32Snapshot(Flags, ProcessId: DWORD): THandle;
  external 'CreateToolhelp32Snapshot@kernel32.dll stdcall';
function Process32FirstW(Snapshot: THandle; var Entry: TSetupProcessEntry): BOOL;
  external 'Process32FirstW@kernel32.dll stdcall';
function Process32NextW(Snapshot: THandle; var Entry: TSetupProcessEntry): BOOL;
  external 'Process32NextW@kernel32.dll stdcall';
function OpenProcess(Access: DWORD; Inherit: BOOL; ProcessId: DWORD): THandle;
  external 'OpenProcess@kernel32.dll stdcall';
function QueryFullProcessImageNameW(Process: THandle; Flags: DWORD; ExeName: String;
  var Size: DWORD): BOOL;
  external 'QueryFullProcessImageNameW@kernel32.dll stdcall';
function TerminateProcess(Process: THandle; ExitCode: DWORD): BOOL;
  external 'TerminateProcess@kernel32.dll stdcall';
function WaitForSingleObject(Handle: THandle; Milliseconds: DWORD): DWORD;
  external 'WaitForSingleObject@kernel32.dll stdcall';
function GetLongPathNameW(ShortPath, LongPath: String; Size: DWORD): DWORD;
  external 'GetLongPathNameW@kernel32.dll stdcall';
function SetTimer(hWnd, nIDEvent, uElapse, lpTimerFunc: Longword): Longword;
  external 'SetTimer@user32.dll stdcall';
function KillTimer(hWnd, nIDEvent: Longword): BOOL;
  external 'KillTimer@user32.dll stdcall';

function LongPathName(const Path: String): String;
var
  Buffer: String;
  Size: DWORD;
begin
  Result := Path;
  SetLength(Buffer, LongPathChars);
  Size := GetLongPathNameW(Path, Buffer, LongPathChars);
  if (Size > 0) and (Size < LongPathChars) then
    Result := Copy(Buffer, 1, Size);
end;

function SameProgram(const Image, Path: String): Boolean;
begin
  Result := (Path <> '') and
    (CompareText(LongPathName(Image), LongPathName(Path)) = 0);
end;

{ End the processes that run one of these two files, matched by full path: a
  Datacron installed anywhere else is left alone. A process that survives the
  swap of datacron.exe reopens it at every late import and reads the new file at
  old offsets, so it is ended rather than left half working. Windows reports the
  new name of a renamed program. }
procedure EndProgramsAt(const First, Second: String);
var
  Snapshot, Process: THandle;
  Entry: TSetupProcessEntry;
  Found: BOOL;
  Image: String;
  Size: DWORD;
begin
  Snapshot := CreateToolhelp32Snapshot(SnapshotProcesses, 0);
  if Snapshot = InvalidHandle then
    Exit;
  Entry.dwSize := SizeOf(Entry);
  Found := Process32FirstW(Snapshot, Entry);
  while Found do
  begin
    Process := OpenProcess(
      ProcessTerminateAccess or ProcessQueryLimitedAccess or SynchronizeAccess,
      False, Entry.th32ProcessID);
    if Process <> 0 then
    begin
      SetLength(Image, LongPathChars);
      Size := LongPathChars;
      if QueryFullProcessImageNameW(Process, 0, Image, Size) then
      begin
        Image := Copy(Image, 1, Size);
        if SameProgram(Image, First) or SameProgram(Image, Second) then
        begin
          Log('Datacron update: ending process ' + IntToStr(Entry.th32ProcessID) + '.');
          TerminateProcess(Process, 1);
          WaitForSingleObject(Process, TerminateWaitMs);
        end;
      end;
      CloseHandle(Process);
    end;
    Found := Process32NextW(Snapshot, Entry);
  end;
  CloseHandle(Snapshot);
end;

function SetAsideName(const Path: String; const Number: Integer): String;
begin
  Result := Path + SetAsideSuffix;
  if Number > 1 then
    Result := Result + '-' + IntToStr(Number);
end;

{ Rename the installed program aside, running or not: a client may start it at
  any moment, and a renamed program cannot be started. The new datacron.exe is
  then a new file, which the rollback of an aborted setup removes. A failed
  rename is left to the copy and its usual retry. }
procedure SetAsideInstalledProgram;
var
  Path, Candidate: String;
  Attempt, Number: Integer;
begin
  Path := ExpandConstant('{app}\datacron.exe');
  if not FileExists(Path) then
    Exit;
  Candidate := '';
  for Number := SetAsideNames downto 1 do
  begin
    DeleteFile(SetAsideName(Path, Number));
    if not FileExists(SetAsideName(Path, Number)) then
      Candidate := SetAsideName(Path, Number);
  end;
  if Candidate = '' then
  begin
    Log('Datacron update: no free name to set the program aside.');
    Exit;
  end;
  for Attempt := 1 to SetAsideAttempts do
  begin
    if RenameFile(Path, Candidate) then
    begin
      ProgramPath := Path;
      SetAsidePath := Candidate;
      Break;
    end;
    EndProgramsAt(Path, '');
    Sleep(SetAsideRetryMs);
  end;
  if SetAsidePath = '' then
    Log('Datacron update: the program could not be renamed aside.');
  EndProgramsAt(Path, SetAsidePath);
end;

{ Also runs when setup ends before a folder is chosen, so the application folder
  constant is never expanded here. The rollback has already removed what setup
  added; the previous program is renamed back over whatever is left. }
procedure DeinitializeSetup;
begin
  if SetAsidePath = '' then
    Exit;
  if PostInstallReached then
    Exit;
  if FileExists(ProgramPath) then
  begin
    EndProgramsAt(ProgramPath, '');
    DeleteFile(ProgramPath);
  end;
  if RenameFile(SetAsidePath, ProgramPath) then
    Log('Datacron update: the previous program was put back.')
  else
    Log('Datacron update: the previous program could not be put back from ' + SetAsidePath);
end;

function IsRuntimeName(const Name: String): Boolean;
var
  Index: Integer;
begin
  Result := (Length(Name) = RuntimeNameChars) and (Pos(RuntimePrefix, Name) = 1);
  if not Result then
    Exit;
  for Index := Length(RuntimePrefix) + 1 to RuntimeNameChars do
    if (Index = 15) or (Index = 20) then
      Result := Result and (Name[Index] = '.')
    else
      Result := Result and (Name[Index] >= '0') and (Name[Index] <= '9');
end;

{ After an update: delete the program set aside and the runtime folders of other
  versions. A folder is renamed first, which Windows refuses while a program uses
  a file in it, so a running program never loses part of its files. Failures only
  leave a line in the log: the next update tries again. }
procedure RemoveOldRuntimes;
var
  App, Name, Renamed: String;
  FindRec: TFindRec;
  Names: TStringList;
  Index: Integer;
begin
  App := ExpandConstant('{app}');
  for Index := 1 to SetAsideNames do
  begin
    Name := SetAsideName(App + '\datacron.exe', Index);
    if FileExists(Name) and (not DeleteFile(Name)) then
      Log('Datacron update: could not delete ' + Name);
  end;
  Names := TStringList.Create;
  try
    if FindFirst(App + '\' + RuntimePrefix + '*', FindRec) then
    try
      repeat
        if ((FindRec.Attributes and FILE_ATTRIBUTE_DIRECTORY) <> 0) and
           ((FindRec.Attributes and ReparsePointAttribute) = 0) then
          Names.Add(FindRec.Name);
      until not FindNext(FindRec);
    finally
      FindClose(FindRec);
    end;
    for Index := 0 to Names.Count - 1 do
    begin
      Name := Names[Index];
      Renamed := '';
      if IsRuntimeName(Name) and (CompareText(Name, '{#RuntimeDirName}') <> 0) then
      begin
        if RenameFile(App + '\' + Name, App + '\' + Name + RetiredSuffix) then
          Renamed := App + '\' + Name + RetiredSuffix
        else
          Log('Datacron update: ' + Name + ' is in use and stays.');
      end
      else if (Length(Name) = RuntimeNameChars + Length(RetiredSuffix)) and
              IsRuntimeName(Copy(Name, 1, RuntimeNameChars)) and
              (CompareText(Copy(Name, RuntimeNameChars + 1, Length(RetiredSuffix)),
                RetiredSuffix) = 0) then
        Renamed := App + '\' + Name;
      if Renamed <> '' then
        if not DelTree(Renamed, True, True, True) then
          Log('Datacron update: could not delete all of ' + Renamed);
    end;
  finally
    Names.Free;
  end;
end;

{ False when this installer is the kept copy itself: a file cannot be copied over itself. }
function InstallerRunsFromElsewhere: Boolean;
begin
  Result := CompareText(ExpandConstant('{srcexe}'),
    ExpandConstant('{app}\Datacron-Setup.exe')) <> 0;
end;

function CommandLineSwitchPresent(const Name: String): Boolean;
var
  Index: Integer;
begin
  Result := False;
  for Index := 1 to ParamCount do
  begin
    if CompareText(ParamStr(Index), '/' + Name) = 0 then
    begin
      Result := True;
      Exit;
    end;
  end;
end;

function CommandLineValue(const Name: String): String;
begin
  Result := Trim(ExpandConstant('{param:' + Name + '|}'));
end;

function NormalizePathEntry(const Value: String): String;
begin
  Result := Trim(Value);
  if (Length(Result) >= 2) and (Result[1] = '"') and
     (Result[Length(Result)] = '"') then
  begin
    Delete(Result, Length(Result), 1);
    Delete(Result, 1, 1);
  end;
  StringChangeEx(Result, '/', '\', True);
  while (Length(Result) > 3) and (Result[Length(Result)] = '\') do
    Delete(Result, Length(Result), 1);
end;

{ The name Windows gives an existing folder: short names, junctions and mapped
  drives all lead to it, as they do in the paths setup writes. A folder that
  cannot be opened keeps its normalized text. }
function FolderIdentity(const Path: String): String;
var
  Handle: THandle;
  Buffer: String;
  Count: Integer;
begin
  Result := NormalizePathEntry(Path);
  if Result = '' then
    Exit;
  try
    Handle := CreateFileW(
      Result, 0, FileShareAll, 0, OpenExistingFile, BackupSemantics, 0
    );
    if Handle = InvalidHandle then
      Exit;
    try
      SetLength(Buffer, FinalPathChars);
      Count := GetFinalPathNameByHandleW(Handle, Buffer, FinalPathChars, 0);
      if (Count > 0) and (Count < FinalPathChars) then
        Result := Copy(Buffer, 1, Count);
    finally
      CloseHandle(Handle);
    end;
  except
    Log('Datacron folder resolve failed: ' + GetExceptionMessage);
  end;
end;

function SameFolder(const First, Second: String): Boolean;
begin
  Result := CompareText(FolderIdentity(First), FolderIdentity(Second)) = 0;
end;

{ The same name for a folder that may not exist yet: its nearest existing parent
  is resolved and the rest is appended, as setup resolves a path. The long path
  prefix is dropped, so a parent that cannot be opened still compares. }
function ResolvedFolder(const Path: String): String;
var
  Existing: String;
  Parent: String;
  Missing: String;
begin
  Result := '';
  Existing := NormalizePathEntry(Path);
  if Existing = '' then
    Exit;
  Missing := '';
  while not DirExists(Existing) do
  begin
    Parent := ExtractFileDir(Existing);
    if (Parent = '') or (Parent = Existing) then
      Break;
    Missing := '\' + ExtractFileName(Existing) + Missing;
    Existing := Parent;
  end;
  Result := NormalizePathEntry(
    AddBackslash(FolderIdentity(Existing)) + Copy(Missing, 2, Length(Missing))
  );
  if Pos('\\?\UNC\', Result) = 1 then
    Result := '\\' + Copy(Result, Length('\\?\UNC\') + 1, Length(Result))
  else if Pos('\\?\', Result) = 1 then
    Delete(Result, 1, Length('\\?\'));
end;

{ Compared by what the folders are, as setup does: a mapped drive, a junction or
  a short name does not move a folder in or out of another. }
function PathIsInside(const Candidate, Root: String): Boolean;
var
  NormCandidate: String;
  NormRoot: String;
begin
  Result := False;
  NormCandidate := ResolvedFolder(Candidate);
  NormRoot := ResolvedFolder(Root);
  if (NormCandidate = '') or (NormRoot = '') then
    Exit;
  if CompareText(NormCandidate, NormRoot) = 0 then
  begin
    Result := True;
    Exit;
  end;
  if NormRoot[Length(NormRoot)] <> '\' then
    NormRoot := NormRoot + '\';
  if Length(NormCandidate) >= Length(NormRoot) then
    Result := CompareText(Copy(NormCandidate, 1, Length(NormRoot)), NormRoot) = 0;
end;

function NormalizePreset(const Value: String): String;
var
  Lowered: String;
begin
  Lowered := Lowercase(Trim(Value));
  if (Lowered = PresetNameEnterpriseReadOnly) or
     (Lowered = PresetNameTeamRunbook) then
    Result := Lowered
  else
    Result := '';
end;

{ An unticked box means no such folder, whatever its page still holds. A ticked
  box leads to a native folder page, which refuses an empty or malformed path. }
function WantedMemoryVaultPath: String;
begin
  if MemoryCheckBox.Checked then
    Result := Trim(MemoryPage.Values[0])
  else
    Result := '';
end;

function WantedRunbookVaultPath: String;
begin
  if RunbookCheckBox.Checked then
    Result := Trim(RunbookPage.Values[0])
  else
    Result := '';
end;

function SelectedVaultPath: String;
begin
  if WizardSilent then
    Result := CommandLineValue('VAULT')
  else
    Result := Trim(VaultPage.Values[0]);
end;

function SelectedMemoryVaultPath: String;
begin
  { A silent upgrade without /MEMORYVAULT= used to run setup as Single-Vault
    against a Dual-Vault install. The recorded memory vault is the default;
    /SINGLEVAULT is the explicit way back. }
  if WizardSilent then
  begin
    if CommandLineSwitchPresent('SINGLEVAULT') then
      Result := ''
    else
    begin
      Result := CommandLineValue('MEMORYVAULT');
      { The recorded memory vault belongs to the recorded docs vault: a
        different /VAULT= must not inherit it. }
      if (Result = '') and (Trim(PreviousVaultPath) <> '') and
         (CompareText(
           NormalizePathEntry(CommandLineValue('VAULT')),
           NormalizePathEntry(PreviousVaultPath)
         ) = 0) then
        Result := Trim(PreviousMemoryVaultPath);
    end;
  end
  else
    Result := WantedMemoryVaultPath;
end;

function SelectedPreset: String;
begin
  if WizardSilent then
    Result := NormalizePreset(CommandLineValue('PRESET'))
  else if PresetPage.SelectedValueIndex = 1 then
    Result := PresetNameEnterpriseReadOnly
  else if PresetPage.SelectedValueIndex = 2 then
    Result := PresetNameTeamRunbook
  else
    Result := '';
end;

function SelectedRunbookVaultPath: String;
var
  InheritedRunbook: String;
begin
  { Optional: empty lets datacron setup keep what the client entry holds, and
    the server then uses _runbooks beside _memory. A silent run reuses the
    recorded folder unless /RUNBOOKVAULT= names another, /VAULT= switches vaults,
    or /SINGLEVAULT drops a memory vault that hosted the previous runbook folder. }
  Result := '';
  { The Enterprise Read-Only preset has no runbooks: setup refuses
    --runbook-vault together with it, so neither the recorded folder nor the
    wizard page is ever used for that preset. }
  if SelectedPreset = PresetNameEnterpriseReadOnly then
    Exit;
  if WizardSilent then
  begin
    Result := CommandLineValue('RUNBOOKVAULT');
    if (Result = '') and (Trim(PreviousVaultPath) <> '') and
       (CompareText(
         NormalizePathEntry(CommandLineValue('VAULT')),
         NormalizePathEntry(PreviousVaultPath)
       ) = 0) then
    begin
      InheritedRunbook := Trim(PreviousRunbookVaultPath);
      if not (CommandLineSwitchPresent('SINGLEVAULT') and
              PathIsInside(InheritedRunbook, PreviousMemoryVaultPath)) then
        Result := InheritedRunbook;
    end;
  end
  else
    Result := WantedRunbookVaultPath;
end;

function EffectiveVaultPath: String;
begin
  if VaultPath <> '' then
    Result := VaultPath
  else
    Result := SelectedVaultPath;
end;

function EffectiveMemoryVaultPath: String;
begin
  { Once PrepareToInstall has settled the paths, an empty memory vault is the
    Single-Vault answer, the same one setup and the registry receive: the
    shortcuts must not fall back to a field or a record that says otherwise. }
  if PathsPrepared or (MemoryVaultPath <> '') then
    Result := MemoryVaultPath
  else
    Result := SelectedMemoryVaultPath;
end;

function SingleVaultRequested: Boolean;
begin
  { An unticked memory box alone is not a choice: a Dual-Vault install made with
    "datacron setup" is not in the registry, and setup keeps the memory vault
    its client entry names. Unticking a box this installer had ticked is the
    choice, and so is /SINGLEVAULT. }
  if WizardSilent then
    Result := CommandLineSwitchPresent('SINGLEVAULT')
  else
    Result := ((Trim(PreviousMemoryVaultPath) <> '') or AssistantMemoryShown) and
      (not MemoryCheckBox.Checked);
end;

function ResetConfigurationRequested: Boolean;
begin
  { /RESETCONFIG seeds the wizard page; it does not override what the operator
    then chooses on it. Answering it first and ignoring the page destroyed a
    custom VAULT.yaml for anyone who passed the switch out of habit and then
    picked "Keep my current configuration", which is the one choice the page
    exists to offer. In silent mode there is no page, so the switch decides. }
  if WizardSilent then
    Result := CommandLineSwitchPresent('RESETCONFIG')
  else
    Result := ExistingConfigDetected and (ReinstallPage.SelectedValueIndex = 1);
end;

function ShouldIndexNow: Boolean;
begin
  if WizardSilent then
    Result := CommandLineSwitchPresent('INDEX')
  else
    Result := IndexNowCheckBox.Checked;
end;

function WriteToolsChecked: Boolean;
begin
  if WizardSilent then
    Result :=
      CommandLineSwitchPresent('ENABLEWRITE') or
      (NormalizePreset(CommandLineValue('PRESET')) = PresetNameTeamRunbook)
  else
    Result := WritePage.Values[0];
end;

{ The folder chosen is not the one the assistants use. When the folder probe did
  not say which one that is, the recorded folder stands for it. }
function NotesFolderChanged: Boolean;
begin
  if AssistantVaultPath <> '' then
    Result := not SameFolder(SelectedVaultPath, AssistantVaultPath)
  else
    Result := (Trim(PreviousVaultPath) <> '') and
      (not SameFolder(SelectedVaultPath, PreviousVaultPath));
end;

function WriteChoice: Integer;
begin
  { Tri-state. Passing --no-write whenever the box was unchecked removed write
    access from every client on any upgrade that did not tick it again, and the
    silent path, which has no box, did the same without /ENABLEWRITE. Only a
    change the operator made reaches setup; anything else keeps the entry. }
  Result := WriteChoiceKeep;
  if WizardSilent then
  begin
    if CommandLineSwitchPresent('ENABLEWRITE') then
      Result := WriteChoiceEnable
    else if CommandLineSwitchPresent('DISABLEWRITE') then
      Result := WriteChoiceDisable;
  end
  else if WritePage.Values[0] and not InitialWriteEnabled then
    Result := WriteChoiceEnable
  else if InitialWriteEnabled and not WritePage.Values[0] then
    Result := WriteChoiceDisable
  else if WritePage.Values[0] and NotesFolderChanged then
    { A ticked box left alone means "write", and a permission does not follow
      the assistants to another folder by itself. }
    Result := WriteChoiceEnable;
end;

function MachineWideWriteRequested: Boolean;
begin
  { Fail-safe: machine-wide is only honored when write tools are enabled.
    A preset selection skips WritePage, so any stale checkbox is ignored. }
  if not WriteToolsChecked then
    Result := False
  else if WizardSilent then
    Result := CommandLineSwitchPresent('MACHINEWIDEWRITE')
  else if PresetPage.SelectedValueIndex <> 0 then
    Result := False
  else
    Result := WritePage.Values[1];
end;

function QuotedArgument(const Value: String): String;
begin
  { Quote unconditionally, and double a trailing backslash. A drive root such
    as G:\ keeps its backslash through normalization, and under the Windows
    command-line rules a backslash before the closing quote escapes it: the
    program then reads the quote and the rest of the line as part of the path. }
  if (Length(Value) > 0) and (Value[Length(Value)] = '\') then
    Result := '"' + Value + '\"'
  else
    Result := '"' + Value + '"';
end;

function VaultArguments: String;
begin
  Result := ' --vault ' + QuotedArgument(EffectiveVaultPath);
  if EffectiveMemoryVaultPath <> '' then
    Result := Result + ' --memory-vault ' + QuotedArgument(EffectiveMemoryVaultPath);
end;

function ShortcutParameters(const Subcommand: String): String;
var
  Command: String;
begin
  { Quote unconditionally. AddQuotes only quotes a path containing a space, so a
    space-free vault path carrying an ampersand reached cmd unquoted: cmd splits
    on the ampersand and runs whatever follows it as a second command, from a
    Start menu shortcut the installer wrote. /s tells cmd to strip exactly the
    outer pair of quotes, which is what makes the inner quoting reliable. }
  Command := '"' + ExpandConstant('{app}\datacron.exe') + '"' +
    ' ' + Subcommand + VaultArguments;
  if ActiveLanguage = 'french' then
    Command := FrenchShortcutPrefix + Command;
  Result := '/s /k "' + Command + '"';
end;

function CompanionShortcutParameters(Param: String): String;
begin
  { The Companion shortcut launched without a vault, so it opened whatever
    DATACRON_VAULT_ROOT or the working directory pointed at, not the vault this
    installer configured. It starts datacron.exe directly, without cmd.
    --preset-vault, not --vault: a shortcut runs at every launch, and --vault
    would each time replace the vaults the user chose in the Companion. }
  Result := 'companion --preset-vault ' + QuotedArgument(EffectiveVaultPath);
  if EffectiveMemoryVaultPath <> '' then
    Result := Result + ' --memory-vault ' + QuotedArgument(EffectiveMemoryVaultPath);
  { The panel's language until one is chosen in it. Both are named: without 'en', an
    English installation on a French Windows would open in French. }
  if ActiveLanguage = 'french' then
    Result := Result + ' --preset-language fr'
  else
    Result := Result + ' --preset-language en';
end;

function StatusShortcutParameters(Param: String): String;
begin
  Result := ShortcutParameters('status');
end;

function SetupShortcutParameters(Param: String): String;
begin
  { Without these the console asks about scope, where the default writes client
    files into the notes folder. }
  Result := ShortcutParameters('setup --client all --scope user --protocol');
end;

procedure WritePageClickCheck(Sender: TObject);
begin
  { Machine-wide propagation is meaningless without the write tools opt-in. }
  if WritePage.Values[1] and not WritePage.Values[0] then
    WritePage.Values[1] := False;
end;

function NewVaultPageBox(
  const Caption: String;
  const Top: Integer;
  const Checked: Boolean
): TNewCheckBox;
begin
  Result := TNewCheckBox.Create(VaultPage);
  Result.Parent := VaultPage.Surface;
  Result.Caption := Caption;
  Result.Checked := Checked;
  Result.Left := VaultPage.Edits[0].Left;
  Result.Top := Top;
  Result.Width := VaultPage.SurfaceWidth;
  Result.Height := ScaleY(17);
end;

procedure InitializeWizard;
var
  InitialPath: String;
  InitialMemoryPath: String;
  InitialRunbookPath: String;
  PreviousWriteChoice: String;
begin
  SetupOutputTail := TStringList.Create;
  SetupMarkers := TStringList.Create;
  { The switch chooses which option the page opens on; the operator still decides. }
  if CommandLineSwitchPresent('RESETCONFIG') then
    ResetSwitchDefault := 1
  else
    ResetSwitchDefault := 0;
  UnregisterWarning := False;
  PreviousVaultPath := '';
  PreviousMemoryVaultPath := '';
  PreviousRunbookVaultPath := '';
  RegQueryStringValue(
    HKCU,
    InstallerStateKey,
    InstallerVaultValue,
    PreviousVaultPath
  );
  RegQueryStringValue(
    HKCU,
    InstallerStateKey,
    InstallerMemoryVaultValue,
    PreviousMemoryVaultPath
  );
  RegQueryStringValue(
    HKCU,
    InstallerStateKey,
    InstallerRunbookVaultValue,
    PreviousRunbookVaultPath
  );

  InitialPath := CommandLineValue('VAULT');
  if InitialPath = '' then
    InitialPath := Trim(PreviousVaultPath);
  if InitialPath = '' then
    InitialPath := ExpandConstant('{userdocs}\Datacron-Vault');

  InitialMemoryPath := CommandLineValue('MEMORYVAULT');
  if InitialMemoryPath = '' then
    InitialMemoryPath := Trim(PreviousMemoryVaultPath);

  { No runbook folder is prefilled for the Enterprise Read-Only preset. }
  if NormalizePreset(CommandLineValue('PRESET')) = PresetNameEnterpriseReadOnly then
    InitialRunbookPath := ''
  else
  begin
    InitialRunbookPath := CommandLineValue('RUNBOOKVAULT');
    if InitialRunbookPath = '' then
      InitialRunbookPath := Trim(PreviousRunbookVaultPath);
  end;

  VaultPage := CreateInputDirPage(
    wpWelcome,
    CustomMessage('VaultPageCaption'),
    CustomMessage('VaultPageDescription'),
    CustomMessage('VaultPageSubCaption'),
    False,
    ''
  );
  VaultPage.Add(CustomMessage('PrimaryVaultLabel'));
  VaultPage.Values[0] := InitialPath;

  IndexNowCheckBox := NewVaultPageBox(
    CustomMessage('IndexNow'),
    VaultPage.Edits[0].Top + VaultPage.Edits[0].Height + ScaleY(16),
    True
  );
  MemoryCheckBox := NewVaultPageBox(
    CustomMessage('MemoryCheck'),
    IndexNowCheckBox.Top + IndexNowCheckBox.Height + ScaleY(8),
    InitialMemoryPath <> ''
  );
  AssistantMemoryShown := MemoryCheckBox.Checked;
  AssistantFoldersAdopted := False;
  RunbookCheckBox := NewVaultPageBox(
    CustomMessage('RunbookCheck'),
    MemoryCheckBox.Top + MemoryCheckBox.Height + ScaleY(8),
    InitialRunbookPath <> ''
  );

  MemoryPage := CreateInputDirPage(
    VaultPage.ID,
    CustomMessage('MemoryPageCaption'),
    CustomMessage('MemoryPageDescription'),
    CustomMessage('MemoryPageSubCaption'),
    False,
    ''
  );
  MemoryPage.Add(CustomMessage('MemoryVaultLabel'));
  MemoryPage.Values[0] := InitialMemoryPath;

  RunbookPage := CreateInputDirPage(
    MemoryPage.ID,
    CustomMessage('RunbookPageCaption'),
    CustomMessage('RunbookPageDescription'),
    CustomMessage('RunbookPageSubCaption'),
    False,
    ''
  );
  RunbookPage.Add(CustomMessage('RunbookVaultLabel'));
  RunbookPage.Values[0] := InitialRunbookPath;

  ReinstallPage := CreateInputOptionPage(
    RunbookPage.ID,
    CustomMessage('ReinstallCaption'),
    CustomMessage('ReinstallDescription'),
    CustomMessage('ReinstallSubCaption'),
    True,
    False
  );
  ReinstallPage.Add(CustomMessage('KeepConfig'));
  ReinstallPage.Add(CustomMessage('ResetConfig'));
  if CommandLineSwitchPresent('RESETCONFIG') then
    ReinstallPage.SelectedValueIndex := 1
  else
    ReinstallPage.SelectedValueIndex := 0;

  PresetPage := CreateInputOptionPage(
    ReinstallPage.ID,
    CustomMessage('PresetPageCaption'),
    CustomMessage('PresetPageDescription'),
    CustomMessage('PresetPageSubCaption'),
    True,
    False
  );
  PresetPage.Add(CustomMessage('PresetCustom'));
  PresetPage.Add(CustomMessage('PresetEnterpriseReadOnly'));
  PresetPage.Add(CustomMessage('PresetTeamRunbook'));
  if NormalizePreset(CommandLineValue('PRESET')) = PresetNameEnterpriseReadOnly then
    PresetPage.SelectedValueIndex := 1
  else if NormalizePreset(CommandLineValue('PRESET')) = PresetNameTeamRunbook then
    PresetPage.SelectedValueIndex := 2
  else
    PresetPage.SelectedValueIndex := 0;

  PreviousWriteChoice := '';
  RegQueryStringValue(HKCU, InstallerStateKey, InstallerWriteValue, PreviousWriteChoice);
  WriteRequestPending := Trim(PreviousWriteChoice) = InstallerWritePending;

  WritePage := CreateInputOptionPage(
    PresetPage.ID,
    CustomMessage('WritePageCaption'),
    CustomMessage('WritePageDescription'),
    { Replaced by ShowWritePageText each time the page is shown. }
    CustomMessage('WriteIntro'),
    False,
    False
  );
  WritePage.Add(CustomMessage('EnableWriteTools'));
  WritePage.Add(CustomMessage('MachineWideWrite'));
  { The first box opens on the choice the last run of this installer recorded,
    so leaving the page alone keeps it; without a record it starts unchecked,
    and leaving it unchecked then changes nothing either. The machine-wide
    opt-in always starts unchecked. A request still waiting for an assistant
    opens ticked without counting as a permission, so setup is asked again. }
  InitialWriteEnabled := Trim(PreviousWriteChoice) = '1';
  WritePage.Values[0] := InitialWriteEnabled;
  if WriteRequestPending then
    WritePage.Values[0] := True;
  WritePage.Values[1] := False;
  WritePage.CheckListBox.OnClickCheck := @WritePageClickCheck;

  ProbePage := CreateOutputMarqueeProgressPage(
    CustomMessage('ProbeCaption'),
    CustomMessage('ProbeDescription')
  );
  AssistantsProbed := False;
  AssistantVaultPath := '';
  AssistantWrite := '';
  ReadOnlyRemovalAccepted := False;
  ReadOnlyRemovalDeclined := False;

  ExistingConfigDetected := False;
  LastDetectedVaultPath := '';
  VaultPath := '';
  MemoryVaultPath := '';
  RunbookVaultPath := '';
  SelectedPresetValue := '';
  SetupFailed := False;
  ProtocolFailed := False;
  NoAssistantFound := False;
  PathsPrepared := False;
end;

procedure RefreshExistingConfig;
var
  SidecarRoot: String;
begin
  SidecarRoot := WantedMemoryVaultPath;
  if SidecarRoot = '' then
    SidecarRoot := Trim(VaultPage.Values[0]);
  if CompareText(SidecarRoot, LastDetectedVaultPath) <> 0 then
    ReinstallPage.SelectedValueIndex := ResetSwitchDefault;
  ExistingConfigDetected := (SidecarRoot <> '') and FileExists(
    AddBackslash(SidecarRoot) + '.datacron\VAULT.yaml'
  );
  if not ExistingConfigDetected then
    ReinstallPage.SelectedValueIndex := ResetSwitchDefault;
  LastDetectedVaultPath := SidecarRoot;
end;

procedure ShowFolderRefusal(const MessageText: String);
begin
  Log('Datacron folder refused: ' + MessageText);
  SuppressibleMsgBox(MessageText, mbError, MB_OK, IDOK);
end;

{ The three page checks repeat rules setup enforces after the files are copied.
  They are never stricter than setup, which stays the judge. }
function NotesFolderAccepted: Boolean;
begin
  Result := CompareText(
    NormalizePathEntry(VaultPage.Values[0]),
    NormalizePathEntry(GetEnv('USERPROFILE'))
  ) <> 0;
  if not Result then
    ShowFolderRefusal(CustomMessage('FolderProfileRoot'));
end;

function MemoryFolderAccepted: Boolean;
begin
  Result := not (
    PathIsInside(MemoryPage.Values[0], VaultPage.Values[0]) or
    PathIsInside(VaultPage.Values[0], MemoryPage.Values[0])
  );
  if not Result then
  begin
    ShowFolderRefusal(FmtMessage(CustomMessage('MemoryOverlap'), [
      Trim(VaultPage.Values[0]), Trim(MemoryPage.Values[0])
    ]));
    Exit;
  end;
  Result := CompareText(
    NormalizePathEntry(MemoryPage.Values[0]),
    NormalizePathEntry(GetEnv('USERPROFILE'))
  ) <> 0;
  if not Result then
    ShowFolderRefusal(CustomMessage('FolderProfileRoot'));
end;

{ The memory folder setup judges the runbooks folder against: the one handed to
  it, or the one its environment names. It does so before it looks for the memory
  the assistants keep, so that one never makes a runbooks folder acceptable. }
function MemoryFolderSetupWillUse: String;
var
  VaultOfEnvironment: String;
begin
  Result := WantedMemoryVaultPath;
  if (Result = '') and (not SingleVaultRequested) then
  begin
    VaultOfEnvironment := GetEnv(VaultRootVariable);
    if (VaultOfEnvironment = '') or
       SameFolder(VaultOfEnvironment, VaultPage.Values[0]) then
      Result := Trim(GetEnv(MemoryRootVariable));
  end;
end;

{ Folders runbooks are never written into, and, beside a separate memory, the
  notes folders that memory hides. }
function RunbookFolderReserved(const Folder, Notes, Memory: String): Boolean;
var
  Root: String;
  Below: String;
  InMemory: Boolean;
begin
  InMemory := (Memory <> '') and PathIsInside(Folder, Memory);
  Root := Notes;
  if InMemory then
    Root := Memory;
  Below := Lowercase('\' + Copy(
    ResolvedFolder(Folder),
    Length(ResolvedFolder(Root)) + 1,
    Length(ResolvedFolder(Folder))
  ) + '\');
  Result := (Pos('\.git\', Below) > 0) or
    (Pos('\confluence-source\', Below) > 0) or
    (Pos('\confluence-updates\', Below) > 0);
  if (not Result) and (Memory <> '') and (not InMemory) then
    Result := PathIsInside(Folder, AddBackslash(Notes) + MemorySubfolder) or
      PathIsInside(Folder, AddBackslash(Notes) + RunbooksSubfolder);
end;

function RunbookFolderAccepted: Boolean;
var
  Folder: String;
  Notes: String;
  Memory: String;
begin
  Folder := Trim(RunbookPage.Values[0]);
  Notes := Trim(VaultPage.Values[0]);
  Memory := MemoryFolderSetupWillUse;
  { In the memory folder, only _runbooks and what lies under it is served. }
  if (Memory <> '') and PathIsInside(Folder, Memory) then
    Result := PathIsInside(Folder, AddBackslash(Memory) + RunbooksSubfolder)
  else
    Result := PathIsInside(Folder, Notes);
  if not Result then
  begin
    if Memory = '' then
      ShowFolderRefusal(FmtMessage(CustomMessage('RunbookOutsideNotes'), [Folder, Notes]))
    else
      ShowFolderRefusal(FmtMessage(CustomMessage('RunbookOutside'), [Folder, Notes, Memory]));
    Exit;
  end;
  Result := not RunbookFolderReserved(Folder, Notes, Memory);
  if not Result then
    ShowFolderRefusal(FmtMessage(CustomMessage('RunbookReserved'), [Folder]));
end;

{ One "key=value" line of the answer of datacron installer-probe. }
function ProbeValue(const Lines: TArrayOfString; const Key: String): String;
var
  Index: Integer;
begin
  Result := '';
  for Index := 0 to GetArrayLength(Lines) - 1 do
    if Pos(Key + '=', Lines[Index]) = 1 then
      Result := Trim(Copy(Lines[Index], Length(Key) + 2, Length(Lines[Index])));
end;

{ Ask the payload, before anything is installed, which folders the assistants
  use. It reads and creates nothing. Any failure, an older program included,
  leaves the wizard as it was. The run has a limit: a program held up at start-up
  by a security scan or an unreachable profile must not hold the wizard. cmd
  turns its output and its end into files, which can be polled. }
function ReadAssistantFolders(var Folder, Memory, Writable: String): Boolean;
var
  Answer: TArrayOfString;
  Probe: String;
  Unpacked: String;
  OutputFile: String;
  DoneFile: String;
  Command: String;
  Status: AnsiString;
  ResultCode: Integer;
  Waited: Integer;
begin
  Result := False;
  ProbePage.Show;
  try
    try
      ProbePage.Animate;
      { The runtime folder first: the solid stream holds it before the program.
        The names keep the application constant as written, under the temporary
        folder of setup. }
      ExtractTemporaryFiles('{app}\{#RuntimeDirName}\*');
      ProbePage.Animate;
      ExtractTemporaryFiles('{app}\datacron.exe');
      Unpacked := ExpandConstant('{tmp}\') + '{app}\';
      Probe := Unpacked + ProbeExecutable;
      OutputFile := ExpandConstant('{tmp}\folder-probe.txt');
      DoneFile := ExpandConstant('{tmp}\folder-probe.done');
      Command := QuotedArgument(Probe) + ' installer-probe > ' + QuotedArgument(OutputFile) +
        ' && (> ' + QuotedArgument(DoneFile) + ' echo ok)' +
        ' || (> ' + QuotedArgument(DoneFile) + ' echo failed)';
      if (not RenameFile(Unpacked + 'datacron.exe', Probe)) or
         (not Exec(
           ExpandConstant('{cmd}'),
           '/s /c "' + Command + '"',
           ExpandConstant('{tmp}'),
           SW_HIDE,
           ewNoWait,
           ResultCode
         )) then
        Log('Datacron folder probe could not start.')
      else
      begin
        Status := '';
        Waited := 0;
        while (Trim(String(Status)) = '') and (Waited < ProbeTimeoutMs) do
        begin
          Sleep(ProbePollMs);
          ProbePage.Animate;
          Waited := Waited + ProbePollMs;
          if FileExists(DoneFile) then
            LoadStringFromFile(DoneFile, Status);
        end;
        if Trim(String(Status)) = '' then
        begin
          Log('Datacron folder probe timed out.');
          Exec(
            ExpandConstant('{sys}\taskkill.exe'),
            '/F /T /IM ' + ProbeExecutable,
            '',
            SW_HIDE,
            ewWaitUntilTerminated,
            ResultCode
          );
        end
        else if Trim(String(Status)) <> 'ok' then
          Log('Datacron folder probe returned a failure.')
        else if LoadStringsFromFile(OutputFile, Answer) then
        begin
          Log('Datacron folder probe state: ' + ProbeValue(Answer, 'state'));
          if ProbeValue(Answer, 'state') = 'agreed' then
          begin
            Folder := ProbeValue(Answer, 'vault');
            Memory := ProbeValue(Answer, 'memory');
            Writable := ProbeValue(Answer, 'write');
            Result := Folder <> '';
          end;
        end;
      end;
    except
      Log('Datacron folder probe failed: ' + GetExceptionMessage);
    end;
  finally
    ProbePage.Hide;
  end;
end;

{ The memory folder as its box and page take it: none when it is the notes folder.
  A runbooks folder remembered for the previous folders may lie outside these. }
procedure UseAssistantMemory(const Folder, Memory: String);
var
  Runbook: String;
begin
  MemoryCheckBox.Checked := (Memory <> '') and (not SameFolder(Memory, Folder));
  if MemoryCheckBox.Checked then
    MemoryPage.Values[0] := Memory
  else
    MemoryPage.Values[0] := '';
  AssistantMemoryShown := MemoryCheckBox.Checked;
  Runbook := WantedRunbookVaultPath;
  if Runbook <> '' then
    if not PathIsInside(Runbook, VaultPage.Values[0]) then
      if not PathIsInside(Runbook, WantedMemoryVaultPath) then
        RunbookCheckBox.Checked := False;
end;

procedure UseAssistantFolders(const Folder, Memory, Writable: String);
var
  StillWaiting: Boolean;
begin
  { Read before the box is set below: an unticked box withdrew the request. }
  StillWaiting := WriteRequestPending and WritePage.Values[0];
  AssistantVaultPath := Folder;
  AssistantFoldersAdopted := True;
  VaultPage.Values[0] := Folder;
  UseAssistantMemory(Folder, Memory);
  { The box shows what the assistants can do there today, so leaving it alone
    changes nothing for them. A request still waiting stays ticked: these may be
    the first assistants it can be given to. }
  InitialWriteEnabled := Writable = 'yes';
  WritePage.Values[0] := InitialWriteEnabled;
  if StillWaiting then
    WritePage.Values[0] := True;
end;

{ The assistants use the folder shown: an untouched write box shows what they can
  do there, whatever this installer recorded. A mixed answer changes nothing. }
procedure ShowAssistantWrite(const Writable: String);
begin
  if (Writable <> 'yes') and (Writable <> 'no') then
    Exit;
  if WritePage.Values[0] <> InitialWriteEnabled then
    Exit;
  InitialWriteEnabled := Writable = 'yes';
  WritePage.Values[0] := InitialWriteEnabled;
end;

{ Same notes folder, another memory folder: an update would send the assistants
  back to the recorded memory. A box or a folder already changed by hand, or
  given on the command line, is the answer and stays. False keeps the page. }
function AssistantMemoryAccepted(const Folder, Memory: String): Boolean;
var
  Theirs: String;
  Shown: String;
begin
  Result := True;
  Shown := Trim(PreviousMemoryVaultPath);
  if (CommandLineValue('MEMORYVAULT') <> '') or
     (MemoryCheckBox.Checked <> (Shown <> '')) or
     (Trim(MemoryPage.Values[0]) <> Shown) then
    Exit;
  Theirs := Memory;
  if SameFolder(Theirs, Folder) then
    Theirs := '';
  if SameFolder(Theirs, Shown) then
    Exit;
  { Nothing recorded: setup keeps their memory folder anyway, so show it. Its
    page comes next. }
  if Shown = '' then
  begin
    UseAssistantMemory(Folder, Theirs);
    Exit;
  end;
  if Theirs = '' then
    Theirs := Folder;
  if SuppressibleMsgBox(
    FmtMessage(CustomMessage('ProbeMemoryQuestion'), [Theirs, Shown]),
    mbConfirmation,
    MB_YESNO,
    IDYES
  ) <> IDYES then
    Exit;
  UseAssistantMemory(Folder, Theirs);
  Result := False;
end;

{ An update offers the folder this installer last recorded. The Companion and
  "datacron setup" may have moved the assistants since: ask before moving them
  back. Once, and only while the recorded folder is still the one shown. }
function AssistantFoldersAccepted: Boolean;
var
  Shown: String;
  Folder: String;
  Memory: String;
  Writable: String;
begin
  Result := True;
  Shown := Trim(VaultPage.Values[0]);
  if AssistantsProbed or (CommandLineValue('VAULT') <> '') or
     (Trim(PreviousVaultPath) = '') then
    Exit;
  if not SameFolder(Shown, PreviousVaultPath) then
    Exit;
  AssistantsProbed := True;
  if not ReadAssistantFolders(Folder, Memory, Writable) then
    Exit;
  { Kept whatever is answered below: it is the folder they use until setup runs. }
  AssistantVaultPath := Folder;
  AssistantWrite := Writable;
  if SameFolder(Folder, Shown) then
  begin
    ShowAssistantWrite(Writable);
    Result := AssistantMemoryAccepted(Folder, Memory);
    Exit;
  end;
  if SuppressibleMsgBox(
    FmtMessage(CustomMessage('ProbeQuestion'), [Folder, Shown]),
    mbConfirmation,
    MB_YESNO,
    IDYES
  ) <> IDYES then
    Exit;
  UseAssistantFolders(Folder, Memory, Writable);
  { Stay on the page, so the folder that will be used is seen. }
  Result := False;
end;

{ The read-only mode this installer itself applied, on a machine whose system
  policy does not impose it: setup refuses to lift a policy's read-only. }
function ReadOnlyAppliedByProfile: Boolean;
var
  Recorded: String;
begin
  Result := False;
  if not RegQueryStringValue(HKCU, InstallerStateKey, InstallerPresetValue, Recorded) then
    Exit;
  if Recorded <> PresetNameEnterpriseReadOnly then
    Exit;
  Result := (GetEnv(PolicyFileVariable) = '') and
    (not FileExists(ExpandConstant(SystemPolicyFile)));
end;

{ A No unticks the box: nothing is asked of setup, nothing is recorded, and the
  last page says why writing stays off. Ticking it again asks again. }
procedure AskToLiftReadOnly;
begin
  ReadOnlyRemovalAccepted := False;
  if not WritePage.Values[0] then
    Exit;
  ReadOnlyRemovalDeclined := False;
  if WritePage.Values[0] and (not InitialWriteEnabled) then
    if ReadOnlyAppliedByProfile then
    begin
      ReadOnlyRemovalAccepted := SuppressibleMsgBox(
        CustomMessage('ReadOnlyQuestion'),
        mbConfirmation,
        MB_YESNO or MB_DEFBUTTON2,
        IDNO
      ) = IDYES;
      if not ReadOnlyRemovalAccepted then
      begin
        ReadOnlyRemovalDeclined := True;
        WritePage.Values[0] := False;
        WritePage.Values[1] := False;
      end;
    end;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  { The runbooks page comes before the preset page: a folder chosen there is
    discarded when Enterprise Read-Only is picked afterwards. }
  if (not WizardSilent) and (CurPageID = PresetPage.ID) and
     (PresetPage.SelectedValueIndex = 1) and
     (WantedRunbookVaultPath <> '') then
  begin
    Result := SuppressibleMsgBox(
      CustomMessage('PresetReadOnlyRunbookDrop'),
      mbConfirmation,
      MB_YESNO,
      IDYES
    ) = IDYES;
    Exit;
  end;
  if WizardSilent then
    Exit;
  if CurPageID = WritePage.ID then
    AskToLiftReadOnly;
  { The runbooks page is skipped while Enterprise Read-Only is selected: a folder
    kept from that time has not been judged against the folders chosen since. }
  if (CurPageID = PresetPage.ID) and (WantedRunbookVaultPath <> '') then
    Result := RunbookFolderAccepted;
  if CurPageID = VaultPage.ID then
  begin
    Result := NotesFolderAccepted;
    if Result then
      Result := AssistantFoldersAccepted;
  end
  else if CurPageID = MemoryPage.ID then
    Result := MemoryFolderAccepted
  else if CurPageID = RunbookPage.ID then
    Result := RunbookFolderAccepted;
end;

procedure UpdateRunbookFieldState;
var
  RunbookEnabled: Boolean;
begin
  { Runbooks are meaningless for Enterprise Read-Only: disable their box. }
  RunbookEnabled := PresetPage.SelectedValueIndex <> 1;
  RunbookCheckBox.Enabled := RunbookEnabled;
end;

{ Only what is true for the folder chosen and the box shown: the page is read
  again each time it opens, and its list moves with the height of the text. }
procedure ShowWritePageText;
var
  Intro: String;
  Body: String;
  Gap: String;
begin
  Gap := #13#10 + #13#10;
  Intro := CustomMessage('WriteIntro');
  { Only that a policy is there: what it holds is for setup to read. }
  if (GetEnv(PolicyFileVariable) <> '') or
     FileExists(ExpandConstant(SystemPolicyFile)) then
    Intro := Intro + ' ' + CustomMessage('WritePolicyMayRefuse');
  if (Trim(PreviousVaultPath) = '') or WriteRequestPending then
  begin
    Body := CustomMessage('FirstInstallNoMemory') + Gap + Intro;
    if WriteRequestPending and WritePage.Values[0] then
      Body := CustomMessage('WriteStillWaiting') + Gap + Body;
  end
  else if NotesFolderChanged then
  begin
    { A box already ticked must not be asked to be ticked. }
    if WritePage.Values[0] then
      Body := Intro + Gap + CustomMessage('WriteFolderKeepTicked')
    else
      Body := Intro + Gap + CustomMessage('WriteFolderChanging');
    if AssistantWrite = 'mixed' then
      Body := Body + ' ' + CustomMessage('WritePermissionsDiffer');
  end
  else if AssistantWrite = 'mixed' then
    Body := Intro + Gap + CustomMessage('WritePermissionsDiffer') + ' ' +
      CustomMessage('WritePermissionsKept')
  else
    Body := Intro + Gap + CustomMessage('WriteBoxCurrent');
  WritePage.SubCaptionLabel.Caption := Body;
  WizardForm.IncTopDecHeight(
    WritePage.CheckListBox, WizardForm.AdjustLabelHeight(WritePage.SubCaptionLabel)
  );
end;

{ The text of a success comes from [Messages], laid out by Inno. A last page that
  cannot say "ready" is laid out again, so that it never covers the boxes below. }
procedure ShowFinishedText;
var
  Name: String;
begin
  if ProgramRejected then
    Name := 'FinishedProgramRejected'
  else if SetupFailed then
    Name := 'FinishedFailed'
  else if NoAssistantFound then
    Name := 'FinishedNoAssistant'
  else if ProtocolFailed then
    Name := 'FinishedNoInstructions'
  else
    Exit;
  Log('Datacron last page: ' + Name);
  WizardForm.FinishedLabel.Caption := CustomMessage(Name);
  WizardForm.IncTopDecHeight(
    WizardForm.RunList, WizardForm.AdjustLabelHeight(WizardForm.FinishedLabel)
  );
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  Log('Datacron wizard page: ' + IntToStr(CurPageID));
  if CurPageID = wpFinished then
    ShowFinishedText;
  if CurPageID = WritePage.ID then
    ShowWritePageText;
  if CurPageID = VaultPage.ID then
    UpdateRunbookFieldState;
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  if WizardSilent then
    Result := (PageID = VaultPage.ID) or (PageID = MemoryPage.ID)
      or (PageID = RunbookPage.ID) or (PageID = ReinstallPage.ID)
      or (PageID = PresetPage.ID) or (PageID = WritePage.ID)
  else if PageID = MemoryPage.ID then
    Result := not MemoryCheckBox.Checked
  else if PageID = RunbookPage.ID then
    Result := (not RunbookCheckBox.Checked) or (PresetPage.SelectedValueIndex = 1)
  else if PageID = ReinstallPage.ID then
  begin
    { Read here, after every folder page, from the folder setup will use. }
    RefreshExistingConfig;
    Result := not ExistingConfigDetected;
  end
  else if PageID = WritePage.ID then
    Result := PresetPage.SelectedValueIndex <> 0
  else
    Result := False;
end;

procedure ShowSetupError(const MessageText, Consequence: String);
var
  LogPath: String;
  DetailText: String;
begin
  SetupFailed := True;
  Log('Datacron setup failed: ' + MessageText);
  Log('Setup will return a failure exit code.');
  DetailText := MessageText + #13#10#13#10 + Consequence;
  LogPath := ExpandConstant('{log}');
  if LogPath <> '' then
    DetailText := DetailText + #13#10#13#10 + FmtMessage(CustomMessage('SetupLogLocation'), [LogPath]);
  SuppressibleMsgBox(
    DetailText,
    mbError,
    MB_OK,
    IDOK
  );
end;

procedure MarkSetupWarning(const MessageText: String);
begin
  { A step that failed without leaving the product unconfigured. It is reported
    on its own, because the SetupFailed suffix tells the operator the install did
    not work and exit 20 tells their deployment tool the same, when in fact
    everything the install had to do was done. }
  UnregisterWarning := True;
  Log('Datacron post-install warning: ' + MessageText);
  SuppressibleMsgBox(MessageText, mbInformation, MB_OK, IDOK);
end;

{ Setup itself succeeded, so the Companion stays offered. The exit code stays the
  failure one that deployment tools know. }
procedure MarkProtocolFailure(const MessageText: String);
begin
  ProtocolFailed := True;
  Log('Setup will return a failure exit code.');
  MarkSetupWarning(MessageText);
end;

procedure MarkSetupFailure(const MessageText: String);
begin
  ShowSetupError(MessageText, CustomMessage('SetupFailed'));
end;

procedure MarkSetupRefusal(const MessageText: String);
begin
  { PrepareToInstall refuses before any file is copied: saying that Datacron was
    installed would send the operator looking for an install that is not there. }
  ShowSetupError(MessageText, CustomMessage('SetupRefused'));
end;

procedure CaptureSetupLine(const S: String; const Error, FirstLine: Boolean);
begin
  Log('datacron: ' + S);
  if Trim(S) = '' then
    Exit;
  if Pos(SetupMarkerPrefix, S) = 1 then
  begin
    SetupMarkers.Add(Trim(S));
    Exit;
  end;
  if Pos(MarkerOption, S) > 0 then
    MarkerOptionRefused := True;
  SetupOutputTail.Add(Copy(S, 1, SetupOutputLineChars));
  if SetupOutputTail.Count > SetupOutputTailLines then
    SetupOutputTail.Delete(0);
end;

{ Runs datacron hidden. Everything it prints goes to the installer log, which
  otherwise named no reason, and the last lines are kept for the failure box. }
function RunDatacronCaptured(
  const ExecutablePath, Parameters: String;
  var ResultCode: Integer
): Boolean;
begin
  SetupOutputTail.Clear;
  SetupMarkers.Clear;
  MarkerOptionRefused := False;
  try
    Result := ExecAndLogOutput(
      ExecutablePath,
      Parameters,
      ExpandConstant('{app}'),
      SW_HIDE,
      ewWaitUntilTerminated,
      ResultCode,
      @CaptureSetupLine
    );
  except
    { Raised when the output cannot be redirected: report it as a start failure. }
    Log(GetExceptionMessage);
    Result := False;
  end;
end;

procedure LogDatacronLine(const S: String; const Error, FirstLine: Boolean);
begin
  Log('datacron: ' + S);
end;

{ Runs datacron hidden for a command whose output only goes to the log. A plain
  Exec hands it a hidden console: a program reading it would wait for ever. Here
  its input is empty. It keeps no list, so the uninstaller can call it. }
function RunDatacronLogged(
  const ExecutablePath, Parameters: String;
  var ResultCode: Integer
): Boolean;
begin
  try
    Result := ExecAndLogOutput(
      ExecutablePath,
      Parameters,
      ExpandConstant('{app}'),
      SW_HIDE,
      ewWaitUntilTerminated,
      ResultCode,
      @LogDatacronLine
    );
  except
    Log(GetExceptionMessage);
    Result := False;
  end;
end;

{ Ask for the markers, and run exactly as before with a datacron without them. }
function RunSetupCommand(
  const ExecutablePath, Parameters: String;
  var ResultCode: Integer
): Boolean;
begin
  Result := RunDatacronCaptured(
    ExecutablePath, Parameters + ' ' + MarkerOption, ResultCode
  );
  if Result and (ResultCode = UsageExitCode) and MarkerOptionRefused then
  begin
    Log('This datacron does not know ' + MarkerOption + '; running setup without it.');
    Result := RunDatacronCaptured(ExecutablePath, Parameters, ResultCode);
  end;
end;

function WithOutputTail(const MessageText: String): String;
begin
  Result := MessageText;
  if SetupOutputTail.Count > 0 then
    Result := Result + #13#10#13#10 + CustomMessage('SetupOutputTail') + #13#10 +
      Trim(SetupOutputTail.Text);
end;

function CompanionCanBeOpened: Boolean;
begin
  Result := not SetupFailed;
end;

function ReadyWriteLine: String;
var
  Preset: String;
  Choice: Integer;
begin
  Preset := SelectedPreset;
  Choice := WriteChoice;
  if MachineWideWriteRequested then
    Choice := WriteChoiceEnable;
  if Preset = PresetNameEnterpriseReadOnly then
    Result := CustomMessage('ReadyWriteNo')
  else if Preset = PresetNameTeamRunbook then
    Result := CustomMessage('ReadyWriteYes')
  else if Choice = WriteChoiceDisable then
    Result := CustomMessage('ReadyWriteNo')
  else if Choice = WriteChoiceEnable then
  begin
    if NotesFolderChanged then
      Result := CustomMessage('ReadyWriteNewFolder')
    else
      Result := CustomMessage('ReadyWriteYes');
  end
  else if ReadOnlyRemovalDeclined then
    Result := CustomMessage('ReadyWriteReadOnly')
  else if (Trim(PreviousVaultPath) = '') or NotesFolderChanged then
    { setup keeps only what an assistant already holds for this folder. }
    Result := CustomMessage('ReadyWriteNotAllowedYet')
  else
    Result := CustomMessage('ReadyWriteUnchanged');
end;

function ReadyFolder(const Title, Path, Space, NewLine: String): String;
begin
  Result := '';
  if Path <> '' then
    Result := Title + NewLine + Space + Path + NewLine;
end;

{ The memory folder setup will use, which the memory box alone does not say: the
  user variable may name one. }
function ReadyMemoryFolder(const Selected: String): String;
begin
  Result := Selected;
  if (Result = '') and (not WizardSilent) then
  begin
    Result := MemoryFolderSetupWillUse;
    if SameFolder(Result, SelectedVaultPath) then
      Result := '';
  end;
end;

{ The last page before anything changes. It runs in silent mode too, where the
  paths are not prepared yet: only the Selected... answers are read here. }
function UpdateReadyMemo(
  Space, NewLine, MemoUserInfoInfo, MemoDirInfo, MemoTypeInfo,
  MemoComponentsInfo, MemoGroupInfo, MemoTasksInfo: String
): String;
begin
  Result :=
    ReadyFolder(CustomMessage('ReadyNotes'), SelectedVaultPath, Space, NewLine) +
    ReadyFolder(
      CustomMessage('ReadyMemory'), ReadyMemoryFolder(SelectedMemoryVaultPath), Space, NewLine
    ) +
    ReadyFolder(CustomMessage('ReadyRunbooks'), SelectedRunbookVaultPath, Space, NewLine) +
    NewLine + ReadyWriteLine + NewLine;
  if SelectedPreset = PresetNameEnterpriseReadOnly then
    Result := Result + CustomMessage('PresetEnterpriseReadOnly') + NewLine
  else if SelectedPreset = PresetNameTeamRunbook then
    Result := Result + CustomMessage('PresetTeamRunbook') + NewLine;
  if ResetConfigurationRequested then
    Result := Result + NewLine + CustomMessage('ReadyReset') + NewLine;
  if MemoDirInfo <> '' then
    Result := Result + NewLine + MemoDirInfo + NewLine;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if WizardSilent and CommandLineSwitchPresent('ENABLEWRITE') and
     CommandLineSwitchPresent('DISABLEWRITE') then
  begin
    MarkSetupRefusal(CustomMessage('WriteSwitchConflict'));
    Result := CustomMessage('WriteSwitchConflict');
    Exit;
  end;
  if WizardSilent and CommandLineSwitchPresent('SINGLEVAULT') and
     (CommandLineValue('MEMORYVAULT') <> '') then
  begin
    MarkSetupRefusal(CustomMessage('SingleVaultConflict'));
    Result := CustomMessage('SingleVaultConflict');
    Exit;
  end;
  SelectedPresetValue := SelectedPreset;
  if (CommandLineValue('PRESET') <> '') and
     (NormalizePreset(CommandLineValue('PRESET')) = '') then
  begin
    MarkSetupRefusal(CustomMessage('PresetInvalidSilent'));
    Result := CustomMessage('PresetInvalidSilent');
    Exit;
  end;
  if WizardSilent and
     (SelectedPresetValue = PresetNameEnterpriseReadOnly) and
     (CommandLineSwitchPresent('ENABLEWRITE') or
      CommandLineSwitchPresent('MACHINEWIDEWRITE')) then
  begin
    MarkSetupRefusal(CustomMessage('PresetWriteConflict'));
    Result := CustomMessage('PresetWriteConflict');
    Exit;
  end;
  { Only a preset given on the command line conflicts: an interactive choice of
    Enterprise Read-Only is confirmed on the preset page instead. }
  if (SelectedPresetValue = PresetNameEnterpriseReadOnly) and
     (NormalizePreset(CommandLineValue('PRESET')) = PresetNameEnterpriseReadOnly) and
     (CommandLineValue('RUNBOOKVAULT') <> '') then
  begin
    MarkSetupRefusal(CustomMessage('PresetReadOnlyRunbookConflict'));
    Result := CustomMessage('PresetReadOnlyRunbookConflict');
    Exit;
  end;
  if WizardSilent and
     (SelectedPresetValue = PresetNameTeamRunbook) and
     CommandLineSwitchPresent('DISABLEWRITE') then
  begin
    MarkSetupRefusal(CustomMessage('PresetRunbookWriteConflict'));
    Result := CustomMessage('PresetRunbookWriteConflict');
    Exit;
  end;
  { Normalize once, here, so every later use agrees: a path ending in a backslash
    would otherwise escape the closing quote of every Exec() and every shortcut
    command line built from it. A path carrying its own double quote cannot be
    quoted safely at all and is refused. }
  VaultPath := NormalizePathEntry(SelectedVaultPath);
  MemoryVaultPath := NormalizePathEntry(SelectedMemoryVaultPath);
  RunbookVaultPath := NormalizePathEntry(SelectedRunbookVaultPath);
  PathsPrepared := True;
  if (Pos('"', VaultPath) > 0) or (Pos('"', MemoryVaultPath) > 0) or
     (Pos('"', RunbookVaultPath) > 0) then
  begin
    Result := CustomMessage('VaultQuoteRejected');
    Exit;
  end;
  if VaultPath = '' then
  begin
    if WizardSilent then
      MarkSetupRefusal(CustomMessage('VaultRequiredSilent'));
    Result := CustomMessage('VaultRequiredSilent');
    Exit;
  end;

  if not DirExists(VaultPath) and not ForceDirectories(VaultPath) then
  begin
    Result := CustomMessage('DirectoryFailed') + #13#10 + VaultPath;
    Exit;
  end;
  if (MemoryVaultPath <> '') and (not DirExists(MemoryVaultPath)) and
     (not ForceDirectories(MemoryVaultPath)) then
    Result := CustomMessage('DirectoryFailed') + #13#10 + MemoryVaultPath;
end;

function UserPathContains(const UserPath, Entry: String): Boolean;
var
  Remaining: String;
  Part: String;
  SeparatorPosition: Integer;
begin
  Result := False;
  Remaining := UserPath;
  while True do
  begin
    SeparatorPosition := Pos(';', Remaining);
    if SeparatorPosition = 0 then
    begin
      Part := Remaining;
      Remaining := '';
    end
    else
    begin
      Part := Copy(Remaining, 1, SeparatorPosition - 1);
      Delete(Remaining, 1, SeparatorPosition);
    end;
    if CompareText(NormalizePathEntry(Part), NormalizePathEntry(Entry)) = 0 then
    begin
      Result := True;
      Exit;
    end;
    if SeparatorPosition = 0 then
      Exit;
  end;
end;

function AddAppToUserPath: Boolean;
var
  CurrentPath: String;
  AppPath: String;
  NewPath: String;
begin
  AppPath := ExpandConstant('{app}');
  if not RegQueryStringValue(HKCU, 'Environment', 'Path', CurrentPath) then
    CurrentPath := '';
  if UserPathContains(CurrentPath, AppPath) then
  begin
    Result := True;
    Exit;
  end;
  if CurrentPath = '' then
    NewPath := AppPath
  else if CurrentPath[Length(CurrentPath)] = ';' then
    NewPath := CurrentPath + AppPath
  else
    NewPath := CurrentPath + ';' + AppPath;
  Result := RegWriteExpandStringValue(HKCU, 'Environment', 'Path', NewPath);
  if Result then
  begin
    { Record that this install is the one that added the entry. Uninstall used to
      remove the directory whenever it appeared in the user PATH, including when
      the user had put it there themselves, or when a second install had added
      it: removing one product took a line out of someone else's environment. }
    RegWriteStringValue(HKCU, InstallerStateKey, 'PathEntryAdded', AppPath);
    Log('Added Datacron application directory to the user PATH.');
  end;
end;

function PathWithoutEntry(
  const UserPath, Entry: String;
  var Removed: Boolean
): String;
var
  Remaining: String;
  Part: String;
  SeparatorPosition: Integer;
  Finished: Boolean;
  WrotePart: Boolean;
begin
  Result := '';
  Removed := False;
  Remaining := UserPath;
  Finished := False;
  WrotePart := False;
  while not Finished do
  begin
    SeparatorPosition := Pos(';', Remaining);
    if SeparatorPosition = 0 then
    begin
      Part := Remaining;
      Remaining := '';
      Finished := True;
    end
    else
    begin
      Part := Copy(Remaining, 1, SeparatorPosition - 1);
      Delete(Remaining, 1, SeparatorPosition);
    end;

    if CompareText(NormalizePathEntry(Part), NormalizePathEntry(Entry)) = 0 then
      Removed := True
    else
    begin
      if WrotePart then
        Result := Result + ';';
      Result := Result + Part;
      WrotePart := True;
    end;
  end;
end;

procedure RemoveAppFromUserPath;
var
  CurrentPath: String;
  NewPath: String;
  AddedPath: String;
  Removed: Boolean;
begin
  { Only remove what this installer added. Without the receipt, uninstalling
    deleted a PATH entry the user had written by hand. }
  if not RegQueryStringValue(HKCU, InstallerStateKey, 'PathEntryAdded', AddedPath) then
  begin
    Log('Leaving the user PATH alone: this installer did not add the entry.');
    Exit;
  end;
  if CompareText(
    NormalizePathEntry(AddedPath), NormalizePathEntry(ExpandConstant('{app}'))
  ) <> 0 then
  begin
    Log('Leaving the user PATH alone: the recorded entry is a different directory.');
    Exit;
  end;
  if not RegQueryStringValue(HKCU, 'Environment', 'Path', CurrentPath) then
    Exit;
  NewPath := PathWithoutEntry(CurrentPath, ExpandConstant('{app}'), Removed);
  if not Removed then
    Exit;
  if NewPath = '' then
    RegDeleteValue(HKCU, 'Environment', 'Path')
  else
    RegWriteExpandStringValue(HKCU, 'Environment', 'Path', NewPath);
  RegDeleteValue(HKCU, InstallerStateKey, 'PathEntryAdded');
  Log('Removed Datacron application directory from the user PATH.');
end;

procedure RecordWriteEnvReceipt(const HadWriteEnv: Boolean);
var
  WrittenValue: String;
begin
  { /MACHINEWIDEWRITE has setup create DATACRON_WRITE_PATHS in the user
    environment, and uninstall left it behind, still granting write access to
    any client started later. The receipt names what this install created, so
    uninstall removes that value and nothing the user set themselves. }
  if HadWriteEnv then
    Exit;
  if RegQueryStringValue(HKCU, UserEnvironmentKey, WriteEnvName, WrittenValue) then
  begin
    RegWriteStringValue(HKCU, InstallerStateKey, InstallerWriteEnvValue, WrittenValue);
    Log('Recorded the user write allowlist created by this installation.');
  end;
end;

procedure RemoveWriteEnvAdded;
var
  AddedValue: String;
  CurrentValue: String;
begin
  if not RegQueryStringValue(HKCU, InstallerStateKey, InstallerWriteEnvValue, AddedValue) then
  begin
    Log('Leaving the user write allowlist alone: this installer did not create it.');
    Exit;
  end;
  if not RegQueryStringValue(HKCU, UserEnvironmentKey, WriteEnvName, CurrentValue) then
    Exit;
  if CurrentValue <> AddedValue then
  begin
    Log('Leaving the user write allowlist alone: it changed after this installer created it.');
    Exit;
  end;
  RegDeleteValue(HKCU, UserEnvironmentKey, WriteEnvName);
  RegDeleteValue(HKCU, InstallerStateKey, InstallerWriteEnvValue);
  Log('Removed the user write allowlist created by this installation.');
end;

{ The folders the next run of this installer starts from. }
function RecordVaultFolders: Boolean;
begin
  Result := RegWriteStringValue(
    HKCU,
    InstallerStateKey,
    InstallerVaultValue,
    VaultPath
  );
  if not Result then
    Exit;
  if MemoryVaultPath <> '' then
    RegWriteStringValue(
      HKCU,
      InstallerStateKey,
      InstallerMemoryVaultValue,
      MemoryVaultPath
    )
  else
    RegDeleteValue(HKCU, InstallerStateKey, InstallerMemoryVaultValue);
  if RunbookVaultPath <> '' then
    RegWriteStringValue(
      HKCU,
      InstallerStateKey,
      InstallerRunbookVaultValue,
      RunbookVaultPath
    )
  else
    RegDeleteValue(HKCU, InstallerStateKey, InstallerRunbookVaultValue);
end;

{ Delete the user write allowlist only while it still holds exactly what this
  installer recorded creating, and hand the value back so it can be restored. }
function TakeBackCreatedWriteEnv(var Value: String): Boolean;
var
  AddedValue: String;
begin
  Result := False;
  if not RegQueryStringValue(HKCU, InstallerStateKey, InstallerWriteEnvValue, AddedValue) then
    Exit;
  if not RegQueryStringValue(HKCU, UserEnvironmentKey, WriteEnvName, Value) then
    Exit;
  if Value <> AddedValue then
    Exit;
  Result := RegDeleteValue(HKCU, UserEnvironmentKey, WriteEnvName);
end;

procedure RestoreWriteEnv(const Value: String);
begin
  if Pos('%', Value) > 0 then
    RegWriteExpandStringValue(HKCU, UserEnvironmentKey, WriteEnvName, Value)
  else
    RegWriteStringValue(HKCU, UserEnvironmentKey, WriteEnvName, Value);
  Log('Restored the user write allowlist: setup wrote nothing.');
end;

{ The recorded runbooks folder would still apply to the folders chosen, and its
  box was unticked: setup keeps what an entry holds, so the default folder has to
  be named. A system policy may refuse that folder, so it keeps the entry. }
function RunbooksFolderDropped: Boolean;
begin
  Result := (not WizardSilent) and
    (SelectedPresetValue <> PresetNameEnterpriseReadOnly) and
    (not RunbookCheckBox.Checked) and
    (GetEnv(PolicyFileVariable) = '') and
    (not FileExists(ExpandConstant(SystemPolicyFile))) and
    (PathIsInside(PreviousRunbookVaultPath, VaultPath) or
     PathIsInside(PreviousRunbookVaultPath, MemoryVaultPath));
end;

function DefaultRunbookVaultPath: String;
var
  Memory: String;
begin
  { Beside the memory setup will use, or setup refuses it as masked. }
  Memory := MemoryVaultPath;
  if Memory = '' then
    Memory := MemoryFolderSetupWillUse;
  if Memory <> '' then
    Result := AddBackslash(Memory) + RunbooksSubfolder
  else
    Result := AddBackslash(VaultPath) + RunbooksSubfolder;
end;

{ The permissions box is what the assistants now have in the folder used: they
  were seen there, or the folder is new to them. Folders kept from the assistants
  count whatever the probe said about writing: for a mixed answer the box opens
  unticked, and an older "1" must not stay recorded against them. }
function WriteBoxIsTheAnswer: Boolean;
begin
  Result := (not WizardSilent) and (SelectedPresetValue = '') and
    (NotesFolderChanged or AssistantFoldersAdopted or
     ((AssistantVaultPath <> '') and
      ((AssistantWrite = 'yes') or (AssistantWrite = 'no'))));
end;

{ Hidden runs can last minutes: say what is happening. The window stays
  responsive while they run. }
procedure ShowProgress(const MessageName: String);
begin
  if WizardSilent then
    Exit;
  WizardForm.StatusLabel.Caption := CustomMessage(MessageName);
  WizardForm.ProgressGauge.Style := npbstMarquee;
end;

procedure HideProgress;
begin
  if not WizardSilent then
    WizardForm.ProgressGauge.Style := npbstNormal;
end;

procedure RunDatacronSetup;
var
  MemoryHidden: Boolean;
  ExecutablePath: String;
  Parameters: String;
  ResetConfiguration: Boolean;
  Choice: Integer;
  MachineWide: Boolean;
  HadWriteEnv: Boolean;
  ResultCode: Integer;
  SetupCode: Integer;
  Updating: Boolean;
  FolderChanged: Boolean;
  Started: Boolean;
  EntriesWritten: Boolean;
  ReadOnlyKept: Boolean;
  LiftReadOnly: Boolean;
  StaleWriteEnvRemoved: Boolean;
  StaleWriteEnv: String;
begin
  if not AddAppToUserPath then
  begin
    MarkSetupFailure(CustomMessage('PathFailed'));
    Exit;
  end;

  ExecutablePath := ExpandConstant('{app}\datacron.exe');
  Updating := Trim(PreviousVaultPath) <> '';
  FolderChanged := Updating and (not SameFolder(PreviousVaultPath, VaultPath));
  { A first install records the folders before setup, so that uninstall knows
    the vault whatever happens next. An update records them only once setup has
    written them into an assistant: until then the previous ones stay true. }
  if not Updating then
    if not RecordVaultFolders then
    begin
      MarkSetupFailure(CustomMessage('RegistryFailed'));
      Exit;
    end;

  ResetConfiguration := ResetConfigurationRequested;
  { User scope only: project scope writes five client configs and their backups
    into the vault root, which the installer promises never to touch. Uninstall
    still unregisters both scopes, so files left by an earlier release go too. }
  Parameters :=
    'setup --yes --client all --scope user --vault ' + QuotedArgument(VaultPath);
  if MemoryVaultPath <> '' then
    Parameters := Parameters + ' --memory-vault ' + QuotedArgument(MemoryVaultPath)
  else if SingleVaultRequested then
    Parameters := Parameters + ' --single-vault';
  if RunbookVaultPath <> '' then
    Parameters := Parameters + ' --runbook-vault ' + QuotedArgument(RunbookVaultPath)
  else if RunbooksFolderDropped then
    Parameters := Parameters + ' --runbook-vault ' + QuotedArgument(DefaultRunbookVaultPath);
  if ResetConfiguration then
    Parameters := Parameters + ' --reset';
  if not ShouldIndexNow then
    Parameters := Parameters + ' --no-index';
  if SelectedPresetValue <> '' then
    Parameters := Parameters + ' --preset ' + SelectedPresetValue;
  Choice := WriteChoice;
  MachineWide := MachineWideWriteRequested;
  if SelectedPresetValue = PresetNameEnterpriseReadOnly then
  begin
    Choice := WriteChoiceKeep;
    MachineWide := False;
  end
  else if SelectedPresetValue = PresetNameTeamRunbook then
    Choice := WriteChoiceKeep;
  { setup accepts --machine-wide-write only together with --enable-write. }
  if MachineWide then
    Choice := WriteChoiceEnable;
  if Choice = WriteChoiceEnable then
    Parameters := Parameters + ' --enable-write'
  else if Choice = WriteChoiceDisable then
    Parameters := Parameters + ' --no-write';
  if MachineWide then
    Parameters := Parameters + ' --machine-wide-write';
  { Only on the answer given on the permissions page, and never for a preset. }
  LiftReadOnly := ReadOnlyRemovalAccepted and (SelectedPresetValue = '') and
    (Choice = WriteChoiceEnable);
  if LiftReadOnly then
    Parameters := Parameters + ' --no-read-only';
  { setup keeps a user write allowlist it finds, which after a change of folder
    names the previous one. Take back the one this installer created, first. }
  StaleWriteEnvRemoved := False;
  if FolderChanged then
    StaleWriteEnvRemoved := TakeBackCreatedWriteEnv(StaleWriteEnv);
  HadWriteEnv := RegValueExists(HKCU, UserEnvironmentKey, WriteEnvName);

  if ShouldIndexNow then
    ShowProgress('ProgressNotes')
  else
    ShowProgress('ProgressConnect');
  Started := RunSetupCommand(ExecutablePath, Parameters, ResultCode);
  SetupCode := ResultCode;
  { Read now: the next captured run clears the markers. }
  NoAssistantFound := SetupMarkers.IndexOf(MarkerNoClients) >= 0;
  MemoryHidden := SetupMarkers.IndexOf(MarkerMemoryHidden) >= 0;
  ReadOnlyKept := SetupMarkers.IndexOf(MarkerReadOnlyKept) >= 0;
  EntriesWritten := Started and
    ((SetupCode = 0) or (SetupMarkers.IndexOf(MarkerEntriesWritten) >= 0));

  if StaleWriteEnvRemoved then
  begin
    if EntriesWritten then
    begin
      RegDeleteValue(HKCU, InstallerStateKey, InstallerWriteEnvValue);
      Log('Removed the user write allowlist of the previous notes folder.');
      if (not MachineWide) and (not WizardSilent) then
        SuppressibleMsgBox(
          CustomMessage('WriteEnvRemoved'), mbInformation, MB_OK, IDOK
        );
    end
    else
      RestoreWriteEnv(StaleWriteEnv);
  end;

  if Updating and EntriesWritten then
  begin
    if not RecordVaultFolders then
      MarkSetupFailure(CustomMessage('RegistryFailed'));
    if FolderChanged then
    begin
      { setup has already replaced the user entries. Only the files an earlier
        release wrote inside the previous folder are left, and 'both' would now
        remove the new entries. }
      ShowProgress('ProgressConnect');
      Parameters :=
        'unregister --yes --client all --scope project --vault ' +
        QuotedArgument(NormalizePathEntry(PreviousVaultPath));
      if not RunDatacronLogged(ExecutablePath, Parameters, ResultCode) then
        { The entries of the assistants are already the new ones: only old files. }
        MarkSetupWarning(FmtMessage(
          CustomMessage('OldFilesNotRemoved'), [NormalizePathEntry(PreviousVaultPath)]
        ))
      else if ResultCode <> 0 then
      begin
        Log(
          'Datacron old-vault unregistration returned exit code ' +
          IntToStr(ResultCode) + '.'
        );
        MarkSetupWarning(FmtMessage(
          CustomMessage('OldFilesCleanupFailed'), [NormalizePathEntry(PreviousVaultPath)]
        ));
      end;
    end;
  end;

  if not Started then
    MarkSetupFailure(CustomMessage('SetupStartFailed'))
  else if SetupCode <> 0 then
  begin
    if ResetConfiguration then
      MarkSetupFailure(WithOutputTail(CustomMessage('ResetFailed')))
    else
      MarkSetupFailure(WithOutputTail(
        FmtMessage(CustomMessage('SetupExitCode'), [IntToStr(SetupCode)])
      ));
  end
  else
  begin
    if SelectedPresetValue = PresetNameEnterpriseReadOnly then
    begin
      RegWriteStringValue(HKCU, InstallerStateKey, InstallerWriteValue, '0');
      RemoveWriteEnvAdded;
    end
    else if (SelectedPresetValue = PresetNameTeamRunbook) or
            (Choice = WriteChoiceEnable) then
    begin
      { Never remember a permission the read-only mode still blocks. }
      if ReadOnlyKept then
        RegWriteStringValue(HKCU, InstallerStateKey, InstallerWriteValue, '0')
      else if NoAssistantFound then
        { Nobody was given it: "1" would open the next run ticked and send nothing. }
        RegWriteStringValue(
          HKCU, InstallerStateKey, InstallerWriteValue, InstallerWritePending
        )
      else
        RegWriteStringValue(HKCU, InstallerStateKey, InstallerWriteValue, '1');
    end
    else if Choice = WriteChoiceDisable then
    begin
      RegWriteStringValue(HKCU, InstallerStateKey, InstallerWriteValue, '0');
      RemoveWriteEnvAdded;
    end
    else if WriteBoxIsTheAnswer then
    begin
      if WritePage.Values[0] and (not ReadOnlyKept) then
        RegWriteStringValue(HKCU, InstallerStateKey, InstallerWriteValue, '1')
      else
        RegWriteStringValue(HKCU, InstallerStateKey, InstallerWriteValue, '0');
    end
    else if WriteRequestPending and (not WizardSilent) and
            (SelectedPresetValue = '') and (not WritePage.Values[0]) then
      { Unticked: the request is withdrawn. }
      RegWriteStringValue(HKCU, InstallerStateKey, InstallerWriteValue, '0');
    if MachineWide then
      RecordWriteEnvReceipt(HadWriteEnv);
    { A custom run keeps what the entries hold, read-only included, so the
      record changes only for a preset or once read-only was lifted. }
    if SelectedPresetValue <> '' then
      RegWriteStringValue(HKCU, InstallerStateKey, InstallerPresetValue, SelectedPresetValue)
    else if LiftReadOnly then
      RegDeleteValue(HKCU, InstallerStateKey, InstallerPresetValue);
    if ReadOnlyKept then
    begin
      Log('Datacron assistants stay read-only: saving notes is still blocked.');
      if (not WizardSilent) and
         (SelectedPresetValue <> PresetNameEnterpriseReadOnly) and
         (WritePage.Values[0] or (SelectedPresetValue = PresetNameTeamRunbook)) then
        SuppressibleMsgBox(
          CustomMessage('ReadOnlyKept'), mbInformation, MB_OK, IDOK
        );
    end;
    if MemoryHidden and (not WizardSilent) then
      SuppressibleMsgBox(
        FmtMessage(CustomMessage('MemoryHidden'), [ExpandConstant('{log}')]),
        mbInformation,
        MB_OK,
        IDOK
      );
    ShowProgress('ProgressInstructions');
    Parameters := 'protocol install --client all --scope user';
    if not RunDatacronCaptured(ExecutablePath, Parameters, ResultCode) then
      MarkProtocolFailure(CustomMessage('ProtocolFailed'))
    else if ResultCode <> 0 then
    begin
      Log(
        'Datacron protocol installation returned exit code ' +
        IntToStr(ResultCode) + '.'
      );
      MarkProtocolFailure(WithOutputTail(CustomMessage('ProtocolFailed')));
    end;
  end;
end;

{ Files in a folder and its subfolders. }
function CountFiles(const Folder: String): Integer;
var
  FindRec: TFindRec;
begin
  Result := 0;
  if FindFirst(Folder + '\*', FindRec) then
  try
    repeat
      if (FindRec.Attributes and FILE_ATTRIBUTE_DIRECTORY) = 0 then
        Result := Result + 1
      else if (FindRec.Name <> '.') and (FindRec.Name <> '..') then
        Result := Result + CountFiles(Folder + '\' + FindRec.Name);
    until not FindNext(FindRec);
  finally
    FindClose(FindRec);
  end;
end;

{ The timer of the version check. A message may already be queued when the timer
  is removed, hence the flag. }
procedure EndHungProgramCheck(Window, MessageId, TimerId, Elapsed: Longword);
begin
  if not ProgramCheckRunning then
    Exit;
  ProgramCheckRunning := False;
  Log('Datacron check: the new program did not answer in time, ending it.');
  EndProgramsAt(ExpandConstant('{app}\datacron.exe'), '');
end;

{ The wizard offers to skip a file that fails to copy, and setup then carries on
  to the end: nothing says the new program is there until it is looked at. The
  version is compared because an older program may still hold the name. }
function NewProgramIsComplete: Boolean;
var
  Path: String;
  ResultCode: Integer;
  Timer: Longword;
begin
  Result := False;
  Path := ExpandConstant('{app}\datacron.exe');
  if not FileExists(Path) then
  begin
    Log('Datacron check: datacron.exe was not copied.');
    Exit;
  end;
  if CountFiles(ExpandConstant('{app}\{#RuntimeDirName}')) < {#RuntimeFileCount} then
  begin
    Log('Datacron check: files are missing from {#RuntimeDirName}.');
    Exit;
  end;
  { The wait of ExecAndLogOutput dispatches window messages, so a timer can end a
    program that hangs: the killed program returns a failure code and is rejected
    like any other. Not done through cmd, which a policy can disable: a good
    program would then be refused. }
  ProgramCheckRunning := True;
  Timer := SetTimer(0, 0, ProgramCheckLimitMs, CreateCallback(@EndHungProgramCheck));
  if Timer = 0 then
    Log('Datacron check: no timer, the version check has no time limit.');
  try
    Result := RunDatacronCaptured(Path, '--version', ResultCode) and (ResultCode = 0) and
      (SetupOutputTail.IndexOf('datacron {#AppVersion}') >= 0);
  finally
    ProgramCheckRunning := False;
    if Timer <> 0 then
      KillTimer(0, Timer);
  end;
  if not Result then
    Log('Datacron check: the new program does not answer with its version.');
end;

{ Put the previous program back now and keep its runtime folder. The end of setup
  tries the rename again if it did not work here. }
procedure RejectNewProgram;
begin
  ProgramRejected := True;
  DeinitializeSetup;
  if not FileExists(SetAsidePath) then
    SetAsidePath := '';
  ShowSetupError(CustomMessage('ProgramRejected'), CustomMessage('ProgramRejectedNext'));
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    try
      if not NewProgramIsComplete then
      begin
        RejectNewProgram;
        Exit;
      end;
      { Nothing is rolled back from here on: the previous program can go. }
      PostInstallReached := True;
      RemoveOldRuntimes;
      RunDatacronSetup;
    finally
      HideProgress;
    end;
end;

function GetCustomSetupExitCode: Integer;
begin
  if SetupFailed or ProtocolFailed then
    Result := 20
  else
    Result := 0;
end;

{ A warning. After an exit code, nobody knows whether the removal was done; a
  program that never started removed nothing. The message says which. }
procedure ShowUnregisterFailure(const MessageName, LogMessage: String);
begin
  Log(LogMessage);
  SuppressibleMsgBox(
    CustomMessage(MessageName),
    mbInformation,
    MB_OK,
    IDOK
  );
end;

procedure ShowProtocolRemoveFailure(const MessageName, LogMessage: String);
begin
  Log(LogMessage);
  SuppressibleMsgBox(
    CustomMessage(MessageName),
    mbInformation,
    MB_OK,
    IDOK
  );
end;

{ A running program cannot be opened for writing. Renaming it would prove
  nothing, and a search by name would also find a copy installed another way. }
function InstalledProgramIsRunning: Boolean;
var
  Path: String;
  Handle: THandle;
begin
  Result := False;
  Path := ExpandConstant('{app}\datacron.exe');
  if not FileExists(Path) then
    Exit;
  try
    Handle := CreateFileW(Path, GenericWrite, 0, 0, OpenExistingFile, 0, 0);
    if Handle = InvalidHandle then
      Result := True
    else
      CloseHandle(Handle);
  except
    Log('Datacron running check failed: ' + GetExceptionMessage);
  end;
end;

{ A warning only: nothing is stopped, and a managed removal is never held. }
function InitializeUninstall: Boolean;
begin
  Result := True;
  if UninstallSilent then
    Exit;
  if InstalledProgramIsRunning then
    Result := SuppressibleMsgBox(
      CustomMessage('CloseBeforeRemoval'), mbInformation, MB_OKCANCEL, IDOK
    ) = IDOK;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  ExecutablePath: String;
  Parameters: String;
  StoredVault: String;
  HasStoredVault: Boolean;
  ResultCode: Integer;
begin
  if CurUninstallStep = usUninstall then
  begin
    StoredVault := '';
    HasStoredVault := RegQueryStringValue(
      HKCU,
      InstallerStateKey,
      InstallerVaultValue,
      StoredVault
    ) and (Trim(StoredVault) <> '');

    ExecutablePath := ExpandConstant('{app}\datacron.exe');
    if FileExists(ExecutablePath) then
    begin
      if HasStoredVault then
        Parameters :=
          'unregister --yes --client all --scope both --vault ' +
          QuotedArgument(NormalizePathEntry(StoredVault))
      else
        Parameters := 'unregister --yes --client all --scope user';

      if not RunDatacronLogged(ExecutablePath, Parameters, ResultCode) then
        ShowUnregisterFailure(
          'UnregisterNotRun',
          'Datacron client unregistration could not start during uninstall.'
        )
      else if ResultCode <> 0 then
        ShowUnregisterFailure(
          'UnregisterFailed',
          'Datacron client unregistration returned exit code ' +
          IntToStr(ResultCode) + ' during uninstall.'
        );

      { The daily task would otherwise keep starting a program that is gone.
        Only the task "datacron backup schedule" creates is removed; archives and
        backup settings stay, and a failure only leaves a line in the log. }
      Parameters := 'backup schedule --remove';
      if not RunDatacronLogged(ExecutablePath, Parameters, ResultCode) then
        Log('Datacron scheduled backup removal could not start during uninstall.')
      else if ResultCode <> 0 then
        Log(
          'Datacron scheduled backup removal returned exit code ' +
          IntToStr(ResultCode) + ' during uninstall.'
        );

      Parameters := 'protocol uninstall --client all --scope user';
      if not RunDatacronLogged(ExecutablePath, Parameters, ResultCode) then
        ShowProtocolRemoveFailure(
          'ProtocolRemoveNotRun',
          'Datacron protocol removal could not start during uninstall.'
        )
      else if ResultCode <> 0 then
        ShowProtocolRemoveFailure(
          'ProtocolRemoveFailed',
          'Datacron protocol removal returned exit code ' +
          IntToStr(ResultCode) + ' during uninstall.'
        );
    end;

    RemoveAppFromUserPath;
    RemoveWriteEnvAdded;
  end
  else if CurUninstallStep = usPostUninstall then
  begin
    if RegDeleteKeyIncludingSubkeys(HKCU, InstallerStateKey) then
      Log('Removed Datacron installer state from the user registry.');
  end;
end;
