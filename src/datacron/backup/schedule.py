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
"""Run the regular backup from the operating system's scheduler.

Windows gets a per-user task; Linux and macOS get the entry to install by hand, and
nothing is changed. No thread or timer runs inside the MCP server.
"""

from __future__ import annotations

import asyncio
import ctypes
import locale
import os
import plistlib
import re
import shlex
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Final
from xml.sax.saxutils import escape

from datacron.backup import BackupError
from datacron.backup.leftovers import temporary_folder
from datacron.core.logger import get_logger

__all__ = [
    "DEFAULT_TIME",
    "TASK_NAME",
    "backup_command",
    "is_scheduled",
    "manual_entry",
    "parse_time",
    "register_task",
    "remove_task",
    "task_xml",
]

_LOGGER = get_logger("backup.schedule")

TASK_NAME: Final[str] = "Datacron Backup"
DEFAULT_TIME: Final[str] = "12:30"
_LAUNCHD_LABEL: Final[str] = "datacron.backup"
_TIME_PATTERN: Final[re.Pattern[str]] = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
_SCHTASKS: Final[str] = "schtasks"
_TASK_NAMESPACE: Final[str] = "http://schemas.microsoft.com/windows/2004/02/mit/task"
_TASK_TIME_LIMIT: Final[str] = "PT2H"
_SCHEDULER_TIMEOUT_SECONDS: Final[int] = 60
# Questions asked while somebody waits for a listing, all of them together.
_QUERY_TIMEOUT_SECONDS: Final[int] = 3
# What ``schtasks /Query`` exits with when there is no task of that name. It exits
# with the same code when it fails, so the answer is checked against a second query.
_TASK_ABSENT_CODE: Final[int] = 1
# A task folder that ships with Windows and is quick to list: a working scheduler answers 0.
_PROBE_FOLDER: Final[str] = "\\Microsoft\\Windows\\Defrag\\"

# Returns the exit code and what the program printed.
Runner = Callable[[list[str]], tuple[int, str]]


def _console_encoding() -> str:
    """Return the encoding console programs write in: the OEM code page on Windows."""
    encoding = locale.getpreferredencoding(False)
    if sys.platform == "win32":
        encoding = f"cp{ctypes.windll.kernel32.GetOEMCP()}"
    return encoding


async def _execute(arguments: list[str], seconds: float) -> tuple[int, str]:
    process = await asyncio.create_subprocess_exec(
        *arguments,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        output, _ = await asyncio.wait_for(process.communicate(), seconds)
    except TimeoutError:
        process.kill()
        await process.wait()
        raise
    return process.returncode or 0, output.decode(_console_encoding(), "replace")


def _run(arguments: list[str], timeout: float = _SCHEDULER_TIMEOUT_SECONDS) -> tuple[int, str]:
    return asyncio.run(_execute(arguments, timeout))


def backup_command() -> list[str]:
    """Return the command a scheduler runs, for this installation."""
    arguments = ["backup", "run", "--if-due"]
    if getattr(sys, "frozen", False):
        return [sys.executable, *arguments]
    return [_windowless(sys.executable), "-m", "datacron.cli", *arguments]


def _windowless(interpreter: str) -> str:
    """Return ``pythonw.exe`` beside a Windows interpreter, so that no console opens."""
    if sys.platform == "win32":
        candidate = Path(interpreter).with_name("pythonw.exe")
        if candidate.is_file():
            return str(candidate)
    return interpreter


def parse_time(at: str) -> tuple[int, int]:
    match = _TIME_PATTERN.fullmatch(at.strip())
    if match is None:
        raise BackupError("backup.error.bad_time", value=at)
    return int(match.group(1)), int(match.group(2))


def task_xml(at: str, user: str) -> str:
    """Describe a daily task that catches up after sleep and also runs on battery."""
    hour, minute = parse_time(at)
    command = backup_command()
    principal = f"<UserId>{escape(user)}</UserId>" if user else ""
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="{_TASK_NAMESPACE}">
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>{date.today().isoformat()}T{hour:02d}:{minute:02d}:00</StartBoundary>
      <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>
    </CalendarTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      {principal}<LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>{_TASK_TIME_LIMIT}</ExecutionTimeLimit>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(command[0])}</Command>
      <Arguments>{escape(subprocess.list2cmdline(command[1:]))}</Arguments>
    </Exec>
  </Actions>
</Task>
"""


def _current_user() -> str:
    name = os.environ.get("USERNAME", "")
    domain = os.environ.get("USERDOMAIN", "")
    return f"{domain}\\{name}" if domain and name else name


def _call(
    runner: Runner | None,
    arguments: list[str],
    refused: Callable[[str], BackupError],
) -> None:
    try:
        code, output = (runner or _run)(arguments)
    except (OSError, TimeoutError) as exc:
        raise refused(str(exc)) from exc
    if code != 0:
        raise refused(output.strip())


def _refused(detail: str) -> BackupError:
    return BackupError(
        "backup.error.schedule_failed",
        detail=detail,
        command=subprocess.list2cmdline(backup_command()),
    )


def _not_removed(detail: str) -> BackupError:
    return BackupError("backup.error.unschedule_failed", detail=detail, name=TASK_NAME)


def register_task(at: str, *, runner: Runner | None = None) -> None:
    """Create or replace the Windows task of the current user."""
    definition = task_xml(at, _current_user())
    with temporary_folder() as work:
        path = work / "task.xml"
        path.write_text(definition, encoding="utf-16")
        _call(runner, [_SCHTASKS, "/Create", "/TN", TASK_NAME, "/XML", str(path), "/F"], _refused)


def remove_task(*, runner: Runner | None = None) -> bool:
    """Delete the task; return ``False`` when there was none to delete."""
    try:
        code, _output = (runner or _run)([_SCHTASKS, "/Query", "/TN", TASK_NAME])
    except (OSError, TimeoutError) as exc:
        raise _not_removed(str(exc)) from exc
    if code != 0:
        return False
    _call(runner, [_SCHTASKS, "/Delete", "/TN", TASK_NAME, "/F"], _not_removed)
    return True


def is_scheduled(*, runner: Runner | None = None) -> bool | None:
    """Return whether the Windows task exists, or ``None`` when it cannot be told.

    It only asks. The exit code alone is read: what ``schtasks`` prints follows the
    language of Windows. ``False`` is returned only when the scheduler answers for
    something else: a refused or failed query must not pass for an absent task.
    """
    deadline = time.monotonic() + _QUERY_TIMEOUT_SECONDS

    def within_the_time_left(arguments: list[str]) -> tuple[int, str]:
        return _run(arguments, deadline - time.monotonic())

    ask = runner or within_the_time_left
    try:
        code, _output = ask([_SCHTASKS, "/Query", "/TN", TASK_NAME])
        if code == 0:
            return True
        if code == _TASK_ABSENT_CODE and ask([_SCHTASKS, "/Query", "/TN", _PROBE_FOLDER])[0] == 0:
            return False
    except Exception:  # a line of a listing must never stop it
        _LOGGER.debug("The scheduled backup task cannot be queried", exc_info=True)
    return None


def manual_entry(at: str, platform: str) -> str:
    """Return the launchd property list (macOS) or the crontab line (elsewhere)."""
    hour, minute = parse_time(at)
    command = backup_command()
    if platform == "darwin":
        payload = {
            "Label": _LAUNCHD_LABEL,
            "ProgramArguments": command,
            "StartCalendarInterval": {"Hour": hour, "Minute": minute},
        }
        return plistlib.dumps(payload).decode("utf-8")
    # cron reads an unescaped percent sign as a line break.
    return f"{minute} {hour} * * * {shlex.join(command)}".replace("%", "\\%")
