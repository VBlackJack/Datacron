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
"""Verify a candidate installer on an explicitly disposable Windows machine.

The silent round trip below was the whole of this script. The 2026-09-17 audit
found four defects in the installer script itself, and none of them shows up in
a default install: they need a vault path carrying an ampersand, a trailing
backslash or a double quote, a PATH entry the user wrote by hand, and a
superseded vault whose unregistration fails. Each is a scenario here, run in
its own installation, so the answer is a receipt rather than a recollection.

A silent run never shows a page, so it cannot see a page that refuses to be
left. ``--interactive`` runs a second set of scenarios that click through the
visible wizard by posting window messages to its own controls: no mouse, no
keyboard. It keeps a picture of the wizard's own windows, each drawn by the window
itself, never of the screen.

Choosing "Keep my current configuration" on the reinstall page after passing
``/RESETCONFIG`` is one of those scenarios. The silent report still lists it as
owed until the owner accepts the automated run in its place. It was run by hand
in Windows Sandbox on 2026-09-21, together with the double quote the command
line cannot carry, and both results are recorded in
``docs/en/daily-workflows.md``.

The installed program is a folder: ``datacron.exe`` and the runtime folder of its
version. A server that is killed must leave nothing in the temporary folder, and
two scenarios update an installation: one from the last one-file release, one
between two runtime folders, with an update that aborts and one whose new
program setup rejects. They need other installers, and
``--require-upgrade-scenarios`` makes a forgotten one a failure.

Two more scenarios cover the installer that bundles ripgrep, and they need
inputs the others do not: the expected digests of the bundled files, and a
second installer built without ripgrep. Without those inputs they are listed in
the report as not covered rather than run, so a bundle prepared for Windows
Sandbox with only a local installer keeps working unchanged. A pipeline that
means to test the bundle passes ``--require-ripgrep-scenarios`` so a forgotten
input is a failure and not a silent gap.

No run can silence the report. It is written before the first scenario with
every scenario failed as not run, again as each program writes its log, and
after each scenario. Each program started here is named in the live output with
the lines of its log, as they come, and a copy of each log is kept beside the
report while it grows. Each has a limit, the whole run has one too,
and a program that reaches its limit is described there and in the report, then
stopped with its process tree. Should this script itself stop answering, the
interpreter ends it shortly after the total limit and prints where it was.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import dataclasses
import faulthandler
import functools
import hashlib
import json
import locale
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import zlib
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, Protocol

from mcp.client import Client
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.types import TextContent

_DEFAULT_TIMEOUT = 300
# For the whole run, under the limit the workflow gives its step.
_DEFAULT_TOTAL_TIMEOUT: Final[int] = 840
# Past the total limit by this much, the interpreter ends a script stuck in Python.
_HARD_EXIT_MARGIN_SECONDS: Final[int] = 120
_STANDARD_ERROR: Final[int] = 2
# How often the log of a running program is echoed.
_FOLLOW_SECONDS: Final[float] = 1.0
# Another program may hold the report file for an instant: try the replace again.
_REPLACE_ATTEMPTS: Final[int] = 5
_REPLACE_RETRY_SECONDS: Final[float] = 0.2
_STOPPED_DURING: Final[str] = "ScenarioError: the run stopped during this scenario"
# What the uninstaller writes about a removal step that reported an error.
_UNINSTALL_MARKS: Final[tuple[str, ...]] = ("could not start", "returned exit code")
# How long describing, then stopping, a hung program may each take.
_DIAGNOSTIC_SECONDS: Final[int] = 30
_NOT_RUN: Final[str] = "ScenarioError: not run: the run stopped before this scenario"
# What the installer exits with when the files are in place but setup refused.
_SETUP_FAILED_EXIT: Final[int] = 20
_DISPOSABLE_FLAG = "DATACRON_DISPOSABLE_MACHINE"
_STATE_KEY: Final[str] = r"Software\Datacron"
_VAULT_VALUE: Final[str] = "VaultRoot"
_MEMORY_VAULT_VALUE: Final[str] = "MemoryVaultRoot"
_RUNBOOK_VAULT_VALUE: Final[str] = "RunbookVaultRoot"
_PATH_RECEIPT_VALUE: Final[str] = "PathEntryAdded"
_ENVIRONMENT_KEY: Final[str] = "Environment"
_SILENT: Final[tuple[str, ...]] = ("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART")
_POWERSHELL: Final[str] = str(
    Path(os.environ.get("SYSTEMROOT", r"C:\Windows"))
    / "System32"
    / "WindowsPowerShell"
    / "v1.0"
    / "powershell.exe"
)
_WINDOWS_ONLY: Final[str] = "Installer validation requires Windows"
_UNINSTALL_SETTLE_SECONDS: Final[int] = 60
_POLL_INTERVAL_SECONDS: Final[float] = 0.5
_RIPGREP_DIR: Final[str] = "ripgrep"
_RIPGREP_EXE: Final[str] = "rg.exe"
_RIPGREP_NOTICES: Final[str] = "THIRD-PARTY-NOTICES.txt"
# The folder of the Python runtime, beside the program, named after its version.
_RUNTIME_FOLDER: Final[re.Pattern[str]] = re.compile(r"_internal-\d{4}\.\d{4}\.\d{2}")
# What a one-file program unpacks itself into, in the temporary folder.
_UNPACKED_PREFIX: Final[str] = "_MEI"
_SET_ASIDE_MARK: Final[str] = ".setup-old"
# The folder that makes the rehearsal installer fail after it has copied the program.
_REHEARSAL_BLOCKER: Final[str] = "rehearsal-failure"
# Every file the installer may leave directly in {app}: the payload, the license
# and third-party notices texts, Inno's uninstaller pair (Inno 6 embeds its
# messages, so there is no unins000.msg), and the two bundled ripgrep files in
# their own folder. {app} is on the user
# PATH, so a stray rg.exe, rg.cmd or rg.bat anywhere in it would make ripgrep
# resolvable by name, which is the one thing the separate folder exists to
# prevent. The [Files] section writes the payload, a copy of the installer itself,
# the two texts and the ripgrep folder, and the [Code] section writes nothing else there:
# logs go beside the folder (/LOG), and the vault and its index live in the
# vault.
_EXPECTED_APP_FILES: Final[frozenset[str]] = frozenset(
    {
        "datacron.exe",
        "datacron-setup.exe",
        "license.txt",
        "third-party-notices.txt",
        "unins000.exe",
        "unins000.dat",
        f"{_RIPGREP_DIR}\\{_RIPGREP_EXE}".casefold(),
        f"{_RIPGREP_DIR}\\{_RIPGREP_NOTICES}".casefold(),
    }
)
# The fixture note holds InstallationCanary. Ripgrep accepts this pattern and
# finds the note; the Python fallback refuses it before any I/O because it
# matches _RISKY_REPETITION_PATTERN in src/datacron/indexing/ripgrep.py (a group
# holding an alternation, then a repetition). A hit therefore proves ripgrep ran,
# and the refusal is the control that proves the probe tells the two apart.
_REGEX_PROBE_PATTERN: Final[str] = "(Installation|Canary)+"
_REGEX_PROBE_NOTE: Final[str] = "welcome.md"
_FALLBACK_REFUSAL: Final[str] = "potentially catastrophic pattern"
_DOCTOR_RUNTIME_CHECK: Final[str] = "durability_and_regex"
_SOURCE_BUNDLED: Final[str] = "bundled"
_SOURCE_MISSING: Final[str] = "missing"
_SOURCE_PATH: Final[str] = "path"
_PROFILE_VARIABLES: Final[tuple[str, ...]] = (
    "HOME",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "XDG_CONFIG_HOME",
)
_OUTPUT_EXCERPT_CHARS: Final[int] = 400
_SHA256_PATTERN: Final[re.Pattern[str]] = re.compile(r"[0-9a-fA-F]{64}")
_SCENARIO_BUNDLED_RIPGREP: Final[str] = "bundled_ripgrep_used"
_SCENARIO_NO_RIPGREP_OVERLAY: Final[str] = "no_ripgrep_overlay_removes_bundled_copy"
_OPTION_RIPGREP_SHA256: Final[str] = "--ripgrep-sha256"
_OPTION_RIPGREP_NOTICES_SHA256: Final[str] = "--ripgrep-notices-sha256"
_OPTION_NO_RIPGREP_INSTALLER: Final[str] = "--no-ripgrep-installer"
_OPTION_NO_RIPGREP_SHA256: Final[str] = "--no-ripgrep-sha256"
_SCENARIO_UPGRADE_FROM_PREVIOUS: Final[str] = "upgrade_from_previous_installer"
_SCENARIO_UPGRADE_RUNTIME: Final[str] = "upgrade_between_runtime_folders"
_OPTION_PREVIOUS_INSTALLER: Final[str] = "--previous-installer"
_OPTION_PREVIOUS_SHA256: Final[str] = "--previous-sha256"
_OPTION_OLDER_INSTALLER: Final[str] = "--older-installer"
_OPTION_OLDER_SHA256: Final[str] = "--older-sha256"
_OPTION_FAILING_INSTALLER: Final[str] = "--failing-installer"
_OPTION_FAILING_SHA256: Final[str] = "--failing-sha256"
_OPTION_REJECTING_INSTALLER: Final[str] = "--rejecting-installer"
_OPTION_REJECTING_SHA256: Final[str] = "--rejecting-sha256"
# Each installer given on the command line, with the option of its digest.
_INSTALLER_OPTIONS: Final[tuple[tuple[str, str], ...]] = (
    (_OPTION_NO_RIPGREP_INSTALLER, _OPTION_NO_RIPGREP_SHA256),
    (_OPTION_PREVIOUS_INSTALLER, _OPTION_PREVIOUS_SHA256),
    (_OPTION_OLDER_INSTALLER, _OPTION_OLDER_SHA256),
    (_OPTION_FAILING_INSTALLER, _OPTION_FAILING_SHA256),
    (_OPTION_REJECTING_INSTALLER, _OPTION_REJECTING_SHA256),
)
_UPGRADE_SCENARIOS: Final[frozenset[str]] = frozenset(
    {_SCENARIO_UPGRADE_FROM_PREVIOUS, _SCENARIO_UPGRADE_RUNTIME}
)
_CANCEL_BUTTON: Final[str] = "Cancel"
# Inno's exit code for Cancel pressed before anything is installed.
_CANCELLED_EXIT: Final[int] = 2
_MANUAL_STEP: Final[str] = (
    "/RESETCONFIG followed by choosing Keep my current configuration on the reinstall "
    "page: a wizard interaction, not covered by the silent scenarios; --interactive has a "
    "scenario for it. Run by hand in Windows Sandbox on 2026-09-21: the configuration was "
    "byte for byte unchanged"
)
# The wizard as a user reads it, in English (the run passes /LANG=english). Inno
# names its window classes after its own control types.
_WIZARD_CLASS: Final[str] = "TWizardForm"
_DIALOG_CLASS: Final[str] = "#32770"
_STATIC_CLASS: Final[str] = "TNewStaticText"
_BUTTON_CLASS: Final[str] = "TNewButton"
# Folder fields: Inno 6.7 shows TNewPathEdit, the 6.6 runtime only has TNewEdit.
_EDIT_CLASSES: Final[tuple[str, ...]] = ("TNewPathEdit", "TNewEdit")
_CHECKBOX_CLASS: Final[str] = "TNewCheckBox"
_OPTION_LIST_CLASS: Final[str] = "TNewCheckListBox"
# In English and in French: one scenario reads the wizard in French.
_FINISH_BUTTONS: Final[tuple[str, ...]] = ("Finish", "Terminer")
_FORWARD_BUTTONS: Final[tuple[str, ...]] = (
    "Next",
    "Install",
    "Suivant",
    "Installer",
    *_FINISH_BUTTONS,
)
_REINSTALL_PAGE_TITLE: Final[str] = "Existing Datacron configuration"
_MEMORY_CHECKBOX_LABEL: Final[str] = "Keep the memory in a separate folder"
_RUNBOOK_CHECKBOX_LABEL: Final[str] = "Use a dedicated runbooks folder"
_MEMORY_PAGE_TITLE: Final[str] = "Memory folder"
_RUNBOOK_PAGE_TITLE: Final[str] = "Runbooks folder"
_BACK_BUTTON: Final[str] = "Back"
# Identifiers of the buttons of a Windows message box.
_ANSWER_OK: Final[int] = 1
_ANSWER_YES: Final[int] = 6
# The identifier Windows gives the only button of a box that offers OK alone.
_IDCANCEL: Final[int] = 2
# How long the pictures of one scenario may take altogether.
_PICTURE_SECONDS: Final[float] = 1.0
# The part of it for a page that passes by itself: later pages say more.
_PASSING_PICTURE_SECONDS: Final[float] = 0.3
_PICTURE_NAME_CHARS: Final[int] = 48
_PICTURE_FRENCH_LANGUAGE: Final[str] = "french"
_FRENCH_MEMORY_CHECKBOX_LABEL: Final[str] = "Garder la mémoire dans un dossier séparé"
_FRENCH_RUNBOOK_CHECKBOX_LABEL: Final[str] = "Utiliser un dossier de runbooks dédié"
# What the Setup shortcut runs before the folders.
_SETUP_SHORTCUT: Final[str] = "setup --client all --scope user --protocol"
_ENV_VAULT_ROOT: Final[str] = "DATACRON_VAULT_ROOT"
_ENV_MEMORY_ROOT: Final[str] = "DATACRON_MEMORY_ROOT"
_ENV_WRITE_PATHS: Final[str] = "DATACRON_WRITE_PATHS"
_WRITE_TOOLS_VALUE: Final[str] = "WriteToolsEnabled"
_WRITE_PENDING: Final[str] = "pending"
_REFUSAL_LOG_MARK: Final[str] = "Datacron folder refused:"
_PAGE_STEP_SECONDS: Final[float] = 60
_WIZARD_POLL_SECONDS: Final[float] = 0.2
_LOG_TAIL_LINES: Final[int] = 80
# What the installer log holds around the folder probe of an update.
_PROBE_LOG_MARK: Final[str] = "Datacron folder probe"
# Written only when the payload answered the installer.
_PROBE_STATE_MARK: Final[str] = "Datacron folder probe state:"
_PROBE_LOG_FAILURES: Final[tuple[str, ...]] = (
    "Datacron folder probe failed",
    "Datacron folder probe could not start",
    "Datacron folder probe timed out",
    "Datacron folder resolve failed",
    "Datacron folder refused",
)
if sys.platform == "win32":
    _CREATION_FLAGS = subprocess.CREATE_NO_WINDOW
else:
    _CREATION_FLAGS = 0


class ScenarioError(RuntimeError):
    """Raised when a scenario reaches a conclusion the installer must not allow.

    ``evidence`` carries what the scenario had gathered when it failed, so the
    report keeps it instead of only the error text.
    """

    def __init__(self, message: str, *, evidence: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.evidence = evidence


def installation_guard(allow_install: bool) -> None:
    """Refuse a normal workstation and any existing conventional installation."""
    if os.name != "nt" or not allow_install or os.environ.get(_DISPOSABLE_FLAG) != "1":
        raise RuntimeError("Requires Windows, --allow-install and DATACRON_DISPOSABLE_MACHINE=1")
    if (Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Datacron").exists():
        raise RuntimeError("An existing Datacron installation must not be replaced by this test")
    if sys.platform == "win32":
        import winreg  # noqa: PLC0415

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _STATE_KEY):
                raise RuntimeError("An existing Datacron installer registry entry was found")
        except FileNotFoundError:
            return
    else:
        raise RuntimeError("Installer validation requires Windows")


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _registry_value(key: str, name: str) -> str | None:
    """Return one HKCU string value, or None when the key or value is absent.

    The platform check is what lets this file be type-checked on Linux, where
    ``winreg`` does not exist: the three matrices that run there check every
    line the guard leaves reachable.
    """
    if sys.platform == "win32":
        import winreg  # noqa: PLC0415

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
                value, _kind = winreg.QueryValueEx(handle, name)
        except FileNotFoundError:
            return None
        return str(value)
    raise RuntimeError(_WINDOWS_ONLY)


def _set_registry_string(key: str, name: str, value: str, *, expand: bool = False) -> None:
    """Write one HKCU string value into a key that already exists."""
    if sys.platform == "win32":
        import winreg  # noqa: PLC0415

        kind = winreg.REG_EXPAND_SZ if expand else winreg.REG_SZ
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as handle:
            winreg.SetValueEx(handle, name, 0, kind, value)
        return
    raise RuntimeError(_WINDOWS_ONLY)


def _set_user_path(value: str) -> None:
    _set_registry_string(_ENVIRONMENT_KEY, "Path", value, expand=True)


def _start_menu_shortcut(name: str) -> Path:
    return (
        Path(os.environ["APPDATA"])
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs"
        / "Datacron"
        / f"{name}.lnk"
    )


def _shortcut_arguments(context: Context, shortcut: Path) -> str:
    """Read a shortcut's argument string through the shell's own resolver."""
    script = (
        "$shell = New-Object -ComObject WScript.Shell; "
        f"$shell.CreateShortcut('{shortcut}').Arguments"
    )
    completed = _run_command(
        context, [_POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", script]
    )
    completed.check_returncode()
    return completed.stdout.strip()


@dataclass(frozen=True)
class Context:
    """Everything a scenario needs, and nothing that varies between them."""

    installer: Path
    root: Path
    env: dict[str, str]
    timeout: int
    ripgrep_sha256: str | None = None
    ripgrep_notices_sha256: str | None = None
    no_ripgrep_installer: Path | None = None
    no_ripgrep_sha256: str | None = None
    previous_installer: Path | None = None
    older_installer: Path | None = None
    failing_installer: Path | None = None
    rejecting_installer: Path | None = None
    # When the whole run must be over, on the monotonic clock.
    deadline: float = math.inf
    # The programs of this scenario that had to be stopped.
    stopped: list[dict[str, Any]] = field(default_factory=list)
    scenario: str = ""
    # Keeps the report current while a program runs.
    progress: Callable[[dict[str, Any]], None] | None = None
    # Where the pictures of the wizard go; none are taken without it.
    pictures: Path | None = None
    # Where the program logs are copied; none are kept without it.
    logs: Path | None = None

    def note_progress(self, command: str, log_tail: list[str]) -> None:
        """Hand the report what runs now and the last lines of its log."""
        if self.progress is not None:
            running: dict[str, Any] = {"command": command, "log_tail": log_tail}
            if self.stopped:
                # Copies: the main thread adds keys to a record while another
                # thread writes the report out.
                running["stopped_programs"] = [dict(item) for item in self.stopped]
            self.progress(running)

    def limit(self) -> float:
        """Return the seconds the next step may take, never past the total limit."""
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise ScenarioError("the total time limit of this run is spent")
        return min(self.timeout, remaining)


def _say(text: str) -> None:
    """Print one line at once; a character the output cannot hold is escaped."""
    encoding = sys.stdout.encoding or "utf-8"
    print(text.encode(encoding, "backslashreplace").decode(encoding), flush=True)


def _new_log_copy(context: Context, log: Path | None) -> Path | None:
    """Create the file that keeps the log of one program, or None when none can be.

    Its number follows the files already there, so a log name used again never
    overwrites an earlier copy.
    """
    if context.logs is None or log is None:
        return None
    with contextlib.suppress(OSError):
        context.logs.mkdir(parents=True, exist_ok=True)
        matches = (re.match(r"(\d+)-", path.name) for path in context.logs.iterdir())
        number = max((int(match[1]) for match in matches if match), default=0) + 1
        copy = context.logs / f"{number:03d}-{context.scenario}-{log.name}"
        copy.touch(exist_ok=False)
        return copy
    return None


@contextlib.contextmanager
def _followed(context: Context, command: str, log: Path | None) -> Iterator[None]:
    """Name a program in the live output, and echo and keep its log while it runs.

    The machine may die with the program: what was not printed by then is lost,
    and the report with it.
    """
    _say(f"scenario {context.scenario}: running {command}")
    context.note_progress(command, [])
    tail: deque[str] = deque(maxlen=_LOG_TAIL_LINES)
    offset = 0
    rest = b""
    copy = _new_log_copy(context, log)

    def echo(*, last: bool = False) -> None:
        nonlocal offset, rest
        if log is None:
            return
        try:
            with log.open("rb") as handle:
                handle.seek(offset)
                data = handle.read()
        except OSError:
            return
        offset += len(data)
        if copy is not None and data:
            with contextlib.suppress(OSError), copy.open("ab") as kept:
                kept.write(data)
        *lines, rest = (rest + data).split(b"\n")
        if last and rest:
            lines, rest = [*lines, rest], b""
        if not lines:
            return
        for raw in lines:
            line = raw.decode("utf-8", "replace").lstrip("\ufeff").rstrip("\r")
            tail.append(line)
            _say(f"scenario {context.scenario}: log {line}")
        context.note_progress(command, list(tail))

    done = threading.Event()

    def follow() -> None:
        while not done.wait(_FOLLOW_SECONDS):
            echo()

    thread = threading.Thread(target=follow, daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join(timeout=_DIAGNOSTIC_SECONDS)
        echo(last=True)


def _discard_log(log: Path) -> None:
    """Remove the log of an earlier program, so that only the new one is echoed."""
    with contextlib.suppress(OSError):
        log.unlink(missing_ok=True)


def _process_tree(root: int) -> list[dict[str, Any]]:
    """Return the process ``root`` and its descendants, with their command lines."""
    script = (
        "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,CommandLine,"
        "@{n='Created';e={$_.CreationDate.Ticks}} | ConvertTo-Json -Compress"
    )
    completed = subprocess.run(  # noqa: S603 - fixed interpreter and script
        [_POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=True,
        timeout=_DIAGNOSTIC_SECONDS,
        creationflags=_CREATION_FLAGS,
    )
    return _descendants(json.loads(completed.stdout), root, os.getpid())


def _descendants(
    processes: list[dict[str, Any]], root: int, this_script: int
) -> list[dict[str, Any]]:
    """Keep ``root`` and what it started.

    Windows keeps the parent id of a process whose parent is gone, and gives ids
    again: only a process created after its parent counts. When ``root`` has
    already exited, the creation of this script is the floor.
    """
    created = {item["ProcessId"]: item["Created"] or 0 for item in processes}
    wanted = {root: created.get(root, created.get(this_script, 0))}
    while True:
        found = {
            item["ProcessId"]: created[item["ProcessId"]]
            for item in processes
            if item["ProcessId"] not in wanted
            and item["ParentProcessId"] in wanted
            and created[item["ProcessId"]] >= wanted[item["ParentProcessId"]]
        }
        if not found:
            return [item for item in processes if item["ProcessId"] in wanted]
        wanted |= found


def _window_texts(desktop: Desktop, processes: set[int]) -> list[dict[str, Any]]:
    """Describe every setup window or box, and every window of ``processes``."""
    windows = []
    for window, process in desktop.top_windows():
        if window.class_name not in (_WIZARD_CLASS, _DIALOG_CLASS) and process not in processes:
            continue
        windows.append(
            {
                "class": window.class_name,
                "title": window.text,
                "process": process,
                "texts": [
                    f"{control.class_name}: {control.text}"
                    for control in desktop.children(window.handle)
                    # An empty folder field is what a refusal is about.
                    if control.visible and (control.text or control.class_name in _EDIT_CLASSES)
                ],
            }
        )
    return windows


def _stop_tree(process: subprocess.Popen[bytes]) -> None:
    """Stop a program this run started, and everything it started itself.

    Setup runs as two processes and datacron as two more: stopping the first one
    alone would leave the others running beside the next scenario.
    """
    taskkill = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / "taskkill.exe"
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(  # noqa: S603 - fixed program, a process id of this run
            [str(taskkill), "/T", "/F", "/PID", str(process.pid)],
            capture_output=True,
            check=False,
            timeout=_DIAGNOSTIC_SECONDS,
            creationflags=_CREATION_FLAGS,
        )
    if process.poll() is None:
        process.kill()
    process.wait(timeout=_DIAGNOSTIC_SECONDS)


@contextlib.contextmanager
def _awaited_ends(processes: list[int]) -> Iterator[list[int]]:
    """Wait, after the block that stops them, until ``processes`` have ended.

    Windows ends a stopped process after the call that stopped it has returned,
    so it can still write a file. Each handle is opened before the stop, which
    keeps its id from being given to another process. The list yielded receives
    the ids still running at the deadline.
    """
    running: list[int] = []
    if sys.platform == "win32":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        synchronize = 0x00100000
        held: list[tuple[int, int]] = []
        try:
            for process in processes:
                handle = kernel32.OpenProcess(synchronize, False, process)
                if handle:
                    held.append((process, handle))
            yield running
            deadline = time.monotonic() + _DIAGNOSTIC_SECONDS
            for process, handle in held:
                left = max(0, int((deadline - time.monotonic()) * 1000))
                if kernel32.WaitForSingleObject(handle, left) != 0:  # not WAIT_OBJECT_0
                    running.append(process)
        finally:
            for _process, handle in held:
                kernel32.CloseHandle(handle)
    else:
        yield running


def _describe_and_stop(
    context: Context,
    process: subprocess.Popen[bytes],
    command: str,
    log: Path | None,
    reason: str,
) -> dict[str, Any]:
    """Record what a program that does not finish shows, then stop its tree.

    It is printed before anything is stopped, since the report may never be
    collected. A description that cannot be obtained is noted and never keeps
    the program running.
    """
    record: dict[str, Any] = {"command": command, "reason": reason, "log_tail": []}
    context.stopped.append(record)
    named = f"scenario {context.scenario}:"
    tree: list[dict[str, Any]] = []
    try:
        _say(f"{named} {reason}: {command}")
        if log is not None:
            try:
                record["log_tail"] = _log_tail(log)
            except OSError as exc:
                record["log_error"] = repr(exc)
                _say(f"{named} the log could not be read: {exc!r}")
        for line in record["log_tail"]:
            _say(f"{named} last log line: {line}")
        try:
            tree = _process_tree(process.pid)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            record["processes_error"] = repr(exc)
        record["processes"] = tree
        for item in tree:
            _say(f"{named} process {item['ProcessId']}: {item.get('CommandLine')}")
        try:
            record["windows"] = _window_texts(_desktop(), {item["ProcessId"] for item in tree})
        except (OSError, RuntimeError) as exc:
            record["windows_error"] = repr(exc)
        for window in record.get("windows", []):
            _say(f"{named} window {window['title']!r}: {window['texts']}")
        context.note_progress(command, record["log_tail"])
    finally:
        others = [item["ProcessId"] for item in tree if item["ProcessId"] != process.pid]
        with _awaited_ends(others) as running:
            _stop_tree(process)
            # A child whose parent had already exited is not reached through the tree.
            for other in others:
                with contextlib.suppress(OSError):
                    os.kill(other, signal.SIGTERM)
        if running:
            record["still_running"] = running
            _say(f"{named} still running after {_DIAGNOSTIC_SECONDS} s: processes {running}")
    return record


def _run_command(
    context: Context,
    command: str | list[str],
    *,
    log: Path | None = None,
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
    encoding: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run one program of this check to its end, without raising on its code.

    Its output goes to files, not pipes: a surviving child holding a pipe would
    keep this script waiting after the limit.
    """
    seconds = context.limit()
    shown = command if isinstance(command, str) else " ".join(command)
    with (
        tempfile.TemporaryFile() as out,
        tempfile.TemporaryFile() as err,
        _followed(context, shown, log),
    ):
        process = subprocess.Popen(  # noqa: S603 - hash-verified candidate on a disposable host
            command,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            env=context.env if env is None else env,
            cwd=cwd,
            creationflags=_CREATION_FLAGS,
        )
        try:
            code = process.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            reason = f"did not finish in {seconds:.0f} s"
            record = _describe_and_stop(context, process, shown, log, reason)
            for name, stream in (("stdout", out), ("stderr", err)):
                stream.seek(0)
                record[name] = _excerpt(stream.read().decode("utf-8", "replace"))
            raise ScenarioError(f"{reason}: {shown}", evidence=record) from None
        texts = []
        for stream in (out, err):
            stream.seek(0)
            raw = stream.read().decode(encoding or locale.getpreferredencoding(False), "replace")
            texts.append(raw.replace("\r\n", "\n"))
    return subprocess.CompletedProcess(command, code, texts[0], texts[1])


def _install(
    context: Context,
    *,
    destination: Path,
    vault_argument: str,
    extra: tuple[str, ...] = (),
) -> subprocess.CompletedProcess[str]:
    """Run one silent installation, returning its result without raising.

    The command line is built as text rather than as a list because three of
    these scenarios are about how the vault path survives quoting, and a list
    would hand that decision to Python instead of measuring the installer.
    """
    log = destination.with_suffix(".log")
    _discard_log(log)
    parts = [
        f'"{context.installer}"',
        *_SILENT,
        f'/LOG="{log}"',
        f'/DIR="{destination}"',
        vault_argument,
        *extra,
    ]
    return _run_command(context, " ".join(parts), log=log)


def _uninstall(context: Context, destination: Path) -> int:
    """Uninstall and wait for it to finish, which the exit code does not say.

    Inno's uninstaller copies itself into the temporary directory and relaunches
    from there, so the process started here returns before anything has been
    removed. Waiting on it alone made every scenario hand the next one a
    recorded vault, and reported the leftover as the installer's doing.
    """
    return _uninstall_settled(context, destination)[0]


def _uninstall_settled(context: Context, destination: Path) -> tuple[int, bool]:
    """Uninstall as ``_uninstall`` does, and also say whether the wait succeeded.

    A scenario that checks what the uninstaller removed must tell a leftover
    from a wait that simply ran out: the first is the installer's doing, the
    second is a slow machine. ``False`` is also returned when there was no
    uninstaller to run.
    """
    uninstaller = destination / "unins000.exe"
    if not uninstaller.is_file():
        return -1, False
    log = destination.with_suffix(".uninstall.log")
    command = " ".join([f'"{uninstaller}"', *_SILENT, f'/LOG="{log}"'])
    seconds = context.limit()
    _discard_log(log)
    with _followed(context, command, log):
        process = subprocess.Popen(  # noqa: S603 - the uninstaller this run installed
            command, env=context.env, creationflags=_CREATION_FLAGS
        )
        try:
            code = process.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            reason = f"did not finish in {seconds:.0f} s"
            record = _describe_and_stop(context, process, command, log, reason)
            raise ScenarioError(f"{reason}: {command}", evidence=record) from None
        settled = _wait_until_removed(destination, min(context.timeout, _UNINSTALL_SETTLE_SECONDS))
        # The copy that does the removal outlives the process started here.
        if not settled and len(_surviving_tree(process.pid)) > 0:
            _describe_and_stop(context, process, command, log, "the removal did not finish")
    return code, settled


def _surviving_tree(root: int) -> list[dict[str, Any]]:
    """Return what still runs below ``root``; nothing when that cannot be asked."""
    try:
        return [item for item in _process_tree(root) if item["ProcessId"] != root]
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return []


def _wait_until_removed(destination: Path, seconds: int) -> bool:
    """Poll until the executable and the registry entry are both gone."""
    deadline = time.monotonic() + seconds
    while True:
        footprint = _footprint(destination)
        if not footprint["executable"] and footprint["recorded_vault"] is None:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(_POLL_INTERVAL_SECONDS)


def _footprint(destination: Path) -> dict[str, Any]:
    """Describe what an installation left behind, for evidence and for refusals.

    A refusal that names only "something was installed" cannot be acted on: the
    executable and the registry entry are written at different moments by
    different code, and only one of them says which.
    """
    return {
        "executable": (destination / "datacron.exe").is_file(),
        "recorded_vault": _registry_value(_STATE_KEY, _VAULT_VALUE),
        "path_receipt": _registry_value(_STATE_KEY, _PATH_RECEIPT_VALUE),
    }


def _installed_anything(destination: Path) -> bool:
    footprint = _footprint(destination)
    return bool(footprint["executable"]) or footprint["recorded_vault"] is not None


def _forget_installer_state() -> dict[str, Any]:
    """Drop leftover installer state so each scenario starts from a known machine.

    HKCU is the one thing the scenarios share. A scenario that fails mid-way, or
    an uninstall that does not reach its last step, otherwise decides the verdict
    of every scenario after it. What was there is returned rather than discarded.
    """
    before: dict[str, Any] = {
        "recorded_vault": _registry_value(_STATE_KEY, _VAULT_VALUE),
        "path_receipt": _registry_value(_STATE_KEY, _PATH_RECEIPT_VALUE),
    }
    if sys.platform == "win32":
        import winreg  # noqa: PLC0415

        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, _STATE_KEY)
        except FileNotFoundError:
            pass
        except OSError:
            before["could_not_be_removed"] = True
    return before


def _expected_shortcut_arguments(destination: Path, subcommand: str, vault: str) -> str:
    executable = destination / "datacron.exe"
    return f'/s /k ""{executable}" {subcommand} --vault "{vault}""'


def _status_through_the_shortcut(context: Context, arguments: str) -> str:
    """Run what the shortcut runs, with /c so it terminates, and return its output."""
    command = "cmd.exe " + arguments.replace("/s /k", "/s /c", 1)
    completed = _run_command(context, command)
    return completed.stdout + completed.stderr


def _reported_vault_root(output: str) -> str | None:
    """Return the vault root ``datacron status`` printed, if it printed one."""
    for line in output.splitlines():
        stripped = line.strip()
        if stripped.startswith("vault_root:"):
            return stripped.split(":", 1)[1].strip()
    return None


def scenario_ampersand_vault(context: Context) -> dict[str, Any]:
    """An ampersand in a space-free vault path must not reach cmd unquoted.

    AddQuotes only quotes a path containing a space, so ``C:\\notes&more`` was
    passed bare and cmd ran whatever followed the ampersand as a second command,
    from a shortcut this installer wrote into the Start menu.
    """
    vault = context.root / "notes&more"
    vault.mkdir()
    destination = context.root / "app-ampersand"
    evidence: dict[str, Any] = {"vault": str(vault), "shortcuts": {}}
    try:
        installed = _install(context, destination=destination, vault_argument=f'/VAULT="{vault}"')
        if installed.returncode != 0:
            raise ScenarioError(f"the installation failed with exit code {installed.returncode}")
        for name, subcommand in (
            ("Datacron Status", "status"),
            ("Datacron Setup", _SETUP_SHORTCUT),
        ):
            shortcut = _start_menu_shortcut(name)
            arguments = _shortcut_arguments(context, shortcut)
            expected = _expected_shortcut_arguments(destination, subcommand, str(vault))
            if arguments != expected:
                raise ScenarioError(f"{name} carries {arguments!r}, expected {expected!r}")
            evidence["shortcuts"][name] = arguments
        output = _status_through_the_shortcut(
            context, _expected_shortcut_arguments(destination, "status", str(vault))
        )
        reached = _reported_vault_root(output)
        evidence["status_reported_vault_root"] = reached
        if reached is None:
            raise ScenarioError(f"the shortcut command line produced no status: {output[:400]!r}")
        # The temporary directory can be handed to the installer in its 8.3 form,
        # and the binary prints the resolved path, so the two spellings differ on
        # everything but the part this measures: whether the name survived the
        # ampersand, or cmd cut the command line there and ran the rest.
        if not reached.casefold().endswith(vault.name.casefold()):
            raise ScenarioError(f"the vault reached the binary as {reached!r}, not {vault.name!r}")
    finally:
        evidence["uninstall_exit_code"] = _uninstall(context, destination)
    return evidence


def scenario_trailing_backslash(context: Context) -> dict[str, Any]:
    """A path ending in a backslash escapes the closing quote of every command."""
    vault = context.root / "trailing"
    vault.mkdir()
    destination = context.root / "app-trailing"
    evidence: dict[str, Any] = {"vault_as_typed": f"{vault}\\"}
    try:
        installed = _install(context, destination=destination, vault_argument=f'/VAULT="{vault}\\"')
        if installed.returncode != 0:
            raise ScenarioError(f"the installation failed with exit code {installed.returncode}")
        recorded = _registry_value(_STATE_KEY, _VAULT_VALUE)
        if recorded != str(vault):
            raise ScenarioError(f"the recorded vault is {recorded!r}, expected {str(vault)!r}")
        evidence["recorded_vault"] = recorded
        for name, subcommand in (
            ("Datacron Status", "status"),
            ("Datacron Setup", _SETUP_SHORTCUT),
        ):
            arguments = _shortcut_arguments(context, _start_menu_shortcut(name))
            expected = _expected_shortcut_arguments(destination, subcommand, str(vault))
            if arguments != expected:
                raise ScenarioError(f"{name} carries {arguments!r}, expected {expected!r}")
        evidence["shortcuts_normalized"] = True
    finally:
        evidence["uninstall_exit_code"] = _uninstall(context, destination)
    return evidence


def scenario_quote_in_vault_path(context: Context) -> dict[str, Any]:
    """A path carrying a double quote cannot be quoted safely and is refused.

    Delivering one is the hard part, and the reason the refusal exists at all:
    a quote is what the Windows command line uses to delimit, so the three
    spellings below may each be consumed before the installer sees anything. An
    attempt that arrives without its quote proves nothing either way, and says
    so rather than passing; the wizard's directory box remains the way a user
    reaches this, and that stays manual.
    """
    attempts: list[dict[str, Any]] = []
    for index, spelling in enumerate(
        (
            '/VAULT="C:\\data\\qu""ote"',
            '/VAULT=C:\\data\\qu\\"ote',
            '/VAULT="C:\\data\\qu\\"ote"',
        )
    ):
        destination = context.root / f"app-quoted-{index}"
        try:
            installed = _install(context, destination=destination, vault_argument=spelling)
        except ScenarioError:
            _uninstall(context, destination)
            raise
        footprint = _footprint(destination)
        recorded = footprint["recorded_vault"]
        delivered = recorded is not None and '"' in recorded
        attempts.append(
            {
                "argument": spelling,
                "exit_code": installed.returncode,
                "footprint": footprint,
                "quote_reached_the_installer": delivered,
            }
        )
        if installed.returncode == 0 or footprint["executable"]:
            _uninstall(context, destination)
        _forget_installer_state()
        if delivered:
            if installed.returncode == 0:
                raise ScenarioError(
                    f"the installer accepted the vault path {recorded!r}: {attempts[-1]}"
                )
            return {"refused": True, "attempts": attempts}
    return {
        "refused": None,
        "inconclusive": True,
        "attempts": attempts,
        "note": (
            "no command line spelling delivers a double quote; the wizard route was run by "
            "hand on 2026-09-21 and Inno's own directory page refuses the character first"
        ),
    }


def scenario_user_path_entry_is_preserved(context: Context) -> dict[str, Any]:
    """Uninstall must not delete a PATH entry the user wrote themselves."""
    destination = context.root / "app-path"
    before = _registry_value(_ENVIRONMENT_KEY, "Path") or ""
    hand_written = f"{before};{destination}" if before else str(destination)
    _set_user_path(hand_written)

    vault = context.root / "path-vault"
    vault.mkdir()
    try:
        try:
            installed = _install(
                context, destination=destination, vault_argument=f'/VAULT="{vault}"'
            )
            if installed.returncode != 0:
                raise ScenarioError(
                    f"the installation failed with exit code {installed.returncode}"
                )
            receipt = _registry_value(_STATE_KEY, _PATH_RECEIPT_VALUE)
        finally:
            uninstall_code = _uninstall(context, destination)
        after = _registry_value(_ENVIRONMENT_KEY, "Path") or ""
    finally:
        _set_user_path(before)
    if str(destination).casefold() not in after.casefold():
        raise ScenarioError("uninstalling removed a PATH entry the installer did not add")
    return {
        "receipt_written_by_installer": receipt,
        "uninstall_exit_code": uninstall_code,
        "entry_survived_uninstall": True,
    }


def scenario_superseded_unregistration_warns(context: Context) -> dict[str, Any]:
    """A failed unregistration of a superseded vault is a warning, not exit 20.

    Only the files inside the superseded folder are unregistered, so the failure
    is provoked there: a project configuration that is not JSON.
    """
    first_vault = context.root / "first-vault"
    first_vault.mkdir()
    destination = context.root / "app-superseded"
    evidence: dict[str, Any] = {}
    try:
        first = _install(context, destination=destination, vault_argument=f'/VAULT="{first_vault}"')
        if first.returncode != 0:
            raise ScenarioError(f"the first installation failed with exit code {first.returncode}")
        superseded = _vault_folder(context, "superseded-vault")
        (superseded / ".mcp.json").write_text("{ not json", encoding="utf-8")
        _set_registry_string(_STATE_KEY, _VAULT_VALUE, str(superseded))
        evidence["superseded_vault"] = str(superseded)

        second_vault = context.root / "second-vault"
        second_vault.mkdir()
        second = _install(
            context, destination=destination, vault_argument=f'/VAULT="{second_vault}"'
        )
        evidence["exit_code"] = second.returncode
        log = destination.with_suffix(".log")
        text = log.read_text(encoding="utf-8", errors="replace") if log.is_file() else ""
        evidence["unregistration_failed"] = "old-vault unregistration returned exit code" in text
        evidence["reported_as_warning"] = "Datacron post-install warning" in text
        if second.returncode != 0:
            raise ScenarioError(f"a superseded vault left the install at exit {second.returncode}")
        if not evidence["unregistration_failed"]:
            raise ScenarioError(
                "the unregistration did not fail, so the warning path was not measured"
            )
        if not evidence["reported_as_warning"]:
            raise ScenarioError("the failed unregistration was not reported as a warning")
    finally:
        evidence["uninstall_exit_code"] = _uninstall(context, destination)
    return evidence


def _entry_vault(config: Path) -> str | None:
    """Return the vault the Datacron entry of a JSON client configuration names."""
    if not config.is_file():
        return None
    servers = json.loads(config.read_text(encoding="utf-8")).get("mcpServers", {})
    value = servers.get("datacron", {}).get("env", {}).get(_ENV_VAULT_ROOT)
    return None if value is None else str(value)


def _entry_memory(config: Path) -> str | None:
    """Return the memory folder the Datacron entry of a JSON configuration names."""
    servers = json.loads(config.read_text(encoding="utf-8")).get("mcpServers", {})
    value = servers.get("datacron", {}).get("env", {}).get(_ENV_MEMORY_ROOT)
    return None if value is None else str(value)


def _entry_writes(config: Path) -> str | None:
    """Return the folders the Datacron entry of a JSON configuration may write."""
    if not config.is_file():
        return None
    servers = json.loads(config.read_text(encoding="utf-8")).get("mcpServers", {})
    value = servers.get("datacron", {}).get("env", {}).get(_ENV_WRITE_PATHS)
    return None if value is None else str(value)


def _edit_entry(config: Path, name: str, value: str) -> None:
    """Change one variable of the Datacron entry, as another program would."""
    content = json.loads(config.read_text(encoding="utf-8"))
    content["mcpServers"]["datacron"].setdefault("env", {})[name] = value
    config.write_text(json.dumps(content, indent=2), encoding="utf-8")


@contextlib.contextmanager
def _cursor_assistant() -> Iterator[Path]:
    """Give setup one assistant to write, on a machine that has none."""
    cursor = Path.home() / ".cursor"
    created = not cursor.exists()
    cursor.mkdir(exist_ok=True)
    try:
        yield cursor / "mcp.json"
    finally:
        if created:
            shutil.rmtree(cursor, ignore_errors=True)


def scenario_refused_folder_change_keeps_the_previous_one(context: Context) -> dict[str, Any]:
    """A setup refused after a change of folder leaves the assistants and the record alone."""
    kept = _vault_folder(context, "kept-vault")
    refused = _vault_folder(context, "refused-vault")
    outside = _vault_folder(context, "outside-runbooks")
    # One assistant for setup to write, on a machine that has none.
    cursor = Path.home() / ".cursor"
    created = not cursor.exists()
    cursor.mkdir(exist_ok=True)
    destination = context.root / "app-refused-change"
    try:
        first = _install(context, destination=destination, vault_argument=f'/VAULT="{kept}"')
        if first.returncode != 0:
            raise ScenarioError(f"the first installation failed with exit code {first.returncode}")
        second = _install(
            context,
            destination=destination,
            vault_argument=f'/VAULT="{refused}"',
            extra=(f'/RUNBOOKVAULT="{outside}"',),
        )
        recorded = _registry_value(_STATE_KEY, _VAULT_VALUE)
        named = _entry_vault(cursor / "mcp.json")
        evidence = {"exit_code": second.returncode, "recorded": recorded, "entry": named}
        if second.returncode != _SETUP_FAILED_EXIT:
            raise ScenarioError("setup did not refuse the folders", evidence=evidence)
        for label, value in (("recorded folder", recorded), ("assistant entry", named)):
            if value is None or not _same_location(Path(value), kept):
                raise ScenarioError(f"the {label} moved to {value!r}", evidence=evidence)
    finally:
        _uninstall(context, destination)
        if created:
            shutil.rmtree(cursor, ignore_errors=True)
    return evidence


def scenario_silent_without_vault(context: Context) -> dict[str, Any]:
    """A silent install with no /VAULT must fail without waiting on a message box."""
    destination = context.root / "app-novault"
    log = destination.with_suffix(".log")
    command = " ".join(
        [f'"{context.installer}"', *_SILENT, f'/LOG="{log}"', f'/DIR="{destination}"']
    )
    try:
        completed = _run_command(context, command, log=log)
    except ScenarioError:
        _uninstall(context, destination)
        raise
    footprint = _footprint(destination)
    if completed.returncode == 0:
        _uninstall(context, destination)
        raise ScenarioError("a silent install without /VAULT reported success")
    if footprint["executable"]:
        _uninstall(context, destination)
        raise ScenarioError(f"the refusal installed the application: {footprint}")
    return {
        "exit_code": completed.returncode,
        "returned_within_timeout": True,
        "footprint": footprint,
    }


@dataclass(frozen=True)
class Control:
    """One window of the running wizard, as read at the time of the call."""

    handle: int
    class_name: str
    text: str
    visible: bool = True
    enabled: bool = True
    # Distance from the top of the screen: the heading of a page is the highest text.
    top: int = 0

    @property
    def label(self) -> str:
        """Return the text without the accelerator marker."""
        return self.text.replace("&", "").strip(" >")


class Desktop(Protocol):
    """The few window operations the wizard driver needs; tests supply a fake."""

    def top_windows(self) -> list[tuple[Control, int]]:
        """Return the visible top-level windows with the id of their process."""

    def children(self, handle: int) -> list[Control]:
        """Return every descendant window of ``handle``."""

    def click(self, control: Control) -> None:
        """Post the click notification of a button or check box."""

    def set_text(self, control: Control, value: str) -> None:
        """Replace the text of an edit field."""

    def answer(self, box: Control, choice: int) -> None:
        """Post the press of one button of a message box."""

    def is_checked(self, control: Control) -> bool:
        """Tell whether a check box is ticked."""

    def choose_option(self, control: Control, index: int) -> None:
        """Select one radio entry of an option list."""


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _WM_SETTEXT: Final[int] = 0x000C
    _WM_GETTEXT: Final[int] = 0x000D
    _WM_KEYDOWN: Final[int] = 0x0100
    _WM_KEYUP: Final[int] = 0x0101
    _WM_COMMAND: Final[int] = 0x0111
    # The message box may be a task dialog, which takes its own message.
    _TDM_CLICK_BUTTON: Final[int] = 0x0400 + 102
    _BM_GETCHECK: Final[int] = 0x00F0
    _LB_SETCURSEL: Final[int] = 0x0186
    _VK_SPACE: Final[int] = 0x20
    _SMTO_ABORTIFHUNG: Final[int] = 0x0002
    _MESSAGE_TIMEOUT_MS: Final[int] = 5000
    _TEXT_CHARS: Final[int] = 4096

    class _Win32Desktop:
        """Standard library only: the wizard's controls are ordinary windows."""

        def __init__(self) -> None:
            self._user32 = ctypes.WinDLL("user32", use_last_error=True)
            self._callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
            self._user32.EnumWindows.argtypes = [self._callback, wintypes.LPARAM]
            self._user32.EnumChildWindows.argtypes = [
                wintypes.HWND,
                self._callback,
                wintypes.LPARAM,
            ]
            self._user32.SendMessageTimeoutW.argtypes = [
                wintypes.HWND,
                wintypes.UINT,
                wintypes.WPARAM,
                ctypes.c_void_p,
                wintypes.UINT,
                wintypes.UINT,
                ctypes.POINTER(ctypes.c_size_t),
            ]
            self._user32.PostMessageW.argtypes = [
                wintypes.HWND,
                wintypes.UINT,
                wintypes.WPARAM,
                wintypes.LPARAM,
            ]
            self._user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
            self._user32.IsWindowVisible.argtypes = [wintypes.HWND]
            self._user32.IsWindowEnabled.argtypes = [wintypes.HWND]
            self._user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
            self._user32.GetDlgItem.argtypes = [wintypes.HWND, ctypes.c_int]
            self._user32.GetDlgItem.restype = wintypes.HWND
            self._user32.GetParent.argtypes = [wintypes.HWND]
            self._user32.GetParent.restype = wintypes.HWND
            self._user32.GetWindowThreadProcessId.argtypes = [
                wintypes.HWND,
                ctypes.POINTER(wintypes.DWORD),
            ]

        def _send(self, handle: int, message: int, wparam: int, lparam: object) -> int:
            result = ctypes.c_size_t(0)
            self._user32.SendMessageTimeoutW(
                handle,
                message,
                wparam,
                lparam,
                _SMTO_ABORTIFHUNG,
                _MESSAGE_TIMEOUT_MS,
                ctypes.byref(result),
            )
            return int(result.value)

        def _control(self, handle: int) -> Control:
            name = ctypes.create_unicode_buffer(256)
            self._user32.GetClassNameW(handle, name, len(name))
            text = ctypes.create_unicode_buffer(_TEXT_CHARS)
            self._send(handle, _WM_GETTEXT, len(text), ctypes.cast(text, ctypes.c_void_p))
            area = wintypes.RECT()
            self._user32.GetWindowRect(handle, ctypes.byref(area))
            return Control(
                handle,
                name.value,
                text.value,
                visible=bool(self._user32.IsWindowVisible(handle)),
                enabled=bool(self._user32.IsWindowEnabled(handle)),
                top=int(area.top),
            )

        def _handles(self, parent: int | None) -> list[int]:
            found: list[int] = []

            def collect(handle: int, _parameter: int) -> bool:
                found.append(handle)
                return True

            callback = self._callback(collect)
            if parent is None:
                self._user32.EnumWindows(callback, 0)
            else:
                self._user32.EnumChildWindows(parent, callback, 0)
            return found

        def top_windows(self) -> list[tuple[Control, int]]:
            windows: list[tuple[Control, int]] = []
            for handle in self._handles(None):
                if not self._user32.IsWindowVisible(handle):
                    continue
                process = wintypes.DWORD(0)
                self._user32.GetWindowThreadProcessId(handle, ctypes.byref(process))
                windows.append((self._control(handle), int(process.value)))
            return windows

        def children(self, handle: int) -> list[Control]:
            return [self._control(child) for child in self._handles(handle)]

        def click(self, control: Control) -> None:
            # Posted, never sent: a click can open a message box, and a sent
            # message would not return before that box is closed.
            parent = self._user32.GetParent(control.handle)
            self._user32.PostMessageW(parent, _WM_COMMAND, 0, control.handle)

        def answer(self, box: Control, choice: int) -> None:
            # A box with OK alone gives that button IDCANCEL and ignores IDOK.
            command = choice
            if choice == _ANSWER_OK and not self._user32.GetDlgItem(box.handle, choice):
                command = _IDCANCEL
            # A plain message box ignores the first, a task dialog closes on it.
            self._user32.PostMessageW(box.handle, _TDM_CLICK_BUTTON, choice, 0)
            self._user32.PostMessageW(box.handle, _WM_COMMAND, command, 0)

        def set_text(self, control: Control, value: str) -> None:
            buffer = ctypes.create_unicode_buffer(value)
            self._send(control.handle, _WM_SETTEXT, 0, ctypes.cast(buffer, ctypes.c_void_p))

        def is_checked(self, control: Control) -> bool:
            return self._send(control.handle, _BM_GETCHECK, 0, None) == 1

        def choose_option(self, control: Control, index: int) -> None:
            self._send(control.handle, _LB_SETCURSEL, index, None)
            self._user32.PostMessageW(control.handle, _WM_KEYDOWN, _VK_SPACE, 0)
            self._user32.PostMessageW(control.handle, _WM_KEYUP, _VK_SPACE, 0)


def _desktop() -> Desktop:
    if sys.platform == "win32":
        return _Win32Desktop()
    raise RuntimeError(_WINDOWS_ONLY)


if sys.platform == "win32":
    # PrintWindow draws what the window composes itself, not only its GDI parts.
    _PW_RENDERFULLCONTENT: Final[int] = 2
    _BITMAP_HEADER_BYTES: Final[int] = 40

    class _BitmapInfo(ctypes.Structure):
        _fields_ = (
            ("size", wintypes.DWORD),
            ("width", wintypes.LONG),
            ("height", wintypes.LONG),
            ("planes", wintypes.WORD),
            ("bits", wintypes.WORD),
            ("compression", wintypes.DWORD),
            ("image_bytes", wintypes.DWORD),
            ("x_per_metre", wintypes.LONG),
            ("y_per_metre", wintypes.LONG),
            ("colours", wintypes.DWORD),
            ("important", wintypes.DWORD),
        )

    def _window_pixels(handle: int) -> tuple[int, int, bytes]:
        """Return the size of a window and its pixels, top row first, as BGRA."""
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.GetDC.argtypes = [wintypes.HWND]
        user32.GetDC.restype = wintypes.HDC
        user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
        gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        gdi32.CreateCompatibleDC.restype = wintypes.HDC
        gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
        gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        gdi32.SelectObject.restype = wintypes.HGDIOBJ
        gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        gdi32.DeleteDC.argtypes = [wintypes.HDC]
        gdi32.GetDIBits.argtypes = [
            wintypes.HDC,
            wintypes.HBITMAP,
            wintypes.UINT,
            wintypes.UINT,
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.UINT,
        ]
        area = wintypes.RECT()
        if not user32.GetWindowRect(handle, ctypes.byref(area)):
            raise OSError("the window has no rectangle")
        width, height = area.right - area.left, area.bottom - area.top
        if width <= 0 or height <= 0:
            raise OSError(f"the window measures {width} x {height}")
        screen = user32.GetDC(None)
        memory = gdi32.CreateCompatibleDC(screen)
        bitmap = gdi32.CreateCompatibleBitmap(screen, width, height)
        try:
            before = gdi32.SelectObject(memory, bitmap)
            drawn = user32.PrintWindow(handle, memory, _PW_RENDERFULLCONTENT)
            # A bitmap is read once no device context holds it.
            gdi32.SelectObject(memory, before)
            if not drawn:
                raise OSError("the window could not be drawn")
            # A negative height asks for the top row first.
            info = _BitmapInfo(_BITMAP_HEADER_BYTES, width, -height, 1, 32)
            pixels = ctypes.create_string_buffer(width * height * 4)
            if gdi32.GetDIBits(memory, bitmap, 0, height, pixels, ctypes.byref(info), 0) != height:
                raise OSError("the pixels of the window could not be read")
            return width, height, pixels.raw
        finally:
            gdi32.DeleteObject(bitmap)
            gdi32.DeleteDC(memory)
            user32.ReleaseDC(None, screen)


def _grab_window(handle: int) -> tuple[int, int, bytes]:
    if sys.platform == "win32":
        return _window_pixels(handle)
    raise RuntimeError(_WINDOWS_ONLY)


def _png(width: int, height: int, pixels: bytes) -> bytes:
    """Write BGRA rows, top first, as a PNG picture without transparency."""
    if len(pixels) != width * height * 4:
        raise ValueError(f"{len(pixels)} bytes do not make {width} x {height} pixels")
    colours = bytearray(width * height * 3)
    colours[0::3] = pixels[2::4]
    colours[1::3] = pixels[1::4]
    colours[2::3] = pixels[0::4]
    stride = width * 3
    # Each row of a PNG starts with the filter it was written with: none here.
    rows = b"".join(b"\x00" + colours[top : top + stride] for top in range(0, len(colours), stride))

    def chunk(kind: bytes, data: bytes) -> bytes:
        checked = kind + data
        return len(data).to_bytes(4, "big") + checked + zlib.crc32(checked).to_bytes(4, "big")

    header = width.to_bytes(4, "big") + height.to_bytes(4, "big") + bytes((8, 2, 0, 0, 0))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows, 1))
        + chunk(b"IEND", b"")
    )


def _picture_slug(text: str) -> str:
    """Turn a heading into a part of a file name."""
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", plain.lower()).strip("-")
    return slug[:_PICTURE_NAME_CHARS].rstrip("-") or "untitled"


class Camera:
    """Keep a picture of the windows a scenario goes through.

    A picture is a convenience: one that cannot be taken is noted, and all of
    them together never cost a scenario more than their budget.
    """

    def __init__(
        self,
        folder: Path,
        scenario: str,
        *,
        grab: Callable[[int], tuple[int, int, bytes]] = _grab_window,
        seconds: float = _PICTURE_SECONDS,
    ) -> None:
        self._folder = folder
        self._scenario = scenario
        self._grab = grab
        self._left = seconds
        self.records: list[dict[str, str]] = []

    def shoot(self, handle: int, name: str, *, at_most: float | None = None) -> None:
        """Save one window under the next number of this scenario.

        ``at_most`` keeps one picture from spending the time left for the others.
        """
        file_name = f"{self._scenario}-{len(self.records) + 1:02d}-{_picture_slug(name)}.png"
        record = {"picture": file_name}
        self.records.append(record)
        if self._left <= 0:
            record["error"] = "not taken: the time for pictures is spent"
            return
        failure: list[str] = []

        def take() -> None:
            try:
                width, height, pixels = self._grab(handle)
                self._folder.mkdir(parents=True, exist_ok=True)
                (self._folder / file_name).write_bytes(_png(width, height, pixels))
            except Exception as exc:
                failure.append(f"{type(exc).__name__}: {exc}")

        # A window that stopped answering holds whoever asks it to draw itself.
        thread = threading.Thread(target=take, daemon=True)
        started = time.monotonic()
        allowed = self._left if at_most is None else min(at_most, self._left)
        thread.start()
        thread.join(timeout=allowed)
        spent = time.monotonic() - started
        # A wait can end a moment early: a time out costs all it was allowed.
        self._left -= allowed if thread.is_alive() else spent
        if thread.is_alive():
            record["error"] = "not taken in time"
        elif failure:
            record["error"] = failure[0]
        if "error" in record:
            _say(f"scenario {self._scenario}: picture {file_name}: {record['error']}")


class Wizard:
    """Drive one visible setup, waiting on what it shows rather than on the clock."""

    def __init__(
        self,
        desktop: Desktop,
        running: Callable[[], bool],
        *,
        timeout: float,
        step: float = _PAGE_STEP_SECONDS,
        poll: float = _WIZARD_POLL_SECONDS,
        camera: Camera | None = None,
    ) -> None:
        self._desktop = desktop
        self._camera = camera
        self._running = running
        self._deadline = time.monotonic() + timeout
        self._step = step
        self._poll = poll
        self._handle = 0
        self._process = 0
        self.pages: list[list[str]] = []
        # Headings of the pages that passed by themselves and have their picture.
        self._passed: set[str] = set()

    def _wait(self, condition: Callable[[], bool], what: str, seconds: float) -> None:
        deadline = min(self._deadline, time.monotonic() + seconds)
        while not condition():
            if time.monotonic() >= deadline:
                raise ScenarioError(f"timed out waiting for {what}", evidence=self.snapshot())
            self._picture_passing()
            time.sleep(self._poll)

    def _find_wizard(self) -> bool:
        for window, process in self._desktop.top_windows():
            if window.class_name == _WIZARD_CLASS:
                self._handle, self._process = window.handle, process
                return True
        return False

    def open(self) -> None:
        self._wait(self._find_wizard, "the setup wizard", self._step)

    def controls(self, *class_names: str) -> list[Control]:
        return [
            control
            for control in self._desktop.children(self._handle)
            if control.class_name in class_names and control.visible
        ]

    def page(self) -> list[str]:
        """Return the texts that tell one page from another."""
        return sorted(control.text for control in self.controls(_STATIC_CLASS) if control.text)

    def _box(self) -> Control | None:
        for window, process in self._desktop.top_windows():
            if window.class_name == _DIALOG_CLASS and process == self._process:
                return window
        return None

    def message_box(self) -> list[str] | None:
        """Return the texts of a box the setup opened, or None."""
        window = self._box()
        if window is None:
            return None
        inner = self._desktop.children(window.handle)
        return [window.text, *(control.text for control in inner if control.text)]

    def _heading(self) -> str:
        texts = [control for control in self.controls(_STATIC_CLASS) if control.text]
        return min(texts, key=lambda control: control.top).text if texts else ""

    def _picture_page(self) -> None:
        if self._camera is None:
            return
        self._camera.shoot(self._handle, self._heading() or "page")

    def _picture_passing(self) -> None:
        """Picture once a page that offers no button: it goes on by itself."""
        if self._camera is None or not self._handle or self._box() is not None:
            return
        if any(button.label in _FORWARD_BUTTONS for button in self.controls(_BUTTON_CLASS)):
            return
        heading = self._heading()
        if heading and heading not in self._passed:
            self._passed.add(heading)
            self._camera.shoot(self._handle, heading, at_most=_PASSING_PICTURE_SECONDS)

    def picture_failure(self) -> None:
        """Keep what a failing scenario was looking at; never hide its failure."""
        with contextlib.suppress(Exception):
            box = self._box()
            if box is not None:
                self._picture_box(box)
            elif self._handle:
                self._picture_page()

    def _picture_box(self, window: Control) -> None:
        if self._camera is None:
            return
        texts = [control.text for control in self._desktop.children(window.handle) if control.text]
        self._camera.shoot(window.handle, f"box {max(texts, key=len, default='')}")

    def ask(self) -> list[str]:
        """Press Next and wait for the box it opens, even behind a progress page."""
        box = self.forward()
        if box is None:
            self._wait(lambda: self.message_box() is not None, "a message box", self._step)
            box = self.message_box()
        return box or []

    def answer(self, choice: int) -> None:
        """Press one button of the open message box and wait for it to close."""
        window = self._box()
        if window is None:
            raise ScenarioError("there is no message box to answer", evidence=self.snapshot())
        self._picture_box(window)
        self._desktop.answer(window, choice)
        self._wait(lambda: self._box() is None, "the message box to close", self._step)

    def wait_for_page(self, title: str) -> None:
        self._wait(lambda: title in self.page(), f"the page {title!r}", self._step)

    def back(self) -> None:
        """Press Back once and wait for the page to change."""

        def button() -> Control | None:
            for control in self.controls(_BUTTON_CLASS):
                if control.label.strip("< ") == _BACK_BUTTON and control.enabled:
                    return control
            return None

        self._wait(lambda: button() is not None, "a Back button", self._step)
        control = button()
        if control is None:
            raise ScenarioError("the Back button vanished", evidence=self.snapshot())
        before = self.page()
        self._picture_page()
        self._desktop.click(control)
        self._wait(lambda: self.page() != before, "the previous page", self._step)

    def cancel(self) -> None:
        """Press Cancel, confirm, and wait for setup to end."""
        buttons = [
            control
            for control in self.controls(_BUTTON_CLASS)
            if control.label == _CANCEL_BUTTON and control.enabled
        ]
        if not buttons:
            raise ScenarioError("this page has no Cancel button", evidence=self.snapshot())
        self._picture_page()
        self._desktop.click(buttons[0])
        self._wait(lambda: self.message_box() is not None, "the confirmation", self._step)
        self.answer(_ANSWER_YES)
        self._wait(lambda: not self._running(), "setup to exit", self._step)

    def first_folder(self) -> str:
        fields = self.controls(*_EDIT_CLASSES)
        if not fields:
            raise ScenarioError("this page has no folder field", evidence=self.snapshot())
        return fields[0].text

    def _forward_button(self) -> Control | None:
        buttons = self.controls(_BUTTON_CLASS)
        for label in _FORWARD_BUTTONS:
            for button in buttons:
                if button.label == label and button.enabled:
                    return button
        return None

    def forward(self) -> list[str] | None:
        """Press Next, Install or Finish once; return a message box if one answers."""
        self._wait(
            lambda: (
                not self._running()
                or self.message_box() is not None
                or self._forward_button() is not None
            ),
            "a Next, Install or Finish button",
            self._deadline - time.monotonic(),
        )
        box = self.message_box()
        if box is not None:
            return box
        button = self._forward_button()
        if button is None:
            if not self._running():
                return None
            raise ScenarioError("the forward button vanished", evidence=self.snapshot())
        before = self.page()
        self.pages.append(before)
        self._picture_page()
        self._desktop.click(button)
        if button.label in _FINISH_BUTTONS:
            self._wait(lambda: not self._running(), "setup to exit", self._step)
            return None
        self._wait(
            lambda: self.message_box() is not None or self.page() != before,
            "the next page",
            self._step,
        )
        return self.message_box()

    def forward_until(self, title: str | None) -> None:
        """Advance until ``title`` is shown, or until setup exits when None.

        A message box on the way is a refusal the caller did not ask for.
        """
        while self._running():
            if title is not None and title in self.page():
                return
            box = self.forward()
            if box is not None:
                raise ScenarioError(
                    f"the wizard stopped on a message box: {box}", evidence=self.snapshot()
                )
        if title is not None:
            raise ScenarioError(f"setup exited before the page {title!r}")

    def checkbox(self, label: str) -> Control:
        for control in self.controls(_CHECKBOX_CLASS):
            if control.label == label:
                return control
        raise ScenarioError(f"no check box {label!r} on this page", evidence=self.snapshot())

    def is_checked(self, control: Control) -> bool:
        return self._desktop.is_checked(control)

    def toggle(self, control: Control) -> None:
        before = self._desktop.is_checked(control)
        self._desktop.click(control)
        self._wait(
            lambda: self._desktop.is_checked(control) is not before,
            f"the check box {control.label!r} to change",
            self._step,
        )

    def empty_first_folder(self) -> None:
        fields = self.controls(*_EDIT_CLASSES)
        if not fields:
            raise ScenarioError("this page has no folder field", evidence=self.snapshot())
        self._desktop.set_text(fields[0], "")

    def choose_option(self, index: int) -> None:
        lists = self.controls(_OPTION_LIST_CLASS)
        if not lists:
            raise ScenarioError("this page has no option list", evidence=self.snapshot())
        self._desktop.choose_option(lists[0], index)

    def snapshot(self) -> dict[str, Any]:
        """Keep every setup window and its texts: a failed run cannot be watched."""
        return {
            "windows": _window_texts(self._desktop, set()),
            "pages_left": list(self.pages),
        }


def _log_tail(log: Path) -> list[str]:
    if not log.is_file():
        return []
    return log.read_text(encoding="utf-8", errors="replace").splitlines()[-_LOG_TAIL_LINES:]


def _click_through(
    context: Context,
    destination: Path,
    drive: Callable[[Wizard], None],
    *,
    extra: tuple[str, ...],
    expect_exit: int | None = 0,
    language: str = "english",
) -> dict[str, Any]:
    """Start the visible wizard, hand it to ``drive`` and always close it."""
    log = destination.with_suffix(".interactive.log")
    command = " ".join(
        [
            f'"{context.installer}"',
            f"/LANG={language}",
            "/SP-",
            "/NORESTART",
            f'/LOG="{log}"',
            f'/DIR="{destination}"',
            *extra,
        ]
    )
    _discard_log(log)
    camera = None if context.pictures is None else Camera(context.pictures, context.scenario)
    taken = [] if camera is None else camera.records
    with _followed(context, command, log):
        process = subprocess.Popen(  # noqa: S603 - hash-verified candidate on a disposable host
            command, env=context.env
        )
        try:
            wizard = Wizard(
                _desktop(),
                lambda: process.poll() is None,
                timeout=context.limit(),
                camera=camera,
            )
            try:
                try:
                    wizard.open()
                    drive(wizard)
                except Exception:
                    wizard.picture_failure()
                    raise
            except ScenarioError as exc:
                evidence = {
                    **(exc.evidence or {}),
                    "installer_log_tail": _log_tail(log),
                    "pictures": taken,
                }
                raise ScenarioError(str(exc), evidence=evidence) from exc
        finally:
            if process.poll() is None:
                _stop_tree(process)
    if expect_exit is not None and process.returncode != expect_exit:
        raise ScenarioError(
            f"setup exited with {process.returncode}",
            evidence={"installer_log_tail": _log_tail(log), "pictures": taken},
        )
    return {"pages_left": len(wizard.pages), "exit_code": process.returncode, "pictures": taken}


def _vault_folder(context: Context, name: str) -> Path:
    folder = context.root / name
    folder.mkdir()
    return folder


def scenario_wizard_default_choices(context: Context) -> dict[str, Any]:
    """A new user presses Next to the end without changing anything."""
    vault = _vault_folder(context, "default-vault")
    destination = context.root / "app-default"
    try:
        evidence = _click_through(
            context,
            destination,
            lambda wizard: wizard.forward_until(None),
            extra=(f'/VAULT="{vault}"',),
        )
        recorded = _registry_value(_STATE_KEY, _VAULT_VALUE)
        if recorded is None or not _same_location(Path(recorded), vault):
            raise ScenarioError(f"the recorded vault is {recorded!r}, expected {str(vault)!r}")
        for name in (_MEMORY_VAULT_VALUE, _RUNBOOK_VAULT_VALUE):
            value = _registry_value(_STATE_KEY, name)
            if value is not None:
                raise ScenarioError(f"default choices recorded {name} = {value!r}")
    finally:
        _uninstall(context, destination)
    return evidence


def scenario_wizard_unticked_memory_box(context: Context) -> dict[str, Any]:
    """Unticking the separate memory folder is the way back to one folder."""
    vault = _vault_folder(context, "docs-vault")
    memory = _vault_folder(context, "memory-vault")
    destination = context.root / "app-memory"
    try:
        installed = _install(
            context,
            destination=destination,
            vault_argument=f'/VAULT="{vault}"',
            extra=(f'/MEMORYVAULT="{memory}"',),
        )
        if installed.returncode != 0:
            raise ScenarioError(f"the installation failed with exit code {installed.returncode}")
        if _registry_value(_STATE_KEY, _MEMORY_VAULT_VALUE) is None:
            raise ScenarioError("the memory folder was not recorded, so nothing can be measured")

        def untick(wizard: Wizard) -> None:
            box = wizard.checkbox(_MEMORY_CHECKBOX_LABEL)
            if not wizard.is_checked(box):
                raise ScenarioError("the recorded memory folder did not tick its box")
            wizard.toggle(box)
            wizard.forward_until(None)

        evidence = _click_through(context, destination, untick, extra=(f'/VAULT="{vault}"',))
        left = _registry_value(_STATE_KEY, _MEMORY_VAULT_VALUE)
        if left is not None:
            raise ScenarioError(f"the memory folder is still recorded: {left!r}")
    finally:
        _uninstall(context, destination)
    return evidence


def scenario_wizard_empty_folder_refused(context: Context) -> dict[str, Any]:
    """Negative control: proves that this check can see a refusal."""
    vault = _vault_folder(context, "refused-vault")
    destination = context.root / "app-refused"
    refusal: list[str] = []

    def empty(wizard: Wizard) -> None:
        first = wizard.page()
        wizard.empty_first_folder()
        box = wizard.forward()
        if box is None:
            raise ScenarioError("an empty notes folder was accepted", evidence=wizard.snapshot())
        refusal.extend(box)
        if wizard.page() != first:
            raise ScenarioError("the refusal left the page", evidence=wizard.snapshot())

    # The wizard is closed by force while its box is open, so there is no exit code to hold.
    evidence = _click_through(
        context, destination, empty, extra=(f'/VAULT="{vault}"',), expect_exit=None
    )
    if (destination / "datacron.exe").exists():
        _uninstall(context, destination)
        raise ScenarioError("a refused page still installed the application")
    return {**evidence, "refusal": refusal}


def scenario_wizard_keep_after_resetconfig(context: Context) -> dict[str, Any]:
    """/RESETCONFIG only preselects: choosing Keep must leave VAULT.yaml alone."""
    vault = _vault_folder(context, "keep-vault")
    destination = context.root / "app-keep"
    try:
        installed = _install(context, destination=destination, vault_argument=f'/VAULT="{vault}"')
        if installed.returncode != 0:
            raise ScenarioError(f"the installation failed with exit code {installed.returncode}")
        config = vault / ".datacron" / "VAULT.yaml"
        # A reset writes the same default bytes: mark them so it cannot go unnoticed.
        config.write_bytes(config.read_bytes() + b"# kept by the wizard check\n")
        before = digest(config)

        def keep(wizard: Wizard) -> None:
            wizard.forward_until(_REINSTALL_PAGE_TITLE)
            wizard.choose_option(0)
            wizard.forward_until(None)

        evidence = _click_through(
            context, destination, keep, extra=(f'/VAULT="{vault}"', "/RESETCONFIG")
        )
        if digest(config) != before:
            raise ScenarioError("choosing Keep did not keep the configuration")
    finally:
        _uninstall(context, destination)
    return evidence


def scenario_wizard_cancel_on_the_first_page(context: Context) -> dict[str, Any]:
    """Setup also ends before a folder is chosen: nothing changes, and no error shows."""
    vault = _vault_folder(context, "cancel-vault")
    destination = context.root / "app-cancel"
    executable = destination / "datacron.exe"
    try:
        installed = _install(context, destination=destination, vault_argument=f'/VAULT="{vault}"')
        if installed.returncode != 0:
            raise ScenarioError(f"the installation failed with exit code {installed.returncode}")
        before = _installed_file_set(destination)
        program = digest(executable)
        evidence = _click_through(
            context,
            destination,
            lambda wizard: wizard.cancel(),
            extra=(f'/VAULT="{vault}"',),
            expect_exit=_CANCELLED_EXIT,
        )
        if digest(executable) != program or _installed_file_set(destination) != before:
            raise ScenarioError("a cancelled setup changed the installation")
    finally:
        _uninstall(context, destination)
    return evidence


def scenario_wizard_update_reaches_the_folder_probe(context: Context) -> dict[str, Any]:
    """An update without /VAULT= asks the payload which folder the assistants use.

    Every other scenario passes /VAULT=, which skips the question and the probe.
    """
    vault = _vault_folder(context, "probe-vault")
    destination = context.root / "app-probe"
    try:
        installed = _install(context, destination=destination, vault_argument=f'/VAULT="{vault}"')
        if installed.returncode != 0:
            raise ScenarioError(f"the installation failed with exit code {installed.returncode}")
        evidence = _click_through(
            context, destination, lambda wizard: wizard.forward_until(None), extra=()
        )
        evidence["probe_log"] = _clean_probe_log(destination)
        recorded = _registry_value(_STATE_KEY, _VAULT_VALUE)
        if recorded is None or not _same_location(Path(recorded), vault):
            raise ScenarioError(f"the recorded vault is {recorded!r}, expected {str(vault)!r}")
    finally:
        _uninstall(context, destination)
    return evidence


def _clean_probe_log(destination: Path) -> list[str]:
    """Return the probe lines of the wizard log; the payload must have answered."""
    log = destination.with_suffix(".interactive.log")
    text = log.read_text(encoding="utf-8", errors="replace") if log.is_file() else ""
    lines = [line for line in text.splitlines() if _PROBE_LOG_MARK in line]
    failures = [mark for mark in _PROBE_LOG_FAILURES if mark in text]
    if failures or not any(_PROBE_STATE_MARK in line for line in lines):
        raise ScenarioError(
            f"the folder probe did not run cleanly: {failures}",
            evidence={"installer_log_tail": _log_tail(log)},
        )
    return lines


def scenario_wizard_update_keeps_the_folder_of_the_assistants(context: Context) -> dict[str, Any]:
    """An assistant moved since the last run: the update asks, and Yes keeps its folder."""
    recorded_folder = _vault_folder(context, "recorded-vault")
    theirs = _vault_folder(context, "assistant-vault")
    destination = context.root / "app-moved"
    with _cursor_assistant() as config:
        try:
            installed = _install(
                context, destination=destination, vault_argument=f'/VAULT="{recorded_folder}"'
            )
            if installed.returncode != 0:
                raise ScenarioError(
                    f"the installation failed with exit code {installed.returncode}"
                )
            _edit_entry(config, _ENV_VAULT_ROOT, str(theirs))

            def keep(wizard: Wizard) -> None:
                wizard.ask()
                wizard.answer(_ANSWER_YES)
                shown = wizard.first_folder()
                if not _same_location(Path(shown), theirs):
                    raise ScenarioError(
                        f"the page shows {shown!r} after Yes", evidence=wizard.snapshot()
                    )
                wizard.forward_until(None)

            evidence = _click_through(context, destination, keep, extra=())
            evidence["probe_log"] = _clean_probe_log(destination)
            for label, value in (
                ("recorded folder", _registry_value(_STATE_KEY, _VAULT_VALUE)),
                ("assistant entry", _entry_vault(config)),
            ):
                if value is None or not _same_location(Path(value), theirs):
                    raise ScenarioError(f"the {label} is {value!r}, expected {str(theirs)!r}")
        finally:
            _uninstall(context, destination)
    return evidence


def scenario_wizard_unrecorded_memory_box_is_a_choice(context: Context) -> dict[str, Any]:
    """A memory folder only the assistants hold is shown, and unticking it removes it."""
    vault = _vault_folder(context, "own-vault")
    memory = _vault_folder(context, "their-memory")
    destination = context.root / "app-their-memory"
    with _cursor_assistant() as config:
        try:
            installed = _install(
                context, destination=destination, vault_argument=f'/VAULT="{vault}"'
            )
            if installed.returncode != 0:
                raise ScenarioError(
                    f"the installation failed with exit code {installed.returncode}"
                )
            _edit_entry(config, _ENV_MEMORY_ROOT, str(memory))

            def untick(wizard: Wizard) -> None:
                wizard.forward()
                wizard.wait_for_page(_MEMORY_PAGE_TITLE)
                shown = wizard.first_folder()
                if not _same_location(Path(shown), memory):
                    raise ScenarioError(
                        f"the memory page shows {shown!r}", evidence=wizard.snapshot()
                    )
                wizard.back()
                box = wizard.checkbox(_MEMORY_CHECKBOX_LABEL)
                if not wizard.is_checked(box):
                    raise ScenarioError("the box of their memory folder is not ticked")
                wizard.toggle(box)
                wizard.forward_until(None)

            evidence = _click_through(context, destination, untick, extra=())
            evidence["probe_log"] = _clean_probe_log(destination)
            left = _entry_memory(config)
            if left is not None:
                raise ScenarioError(f"the assistant entry still names the memory {left!r}")
            recorded = _registry_value(_STATE_KEY, _MEMORY_VAULT_VALUE)
            if recorded is not None:
                raise ScenarioError(f"the memory folder is recorded: {recorded!r}")
        finally:
            _uninstall(context, destination)
    return evidence


def scenario_wizard_runbooks_outside_the_notes_refused(context: Context) -> dict[str, Any]:
    """Runbooks left in a memory folder that is unticked are refused on their page."""
    vault = _vault_folder(context, "notes-vault")
    memory = _vault_folder(context, "runbook-memory")
    runbooks = memory / "_runbooks"
    destination = context.root / "app-runbooks"
    try:
        installed = _install(
            context,
            destination=destination,
            vault_argument=f'/VAULT="{vault}"',
            extra=(f'/MEMORYVAULT="{memory}"', f'/RUNBOOKVAULT="{runbooks}"'),
        )
        if installed.returncode != 0:
            raise ScenarioError(f"the installation failed with exit code {installed.returncode}")
        for name in (_MEMORY_VAULT_VALUE, _RUNBOOK_VAULT_VALUE):
            if _registry_value(_STATE_KEY, name) is None:
                raise ScenarioError(f"{name} was not recorded, so nothing can be measured")

        def refuse_then_drop(wizard: Wizard) -> None:
            wizard.toggle(wizard.checkbox(_MEMORY_CHECKBOX_LABEL))
            wizard.forward_until(_RUNBOOK_PAGE_TITLE)
            if wizard.forward() is None:
                raise ScenarioError(
                    "runbooks outside the notes were accepted", evidence=wizard.snapshot()
                )
            wizard.answer(_ANSWER_OK)
            if _RUNBOOK_PAGE_TITLE not in wizard.page():
                raise ScenarioError("the refusal left the page", evidence=wizard.snapshot())
            wizard.back()
            wizard.toggle(wizard.checkbox(_RUNBOOK_CHECKBOX_LABEL))
            wizard.forward_until(None)

        evidence = _click_through(
            context, destination, refuse_then_drop, extra=(f'/VAULT="{vault}"',)
        )
        log = destination.with_suffix(".interactive.log")
        if _REFUSAL_LOG_MARK not in log.read_text(encoding="utf-8", errors="replace"):
            raise ScenarioError("the box that was answered was not the folder refusal")
        for name in (_MEMORY_VAULT_VALUE, _RUNBOOK_VAULT_VALUE):
            value = _registry_value(_STATE_KEY, name)
            if value is not None:
                raise ScenarioError(f"{name} is still recorded: {value!r}")
    finally:
        _uninstall(context, destination)
    return evidence


def scenario_wizard_write_request_waits_for_an_assistant(context: Context) -> dict[str, Any]:
    """Writing asked for with no assistant is granted by the run that finds one."""
    vault = _vault_folder(context, "waiting-vault")
    destination = context.root / "app-waiting"
    try:
        installed = _install(
            context,
            destination=destination,
            vault_argument=f'/VAULT="{vault}"',
            extra=("/ENABLEWRITE",),
        )
        if installed.returncode != 0:
            raise ScenarioError(f"the installation failed with exit code {installed.returncode}")
        waiting = _registry_value(_STATE_KEY, _WRITE_TOOLS_VALUE)
        if waiting != _WRITE_PENDING:
            raise ScenarioError(f"with no assistant the write choice is {waiting!r}")
        with _cursor_assistant() as config:
            evidence = _click_through(
                context, destination, lambda wizard: wizard.forward_until(None), extra=()
            )
            if not _entry_writes(config):
                raise ScenarioError("the assistant found afterwards cannot write")
        recorded = _registry_value(_STATE_KEY, _WRITE_TOOLS_VALUE)
        if recorded != "1":
            raise ScenarioError(f"the write choice is {recorded!r} after it was granted")
    finally:
        _uninstall(context, destination)
    return evidence


def scenario_wizard_french_pages(context: Context) -> dict[str, Any]:
    """Go through the pages in French with every folder box ticked, for the pictures.

    A first silent run asks for writing while there is no assistant: the request
    left waiting gives the write page its longest text.
    """
    vault = _vault_folder(context, "coffre-notes")
    memory = _vault_folder(context, "coffre-memoire")
    destination = context.root / "app-french"
    folders = (f'/MEMORYVAULT="{memory}"', f'/RUNBOOKVAULT="{memory / "_runbooks"}"')

    def read(wizard: Wizard) -> None:
        for label in (_FRENCH_MEMORY_CHECKBOX_LABEL, _FRENCH_RUNBOOK_CHECKBOX_LABEL):
            if not wizard.is_checked(wizard.checkbox(label)):
                raise ScenarioError(f"the box {label!r} is not ticked", evidence=wizard.snapshot())
        wizard.forward_until(None)

    try:
        installed = _install(
            context,
            destination=destination,
            vault_argument=f'/VAULT="{vault}"',
            extra=(*folders, "/ENABLEWRITE"),
        )
        if installed.returncode != 0:
            raise ScenarioError(f"the installation failed with exit code {installed.returncode}")
        evidence = _click_through(
            context,
            destination,
            read,
            extra=(f'/VAULT="{vault}"', *folders),
            language=_PICTURE_FRENCH_LANGUAGE,
        )
    finally:
        _uninstall(context, destination)
    return evidence


async def smoke(executable: Path, vault: Path, env: dict[str, str]) -> dict[str, Any]:
    """Use a fresh MCP connection to the installed binary, without Python on PATH."""
    params = StdioServerParameters(
        command=str(executable), args=["mcp", "serve", "--vault", str(vault)], env=env
    )
    async with Client(stdio_client(params), mode="auto") as session:
        versions = await session.call_tool("get_health", {})
        note = await session.call_tool("get_note", {"id_or_path": "welcome.md"})
        search = await session.call_tool("search_text", {"query": "InstallationCanary"})
        outputs = []
        for response in (versions, note, search):
            if response.is_error or not isinstance(response.content[0], TextContent):
                raise RuntimeError("Installed MCP smoke returned a tool error")
            outputs.append(json.loads(response.content[0].text))
        if "InstallationCanary" not in outputs[1]["content"] or not outputs[2]["returned"]:
            raise RuntimeError("Installed MCP could not retrieve the fixture")
        if not outputs[0]["index"]["consistent_with_vault"]:
            raise RuntimeError("Installed index is not consistent with fixture bytes")
        return {
            "server_version": outputs[0]["server_version"],
            "mcp_read": True,
            "mcp_search": True,
        }


async def bounded_smoke(
    executable: Path, vault: Path, env: dict[str, str], seconds: float
) -> dict[str, Any]:
    async with asyncio.timeout(seconds):
        return await smoke(executable, vault, env)


def scenario_install_reinstall_and_serve(context: Context) -> dict[str, Any]:
    """The original round trip: install, serve, reinstall, and keep both intact."""
    vault = context.root / "smoke-vault"
    vault.mkdir()
    fixture = vault / "welcome.md"
    fixture.write_text("# InstallationCanary\n\nPreserve these bytes.\n", encoding="utf-8")
    before = digest(fixture)
    destination = context.root / "app-smoke"

    config = vault / ".datacron" / "VAULT.yaml"
    executable = destination / "datacron.exe"
    evidence: dict[str, Any] = {}
    try:
        first_run = _install(
            context, destination=destination, vault_argument=f'/VAULT="{vault}"', extra=("/INDEX",)
        )
        if first_run.returncode != 0:
            raise ScenarioError(f"the installation failed with exit code {first_run.returncode}")
        config_before = digest(config)
        evidence["first_install"] = _serve(context, executable, vault)
        second_run = _install(
            context,
            destination=destination,
            vault_argument=f'/VAULT="{vault}"',
            extra=("/INDEX",),
        )
        if second_run.returncode != 0:
            raise ScenarioError(f"the reinstall failed with exit code {second_run.returncode}")
        evidence["reinstall"] = _serve(context, executable, vault)
        evidence["temp_after_kill"] = _require_no_unpacked_folder(context, executable, vault)
        if digest(config) != config_before or digest(fixture) != before:
            raise ScenarioError("Reinstallation changed vault configuration or fixture bytes")
        evidence["config_preserved"] = True
        evidence["note_preserved"] = True
    finally:
        evidence["uninstall_exit_code"] = _uninstall(context, destination)
        # Measured because the first run showed every scenario handing the next
        # one a recorded vault: the uninstaller's own log line says it removes
        # this key, so whether it is still here after a clean uninstall is worth
        # a receipt rather than an assumption.
        evidence["footprint_after_uninstall"] = _footprint(destination)
    return evidence


def _same_location(first: Path, second: Path) -> bool:
    """Tell whether two paths name the same file or folder.

    ``samefile`` is the authority when both exist, because a runner can hand the
    installer a temporary directory in its 8.3 short form while the registry and
    the binary report the long one. When one of them does not exist there is
    nothing to open, so the resolved, case-folded spellings are compared.
    """
    try:
        if first.exists() and second.exists():
            return os.path.samefile(first, second)
    except OSError:
        pass
    return os.path.normcase(str(first.resolve())) == os.path.normcase(str(second.resolve()))


def _is_same_or_inside(candidate: Path, root: Path) -> bool:
    """Tell whether ``candidate`` is ``root`` itself or anything below it."""
    if _same_location(candidate, root):
        return True
    resolved_candidate = os.path.normcase(str(candidate.resolve()))
    resolved_root = os.path.normcase(str(root.resolve()))
    try:
        return os.path.commonpath([resolved_candidate, resolved_root]) == resolved_root
    except ValueError:
        return False


def _assert_digest(path: Path, expected: str, label: str) -> str:
    """Return the digest of ``path`` after checking it exists and matches."""
    if not path.is_file():
        raise ScenarioError(f"{label} is missing: {path}")
    actual = digest(path)
    if actual != expected.lower():
        raise ScenarioError(f"{label} has SHA-256 {actual}, expected {expected.lower()}")
    return actual


def _installed_file_set(destination: Path) -> set[str]:
    """List every file under ``destination`` as a case-folded backslash path."""
    found: set[str] = set()
    for directory, _folders, names in os.walk(destination):
        for name in names:
            relative = Path(directory, name).relative_to(destination)
            found.add(str(relative).replace("/", "\\").casefold())
    return found


def _app_file_differences(files: set[str]) -> tuple[list[str], list[str]]:
    """Return the unexpected and the missing files of an application folder.

    Beside the fixed files, exactly one runtime folder must hold files.
    """
    folders = {name.split("\\", 1)[0] for name in files if "\\" in name}
    runtimes = sorted(folder for folder in folders if _RUNTIME_FOLDER.fullmatch(folder))
    fixed = {name for name in files if name.split("\\", 1)[0] not in runtimes}
    extras = sorted(fixed - _EXPECTED_APP_FILES)
    missing = sorted(_EXPECTED_APP_FILES - fixed)
    if not runtimes:
        missing.append("the runtime folder")
    extras.extend(runtimes[1:])
    return extras, missing


def _runtime_folders(destination: Path) -> list[str]:
    """Return the names of the runtime folders in ``destination``, empty ones too."""
    if not destination.is_dir():
        return []
    return sorted(
        path.name
        for path in destination.iterdir()
        if path.is_dir() and path.name.startswith("_internal-")
    )


def _require_one_runtime_folder(destination: Path) -> str:
    folders = _runtime_folders(destination)
    if len(folders) != 1 or not _RUNTIME_FOLDER.fullmatch(folders[0]):
        raise ScenarioError(f"expected one runtime folder, found {folders}")
    _require_no_set_aside_program(destination)
    return folders[0]


def _require_no_set_aside_program(destination: Path) -> None:
    leftovers = sorted(p.name for p in destination.glob(f"*{_SET_ASIDE_MARK}*"))
    if leftovers:
        raise ScenarioError(f"setup left a program set aside: {leftovers}")


def _unpacked_folders(temporary: Path) -> list[str]:
    """Return the folders a one-file program unpacked itself into."""
    return sorted(
        path.name
        for path in temporary.iterdir()
        if path.is_dir() and path.name.startswith(_UNPACKED_PREFIX)
    )


class _Server:
    """One ``datacron mcp serve`` of this run, held open after it has answered."""

    def __init__(self, executable: Path, vault: Path, env: dict[str, str], seconds: float) -> None:
        self.process = subprocess.Popen(  # noqa: S603 - hash-verified installation of this run
            [str(executable), "mcp", "serve", "--vault", str(vault)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            creationflags=_CREATION_FLAGS,
        )
        try:
            self._handshake(seconds)
        except BaseException:
            self.kill()
            raise

    def _handshake(self, seconds: float) -> None:
        stdin, stdout = self.process.stdin, self.process.stdout
        if stdin is None or stdout is None:
            raise ScenarioError("the server was started without its pipes")
        request = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "datacron-validation", "version": "1"},
            },
        }
        stdin.write((json.dumps(request) + "\n").encode("utf-8"))
        stdin.flush()
        answers: list[bytes] = []
        reader = threading.Thread(target=lambda: answers.append(stdout.readline()), daemon=True)
        reader.start()
        reader.join(seconds)
        if not answers or b'"result"' not in answers[0]:
            raise ScenarioError(f"the server did not answer in {seconds:.0f} s: {answers}")

    def ended(self, seconds: float) -> bool:
        try:
            self.process.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            return False
        return True

    def kill(self) -> None:
        """Kill the processes of the server at once, the first one first.

        A one-file program removes its folder itself when only its child is
        stopped: killing the first process first is what a client that ends a
        session abruptly does.
        """
        others: list[int] = []
        if self.process.poll() is None:
            with contextlib.suppress(OSError, ValueError, KeyError, subprocess.SubprocessError):
                others = [
                    item["ProcessId"]
                    for item in _process_tree(self.process.pid)
                    if item["ProcessId"] != self.process.pid
                ]
        with _awaited_ends(others):
            self.process.kill()
            for other in others:
                with contextlib.suppress(OSError):
                    os.kill(other, signal.SIGTERM)
        self.process.wait(timeout=_DIAGNOSTIC_SECONDS)
        for stream in (self.process.stdin, self.process.stdout):
            if stream is not None:
                with contextlib.suppress(OSError):
                    stream.close()


def _unpacked_by_a_killed_server(context: Context, executable: Path, vault: Path) -> list[str]:
    """Serve once in a private temporary folder, kill, and return what stayed there."""
    temporary = Path(tempfile.mkdtemp(prefix="server-temp-", dir=context.root))
    environment = {**context.env, "TEMP": str(temporary), "TMP": str(temporary)}
    _Server(executable, vault, environment, context.limit()).kill()
    return _unpacked_folders(temporary)


def _require_no_unpacked_folder(context: Context, executable: Path, vault: Path) -> list[str]:
    left = _unpacked_by_a_killed_server(context, executable, vault)
    if left:
        raise ScenarioError(f"a killed server left {left} in the temporary folder")
    return left


@contextlib.contextmanager
def _relaunching_client(executable: Path, vault: Path, env: dict[str, str]) -> Iterator[list[int]]:
    """Start a server again each time it ends, as an assistant left open does."""
    stop = threading.Event()
    started: list[int] = []
    current: list[subprocess.Popen[bytes]] = []

    def relaunch() -> None:
        while not stop.is_set():
            try:
                process = subprocess.Popen(  # noqa: S603 - the installation of this run
                    [str(executable), "mcp", "serve", "--vault", str(vault)],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env=env,
                    creationflags=_CREATION_FLAGS,
                )
            except OSError:
                # Between the rename and the copy there is no program to start.
                stop.wait(_POLL_INTERVAL_SECONDS)
                continue
            current[:] = [process]
            started.append(process.pid)
            while process.poll() is None and not stop.is_set():
                stop.wait(_POLL_INTERVAL_SECONDS)
            stop.wait(_POLL_INTERVAL_SECONDS)

    thread = threading.Thread(target=relaunch, daemon=True)
    thread.start()
    try:
        yield started
    finally:
        stop.set()
        thread.join(_DIAGNOSTIC_SECONDS)
        for process in current:
            if process.poll() is None:
                _stop_tree(process)
            if process.stdin is not None:
                with contextlib.suppress(OSError):
                    process.stdin.close()


def _user_path_entries() -> list[str]:
    """Return the HKCU Path entries with environment references expanded."""
    raw = _registry_value(_ENVIRONMENT_KEY, "Path") or ""
    entries: list[str] = []
    for part in raw.split(";"):
        cleaned = part.strip().strip('"')
        if cleaned:
            entries.append(os.path.expandvars(cleaned))
    return entries


def _check_user_path(destination: Path) -> dict[str, Any]:
    """Check what the installer put on the user PATH and what that exposes.

    The application folder must be there, since that is how ``datacron`` is found
    by name. The bundled ripgrep folder must not be, nor anything inside it, and
    a lookup of ``rg`` over exactly these entries must not land inside the
    application folder. The lookup is made with the expanded entries only: the
    machine PATH of the runner is not what the installer changed.
    """
    entries = _user_path_entries()
    ripgrep_folder = destination / _RIPGREP_DIR
    referring = [entry for entry in entries if _same_location(Path(entry), destination)]
    if not referring:
        raise ScenarioError(f"no user PATH entry refers to the application folder: {entries}")
    exposed = [entry for entry in entries if _is_same_or_inside(Path(entry), ripgrep_folder)]
    if exposed:
        raise ScenarioError(f"the user PATH exposes the bundled ripgrep folder: {exposed}")
    found = shutil.which("rg", path=os.pathsep.join(entries))
    if found is not None and _is_same_or_inside(Path(found), destination):
        raise ScenarioError(f"rg resolves by name from the user PATH to {found}")
    return {"entries_referring_to_app": len(referring), "rg_found_on_user_path": found}


def _isolated_profile_environment(context: Context) -> dict[str, str]:
    """Return a probe environment whose profile folders are empty and fresh.

    A ripgrep configuration file, a stray rg on a profile path or a leftover
    setting must not be able to decide what a probe reports. TEMP and TMP are
    kept: the one-folder program unpacks nothing there.
    """
    environment = dict(context.env)
    base = context.root / "probe-profile"
    for variable in _PROFILE_VARIABLES:
        folder = base / variable.lower()
        folder.mkdir(parents=True, exist_ok=True)
        environment[variable] = str(folder)
    return environment


def _excerpt(text: str) -> str:
    return text[:_OUTPUT_EXCERPT_CHARS]


def _doctor_runtime_details(
    context: Context, executable: Path, vault: Path, environment: dict[str, str]
) -> tuple[int, dict[str, Any]]:
    """Run ``datacron doctor --json`` and return its exit code and runtime check details.

    ``doctor`` exits 1 when any check is an error, which an empty vault can
    cause for reasons unrelated to ripgrep, so the exit code is recorded and the
    JSON is read whatever it was. The working directory is the scenario root:
    Windows looks in it for a bare ``rg`` before it looks at PATH.
    """
    completed = _run_command(
        context,
        [str(executable), "doctor", "--vault", str(vault), "--json"],
        env=environment,
        cwd=context.root,
        encoding="utf-8",
    )
    try:
        report = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise ScenarioError(
            f"doctor printed no JSON (exit code {completed.returncode}): "
            f"stdout={_excerpt(completed.stdout)!r} stderr={_excerpt(completed.stderr)!r}"
        ) from exc
    checks = report.get("checks") if isinstance(report, dict) else None
    if not isinstance(checks, list):
        raise ScenarioError(
            f"doctor JSON has no check list (exit code {completed.returncode}): "
            f"{_excerpt(completed.stdout)!r}"
        )
    for check in checks:
        if isinstance(check, dict) and check.get("name") == _DOCTOR_RUNTIME_CHECK:
            details = check.get("details")
            if not isinstance(details, dict):
                raise ScenarioError(
                    f"the {_DOCTOR_RUNTIME_CHECK} check carries no details: {check}"
                )
            return completed.returncode, details
    names = [check.get("name") for check in checks if isinstance(check, dict)]
    raise ScenarioError(
        f"doctor reported no {_DOCTOR_RUNTIME_CHECK} check (exit code {completed.returncode}): "
        f"{names}"
    )


async def regex_probe(
    executable: Path, vault: Path, env: dict[str, str], cwd: Path, seconds: float
) -> dict[str, Any]:
    """Call ``search_regex`` with the probe pattern through a fresh MCP session."""
    params = StdioServerParameters(
        command=str(executable),
        args=["mcp", "serve", "--vault", str(vault)],
        env=env,
        cwd=cwd,
    )
    async with asyncio.timeout(seconds):
        async with Client(stdio_client(params), mode="auto") as session:
            response = await session.call_tool("search_regex", {"pattern": _REGEX_PROBE_PATTERN})
    if not response.content or not isinstance(response.content[0], TextContent):
        raise RuntimeError("search_regex returned no text content")
    try:
        payload = json.loads(response.content[0].text)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"search_regex returned non-JSON text: {_excerpt(response.content[0].text)!r}"
        ) from exc
    if not isinstance(payload, dict):
        raise RuntimeError("search_regex returned a payload that is not an object")
    return payload


def _run_regex_probe(
    executable: Path, vault: Path, env: dict[str, str], cwd: Path, seconds: float
) -> dict[str, Any]:
    """Run ``regex_probe`` and fold any client-side failure into ``RuntimeError``.

    The MCP client raises its own exception type and task-group exception
    groups, neither of which is a ``RuntimeError``; left alone they would escape
    ``main`` and lose the whole report.
    """
    try:
        return asyncio.run(regex_probe(executable, vault, env, cwd, seconds))
    except (RuntimeError, OSError):
        raise
    except Exception as exc:
        raise RuntimeError(f"search_regex probe failed: {exc!r}") from exc


def _probe_summary(payload: dict[str, Any]) -> dict[str, Any]:
    """Reduce a ``search_regex`` payload to what the evidence needs."""
    results = payload.get("results")
    paths = (
        [item.get("note_rel_path") for item in results if isinstance(item, dict)]
        if isinstance(results, list)
        else []
    )
    error = payload.get("error")
    return {
        "error_message": error.get("message") if isinstance(error, dict) else None,
        "returned": len(paths),
        "note_rel_paths": paths,
    }


def _wait_until_absent(path: Path, seconds: int) -> bool:
    """Poll until ``path`` no longer exists; return whether it went away in time."""
    deadline = time.monotonic() + seconds
    while path.exists():
        if time.monotonic() >= deadline:
            return False
        time.sleep(_POLL_INTERVAL_SECONDS)
    return True


def _write_canary_vault(context: Context, name: str) -> tuple[Path, Path]:
    """Create the fixture vault used by the install-and-serve scenarios."""
    vault = context.root / name
    vault.mkdir()
    fixture = vault / _REGEX_PROBE_NOTE
    fixture.write_text("# InstallationCanary\n\nPreserve these bytes.\n", encoding="utf-8")
    return vault, fixture


def _require(value: str | Path | None, option: str) -> str:
    """Return a scenario input that ``main`` guarantees, or refuse loudly."""
    if value is None:
        raise ScenarioError(f"scenario input {option} was not provided")
    return str(value)


def scenario_bundled_ripgrep_used(context: Context) -> dict[str, Any]:
    """The installer that bundles ripgrep must install it, use it and remove it.

    ``installer`` here is the ripgrep build. Five things can each be wrong while
    a default install still passes: the bundled bytes are not the pinned ones,
    the copy sits in the application folder that is on the user PATH, the
    binary does not pick it up, a search silently runs on the slower Python
    fallback, or the uninstaller leaves the folder behind. The search is the
    deciding one, and the probe pattern is chosen so that only ripgrep can
    answer it.
    """
    expected_exe = _require(context.ripgrep_sha256, _OPTION_RIPGREP_SHA256)
    expected_notices = _require(context.ripgrep_notices_sha256, _OPTION_RIPGREP_NOTICES_SHA256)
    vault, _fixture = _write_canary_vault(context, "ripgrep-vault")
    destination = context.root / "app-ripgrep"
    ripgrep_folder = destination / _RIPGREP_DIR
    executable = destination / "datacron.exe"
    evidence: dict[str, Any] = {}
    try:
        try:
            installed = _install(
                context,
                destination=destination,
                vault_argument=f'/VAULT="{vault}"',
                extra=("/INDEX",),
            )
            if installed.returncode != 0:
                raise ScenarioError(
                    f"the installation failed with exit code {installed.returncode}"
                )
            evidence["rg_sha256"] = _assert_digest(
                ripgrep_folder / _RIPGREP_EXE, expected_exe, "the bundled rg.exe"
            )
            evidence["notices_sha256"] = _assert_digest(
                ripgrep_folder / _RIPGREP_NOTICES, expected_notices, "the bundled notices file"
            )
            files = _installed_file_set(destination)
            evidence["app_files"] = sorted(files)
            extras, missing = _app_file_differences(files)
            if extras or missing:
                raise ScenarioError(
                    f"the application folder holds unexpected files {extras}, missing {missing}"
                )
            evidence["user_path"] = _check_user_path(destination)

            environment = _isolated_profile_environment(context)
            exit_code, details = _doctor_runtime_details(context, executable, vault, environment)
            source = details.get("ripgrep_source")
            reported_path = details.get("ripgrep_path")
            evidence["doctor"] = {
                "exit_code": exit_code,
                "ripgrep_source": source,
                "ripgrep_path": reported_path,
            }
            if source != _SOURCE_BUNDLED:
                raise ScenarioError(f"doctor reports the ripgrep source {source!r}, not 'bundled'")
            if not isinstance(reported_path, str) or not _same_location(
                Path(reported_path), ripgrep_folder / _RIPGREP_EXE
            ):
                raise ScenarioError(f"doctor reports the ripgrep path {reported_path!r}")

            payload = _run_regex_probe(
                executable, vault, environment, context.root, context.limit()
            )
            summary = _probe_summary(payload)
            evidence["regex_probe"] = summary
            if "error" in payload:
                raise ScenarioError(
                    f"the ripgrep-only probe was refused: {summary['error_message']!r}"
                )
            if _REGEX_PROBE_NOTE not in summary["note_rel_paths"]:
                raise ScenarioError(f"the probe did not find {_REGEX_PROBE_NOTE}: {summary}")
        finally:
            code, settled = _uninstall_settled(context, destination)
            evidence["uninstall_exit_code"] = code
            evidence["uninstall_settled"] = settled
        if not _wait_until_absent(ripgrep_folder, min(context.timeout, _UNINSTALL_SETTLE_SECONDS)):
            remaining = sorted(_installed_file_set(destination)) if destination.exists() else []
            cause = (
                "the uninstaller left it behind"
                if settled
                else "the wait for the uninstall itself timed out, so this may only be slow"
            )
            raise ScenarioError(f"{ripgrep_folder} still exists ({cause}); remaining: {remaining}")
    except (ScenarioError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        raise ScenarioError(str(exc), evidence=evidence) from exc
    evidence["ripgrep_folder_removed"] = True
    return evidence


def scenario_no_ripgrep_overlay_removes_bundled_copy(context: Context) -> dict[str, Any]:
    """Installing a build without ripgrep over one with it must remove the copy.

    The ripgrep build goes in first, then the build without it over the same
    folder, vault and index. The [InstallDelete] section of the second is what
    removes the first one's files, and nothing else tests that it does. The
    final probe is the negative control for the whole pair of scenarios: with no
    ripgrep reachable, the same pattern must be refused, which shows that the
    positive result above could only have come from ripgrep.
    """
    overlay = context.no_ripgrep_installer
    if overlay is None:
        raise ScenarioError(f"scenario input {_OPTION_NO_RIPGREP_INSTALLER} was not provided")
    _require(context.no_ripgrep_sha256, _OPTION_NO_RIPGREP_SHA256)
    vault, _fixture = _write_canary_vault(context, "overlay-vault")
    destination = context.root / "app-overlay"
    vault_argument = f'/VAULT="{vault}"'
    ripgrep_folder = destination / _RIPGREP_DIR
    executable = destination / "datacron.exe"
    evidence: dict[str, Any] = {}
    try:
        try:
            first = _install(
                context, destination=destination, vault_argument=vault_argument, extra=("/INDEX",)
            )
            if first.returncode != 0:
                raise ScenarioError(
                    f"the ripgrep installation failed with exit code {first.returncode}"
                )
            if not (ripgrep_folder / _RIPGREP_EXE).is_file():
                raise ScenarioError("the installer under test did not bundle ripgrep to begin with")
            evidence["bundled_before_overlay"] = True
            second = _install(
                dataclasses.replace(context, installer=overlay),
                destination=destination,
                vault_argument=vault_argument,
                extra=("/INDEX",),
            )
            evidence["overlay_exit_code"] = second.returncode
            if second.returncode != 0:
                raise ScenarioError(
                    f"the overlay installation failed with exit code {second.returncode}"
                )
            if ripgrep_folder.exists():
                raise ScenarioError(
                    f"the overlay left {ripgrep_folder}: {sorted(_installed_file_set(destination))}"
                )
            evidence["ripgrep_folder_removed_by_overlay"] = True

            environment = _isolated_profile_environment(context)
            exit_code, details = _doctor_runtime_details(context, executable, vault, environment)
            source = details.get("ripgrep_source")
            evidence["doctor"] = {
                "exit_code": exit_code,
                "ripgrep_source": source,
                "ripgrep_path": details.get("ripgrep_path"),
            }
            if source == _SOURCE_PATH:
                raise ScenarioError(
                    "inconclusive: doctor found a ripgrep on PATH (System32 holds an rg.exe on "
                    "this machine), so the absence of the bundled copy cannot be measured here"
                )
            if source != _SOURCE_MISSING:
                raise ScenarioError(f"doctor reports the ripgrep source {source!r}, not 'missing'")

            payload = _run_regex_probe(
                executable, vault, environment, context.root, context.limit()
            )
            summary = _probe_summary(payload)
            evidence["regex_probe"] = summary
            message = summary["error_message"]
            if not isinstance(message, str) or _FALLBACK_REFUSAL not in message:
                raise ScenarioError(
                    "the probe was not refused by the fallback, so it does not "
                    f"discriminate: {summary}"
                )
        finally:
            code, settled = _uninstall_settled(context, destination)
            evidence["uninstall_exit_code"] = code
            evidence["uninstall_settled"] = settled
    except (ScenarioError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        raise ScenarioError(str(exc), evidence=evidence) from exc
    return evidence


def _silent_install(
    context: Context,
    destination: Path,
    vault: Path,
    step: str,
    *,
    installer: Path | None = None,
    extra: tuple[str, ...] = (),
) -> None:
    """Install, and fail the scenario when setup does."""
    used = context if installer is None else dataclasses.replace(context, installer=installer)
    completed = _install(
        used, destination=destination, vault_argument=f'/VAULT="{vault}"', extra=extra
    )
    if completed.returncode != 0:
        raise ScenarioError(f"{step} failed with exit code {completed.returncode}")


def _leaf_errors(group: BaseExceptionGroup[BaseException]) -> Iterator[BaseException]:
    for error in group.exceptions:
        if isinstance(error, BaseExceptionGroup):
            yield from _leaf_errors(error)
        else:
            yield error


def _serve(context: Context, executable: Path, vault: Path) -> dict[str, Any]:
    """Use the installed server once, naming what failed inside the MCP client."""
    try:
        return asyncio.run(bounded_smoke(executable, vault, context.env, context.limit()))
    except ExceptionGroup as group:
        named = "; ".join(f"{type(error).__name__}: {error}" for error in _leaf_errors(group))
        raise ScenarioError(f"the installed server failed: {named}") from group


def scenario_upgrade_from_previous_installer(context: Context) -> dict[str, Any]:
    """An installation of the last one-file release takes the one-folder build.

    The old program must be seen to leave its folder in the temporary folder
    first, or the absence of one afterwards would prove nothing. A client keeps
    starting the server while setup replaces it, and files a person added to the
    application folder must survive everything, uninstall included.
    """
    previous = context.previous_installer
    if previous is None:
        raise ScenarioError(f"scenario input {_OPTION_PREVIOUS_INSTALLER} was not provided")
    vault, _fixture = _write_canary_vault(context, "upgrade-vault")
    destination = context.root / "app-upgrade"
    executable = destination / "datacron.exe"
    foreign = {"datacron.exe.bak-manual": b"a copy a person made", "kept\\note.txt": b"mine"}
    evidence: dict[str, Any] = {}
    try:
        try:
            # Only this install asks for the index: consistent later means the updates kept it.
            _silent_install(
                context,
                destination,
                vault,
                "the old install",
                installer=previous,
                extra=("/INDEX",),
            )
            control = _unpacked_by_a_killed_server(context, executable, vault)
            evidence["old_program_left_in_temp"] = control
            if not control:
                raise ScenarioError(
                    "the one-file program left nothing in the temporary folder, so the "
                    "check of the new one would prove nothing"
                )
            for name, content in foreign.items():
                path = destination / name.replace("\\", os.sep)
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(content)

            def foreign_intact() -> None:
                for name, content in foreign.items():
                    path = destination / name.replace("\\", os.sep)
                    if not path.is_file() or path.read_bytes() != content:
                        raise ScenarioError(f"setup touched {name}")

            with _relaunching_client(executable, vault, context.env) as started:
                _silent_install(context, destination, vault, "the update")
            evidence["servers_started_during_update"] = len(started)
            _require_one_runtime_folder(destination)
            foreign_intact()
            evidence["served_after_update"] = _serve(context, executable, vault)
            _require_no_unpacked_folder(context, executable, vault)

            _silent_install(context, destination, vault, "the reinstall")
            _require_one_runtime_folder(destination)
            _silent_install(context, destination, vault, "the downgrade", installer=previous)
            evidence["served_after_downgrade"] = _serve(context, executable, vault)
            _silent_install(context, destination, vault, "the second update")
            _require_one_runtime_folder(destination)
            evidence["served_after_second_update"] = _serve(context, executable, vault)
            foreign_intact()
        finally:
            evidence["uninstall_exit_code"] = _uninstall(context, destination)
        remaining = _installed_file_set(destination)
        evidence["remaining_after_uninstall"] = sorted(remaining)
        if remaining != {name.casefold() for name in foreign}:
            raise ScenarioError(f"uninstall left {sorted(remaining)}")
    except (ScenarioError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        raise ScenarioError(str(exc), evidence=evidence) from exc
    return evidence


def _require_served_version(context: Context, executable: Path, vault: Path, runtime: str) -> None:
    """Serve, and require the version the runtime folder is named after."""
    served = _serve(context, executable, vault)
    if served["server_version"] != runtime.removeprefix("_internal-"):
        raise ScenarioError(f"{runtime} is installed but {served['server_version']} is served")


def _rehearse_an_aborted_update(
    context: Context,
    destination: Path,
    vault: Path,
    failing: Path,
    old_runtime: str,
    evidence: dict[str, Any],
) -> None:
    """Fail an update after it has copied the program: the older one must start again."""
    executable = destination / "datacron.exe"
    old_program = digest(executable)
    blocker = destination / _REHEARSAL_BLOCKER
    blocker.mkdir()
    server = _Server(executable, vault, context.env, context.limit())
    try:
        aborted = _install(
            dataclasses.replace(context, installer=failing),
            destination=destination,
            vault_argument=f'/VAULT="{vault}"',
        )
    finally:
        server.kill()
    evidence["aborted_exit_code"] = aborted.returncode
    if aborted.returncode == 0:
        raise ScenarioError("the rehearsal installer did not abort")
    blocker.rmdir()
    if digest(executable) != old_program:
        raise ScenarioError("the aborted update did not put the program back")
    if _require_one_runtime_folder(destination) != old_runtime:
        raise ScenarioError(f"the aborted update left {_runtime_folders(destination)}")
    _require_served_version(context, executable, vault, old_runtime)


def _rehearse_a_rejected_update(
    context: Context,
    destination: Path,
    vault: Path,
    rejecting: Path,
    old_runtime: str,
    evidence: dict[str, Any],
) -> None:
    """Install a program that setup rejects: the older one must be put back."""
    executable = destination / "datacron.exe"
    old_program = digest(executable)
    server = _Server(executable, vault, context.env, context.limit())
    try:
        rejected = _install(
            dataclasses.replace(context, installer=rejecting),
            destination=destination,
            vault_argument=f'/VAULT="{vault}"',
        )
    finally:
        server.kill()
    evidence["rejected_exit_code"] = rejected.returncode
    if rejected.returncode != _SETUP_FAILED_EXIT:
        raise ScenarioError(f"the rejected update exited with {rejected.returncode}")
    if digest(executable) != old_program:
        raise ScenarioError("the rejected update did not put the program back")
    folders = _runtime_folders(destination)
    evidence["runtime_folders_after_rejection"] = folders
    if old_runtime not in folders:
        raise ScenarioError(f"the rejected update removed {old_runtime}: {folders}")
    _require_no_set_aside_program(destination)
    _require_served_version(context, executable, vault, old_runtime)
    # Setup does not roll back here: the new runtime folder stays beside the old one.
    others = [name for name in folders if name != old_runtime]
    if len(others) != 1:
        raise ScenarioError(f"expected one new runtime folder, found {folders}")
    # As if one file had been skipped or quarantined: setup counts the files, so
    # the successful update that follows has to restore it.
    files = sorted(path for path in (destination / others[0]).rglob("*") if path.is_file())
    if not files:
        raise ScenarioError(f"{others[0]} holds no file")
    files[0].unlink()


def _update_over_a_held_server(
    context: Context,
    destination: Path,
    vault: Path,
    old_runtime: str,
    evidence: dict[str, Any],
) -> None:
    """Update while a server stays open, then reinstall the same version."""
    executable = destination / "datacron.exe"
    server = _Server(executable, vault, context.env, context.limit())
    try:
        _silent_install(context, destination, vault, "the update", extra=("/NOCLOSEAPPLICATIONS",))
        if not server.ended(_DIAGNOSTIC_SECONDS):
            raise ScenarioError("a server of the older version survived the update")
    finally:
        server.kill()
    new_runtime = _require_one_runtime_folder(destination)
    evidence["runtime_folders"] = [old_runtime, new_runtime]
    if new_runtime == old_runtime:
        raise ScenarioError("the update did not change the runtime folder")
    _require_served_version(context, executable, vault, new_runtime)
    _require_no_unpacked_folder(context, executable, vault)
    _silent_install(context, destination, vault, "the reinstall")
    if _require_one_runtime_folder(destination) != new_runtime:
        raise ScenarioError("the reinstall changed the runtime folder")


def scenario_upgrade_between_runtime_folders(context: Context) -> dict[str, Any]:
    """Update between two one-folder builds, after two updates that fail.

    The first aborts after it has copied the program, and setup rejects the
    program of the second one: each time the older version must start again.
    The successful one runs with /NOCLOSEAPPLICATIONS while a
    server is held open, so that setup itself has to end it before it can remove
    the older runtime folder.
    """
    older, failing = context.older_installer, context.failing_installer
    rejecting = context.rejecting_installer
    if older is None or failing is None or rejecting is None:
        raise ScenarioError("the older, failing and rejecting installers were not provided")
    vault, _fixture = _write_canary_vault(context, "runtime-vault")
    destination = context.root / "app-runtime"
    evidence: dict[str, Any] = {}
    try:
        try:
            # Only this install asks for the index: consistent later means the updates kept it.
            _silent_install(
                context,
                destination,
                vault,
                "the older install",
                installer=older,
                extra=("/INDEX",),
            )
            old_runtime = _require_one_runtime_folder(destination)

            _rehearse_an_aborted_update(context, destination, vault, failing, old_runtime, evidence)
            _rehearse_a_rejected_update(
                context, destination, vault, rejecting, old_runtime, evidence
            )
            _update_over_a_held_server(context, destination, vault, old_runtime, evidence)
        finally:
            evidence["uninstall_exit_code"] = _uninstall(context, destination)
        remaining = sorted(_installed_file_set(destination))
        if remaining:
            raise ScenarioError(f"uninstall left {remaining}")
    except (ScenarioError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        raise ScenarioError(str(exc), evidence=evidence) from exc
    return evidence


_SCENARIOS: Final[tuple[tuple[str, Callable[[Context], dict[str, Any]]], ...]] = (
    ("install_reinstall_and_serve", scenario_install_reinstall_and_serve),
    ("ampersand_vault_path", scenario_ampersand_vault),
    ("trailing_backslash_vault_path", scenario_trailing_backslash),
    ("quote_in_vault_path_refused", scenario_quote_in_vault_path),
    ("user_path_entry_preserved", scenario_user_path_entry_is_preserved),
    ("superseded_unregistration_warns", scenario_superseded_unregistration_warns),
    (
        "refused_folder_change_keeps_the_previous_one",
        scenario_refused_folder_change_keeps_the_previous_one,
    ),
    ("silent_without_vault_refused", scenario_silent_without_vault),
)

# Scenarios that need inputs a plain run does not have. Each names the options it
# cannot run without; a run that lacks them lists the scenario as not covered, or
# fails when the caller said the scenarios were required.
_OPTIONAL_SCENARIOS: Final[
    tuple[tuple[str, Callable[[Context], dict[str, Any]], tuple[str, ...]], ...]
] = (
    (
        _SCENARIO_BUNDLED_RIPGREP,
        scenario_bundled_ripgrep_used,
        (_OPTION_RIPGREP_SHA256, _OPTION_RIPGREP_NOTICES_SHA256),
    ),
    (
        _SCENARIO_NO_RIPGREP_OVERLAY,
        scenario_no_ripgrep_overlay_removes_bundled_copy,
        (_OPTION_NO_RIPGREP_INSTALLER, _OPTION_NO_RIPGREP_SHA256),
    ),
    (
        _SCENARIO_UPGRADE_FROM_PREVIOUS,
        scenario_upgrade_from_previous_installer,
        (_OPTION_PREVIOUS_INSTALLER, _OPTION_PREVIOUS_SHA256),
    ),
    (
        _SCENARIO_UPGRADE_RUNTIME,
        scenario_upgrade_between_runtime_folders,
        (
            _OPTION_OLDER_INSTALLER,
            _OPTION_OLDER_SHA256,
            _OPTION_FAILING_INSTALLER,
            _OPTION_FAILING_SHA256,
            _OPTION_REJECTING_INSTALLER,
            _OPTION_REJECTING_SHA256,
        ),
    ),
)


# Run by --interactive only: they show the wizard, so they are kept apart from the
# silent round trip and report to their own file.
_INTERACTIVE_SCENARIOS: Final[tuple[tuple[str, Callable[[Context], dict[str, Any]]], ...]] = (
    ("wizard_default_choices_install", scenario_wizard_default_choices),
    ("wizard_unticked_memory_box_returns_to_one_folder", scenario_wizard_unticked_memory_box),
    ("wizard_empty_notes_folder_refused", scenario_wizard_empty_folder_refused),
    ("wizard_keep_after_resetconfig", scenario_wizard_keep_after_resetconfig),
    ("wizard_update_reaches_the_folder_probe", scenario_wizard_update_reaches_the_folder_probe),
    ("wizard_cancel_on_first_page_changes_nothing", scenario_wizard_cancel_on_the_first_page),
    (
        "wizard_update_keeps_the_folder_of_the_assistants",
        scenario_wizard_update_keeps_the_folder_of_the_assistants,
    ),
    (
        "wizard_unrecorded_memory_box_is_a_choice",
        scenario_wizard_unrecorded_memory_box_is_a_choice,
    ),
    (
        "wizard_runbooks_outside_the_notes_refused",
        scenario_wizard_runbooks_outside_the_notes_refused,
    ),
    (
        "wizard_write_request_waits_for_an_assistant",
        scenario_wizard_write_request_waits_for_an_assistant,
    ),
    ("wizard_french_pages", scenario_wizard_french_pages),
)


def _clean_environment() -> dict[str, str]:
    """Serve from a PATH that cannot reach a development Python or this checkout."""
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("DATACRON_", "PYTHON")) and key != "VIRTUAL_ENV"
    }
    env["PATH"] = str(Path(os.environ["SYSTEMROOT"]) / "System32")
    return env


def _build_parser() -> argparse.ArgumentParser:
    """Declare the command line; kept apart from ``main`` so tests can parse it."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installer", required=True, type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--allow-install", action="store_true")
    parser.add_argument(
        "--interactive",
        action="store_true",
        help="Click through the visible wizard instead of running the silent scenarios.",
    )
    parser.add_argument("--timeout", type=int, default=_DEFAULT_TIMEOUT)
    parser.add_argument(
        "--total-timeout",
        type=int,
        default=_DEFAULT_TOTAL_TIMEOUT,
        help="Seconds for the whole run; scenarios not reached are reported as failed.",
    )
    parser.add_argument(
        "--only",
        action="append",
        default=[],
        help="Run only the named scenario; repeat for several.",
    )
    parser.add_argument(
        _OPTION_RIPGREP_SHA256,
        help="Expected SHA-256 of {app}\\ripgrep\\rg.exe in the installer under test.",
    )
    parser.add_argument(
        _OPTION_RIPGREP_NOTICES_SHA256,
        help="Expected SHA-256 of {app}\\ripgrep\\THIRD-PARTY-NOTICES.txt.",
    )
    parser.add_argument(
        _OPTION_NO_RIPGREP_INSTALLER,
        type=Path,
        help="An installer built without ripgrep, reinstalled over the ripgrep build.",
    )
    parser.add_argument(
        _OPTION_NO_RIPGREP_SHA256,
        help="Expected SHA-256 of the installer named by --no-ripgrep-installer.",
    )
    for option, text_help in (
        (_OPTION_PREVIOUS_INSTALLER, "The last one-file installer, updated from."),
        (_OPTION_OLDER_INSTALLER, "A one-folder installer of a lower version."),
        (_OPTION_FAILING_INSTALLER, "The candidate built with /DRehearseFailure."),
        (_OPTION_REJECTING_INSTALLER, "The candidate built with --rehearse-rejection."),
    ):
        parser.add_argument(option, type=Path, help=text_help)
    for option, named in (
        (_OPTION_PREVIOUS_SHA256, _OPTION_PREVIOUS_INSTALLER),
        (_OPTION_OLDER_SHA256, _OPTION_OLDER_INSTALLER),
        (_OPTION_FAILING_SHA256, _OPTION_FAILING_INSTALLER),
        (_OPTION_REJECTING_SHA256, _OPTION_REJECTING_INSTALLER),
    ):
        parser.add_argument(option, help=f"Expected SHA-256 of the installer named by {named}.")
    parser.add_argument(
        "--require-upgrade-scenarios",
        action="store_true",
        help="Fail, instead of listing as not covered, an upgrade scenario lacking its inputs.",
    )
    parser.add_argument(
        "--require-ripgrep-scenarios",
        action="store_true",
        help="Fail, instead of listing as not covered, a ripgrep scenario lacking its inputs.",
    )
    return parser


def _option_value(arguments: argparse.Namespace, option: str) -> object:
    return getattr(arguments, option.lstrip("-").replace("-", "_"))


def _missing_options(arguments: argparse.Namespace, required: tuple[str, ...]) -> list[str]:
    return [option for option in required if _option_value(arguments, option) is None]


def _validate_arguments(parser: argparse.ArgumentParser, arguments: argparse.Namespace) -> None:
    """Refuse inconsistent options before anything is installed."""
    if arguments.timeout < 1 or arguments.total_timeout < 1:
        parser.error("timeout must be positive")
    for path_option, digest_option in _INSTALLER_OPTIONS:
        if (_option_value(arguments, path_option) is None) != (
            _option_value(arguments, digest_option) is None
        ):
            parser.error(f"{path_option} and {digest_option} go together")
    for option in (
        _OPTION_RIPGREP_SHA256,
        _OPTION_RIPGREP_NOTICES_SHA256,
        *(digest_option for _path, digest_option in _INSTALLER_OPTIONS),
    ):
        value = _option_value(arguments, option)
        if value is not None and not _SHA256_PATTERN.fullmatch(str(value)):
            parser.error(f"{option} must be 64 hexadecimal characters")
    for name, _run, required in _OPTIONAL_SCENARIOS:
        missing = _missing_options(arguments, required)
        if name in arguments.only and missing:
            parser.error(f"--only {name} needs {', '.join(missing)}")


def _select_scenarios(
    arguments: argparse.Namespace,
) -> tuple[list[tuple[str, Callable[[Context], dict[str, Any]]]], dict[str, list[str]]]:
    """Return the scenarios to run and, for those without inputs, the missing options."""
    wanted = set(arguments.only)
    if arguments.interactive:
        chosen = [(n, r) for n, r in _INTERACTIVE_SCENARIOS if not wanted or n in wanted]
        return chosen, {}
    selected = [(name, run) for name, run in _SCENARIOS if not wanted or name in wanted]
    unavailable: dict[str, list[str]] = {}
    for name, run, required in _OPTIONAL_SCENARIOS:
        if wanted and name not in wanted:
            continue
        missing = _missing_options(arguments, required)
        if missing:
            unavailable[name] = missing
        else:
            selected.append((name, run))
    return selected, unavailable


def main() -> int:
    """Install only on an opted-in disposable machine; retain evidence for each scenario."""
    parser = _build_parser()
    arguments = parser.parse_args()
    _validate_arguments(parser, arguments)
    installation_guard(arguments.allow_install)
    installer = arguments.installer.resolve(strict=True)
    if digest(installer) != arguments.sha256.lower():
        raise RuntimeError("Installer SHA256 mismatch")
    others: dict[str, Path | None] = {}
    for path_option, digest_option in _INSTALLER_OPTIONS:
        given = _option_value(arguments, path_option)
        resolved = None if given is None else Path(str(given)).resolve(strict=True)
        if resolved is not None:
            expected = str(_option_value(arguments, digest_option)).lower()
            if digest(resolved) != expected:
                raise RuntimeError(f"SHA256 mismatch for {path_option}")
        others[path_option] = resolved

    selected, unavailable = _select_scenarios(arguments)
    if not selected and not unavailable:
        parser.error("no scenario matches --only")

    results: dict[str, Any] = {}
    not_covered: list[str] = [] if arguments.interactive else [_MANUAL_STEP]
    for name, missing in unavailable.items():
        reason = f"{name}: not run, missing {', '.join(missing)}"
        required_switch = (
            arguments.require_upgrade_scenarios
            if name in _UPGRADE_SCENARIOS
            else arguments.require_ripgrep_scenarios
        )
        if required_switch:
            results[name] = {"passed": False, "error": f"ScenarioError: {reason}"}
        else:
            not_covered.append(reason)
    # Failed until it has run: a run that is cut leaves no scenario unaccounted.
    for name, _run in selected:
        results[name] = {"passed": False, "error": _NOT_RUN}
    environment = _clean_environment()

    def write_report() -> tuple[list[str], list[str]]:
        failures = [name for name, result in results.items() if not result["passed"]]
        inconclusive = [
            name
            for name, result in results.items()
            if result["passed"]
            and isinstance(result.get("evidence"), dict)
            and result["evidence"].get("inconclusive")
        ]
        report = {
            "installer_sha256": arguments.sha256,
            "runtime_path": environment["PATH"],
            "scenarios": results,
            "failed": failures,
            "inconclusive": inconclusive,
            "not_covered": not_covered,
            "scope": (
                "disposable_windows_interactive_wizard"
                if arguments.interactive
                else "disposable_windows_silent_install_not_interactive_gui"
            ),
        }
        arguments.report.parent.mkdir(parents=True, exist_ok=True)
        # Replaced in one step: a run cut while writing keeps the previous report.
        partial = arguments.report.with_name(f"{arguments.report.name}.partial")
        partial.write_text(json.dumps(report, indent=2), encoding="utf-8")
        _replace_with_retry(partial, arguments.report)
        return failures, inconclusive

    write_report()
    make_context = functools.partial(
        Context,
        installer=installer,
        env=environment,
        timeout=arguments.timeout,
        ripgrep_sha256=arguments.ripgrep_sha256,
        ripgrep_notices_sha256=arguments.ripgrep_notices_sha256,
        no_ripgrep_installer=others[_OPTION_NO_RIPGREP_INSTALLER],
        previous_installer=others[_OPTION_PREVIOUS_INSTALLER],
        older_installer=others[_OPTION_OLDER_INSTALLER],
        failing_installer=others[_OPTION_FAILING_INSTALLER],
        rejecting_installer=others[_OPTION_REJECTING_INSTALLER],
        no_ripgrep_sha256=arguments.no_ripgrep_sha256,
        # Beside the report, so that the upload of the evidence can name both.
        pictures=(
            arguments.report.with_name(f"{arguments.report.stem}-pictures").resolve()
            if arguments.interactive
            else None
        ),
        logs=arguments.report.with_name(f"{arguments.report.stem}-logs").resolve(),
    )
    # A wait inside Python has no limit of its own: the interpreter ends it.
    faulthandler.dump_traceback_later(
        arguments.total_timeout + _HARD_EXIT_MARGIN_SECONDS, exit=True, file=_STANDARD_ERROR
    )
    try:
        _run_selected(selected, results, write_report, make_context, arguments.total_timeout)
    finally:
        faulthandler.cancel_dump_traceback_later()
    failures, inconclusive = write_report()
    print(
        json.dumps(
            {
                "failed": failures,
                "inconclusive": inconclusive,
                "report": str(arguments.report),
            }
        )
    )
    return 1 if failures else 0


def _replace_with_retry(source: Path, target: Path) -> None:
    """Replace ``target``, waiting a moment while another program holds it."""
    for attempt in range(1, _REPLACE_ATTEMPTS + 1):
        try:
            source.replace(target)
        except PermissionError:
            if attempt == _REPLACE_ATTEMPTS:
                raise
            time.sleep(_REPLACE_RETRY_SECONDS)
        else:
            return


def _run_selected(
    selected: list[tuple[str, Callable[[Context], dict[str, Any]]]],
    results: dict[str, Any],
    write_report: Callable[[], object],
    make_context: Callable[..., Context],
    total_timeout: int,
) -> None:
    """Run each scenario in a folder of its own, keeping the report current."""

    # The log of a program is followed from a thread of its own.
    writing = threading.Lock()

    def keep_current(name: str, running: dict[str, Any]) -> None:
        results[name] = {"passed": False, "error": _STOPPED_DURING, "running": running}
        # The report is a convenience here: the program that runs comes first.
        with writing, contextlib.suppress(OSError):
            write_report()

    deadline = time.monotonic() + total_timeout
    for name, run in selected:
        _say(f"scenario {name}: start")
        started = time.monotonic()
        if started >= deadline:
            results[name]["error"] = (
                f"ScenarioError: not run: the total limit of {total_timeout} s was spent"
            )
        else:
            with tempfile.TemporaryDirectory(
                prefix=f"datacron-{name}-", ignore_cleanup_errors=True
            ) as directory:
                context = make_context(
                    root=Path(directory),
                    deadline=deadline,
                    scenario=name,
                    progress=functools.partial(keep_current, name),
                )
                results[name] = _run_scenario(run, context)
        try:
            write_report()
        except OSError as exc:
            # The last write of the run stays strict: the next scenarios matter more.
            _say(f"scenario {name}: the report could not be written yet: {exc!r}")
        for earlier in results[name].get("earlier_errors", []):
            _say(f"scenario {name}: earlier error: {earlier['error']}")
        for line in results[name].get("uninstaller_log_lines", []):
            _say(f"scenario {name}: uninstaller: {line}")
        verdict = "passed" if results[name]["passed"] else f"FAILED {results[name]['error']}"
        _say(f"scenario {name}: end after {time.monotonic() - started:.1f} s, {verdict}")


def _earlier_errors(exc: BaseException) -> list[dict[str, Any]]:
    """Return what was being handled when ``exc`` was raised, nearest first."""
    found: list[dict[str, Any]] = []
    link = exc.__context__
    while link is not None:
        evidence = link.evidence if isinstance(link, ScenarioError) else None
        repeated = str(link) == str(exc) and evidence is None
        if not isinstance(link, subprocess.TimeoutExpired) and not repeated:
            entry: dict[str, Any] = {"error": f"{type(link).__name__}: {link}"}
            if evidence is not None:
                entry["evidence"] = evidence
            found.append(entry)
        link = link.__context__
    return found


def _readable_tail(log: Path) -> list[str]:
    """Return the tail of ``log``, or why it cannot be read."""
    try:
        return _log_tail(log)
    except OSError as exc:
        return [f"could not be read: {exc!r}"]


def _uninstaller_errors(root: Path) -> list[str]:
    """Return the lines in which an uninstaller of this scenario reported an error."""
    found: list[str] = []
    for log in sorted(root.glob("*.uninstall.log")):
        with contextlib.suppress(OSError):
            text = log.read_text(encoding="utf-8", errors="replace")
            found.extend(
                line for line in text.splitlines() if any(mark in line for mark in _UNINSTALL_MARKS)
            )
    return found


def _run_scenario(run: Callable[[Context], dict[str, Any]], context: Context) -> dict[str, Any]:
    """Run one scenario and turn whatever happens into its entry of the report.

    Every exception is a failure of that scenario alone: the MCP client raises
    types of its own, and one escaping would lose the scenarios that follow.
    """
    leftover: dict[str, Any] = {}
    result: dict[str, Any]
    try:
        leftover = _forget_installer_state()
        result = {"passed": True, "evidence": run(context)}
    except Exception as exc:
        result = {"passed": False, "error": f"{type(exc).__name__}: {exc}"}
        if isinstance(exc, ScenarioError) and exc.evidence is not None:
            result["evidence"] = exc.evidence
        # A failing uninstall in a ``finally`` replaces the error that led there.
        earlier = _earlier_errors(exc)
        if earlier:
            result["earlier_errors"] = earlier
    if context.stopped:
        # A program that had to be stopped fails its scenario, whatever it concluded.
        if result["passed"]:
            result["passed"] = False
            result["error"] = "ScenarioError: a program had to be stopped"
        result["stopped_programs"] = context.stopped
    # Read while the folder of the scenario still exists: it goes with its logs.
    if not result["passed"]:
        logs = {path.name: _readable_tail(path) for path in sorted(context.root.glob("*.log"))}
        if logs:
            result["logs"] = logs
    removal = _uninstaller_errors(context.root)
    if removal:
        result["uninstaller_log_lines"] = removal
    if any(value is not None and value is not False for value in leftover.values()):
        result["state_left_by_an_earlier_scenario"] = leftover
    return result


if __name__ == "__main__":
    raise SystemExit(main())
