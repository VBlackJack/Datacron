# Copyright 2026 Julien Bombled
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Static guards on the Windows installer script.

Compiling the ``.iss`` needs Inno Setup and exercising it needs a disposable
Windows machine, so none of it runs in this suite. These are the properties that
can be read off the source, and they are the ones whose absence caused the
defects the 2026-09-17 audit found: a command line built without quotes, a PATH
entry removed without a receipt, a switch that answered a question the operator
was still being asked.

They are not a substitute for an install. ``scripts/verify_windows_install.py``
is that, on a machine that opted in.
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Final

import pytest
import yaml

from datacron.core.config import (
    MEMORY_SUBFOLDER_NAME,
    RUNBOOK_EXCLUDED_DIRECTORIES,
    RUNBOOKS_SUBFOLDER_NAME,
)

_REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
_INSTALLER: Final[Path] = _REPO_ROOT / "packaging" / "windows" / "datacron-installer.iss"
_VALIDATOR: Final[Path] = _REPO_ROOT / "scripts" / "verify_windows_install.py"
_FRENCH: Final[Path] = _INSTALLER.with_name("datacron-french.isl")
_MESSAGE_NAME: Final[re.Pattern[str]] = re.compile(r"^([A-Za-z0-9_]+)=", re.M)


_ROUTINE: Final[re.Pattern[str]] = re.compile(r"^(?:function|procedure)\s+([A-Za-z_]\w*)", re.M)
_BRACE_COMMENT: Final[re.Pattern[str]] = re.compile(r"\{[^}]*\}", re.S)
_LINE_COMMENT: Final[re.Pattern[str]] = re.compile(r"//[^\n]*")
_STRING_LITERAL: Final[re.Pattern[str]] = re.compile(r"'(?:[^']|'')*'")


def _source() -> str:
    return _INSTALLER.read_text(encoding="utf-8")


def _french() -> str:
    """Return the French custom messages, which carry no language prefix."""
    return _FRENCH.read_text(encoding="utf-8")


def _french_has(name: str) -> bool:
    return re.search(rf"^{name}=", _french(), re.M) is not None


def _code_section() -> str:
    """Return the Pascal Script with comments and string literals blanked out.

    A routine named inside a comment or a message string is not a call, and
    keeping them would make the declaration-order check below report a routine
    that only its own explanation mentions.
    """
    body = _source()
    code = body[body.index("[Code]") :]
    for pattern in (_BRACE_COMMENT, _LINE_COMMENT, _STRING_LITERAL):
        code = pattern.sub(lambda match: " " * len(match.group(0)), code)
    return code


def test_no_routine_is_called_before_it_is_declared() -> None:
    """Inno Setup's Pascal Script has no implicit forward declaration.

    Moving the vault-path normalization into ``PrepareToInstall`` left it calling
    ``NormalizePathEntry`` twenty-five lines before that function was declared.
    The compiler answers ``Unknown identifier`` and aborts, so the installer
    could not be built at all - and every guard in this file passed, because the
    text they each look for was exactly where they looked for it. Compiling needs
    Inno Setup and a built payload; the declaration order does not.
    """
    code = _code_section()
    declarations = [(match.group(1), match.start()) for match in _ROUTINE.finditer(code)]
    assert len(declarations) > 20, "the routine scan found almost nothing, so it is broken"

    offences: list[str] = []
    for index, (name, start) in enumerate(declarations):
        end = declarations[index + 1][1] if index + 1 < len(declarations) else len(code)
        body = code[start:end]
        for other, other_start in declarations:
            if other == name or other_start <= start:
                continue
            if re.search(rf"(?<![A-Za-z0-9_.]){other}(?![A-Za-z0-9_])", body):
                offences.append(f"{name} calls {other}, declared later")

    assert not offences, "; ".join(offences)


def test_shortcut_command_lines_quote_unconditionally() -> None:
    """An ampersand in a space-free vault path must not reach cmd unquoted.

    `AddQuotes` only quotes a path containing a space, so `C:\\notes&calc` was
    passed bare: cmd splits on the ampersand and runs what follows as a second
    command, from a shortcut the installer wrote into the Start menu.
    """
    body = _source()
    start = body.index("function ShortcutParameters")
    end = body.index("end;", start)
    builder = body[start:end]

    assert "AddQuotes(" not in builder, "the shortcut builder must not rely on the space heuristic"
    assert "'\"' + ExpandConstant" in builder, "the executable is quoted explicitly"
    assert "VaultArguments" in builder, "the vault arguments come from the quoting helper"
    arguments = body[body.index("function VaultArguments") : start]
    assert "QuotedArgument(EffectiveVaultPath)" in arguments, "the vault path is quoted explicitly"
    quoting = body[body.index("function QuotedArgument") : body.index("function VaultArguments")]
    assert "'\"' + Value + '\"'" in quoting, "the quoting helper quotes unconditionally"
    assert "/s /k" in builder, "cmd needs /s to strip exactly the outer quote pair"


def test_the_vault_path_is_normalized_once_before_any_command_line() -> None:
    """A trailing backslash escapes the closing quote of every command built from it."""
    body = _source()

    assert "VaultPath := NormalizePathEntry(SelectedVaultPath);" in body
    assert "VaultQuoteRejected" in body, "a path carrying a quote cannot be quoted and is refused"
    assert body.count("VaultPath := SelectedVaultPath;") == 0


def test_the_user_path_entry_is_removed_only_against_a_receipt() -> None:
    """Uninstall must not delete a PATH entry the user wrote themselves."""
    body = _source()
    start = body.index("procedure RemoveAppFromUserPath")
    end = body.index("end;", body.index("Removed Datacron application directory", start))
    remover = body[start:end]

    assert "'PathEntryAdded'" in remover, "removal must consult the receipt"
    assert remover.index("'PathEntryAdded'") < remover.index("PathWithoutEntry"), (
        "the receipt is checked before the PATH is touched"
    )
    adder = body[body.index("function AddAppToUserPath") : start]
    assert "RegWriteStringValue(HKCU, InstallerStateKey, 'PathEntryAdded', AppPath)" in adder


def test_resetconfig_seeds_the_wizard_rather_than_overriding_it() -> None:
    """The switch must not destroy a config the operator just chose to keep."""
    body = _source()
    start = body.index("function ResetConfigurationRequested")
    end = body.index("end;", start)
    decision = body[start:end]

    assert "WizardSilent" in decision
    assert re.search(r"if WizardSilent then\s+Result := CommandLineSwitchPresent", decision), (
        "outside silent mode the page decides, not the switch"
    )
    assert "ResetSwitchDefault" in body, "the switch seeds the page's initial selection"


def test_a_stale_unregister_is_a_warning_and_not_a_failed_install() -> None:
    """Exit 20 must mean the product is unconfigured, not that a cleanup step failed."""
    body = _source()
    assert re.search(
        r"MarkSetupWarning\(FmtMessage\(\s*CustomMessage\('OldFilesCleanupFailed'\)", body
    )
    for name in ("OldFilesCleanupFailed", "UnregisterFailed"):
        assert not re.search(rf"MarkSetupFailure\([^;]*'{name}'", body), name
    assert "procedure MarkSetupWarning" in body
    warning = body[
        body.index("procedure MarkSetupWarning") : body.index("procedure MarkSetupFailure")
    ]
    assert "SetupFailed := True" not in warning, "a warning must not set the failure flag"
    assert "CustomMessage('SetupFailed')" not in warning


def test_a_removal_that_reported_an_error_is_not_announced_as_lost() -> None:
    """The exit code cannot say whether the entries are gone: say what is known."""
    for name in ("ShowUnregisterFailure", "ShowProtocolRemoveFailure"):
        box = _routine_text(name)
        assert "mbInformation" in box, name
        assert "mbError" not in box, name
    french = _FRENCH.read_text(encoding="utf-8")
    # A program that never started reported nothing and removed nothing.
    uninstall = _routine_text("CurUninstallStepChanged")
    for failed, not_run in (
        ("UnregisterFailed", "UnregisterNotRun"),
        ("ProtocolRemoveFailed", "ProtocolRemoveNotRun"),
    ):
        assert re.search(rf"'{not_run}',\s+'Datacron [^']+ could not start", uninstall), not_run
        assert re.search(rf"'{failed}',\s+'Datacron [^']+ returned exit code", uninstall), failed
        (english,) = re.findall(rf"^english\.{not_run}=(.+)$", _source(), re.M)
        (translated,) = re.findall(rf"^{not_run}=(.+)$", french, re.M)
        assert "were not removed" in english, not_run
        assert "reported" not in english, not_run
        assert "n'ont pas été retiré" in translated, not_run
    setup = _routine_text("RunDatacronSetup")
    # After a change of folder the entries are already replaced: only old files are left.
    assert re.search(
        r"ResultCode\) then\s+(\{[^}]*\}\s+)?MarkSetupWarning\(FmtMessage\(\s*"
        r"CustomMessage\('OldFilesNotRemoved'\), \[NormalizePathEntry\(PreviousVaultPath\)\]",
        setup,
    )
    assert "CustomMessage('UnregisterNotRun')" not in setup
    assert "UnregisterFailed" not in setup, "the entries are not what failed there"
    # The clean-up ran and returned an error: the same folder, another cause.
    assert re.search(
        r"else if ResultCode <> 0 then\s+begin\s+Log\(\s*"
        r"'Datacron old-vault unregistration returned exit code '[^;]*;\s+"
        r"MarkSetupWarning\(FmtMessage\(\s*CustomMessage\('OldFilesCleanupFailed'\), "
        r"\[NormalizePathEntry\(PreviousVaultPath\)\]",
        setup,
    )
    for key in ("OldFilesNotRemoved", "OldFilesCleanupFailed"):
        old_files = _message(key)
        for text in old_files:
            assert "%1" in text, key
        for word in ("entries", "settings", "assistant"):
            assert word not in old_files[0], key
        for word in ("entrées", "réglages", "assistant"):
            assert word not in old_files[1], key
    for key in ("UnregisterFailed", "ProtocolRemoveFailed"):
        (english,) = re.findall(rf"^english\.{key}=(.+)$", _source(), re.M)
        (translated,) = re.findall(rf"^{key}=(.+)$", french, re.M)
        assert english.startswith("Datacron reported an error"), key
        assert "could not" not in english, key
        assert translated.startswith("Datacron a signalé une erreur"), key
        assert "n'a pas pu" not in translated, key


def _validator_module() -> ModuleType:
    """Load the disposable-machine validator without installing anything.

    Importing it runs no scenario: every one of them is behind ``main``, which
    is behind ``installation_guard``.
    """
    spec = importlib.util.spec_from_file_location("verify_windows_install", _VALIDATOR)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_each_installer_finding_has_a_scenario_that_would_catch_it() -> None:
    """The four defects above are answered by a run, not only by the guards here.

    Each needs a vault path or a machine state a default install never reaches,
    which is how all four survived every install anyone had done. Naming them
    here keeps the claim and the script from drifting apart, and keeps the one
    step that stays manual visible instead of quietly dropped.
    """
    module = _validator_module()
    names = {name for name, _run in module._SCENARIOS}

    assert {
        "ampersand_vault_path",
        "trailing_backslash_vault_path",
        "quote_in_vault_path_refused",
        "user_path_entry_preserved",
        "superseded_unregistration_warns",
        "silent_without_vault_refused",
        "refused_folder_change_keeps_the_previous_one",
    } <= names
    assert "RESETCONFIG" in module._MANUAL_STEP, "the wizard step is still owed and must say so"


def test_dual_vault_memory_field_is_exposed_and_wired() -> None:
    """The Windows installer wizard exposes and wires the optional Dual-Vault memory folder."""
    body = _source()
    assert "english.MemoryVaultLabel=" in body
    assert _french_has("MemoryVaultLabel")
    _assert_one_folder_per_page(body)
    assert "VaultPage.Add(CustomMessage('PrimaryVaultLabel'));" in body
    assert "MemoryPage.Add(CustomMessage('MemoryVaultLabel'));" in body
    skip = _routine_text("ShouldSkipPage")
    assert "(PageID = VaultPage.ID) or (PageID = MemoryPage.ID)" in skip
    assert "Result := not MemoryCheckBox.Checked" in skip
    wanted = _routine_text("WantedMemoryVaultPath")
    assert "if MemoryCheckBox.Checked then" in wanted
    assert "Trim(MemoryPage.Values[0])" in wanted
    assert "MemoryVaultPath := NormalizePathEntry(SelectedMemoryVaultPath);" in body
    assert "' --memory-vault ' + QuotedArgument(MemoryVaultPath)" in body
    assert "Parameters := Parameters + ' --no-write';" in body


def test_optional_runbook_folder_is_exposed_and_wired() -> None:
    """The wizard offers an optional runbooks folder and hands it to setup only when set."""
    body = _source()
    assert "english.RunbookVaultLabel=" in body
    assert _french_has("RunbookVaultLabel")
    _assert_one_folder_per_page(body)
    assert "RunbookPage.Add(CustomMessage('RunbookVaultLabel'));" in body
    skip = _routine_text("ShouldSkipPage")
    assert "(PageID = RunbookPage.ID)" in skip
    assert "Result := (not RunbookCheckBox.Checked) or" in skip
    assert "RunbookVaultPath := NormalizePathEntry(SelectedRunbookVaultPath);" in body
    assert "if RunbookVaultPath <> '' then\n    Parameters := Parameters + ' --runbook-vault '" in (
        body.replace("\r\n", "\n")
    )
    assert "CommandLineValue('RUNBOOKVAULT')" in body


def test_enterprise_presets_are_exposed_and_wired() -> None:
    """The installer exposes enterprise presets in wizard and silent modes."""
    body = _source()
    assert "english.PresetEnterpriseReadOnly=" in body
    assert _french_has("PresetEnterpriseReadOnly")
    assert "english.PresetTeamRunbook=" in body
    assert _french_has("PresetTeamRunbook")
    assert "PresetNameEnterpriseReadOnly = 'enterprise-readonly'" in body
    assert "PresetNameTeamRunbook = 'team-runbook'" in body
    assert "CommandLineValue('PRESET')" in body
    assert "PresetInvalidSilent" in body
    assert "PresetWriteConflict" in body
    assert "PresetRunbookWriteConflict" in body
    assert "' --preset ' + SelectedPresetValue" in body
    assert "RegWriteStringValue(HKCU, InstallerStateKey, InstallerWriteValue, '0')" in body
    assert "RegWriteStringValue(HKCU, InstallerStateKey, InstallerWriteValue, '1')" in body


def test_revoking_write_access_cleans_installer_env_receipt() -> None:
    """Disabling writes or choosing enterprise-readonly removes installer-created env."""
    body = _source()
    setup_proc = body[body.index("procedure RunDatacronSetup") :]
    assert setup_proc.count("RemoveWriteEnvAdded;") >= 2


def test_silent_singlevault_drops_runbook_inside_removed_memory_vault() -> None:
    """Switching silently to /SINGLEVAULT must not inherit a RunbookVaultRoot inside memory."""
    body = _source()
    fn = body[
        body.index("function SelectedRunbookVaultPath") : body.index("function EffectiveVaultPath")
    ]
    assert "CommandLineSwitchPresent('SINGLEVAULT')" in fn
    assert "PathIsInside(InheritedRunbook, PreviousMemoryVaultPath)" in fn


def test_silent_team_runbook_preset_honors_machinewidewrite() -> None:
    """Silent /PRESET=team-runbook /MACHINEWIDEWRITE must imply write tools enabled."""
    body = _source()
    fn = body[body.index("function WriteToolsChecked") : body.index("function WriteChoice")]
    assert "NormalizePreset(CommandLineValue('PRESET')) = PresetNameTeamRunbook" in fn


def test_enterprise_readonly_never_passes_or_records_a_runbook_folder() -> None:
    """Setup refuses --runbook-vault with the read-only preset; the installer must not send it."""
    body = _source().replace("\r\n", "\n")
    fn = body[
        body.index("function SelectedRunbookVaultPath") : body.index("function EffectiveVaultPath")
    ]
    assert "if SelectedPreset = PresetNameEnterpriseReadOnly then\n    Exit;" in fn
    # The preset helper must precede its use (no forward declarations in this script).
    assert body.index("function SelectedPreset: String;") < body.index(
        "function SelectedRunbookVaultPath"
    )
    # An explicit /RUNBOOKVAULT= with the preset is refused before any file is copied.
    prepare = body[
        body.index("function PrepareToInstall") : body.index("function UserPathContains")
    ]
    guard = (
        "(SelectedPresetValue = PresetNameEnterpriseReadOnly) and\n"
        "     (NormalizePreset(CommandLineValue('PRESET')) = PresetNameEnterpriseReadOnly) and\n"
        "     (CommandLineValue('RUNBOOKVAULT') <> '')"
    )
    assert guard in prepare
    assert "PresetReadOnlyRunbookConflict" in prepare
    assert "english.PresetReadOnlyRunbookConflict=" in body
    assert _french_has("PresetReadOnlyRunbookConflict")
    # The wizard disables the box for that preset, skips its page and does not prefill it.
    assert "RunbookCheckBox.Enabled := RunbookEnabled;" in body
    assert (
        "Result := (not RunbookCheckBox.Checked) or (PresetPage.SelectedValueIndex = 1)"
        in _routine_text("ShouldSkipPage")
    )
    assert "then\n    InitialRunbookPath := ''\n  else" in body


def test_readonly_preset_confirms_before_dropping_a_typed_runbook_folder() -> None:
    """The runbook field precedes the preset page: leaving it with the preset must ask first."""
    body = _source().replace("\r\n", "\n")
    nxt = body[
        body.index("function NextButtonClick") : body.index("procedure UpdateRunbookFieldState")
    ]
    assert "(not WizardSilent) and (CurPageID = PresetPage.ID) and" in nxt
    assert "(PresetPage.SelectedValueIndex = 1) and" in nxt
    assert "(WantedRunbookVaultPath <> '')" in nxt
    wanted = _routine_text("WantedRunbookVaultPath")
    assert "if RunbookCheckBox.Checked then" in wanted
    assert "Trim(RunbookPage.Values[0])" in wanted
    assert "CustomMessage('PresetReadOnlyRunbookDrop')" in nxt
    assert "MB_YESNO" in nxt
    assert "= IDYES;" in nxt
    # The confirmation is localized both ways.
    assert "english.PresetReadOnlyRunbookDrop=" in body
    assert _french_has("PresetReadOnlyRunbookDrop")
    # The command-line conflict applies only to a preset passed on the command line.
    prepare = body[
        body.index("function PrepareToInstall") : body.index("function UserPathContains")
    ]
    at = prepare.index("CustomMessage('PresetReadOnlyRunbookConflict')")
    assert (
        "NormalizePreset(CommandLineValue('PRESET')) = PresetNameEnterpriseReadOnly"
        in prepare[at - 300 : at]
    )


def test_both_languages_hold_exactly_the_same_messages() -> None:
    """A message missing in one language stops the compilation, on the runner only."""
    body = _source()
    for section, least in (("CustomMessages", 40), ("Messages", 5)):
        english = re.findall(r"^english\.([A-Za-z0-9_]+)=", _section(body, section), re.M)
        french = _MESSAGE_NAME.findall(_section(_french(), section))

        assert len(english) > least, f"the {section} scan found almost nothing, so it is broken"
        assert sorted(french) == sorted(english), section
        assert len(set(english)) == len(english), section
    # A message without a language prefix would replace the French one too.
    assert not re.search(r"^[A-Za-z0-9_]+=", _section(body, "Messages"), re.M)
    assert not re.search(r"^french\.", body, re.M), "French lives in the .isl alone"
    assert '"compiler:Languages\\French.isl,datacron-french.isl"' in body


def _section(text: str, name: str) -> str:
    """Return the lines of one ``[name]`` section of a script or language file."""
    after = re.split(rf"^\[{name}\]\s*$", text, maxsplit=1, flags=re.M)[1]
    return re.split(r"^\[[A-Za-z]+\]\s*$", after, maxsplit=1, flags=re.M)[0]


def _message(name: str) -> tuple[str, str]:
    """Return the English and French texts of one message."""
    (english,) = re.findall(rf"^english\.{name}=(.+)$", _source(), re.M)
    (french,) = re.findall(rf"^{name}=(.+)$", _french(), re.M)
    return english.rstrip(), french.rstrip()


def test_the_last_page_says_ready_only_when_it_is() -> None:
    for name in ("FinishedLabel", "FinishedLabelNoIcons"):
        english, french = _message(name)
        assert english.startswith("Datacron is ready. Close your AI assistant completely"), name
        assert french.startswith("Datacron est prêt. Fermez complètement votre assistant"), name
    for name in ("FinishedFailed", "FinishedNoAssistant", "FinishedNoInstructions"):
        english, french = _message(name)
        assert "ready" not in english, name
        assert "prêt" not in french, name
    shown = _routine_text("ShowFinishedText")
    assert shown.index("SetupFailed") < shown.index("NoAssistantFound")
    assert shown.index("NoAssistantFound") < shown.index("ProtocolFailed")
    assert "else\n    Exit;" in shown.replace("\r\n", "\n"), "a success keeps Inno's layout"
    assert "WizardForm.AdjustLabelHeight(WizardForm.FinishedLabel)" in shown
    assert "WizardForm.IncTopDecHeight(" in shown
    assert "WizardForm.RunList" in shown
    assert "if CurPageID = wpFinished then" in _routine_text("CurPageChanged")
    setup = _routine_text("RunDatacronSetup")
    read = setup.index("SetupMarkers.IndexOf(MarkerNoClients)")
    assert setup.index("RunSetupCommand(") < read < setup.index("'protocol install ")
    assert "MarkerNoClients = '@@datacron:no_clients';" in _source()
    assert "MarkerMemoryHidden = '@@datacron:memory_hidden';" in _source()


def test_hidden_memory_notes_are_announced_but_never_in_silent_mode() -> None:
    setup = _routine_text("RunDatacronSetup")
    assert re.search(
        r"if MemoryHidden and \(not WizardSilent\) then\s+SuppressibleMsgBox\(\s*"
        r"FmtMessage\(CustomMessage\('MemoryHidden'\)",
        setup,
    )
    english, french = _message("MemoryHidden")
    assert "Nothing was deleted." in english
    # The program sets the marker on a run that changed no folder too.
    assert "changed" not in english
    assert "changé" not in french


def test_failed_memory_instructions_keep_exit_20_and_still_offer_the_companion() -> None:
    failure = _routine_text("MarkProtocolFailure")
    assert "ProtocolFailed := True;" in failure
    assert "MarkSetupWarning(MessageText);" in failure
    assert "SetupFailed" not in failure
    assert "if SetupFailed or ProtocolFailed then" in _source()
    setup = _routine_text("RunDatacronSetup")
    assert setup.count("MarkProtocolFailure(") == 2
    assert "MarkSetupFailure(CustomMessage('ProtocolFailed'))" not in setup
    english, french = _message("ProtocolFailed")
    for text in (english, french):
        assert "datacron protocol install --client all" in text


def test_the_write_page_says_what_an_empty_box_costs_on_a_first_install_only() -> None:
    page = _routine_text("ShowWritePageText")
    first = page.index("if (Trim(PreviousVaultPath) = '') or WriteRequestPending then")
    changed = page.index("else if NotesFolderChanged then")
    assert first < page.index("CustomMessage('FirstInstallNoMemory')") < changed
    assert page.count("CustomMessage('FirstInstallNoMemory')") == 1
    assert "remembers nothing" in _message("FirstInstallNoMemory")[0]
    assert "ne retient rien" in _message("FirstInstallNoMemory")[1]
    english, french = _message("WriteIntro")
    assert "and the runbooks folder, if you use one" in english
    assert "et le dossier des runbooks, si vous en utilisez un" in french
    for folder in ("_memory", "_drafts", "_journal"):
        assert folder in english
        assert folder in french
    # Nothing about a current or an earlier permission on a first install.
    for name in ("FirstInstallNoMemory", "WriteIntro"):
        assert "current" not in _message(name)[0], name
        assert "actuelle" not in _message(name)[1], name


def test_the_write_page_shows_only_what_is_true_for_its_state() -> None:
    page = _routine_text("ShowWritePageText")
    changed = page.index("else if NotesFolderChanged then")
    mixed = page.index("else if AssistantWrite = 'mixed' then")
    last = page.index("Body := Intro + Gap + CustomMessage('WriteBoxCurrent')")
    assert changed < page.index("CustomMessage('WriteFolderChanging')") < mixed < last
    assert page.count("CustomMessage('WriteBoxCurrent')") == 1
    # Differing permissions are spoken of only when the probe found them.
    assert page.count("CustomMessage('WritePermissionsDiffer')") == 2
    assert "if AssistantWrite = 'mixed' then\n      Body := Body + ' ' + " in page
    assert mixed < page.index("CustomMessage('WritePermissionsKept')") < last
    assert "WritePage.SubCaptionLabel.Caption := Body;" in page
    assert "WizardForm.AdjustLabelHeight(WritePage.SubCaptionLabel)" in page
    assert "WizardForm.IncTopDecHeight(" in page
    assert "if CurPageID = WritePage.ID then\n    ShowWritePageText;" in _routine_text(
        "CurPageChanged"
    )
    english, french = _message("WriteBoxCurrent")
    assert english == (
        "The box shows the current permission when Datacron can read it, otherwise your last "
        "choice here. Leaving it as it is keeps the permission; unchecking it removes it."
    )
    assert french.startswith("La case montre l'autorisation actuelle")
    assert _message("WriteFolderChanging")[0] == (
        "You are changing the notes folder: tick the box to allow writing in the new one."
    )
    # The sentence follows the box as it is when the page opens.
    assert (
        "    if WritePage.Values[0] then\n"
        "      Body := Intro + Gap + CustomMessage('WriteFolderKeepTicked')\n"
        "    else\n"
        "      Body := Intro + Gap + CustomMessage('WriteFolderChanging');\n"
    ) in page
    assert _message("WriteFolderChanging")[1] == (
        "Vous changez de dossier de notes : cochez la case pour autoriser "
        "l'écriture dans le nouveau."
    )
    assert _message("WriteFolderKeepTicked") == (
        "You are changing the notes folder: leave the box ticked to allow writing in the new one.",
        "Vous changez de dossier de notes : laissez la case cochée pour autoriser "
        "l'écriture dans le nouveau.",
    )
    for name in ("WriteBoxCurrent", "WriteFolderChanging", "WritePermissionsKept"):
        for text in _message(name):
            assert "Datacron assistants" not in text, name
    assert "WritePageSubCaption" not in _source() + _french()


def test_the_write_page_warns_that_a_policy_of_the_computer_may_refuse() -> None:
    page = _routine_text("ShowWritePageText")
    # Only that a policy is there, never what it holds.
    assert (
        "  if (GetEnv(PolicyFileVariable) <> '') or\n"
        "     FileExists(ExpandConstant(SystemPolicyFile)) then\n"
        "    Intro := Intro + ' ' + CustomMessage('WritePolicyMayRefuse');\n"
    ) in page
    assert _source().count("CustomMessage('WritePolicyMayRefuse')") == 1
    assert _message("WritePolicyMayRefuse") == (
        "A policy of this computer may refuse it.",
        "Une règle de cet ordinateur peut le refuser.",
    )


def test_the_first_pages_use_plain_words() -> None:
    assert _message("PrimaryVaultLabel") == ("Your notes folder:", "Dossier de vos notes :")
    assert _message("MemoryVaultLabel") == ("Memory folder:", "Dossier de la mémoire :")
    assert _message("IndexNow") == (
        "Index my notes now (recommended)",
        "Indexer mes notes maintenant (recommandé)",
    )


def test_the_existing_configuration_page_speaks_plainly_and_promises_little() -> None:
    english, french = _message("ReinstallSubCaption")
    assert "synonyms and folder rules" in english
    assert "vos synonymes et vos règles de dossiers" in french
    assert "Your notes stay unchanged in both cases." in english
    assert "Vos notes restent inchangées dans les deux cas." in french
    # The page text names the choice by the word its label starts with.
    label_english, label_french = _message("ResetConfig")
    assert label_english.startswith("Reset")
    assert "Reset erases" in english
    assert label_french.startswith("Réinitialiser")
    assert "Réinitialiser les efface" in french
    for name in ("ReinstallSubCaption", "ReinstallDescription", "ResetConfig"):
        for text in _message(name):
            # A reset returns the retention to its default, so no promise on the history.
            for word in (
                "setup",
                "identit",
                "audit",
                "log",
                "Markdown",
                "vault",
                "index",
                "history",
                "historique",
            ):
                assert word.lower() not in text.lower(), (name, word)


def test_removal_and_update_say_that_the_notes_stay() -> None:
    for name, english_part, french_part in (
        ("ConfirmUninstall", "Your notes, their history", "Vos notes, leur historique"),
        ("UninstalledAll", "Your notes are still", "Vos notes sont toujours"),
        ("UninstalledMost", "Your notes are still", "Vos notes sont toujours"),
        ("ApplicationsFound", "Your notes are not affected", "Vos notes ne risquent rien"),
        ("ApplicationsFound2", "Your notes are not affected", "Vos notes ne risquent rien"),
    ):
        english, french = _message(name)
        assert english_part in english, name
        assert french_part in french, name


def test_removal_warns_about_a_running_program_without_ever_holding_a_silent_one() -> None:
    start = _routine_text("InitializeUninstall")
    assert start.index("if UninstallSilent then") < start.index("InstalledProgramIsRunning")
    assert "MB_OKCANCEL, IDOK" in start
    assert "taskkill" not in start
    running = _routine_text("InstalledProgramIsRunning")
    assert "{app}\\datacron.exe" in running
    assert "CreateFileW(Path, GenericWrite, 0, 0, OpenExistingFile, 0, 0)" in running
    assert "except" in running


def test_shortcuts_speak_french_after_a_french_installation_and_ask_nothing_technical() -> None:
    builder = _routine_text("ShortcutParameters")
    assert re.search(
        r"if ActiveLanguage = 'french' then\s+Command := FrenchShortcutPrefix \+ Command;", builder
    )
    assert "FrenchShortcutPrefix = 'set \"DATACRON_LANG=fr\"&& ';" in _source()
    assert "'setup --client all --scope user --protocol'" in _routine_text(
        "SetupShortcutParameters"
    )


def test_hidden_runs_say_what_they_are_doing() -> None:
    shown = _routine_text("ShowProgress")
    assert shown.index("if WizardSilent then") < shown.index("WizardForm.StatusLabel.Caption")
    assert "npbstMarquee" in shown
    setup = _routine_text("RunDatacronSetup")
    assert setup.index("ShowProgress('ProgressNotes')") < setup.index("RunSetupCommand(")
    assert setup.index("ShowProgress('ProgressInstructions')") < setup.index("'protocol install ")
    assert re.search(r"RunDatacronSetup;\s+finally\s+HideProgress;", _source())


def test_the_french_file_is_utf8_without_a_byte_order_mark_and_is_accented() -> None:
    raw = _FRENCH.read_bytes()

    assert not raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8")
    for word in ("écriture", "mémoire", "créer", "été", "Vérif".lower()):
        assert word in text, word


def _routine_text(name: str) -> str:
    body = _source()
    start = re.search(rf"^(?:function|procedure) {name}\b", body, re.M)
    assert start is not None, name
    following = re.search(r"^(?:function|procedure) ", body[start.end() :], re.M)
    end = len(body) if following is None else start.end() + following.start()
    return body[start.start() : end]


def _assert_one_folder_per_page(body: str) -> None:
    """Inno refuses Next while any field of a folder page is empty.

    A page with a second, optional field can therefore not be left with its
    default choices, which is what stopped every new interactive install.
    """
    for page in ("VaultPage", "MemoryPage", "RunbookPage"):
        assert body.count(f"{page}.Add(") == 1, page
    assert "VaultPage.Values[1]" not in body
    assert "VaultPage.Values[2]" not in body


def test_existing_configuration_is_read_from_the_folder_setup_will_use() -> None:
    refresh = _routine_text("RefreshExistingConfig")
    assert refresh.index("WantedMemoryVaultPath") < refresh.index("VaultPage.Values[0]")
    assert "ReinstallPage.SelectedValueIndex := ResetSwitchDefault" in refresh
    skip = _routine_text("ShouldSkipPage")
    assert skip.index("else if PageID = ReinstallPage.ID") < skip.index("RefreshExistingConfig;")


def test_folder_combinations_setup_refuses_are_refused_on_their_page() -> None:
    notes = _routine_text("NotesFolderAccepted")
    assert "GetEnv('USERPROFILE')" in notes
    memory = _routine_text("MemoryFolderAccepted")
    assert "PathIsInside(MemoryPage.Values[0], VaultPage.Values[0])" in memory
    assert "PathIsInside(VaultPage.Values[0], MemoryPage.Values[0])" in memory
    runbook = _routine_text("RunbookFolderAccepted")
    assert "Result := PathIsInside(Folder, Notes)" in runbook
    assert "MemoryCheckBox" not in runbook, "an unticked box exempts no folder"
    nxt = _routine_text("NextButtonClick")
    for page, check in (
        ("VaultPage", "NotesFolderAccepted"),
        ("MemoryPage", "MemoryFolderAccepted"),
        ("RunbookPage", "RunbookFolderAccepted"),
    ):
        assert re.search(rf"CurPageID = {page}\.ID then\s+(begin\s+)?Result := {check}", nxt), page
    assert nxt.index("if WizardSilent then") < nxt.index("Result := NotesFolderAccepted")


def test_an_update_records_the_folders_only_after_setup_wrote_them() -> None:
    """A setup that fails must leave the assistants and the remembered folder alone."""
    setup = _routine_text("RunDatacronSetup")
    run = setup.index("RunSetupCommand(")

    first_install = setup.index("if not Updating then")
    assert first_install < setup.index("RecordVaultFolders") < run
    assert setup.index("if Updating and EntriesWritten then") > run
    assert setup.rindex("RecordVaultFolders") > run
    assert setup.index("'unregister ") > run
    assert "--scope project --vault" in setup
    assert "--scope both" not in setup
    assert "SetupMarkers.IndexOf(MarkerEntriesWritten)" in setup
    assert setup.count("InstallerVaultValue") == 0, "one writer of the folders"


def test_a_setup_without_the_marker_option_runs_as_before() -> None:
    body = _source()
    helper = _routine_text("RunSetupCommand")

    assert "MarkerOption = '--installer-markers';" in body
    assert "(ResultCode = UsageExitCode) and MarkerOptionRefused" in helper
    assert "RunDatacronCaptured(ExecutablePath, Parameters, ResultCode)" in helper
    assert "MarkerOptionRefused := True;" in _routine_text("CaptureSetupLine")


def test_a_write_allowlist_of_the_previous_folder_is_taken_back_and_restorable() -> None:
    setup = _routine_text("RunDatacronSetup")
    take = _routine_text("TakeBackCreatedWriteEnv")

    assert take.index("if Value <> AddedValue then") < take.index("RegDeleteValue")
    removal = setup.index("TakeBackCreatedWriteEnv(StaleWriteEnv)")
    assert setup.index("if FolderChanged then") < removal
    assert removal < setup.index("HadWriteEnv := RegValueExists") < setup.index("RunSetupCommand(")
    assert "RestoreWriteEnv(StaleWriteEnv)" in setup


def test_an_update_asks_before_moving_the_assistants_back_to_an_older_folder() -> None:
    guard = _routine_text("AssistantFoldersAccepted")

    for condition in (
        "AssistantsProbed",
        "CommandLineValue('VAULT') <> ''",
        "Trim(PreviousVaultPath) = ''",
        "SameFolder(Shown, PreviousVaultPath)",
    ):
        assert guard.index(condition) < guard.index("ReadAssistantFolders("), condition
    assert "CustomMessage('ProbeQuestion')" in guard
    assert "MB_YESNO" in guard
    assert "IDYES" in guard
    assert guard.index("UseAssistantFolders(") < guard.index("Result := False;")
    nxt = _routine_text("NextButtonClick")
    assert nxt.index("if WizardSilent then") < nxt.index("AssistantFoldersAccepted")


def test_the_folder_probe_changes_nothing_when_it_cannot_answer() -> None:
    probe = _routine_text("ReadAssistantFolders")

    # One file of the one-folder program does not start: its runtime comes with it,
    # first, since the solid stream holds it before the executable.
    runtime = probe.index("ExtractTemporaryFiles('{app}\\{#RuntimeDirName}\\*')")
    assert runtime < probe.index("ProbePage.Animate", runtime)
    assert probe.index("ProbePage.Animate", runtime) < probe.index(
        "ExtractTemporaryFiles('{app}\\datacron.exe')"
    )
    assert "ExtractTemporaryFile(" not in probe
    assert "Trim(String(Status)) <> 'ok'" in probe
    assert "' installer-probe > '" in probe
    assert "except" in probe
    assert "= 'agreed' then" in probe
    assert "RunDatacronCaptured" not in probe
    assert "Mark" not in probe, "a failed probe is not a failed or warned setup"


def test_the_write_box_shows_what_the_adopted_assistants_can_do() -> None:
    adopt = _routine_text("UseAssistantFolders")

    assert "AssistantVaultPath := Folder;" in adopt
    assert "InitialWriteEnabled := Writable = 'yes';" in adopt
    assert "WritePage.Values[0] := InitialWriteEnabled;" in adopt
    assert "UseAssistantMemory(Folder, Memory);" in adopt
    assert "RunbookCheckBox.Checked := False;" in _routine_text("UseAssistantMemory")


def test_a_ticked_write_box_follows_a_change_of_folder_only_in_the_wizard() -> None:
    choice = _routine_text("WriteChoice")
    silent, wizard = choice.split("else if WritePage.Values[0] and not InitialWriteEnabled", 1)
    assert "NotesFolderChanged" not in silent, "silent mode needs /ENABLEWRITE"
    assert "else if WritePage.Values[0] and NotesFolderChanged then" in wizard
    changed = _routine_text("NotesFolderChanged")
    assert "(Trim(PreviousVaultPath) <> '')" in changed
    assert "not SameFolder(SelectedVaultPath, PreviousVaultPath)" in changed
    assert "not SameFolder(SelectedVaultPath, AssistantVaultPath)" in changed


def test_read_only_is_lifted_only_after_a_question_answered_yes() -> None:
    body = _source()
    ask = _routine_text("AskToLiftReadOnly")
    assert "WritePage.Values[0] and (not InitialWriteEnabled)" in ask
    assert "MB_YESNO or MB_DEFBUTTON2" in ask
    assert "IDNO" in ask
    applied = _routine_text("ReadOnlyAppliedByProfile")
    assert "Recorded <> PresetNameEnterpriseReadOnly" in applied
    assert "GetEnv(PolicyFileVariable) = ''" in applied
    assert "not FileExists(ExpandConstant(SystemPolicyFile))" in applied
    setup = _routine_text("RunDatacronSetup")
    assert body.count("' --no-read-only'") == 1
    assert "if LiftReadOnly then\n    Parameters := Parameters + ' --no-read-only';" in setup
    assert "ReadOnlyRemovalAccepted and (SelectedPresetValue = '')" in setup
    assert setup.index("else if SetupCode <> 0 then") < setup.index("InstallerPresetValue")
    assert "SetupMarkers.IndexOf(MarkerReadOnlyKept)" in setup


def test_the_ready_page_repeats_the_folders_and_the_permission() -> None:
    memo = _routine_text("UpdateReadyMemo")
    for name in ("SelectedVaultPath", "SelectedMemoryVaultPath", "SelectedRunbookVaultPath"):
        assert name in memo
    for forbidden in ("Effective", "Values[", "PreviousVaultPath"):
        assert forbidden not in memo, forbidden
    assert "ResetConfigurationRequested" in memo
    assert "MemoDirInfo" in memo
    line = _routine_text("ReadyWriteLine")
    assert "WriteChoice" in line
    for message in ("ReadyWriteYes", "ReadyWriteNo", "ReadyWriteUnchanged", "ReadyWriteNewFolder"):
        assert f"CustomMessage('{message}')" in line


def test_a_no_to_the_read_only_question_leaves_writing_off_everywhere() -> None:
    """The No unticks the box: no --enable-write, no record, and the last page says no."""
    ask = _routine_text("AskToLiftReadOnly")
    refused = ask[ask.index("if not ReadOnlyRemovalAccepted then") :]
    assert "WritePage.Values[0] := False;" in refused
    assert "WritePage.Values[1] := False;" in refused
    assert "ReadOnlyRemovalDeclined := True;" in refused
    assert ask.index("if not WritePage.Values[0] then") < ask.index(
        "ReadOnlyRemovalDeclined := False;"
    ), "leaving the unticked page again keeps the No"
    line = _routine_text("ReadyWriteLine")
    assert line.index("Choice = WriteChoiceEnable then") < line.index("ReadOnlyRemovalDeclined")
    assert line.index("ReadOnlyRemovalDeclined") < line.index("'ReadyWriteReadOnly'")


def test_a_permission_the_read_only_mode_blocks_is_never_remembered() -> None:
    setup = _routine_text("RunDatacronSetup")
    granted = setup[setup.index("(Choice = WriteChoiceEnable) then") :]
    assert granted.index("if ReadOnlyKept then") < granted.index("InstallerWriteValue, '1'")
    assert "if WritePage.Values[0] and (not ReadOnlyKept) then" in setup


def test_an_unticked_box_on_a_new_folder_is_not_called_unchanged() -> None:
    line = _routine_text("ReadyWriteLine")
    new = line.index("(Trim(PreviousVaultPath) = '') or NotesFolderChanged")
    assert new < line.index("'ReadyWriteNotAllowedYet'") < line.index("'ReadyWriteUnchanged'")


def test_the_folder_the_assistants_use_is_remembered_whatever_the_answer() -> None:
    """After a No, choosing the recorded folder still moves the assistants."""
    guard = _routine_text("AssistantFoldersAccepted")
    assert guard.index("AssistantVaultPath := Folder;") < guard.index("'ProbeQuestion'")
    changed = _routine_text("NotesFolderChanged")
    known, unknown = changed.split("else", 1)
    assert "if AssistantVaultPath <> '' then" in known
    assert "PreviousVaultPath" not in known
    assert "PreviousVaultPath" in unknown


def test_folders_are_compared_by_what_they_are_not_by_their_spelling() -> None:
    identity = _routine_text("FolderIdentity")
    assert "GetFinalPathNameByHandleW(" in identity
    assert "CloseHandle(Handle);" in identity
    assert "except" in identity
    assert "FolderIdentity(First), FolderIdentity(Second)" in _routine_text("SameFolder")
    assert "not SameFolder(PreviousVaultPath, VaultPath)" in _routine_text("RunDatacronSetup")
    for name in ("AssistantFoldersAccepted", "NotesFolderChanged"):
        assert "NormalizePathEntry" not in _routine_text(name), name


def test_another_memory_folder_is_shown_before_the_update_moves_it() -> None:
    guard = _routine_text("AssistantFoldersAccepted")
    assert "Result := AssistantMemoryAccepted(Folder, Memory);" in guard
    memory = _routine_text("AssistantMemoryAccepted")
    for kept in ("CommandLineValue('MEMORYVAULT')", "MemoryCheckBox.Checked <>"):
        assert memory.index(kept) < memory.index("UseAssistantMemory("), kept
    assert "CustomMessage('ProbeMemoryQuestion'), [Theirs, Shown]" in memory
    assert memory.index("<> IDYES then") < memory.rindex("UseAssistantMemory(")
    assert memory.rindex("UseAssistantMemory(") < memory.index("Result := False;")


def test_the_write_box_follows_the_probe_on_the_same_folder_and_is_recorded() -> None:
    guard = _routine_text("AssistantFoldersAccepted")
    assert "ShowAssistantWrite(Writable);" in guard
    show = _routine_text("ShowAssistantWrite")
    assert "(Writable <> 'yes') and (Writable <> 'no')" in show
    assert "WritePage.Values[0] <> InitialWriteEnabled" in show, "a box touched by hand stays"
    answer = _routine_text("WriteBoxIsTheAnswer")
    assert "(not WizardSilent)" in answer
    assert "(SelectedPresetValue = '')" in answer
    assert "NotesFolderChanged or" in answer
    assert "else if WriteBoxIsTheAnswer then" in _routine_text("RunDatacronSetup")


def test_an_unticked_runbooks_box_names_the_default_folder() -> None:
    """setup keeps the folder an entry holds, so dropping one means naming another."""
    dropped = _routine_text("RunbooksFolderDropped")
    for condition in (
        "(not WizardSilent)",
        "(SelectedPresetValue <> PresetNameEnterpriseReadOnly)",
        "(not RunbookCheckBox.Checked)",
        "not FileExists(ExpandConstant(SystemPolicyFile))",
        "PathIsInside(PreviousRunbookVaultPath, VaultPath)",
    ):
        assert condition in dropped, condition
    setup = _routine_text("RunDatacronSetup")
    assert "else if RunbooksFolderDropped then" in setup
    assert "QuotedArgument(DefaultRunbookVaultPath)" in setup
    assert "RunbooksSubfolder = '_runbooks';" in _source()


def test_the_folder_probe_is_given_a_limit() -> None:
    probe = _routine_text("ReadAssistantFolders")
    assert "ewNoWait" in probe
    assert "Waited < ProbeTimeoutMs" in probe
    assert "'/F /T /IM ' + ProbeExecutable" in probe, "only the probe is ended"
    assert "ProbeExecutable = 'datacron-folder-probe.exe';" in _source()


def test_unticking_a_memory_box_this_installer_ticked_is_a_choice() -> None:
    adopt = _routine_text("UseAssistantMemory")
    assert adopt.index("MemoryCheckBox.Checked := ") < adopt.index(
        "AssistantMemoryShown := MemoryCheckBox.Checked;"
    )
    assert "AssistantMemoryShown := MemoryCheckBox.Checked;" in _routine_text("InitializeWizard")
    single = _routine_text("SingleVaultRequested")
    assert "((Trim(PreviousMemoryVaultPath) <> '') or AssistantMemoryShown) and" in single
    assert "(not MemoryCheckBox.Checked)" in single


def test_folders_kept_from_the_assistants_record_the_box_shown() -> None:
    """A mixed answer about writing must not leave an older '1' recorded."""
    assert "AssistantFoldersAdopted := True;" in _routine_text("UseAssistantFolders")
    assert "AssistantFoldersAdopted := False;" in _routine_text("InitializeWizard")
    answer = _routine_text("WriteBoxIsTheAnswer")
    assert "(NotesFolderChanged or AssistantFoldersAdopted or" in answer


def test_both_folder_questions_untick_a_runbooks_folder_left_outside() -> None:
    memory = _routine_text("UseAssistantMemory")
    assert "not PathIsInside(Runbook, VaultPage.Values[0])" in memory
    assert "not PathIsInside(Runbook, WantedMemoryVaultPath)" in memory
    assert "RunbookCheckBox.Checked := False;" in memory
    assert "RunbookCheckBox" not in _routine_text("UseAssistantFolders")
    assert "UseAssistantMemory(" in _routine_text("AssistantMemoryAccepted")


def test_the_runbooks_page_judges_the_memory_folder_setup_will_be_given() -> None:
    """The memory page keeps its text once its box is unticked."""
    will_use = _routine_text("MemoryFolderSetupWillUse")
    assert "Result := WantedMemoryVaultPath;" in will_use
    assert "(Result = '') and (not SingleVaultRequested)" in will_use
    assert "GetEnv(MemoryRootVariable)" in will_use
    runbook = _routine_text("RunbookFolderAccepted")
    assert "Memory := MemoryFolderSetupWillUse;" in runbook
    assert "MemoryPage" not in runbook
    assert "CustomMessage('RunbookOutsideNotes'), [Folder, Notes]" in runbook


def test_the_runbooks_page_refuses_what_setup_does_not_serve() -> None:
    runbook = _routine_text("RunbookFolderAccepted")
    assert "Result := PathIsInside(Folder, AddBackslash(Memory) + RunbooksSubfolder)" in runbook
    assert "Result := not RunbookFolderReserved(Folder, Notes, Memory);" in runbook
    reserved = _routine_text("RunbookFolderReserved")
    for name in sorted(RUNBOOK_EXCLUDED_DIRECTORIES):
        assert f"'\\{name}\\'" in reserved, name
    for name in ("MemorySubfolder", "RunbooksSubfolder"):
        assert f"AddBackslash(Notes) + {name}" in reserved, name
    assert f"MemorySubfolder = '{MEMORY_SUBFOLDER_NAME}';" in _source()
    assert f"RunbooksSubfolder = '{RUNBOOKS_SUBFOLDER_NAME}';" in _source()
    assert "GetEnv('USERPROFILE')" in _routine_text("MemoryFolderAccepted")


def test_the_page_texts_say_what_the_pages_do() -> None:
    body = _source()
    french = _french()
    assert "or _runbooks in the memory folder. Without" in body
    assert "ou _runbooks dans le dossier de la mémoire. Sans" in french
    assert "current permission when Datacron can read it" in body
    assert "l'autorisation actuelle quand Datacron peut la lire" in french
    assert "are optional. On a first install" in body
    assert "sont facultatives. À la première installation" in french
    # Writing creates folders among the notes, so the memory page must not call
    # their folder untouched.
    memory_english, memory_french = _message("MemoryPageSubCaption")
    assert "untouched" not in memory_english
    assert "sans toucher" not in memory_french
    assert "Your notes stay in their own folder." in memory_english
    assert "Vos notes restent dans leur propre dossier." in memory_french


_BASE_ARGUMENTS: Final[list[str]] = [
    "--installer",
    "setup.exe",
    "--sha256",
    "0" * 64,
    "--report",
    "report.json",
]
_SHA_A: Final[str] = "a" * 64
_SHA_B: Final[str] = "b" * 64


def _validate(extra: list[str]) -> None:
    """Parse and validate options the way ``main`` does, without installing."""
    module = _validator_module()
    parser = module._build_parser()
    module._validate_arguments(parser, parser.parse_args([*_BASE_ARGUMENTS, *extra]))


def test_the_validator_knows_both_ripgrep_scenarios_without_changing_the_others() -> None:
    """The ripgrep scenarios are optional: the eight that always run stay as they are."""
    module = _validator_module()
    assert len(module._SCENARIOS) == 8
    optional = {name: required for name, _run, required in module._OPTIONAL_SCENARIOS}

    assert set(optional) == {
        "bundled_ripgrep_used",
        "no_ripgrep_overlay_removes_bundled_copy",
        "upgrade_from_previous_installer",
        "upgrade_between_runtime_folders",
    }
    assert optional["upgrade_from_previous_installer"] == (
        "--previous-installer",
        "--previous-sha256",
    )
    assert optional["upgrade_between_runtime_folders"] == (
        "--older-installer",
        "--older-sha256",
        "--failing-installer",
        "--failing-sha256",
        "--rejecting-installer",
        "--rejecting-sha256",
    )
    assert not set(optional) & {name for name, _run in module._SCENARIOS}
    assert optional["bundled_ripgrep_used"] == ("--ripgrep-sha256", "--ripgrep-notices-sha256")
    assert optional["no_ripgrep_overlay_removes_bundled_copy"] == (
        "--no-ripgrep-installer",
        "--no-ripgrep-sha256",
    )


def test_a_no_ripgrep_installer_must_come_with_its_digest() -> None:
    with pytest.raises(SystemExit):
        _validate(["--no-ripgrep-installer", "other.exe"])
    with pytest.raises(SystemExit):
        _validate(["--no-ripgrep-sha256", _SHA_B])
    _validate(["--no-ripgrep-installer", "other.exe", "--no-ripgrep-sha256", _SHA_B])


def test_naming_a_ripgrep_scenario_without_its_inputs_is_a_parser_error() -> None:
    with pytest.raises(SystemExit):
        _validate(["--only", "bundled_ripgrep_used", "--ripgrep-sha256", _SHA_A])
    with pytest.raises(SystemExit):
        _validate(["--only", "bundled_ripgrep_used"])
    with pytest.raises(SystemExit):
        _validate(["--only", "no_ripgrep_overlay_removes_bundled_copy"])
    _validate(
        [
            "--only",
            "bundled_ripgrep_used",
            "--ripgrep-sha256",
            _SHA_A,
            "--ripgrep-notices-sha256",
            _SHA_B,
        ]
    )


def test_a_digest_option_must_be_a_sha256() -> None:
    with pytest.raises(SystemExit):
        _validate(["--ripgrep-sha256", "not-a-digest"])


def test_missing_inputs_leave_the_ripgrep_scenarios_out_of_the_run() -> None:
    """Without inputs the scenarios are reported, not run, so the sandbox bundle still works."""
    module = _validator_module()
    parser = module._build_parser()
    selected, unavailable = module._select_scenarios(parser.parse_args(_BASE_ARGUMENTS))

    assert [name for name, _run in selected] == [name for name, _run in module._SCENARIOS]
    assert set(unavailable) == {
        "bundled_ripgrep_used",
        "no_ripgrep_overlay_removes_bundled_copy",
        "upgrade_from_previous_installer",
        "upgrade_between_runtime_folders",
    }


def test_the_regex_probe_is_the_pattern_only_ripgrep_accepts() -> None:
    assert _validator_module()._REGEX_PROBE_PATTERN == "(Installation|Canary)+"


def test_a_scenario_error_keeps_the_evidence_gathered_before_it_failed() -> None:
    module = _validator_module()
    gathered = {"uninstall_exit_code": 0}

    assert module.ScenarioError("plain").evidence is None
    assert module.ScenarioError("kept", evidence=gathered).evidence == gathered


def test_the_regex_probe_folds_a_client_failure_into_a_runtime_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _validator_module()

    async def failing_probe(*_args: object) -> dict[str, object]:
        raise ExceptionGroup("client", [ValueError("boom")])

    monkeypatch.setattr(module, "regex_probe", failing_probe)

    with pytest.raises(RuntimeError, match="search_regex probe failed"):
        module._run_regex_probe(tmp_path, tmp_path, {}, tmp_path, 5)


def test_a_runbooks_folder_is_judged_again_after_the_preset_page() -> None:
    """Its own page is skipped while Enterprise Read-Only is selected."""
    nxt = _routine_text("NextButtonClick")
    assert re.search(
        r"if \(CurPageID = PresetPage\.ID\) and \(WantedRunbookVaultPath <> ''\) then\s+"
        r"Result := RunbookFolderAccepted;",
        nxt,
    )
    assert nxt.index("if WizardSilent then") < nxt.index("Result := RunbookFolderAccepted;")


def test_folders_are_nested_by_what_they_are_not_by_their_spelling() -> None:
    """Setup compares resolved paths: a mapped drive or a junction must not differ."""
    inside = _routine_text("PathIsInside")
    assert "ResolvedFolder(Candidate)" in inside
    assert "ResolvedFolder(Root)" in inside
    resolved = _routine_text("ResolvedFolder")
    assert "while not DirExists(Existing) do" in resolved
    assert "FolderIdentity(Existing)" in resolved
    reserved = _routine_text("RunbookFolderReserved")
    assert "NormalizePathEntry" not in reserved
    assert "ResolvedFolder(Root)" in reserved


def test_the_memory_folder_of_the_user_variable_is_used_everywhere() -> None:
    """Setup adopts DATACRON_MEMORY_ROOT even when it is the notes folder."""
    will_use = _routine_text("MemoryFolderSetupWillUse")
    assert "Result := ''" not in will_use.split("GetEnv(MemoryRootVariable)")[1]
    reserved = _routine_text("RunbookFolderReserved")
    assert "(Memory <> '') and (not InMemory)" in reserved
    assert "ReadyMemoryFolder" in _routine_text("UpdateReadyMemo")
    assert "MemoryFolderSetupWillUse" in _routine_text("ReadyMemoryFolder")
    assert "Memory := MemoryFolderSetupWillUse;" in _routine_text("DefaultRunbookVaultPath")


def test_writing_asked_for_with_no_assistant_is_asked_again() -> None:
    """A recorded "1" opened the next run ticked, and setup was asked for nothing."""
    setup = _routine_text("RunDatacronSetup")
    assert re.search(
        r"if ReadOnlyKept then\s+RegWriteStringValue\([^;]*'0'\)\s+"
        r"else if NoAssistantFound then\s+(\{[^}]*\}\s+)?"
        r"RegWriteStringValue\(\s*HKCU, InstallerStateKey, InstallerWriteValue, "
        r"InstallerWritePending\s*\)",
        setup,
    )
    assert re.search(
        r"else if WriteRequestPending and \(not WizardSilent\) and\s+"
        r"\(SelectedPresetValue = ''\) and \(not WritePage\.Values\[0\]\) then",
        setup,
    ), "an unticked box withdraws the request"
    wizard = _routine_text("InitializeWizard")
    assert "InitialWriteEnabled := Trim(PreviousWriteChoice) = '1';" in wizard
    assert re.search(r"if WriteRequestPending then\s+WritePage\.Values\[0\] := True;", wizard)


def test_the_texts_use_the_words_of_the_pages() -> None:
    for name in (
        "UnregisterFailed",
        "UnregisterNotRun",
        "ProtocolRemoveNotRun",
        "ProtocolRemoveFailed",
    ):
        english, french = _message(name)
        assert "settings of your AI assistants" in english, name
        assert "réglages de vos assistants IA" in french, name
        assert "client" not in english, name
        assert "client" not in french, name
    english, french = _message("PresetReadOnlyRunbookDrop")
    assert english.endswith("Continue with this type of use?")
    assert french.endswith("Continuer avec ce type d'utilisation ?")
    assert "preset" not in english.lower() + french.lower()


def test_the_first_page_names_what_datacron_adds_to_a_notes_folder() -> None:
    for text in _message("VaultPageSubCaption"):
        for folder in (".datacron", "_memory", "_drafts", "_journal"):
            assert folder in text


def test_a_waiting_request_is_named_and_survives_the_folder_of_the_assistants() -> None:
    """ "Leaving it as it is keeps the current permission" says nothing of a request."""
    page = _routine_text("ShowWritePageText")
    # Said first, and only while the box it speaks of is still ticked.
    assert re.search(
        r"if WriteRequestPending and WritePage\.Values\[0\] then\s+"
        r"Body := CustomMessage\('WriteStillWaiting'\) \+ Gap \+ Body;",
        page,
    )
    assert page.count("'WriteStillWaiting'") == 1
    english, french = _message("WriteStillWaiting")
    assert "leave the box ticked" in english
    assert "laissez la case cochée" in french
    # An unticked box withdraws the request, so adopting their folder must not untick it.
    adopt = _routine_text("UseAssistantFolders")
    assert re.search(
        r"WritePage\.Values\[0\] := InitialWriteEnabled;\s+"
        r"if StillWaiting then\s+WritePage\.Values\[0\] := True;",
        adopt,
    )
    # A box the person unticked stays so: it is read before anything sets it.
    read = adopt.index("StillWaiting := WriteRequestPending and WritePage.Values[0];")
    assert read < adopt.index("InitialWriteEnabled := ")
    assert adopt.count("WritePage.Values[0] := True;") == 1


def _file_entries() -> list[str]:
    shipped = _section(_source(), "Files").split("#ifdef RehearseFailure")[0]
    return [line for line in shipped.splitlines() if "Source:" in line]


def test_the_program_is_copied_after_everything_it_needs() -> None:
    """Until datacron.exe is replaced, the installed version stays complete."""
    entries = _file_entries()
    runtime = entries[0]

    assert 'Source: "{#RuntimePath}\\*"; DestDir: "{app}\\{#RuntimeDirName}"' in runtime
    for flag in ("ignoreversion", "comparetimestamp", "recursesubdirs", "createallsubdirs"):
        assert flag in runtime
    assert 'DestName: "datacron.exe"' in entries[-1]
    assert "BeforeInstall: SetAsideInstalledProgram" in entries[-1]
    assert "TimeStampsInUTC=yes" in _section(_source(), "Setup")
    assert '#define RuntimeDirName "_internal-" + AppVersion' in _source()


def test_the_installed_program_is_always_renamed_aside_and_its_processes_ended() -> None:
    aside = _routine_text("SetAsideInstalledProgram")

    # Whether it runs or not: a client may start it between any check and the copy.
    assert "InstalledProgramIsRunning" not in aside
    assert "for Attempt := 1 to SetAsideAttempts do" in aside
    assert "RenameFile(Path, Candidate)" in aside
    assert "EndProgramsAt(Path, SetAsidePath)" in aside
    ended = _routine_text("EndProgramsAt")
    assert "QueryFullProcessImageNameW" in _source()
    assert "TerminateProcess(" in ended
    assert "SameProgram(" in ended
    assert "szExeFile" not in ended, "processes are matched by full path, never by name"
    assert "CompareText(" in _routine_text("SameProgram")


def test_an_aborted_setup_puts_the_previous_program_back() -> None:
    restore = _routine_text("DeinitializeSetup")

    # Setup also ends before a folder is chosen, where {app} raises an error.
    assert "{app}" not in restore
    assert restore.index("if SetAsidePath = '' then") < restore.index("FileExists(")
    assert restore.index("if PostInstallReached then") < restore.index("DeleteFile(ProgramPath)")
    assert restore.index("DeleteFile(ProgramPath)") < restore.index(
        "RenameFile(SetAsidePath, ProgramPath)"
    )
    step = _routine_text("CurStepChanged")
    assert step.index("PostInstallReached := True;") < step.index("RemoveOldRuntimes")
    assert step.index("RemoveOldRuntimes") < step.index("RunDatacronSetup")


def test_the_previous_program_goes_only_once_the_new_one_is_seen_to_start() -> None:
    """A person can skip a file that fails to copy: setup then reaches ssPostInstall."""
    step = _routine_text("CurStepChanged")
    check = step.index("if not NewProgramIsComplete then")
    rejected = step.index("RejectNewProgram;")
    assert check < rejected < step.index("Exit;", rejected)
    assert step.index("Exit;", rejected) < step.index("PostInstallReached := True;")

    complete = _routine_text("NewProgramIsComplete")
    assert "FileExists(Path)" in complete
    # A skipped runtime file may only be imported later: every one of them is counted.
    assert "< {#RuntimeFileCount}" in complete
    assert "RunDatacronCaptured(Path, '--version', ResultCode)" in complete
    assert "(ResultCode = 0)" in complete
    # The program left over from a failed rename answers too, with its own version.
    assert "IndexOf('datacron {#AppVersion}')" in complete

    reject = _routine_text("RejectNewProgram")
    assert reject.index("DeinitializeSetup;") < reject.index("SetAsidePath := '';")
    # Cleared only once the rename worked, so the end of setup can try it again.
    assert "if not FileExists(SetAsidePath) then" in reject
    assert "PostInstallReached" not in reject
    assert "RemoveOldRuntimes" not in reject
    assert "ShowSetupError(" in reject
    assert "#ifndef RuntimeFileCount" in _source()


def test_the_version_check_of_the_new_program_has_a_time_limit() -> None:
    source = _source()
    assert "external 'SetTimer@user32.dll stdcall';" in source
    assert "external 'KillTimer@user32.dll stdcall';" in source
    assert "ProgramCheckLimitMs = 120000;" in source

    complete = _routine_text("NewProgramIsComplete")
    flagged = complete.index("ProgramCheckRunning := True;")
    armed = complete.index("SetTimer(0, 0, ProgramCheckLimitMs, CreateCallback(")
    tried = complete.index("try", armed)
    check = complete.index("RunDatacronCaptured(Path, '--version', ResultCode)")
    final = complete.index("finally", check)
    assert flagged < armed < tried < check < final
    assert final < complete.index("ProgramCheckRunning := False;")
    assert final < complete.index("KillTimer(0, Timer);")

    hung = _routine_text("EndHungProgramCheck")
    assert hung.index("if not ProgramCheckRunning then") < hung.index("EndProgramsAt(")
    assert hung.index("ProgramCheckRunning := False;") < hung.index("EndProgramsAt(")
    assert "ExpandConstant('{app}\\datacron.exe')" in hung


def test_the_rehearsed_rejection_exists_only_in_a_test_build() -> None:
    source = _source()
    guard = source.index("#ifndef RuntimeFileCount")
    rehearsal = source.index("#ifdef RehearseRejection")

    assert guard < source.index("#endif", guard) < rehearsal
    assert "#define RuntimeFileCount Int(RuntimeFileCount) + 1" in source[rehearsal:]
    release = _RELEASE_WORKFLOW_PATH.read_text(encoding="utf-8")
    assert "RehearseRejection" not in release
    assert "rehearse-rejection" not in release


@pytest.mark.parametrize(
    ("fault", "message"),
    [
        (None, None),
        ("exit_code", "exited with 0"),
        ("program", "did not put the program back"),
        ("old_runtime", "removed _internal-2000"),
        ("set_aside", "left a program set aside"),
    ],
)
def test_the_rejected_update_rehearsal_requires_the_previous_program(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fault: str | None,
    message: str | None,
) -> None:
    module = _validator_module()
    destination = tmp_path / "app"
    old_runtime = "_internal-2000.0101.00"
    new_runtime = "_internal-2027.0101.00"
    (destination / old_runtime).mkdir(parents=True)
    executable = destination / "datacron.exe"
    executable.write_bytes(b"older")
    served: list[str] = []
    killed: list[bool] = []

    class _FakeServer:
        def __init__(self, *_args: object) -> None:
            pass

        def kill(self) -> None:
            killed.append(True)

    def fake_install(context: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        assert getattr(context, "installer") == tmp_path / "rejecting.exe"  # noqa: B009
        (destination / new_runtime).mkdir()
        for name in ("a.dll", "b.dll"):
            (destination / new_runtime / name).write_bytes(b"new")
        if fault == "program":
            executable.write_bytes(b"newer")
        if fault == "old_runtime":
            (destination / old_runtime).rmdir()
        if fault == "set_aside":
            (destination / "datacron.exe.setup-old").write_bytes(b"older")
        code = 0 if fault == "exit_code" else module._SETUP_FAILED_EXIT
        return subprocess.CompletedProcess(args="setup", returncode=code)

    monkeypatch.setattr(module, "_install", fake_install)
    monkeypatch.setattr(module, "_Server", _FakeServer)
    monkeypatch.setattr(
        module, "_require_served_version", lambda *args: served.append(str(args[-1]))
    )
    context = module.Context(installer=tmp_path / "candidate.exe", root=tmp_path, env={}, timeout=1)
    evidence: dict[str, object] = {}

    def rehearse() -> None:
        module._rehearse_a_rejected_update(
            context,
            destination,
            tmp_path / "vault",
            tmp_path / "rejecting.exe",
            old_runtime,
            evidence,
        )

    if message is None:
        rehearse()
        assert evidence["rejected_exit_code"] == module._SETUP_FAILED_EXIT
        assert evidence["runtime_folders_after_rejection"] == [old_runtime, new_runtime]
        assert served == [old_runtime]
        # One file is taken away, which the successful update has to restore.
        assert [path.name for path in (destination / new_runtime).iterdir()] == ["b.dll"]
    else:
        with pytest.raises(module.ScenarioError, match=message):
            rehearse()
    assert killed == [True]


def test_old_runtime_folders_are_renamed_before_they_are_deleted() -> None:
    """A folder in use refuses the rename, so a live program never loses files."""
    prune = _routine_text("RemoveOldRuntimes")

    assert prune.index("RenameFile(") < prune.index("DelTree(Renamed")
    assert "CompareText(Name, '{#RuntimeDirName}')" in prune
    assert "ReparsePointAttribute" in prune
    assert "IsRuntimeName(" in prune
    assert ".bak" not in prune


def test_uninstall_removes_only_the_leftovers_of_an_update() -> None:
    entries = [
        line
        for line in _section(_source(), "UninstallDelete").splitlines()
        if line.startswith("Type:")
    ]

    assert entries == [
        'Type: files; Name: "{app}\\datacron.exe.setup-old*"',
        'Type: filesandordirs; Name: "{app}\\_internal-????.????.??.old"',
    ]


def test_the_rehearsal_failure_exists_only_in_a_test_build() -> None:
    files = _section(_source(), "Files")
    guarded = files.index("#ifdef RehearseFailure")

    assert files.index('DestName: "datacron.exe"') < guarded
    assert guarded < files.index('DestName: "rehearsal-failure"')
    release = _RELEASE_WORKFLOW_PATH.read_text(encoding="utf-8")
    assert "RehearseFailure" not in release


_RELEASE_WORKFLOW_PATH: Final[Path] = (
    Path(__file__).resolve().parents[2] / ".github" / "workflows" / "release.yml"
)


def test_the_validator_is_given_the_upgrade_installers() -> None:
    workflow = (
        Path(__file__).resolve().parents[2] / ".github" / "workflows" / "runtime-validation.yml"
    ).read_text(encoding="utf-8")
    steps = yaml.safe_load(workflow)["jobs"]["windows-install"]["steps"]
    (updates,) = [s for s in steps if s.get("name") == "Verify updates between versions"]

    for option in (
        "--previous-installer",
        "--previous-sha256",
        "--older-installer",
        "--older-sha256",
        "--failing-installer",
        "--failing-sha256",
        "--rejecting-installer",
        "--rejecting-sha256",
        "--require-upgrade-scenarios",
    ):
        assert option in updates["run"], option
    for option in ("/DRehearseFailure", "--rehearse-rejection"):
        assert option in workflow, option
    assert "f27429e5fdc5ec961478b72493d3e1e4aef05867e187ac5a7e3dbf11a9dc579a" in workflow


def test_the_new_upgrade_options_go_in_pairs_and_are_digests() -> None:
    for path_option, digest_option in (
        ("--previous-installer", "--previous-sha256"),
        ("--older-installer", "--older-sha256"),
        ("--failing-installer", "--failing-sha256"),
        ("--rejecting-installer", "--rejecting-sha256"),
    ):
        with pytest.raises(SystemExit):
            _validate([path_option, "other.exe"])
        with pytest.raises(SystemExit):
            _validate([digest_option, _SHA_B])
        with pytest.raises(SystemExit):
            _validate([path_option, "other.exe", digest_option, "nope"])
        _validate([path_option, "other.exe", digest_option, _SHA_B])


def test_a_leftover_in_the_temporary_folder_is_what_a_one_file_program_leaves(
    tmp_path: Path,
) -> None:
    (tmp_path / "_MEI123").mkdir()
    (tmp_path / "other").mkdir()

    assert _validator_module()._unpacked_folders(tmp_path) == ["_MEI123"]
