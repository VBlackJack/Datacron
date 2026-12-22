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
"""One judgement of a vault's regular backup for everything that shows it.

``doctor``, ``get_health``, ``session_context`` and the Companion report the same
state from here, so the owner never gets two answers. Only the settings file of
this computer is read: no lock, and neither the vault nor the destination.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, Literal

from datacron.backup import BackupError
from datacron.backup.settings import BackupProfile, read_profiles
from datacron.backup.status import BackupStatus, backup_status, status_of

__all__ = [
    "UNREADABLE_KEY",
    "BackupHealth",
    "BackupState",
    "find_profile",
    "read_backup_health",
]

BackupState = Literal["none", "unreadable", "failed", "incomplete", "late", "waiting", "ok"]
UNREADABLE_KEY: Final[str] = "backup.error.settings_invalid"
# What a damaged or locked settings file can raise, including a timestamp nobody
# can compare: a report about backups must never break the report that holds it.
# OverflowError: a stored interval too large for a duration.
_UNREADABLE: Final = (BackupError, OSError, ValueError, TypeError, OverflowError)
_CONFIGURE_COMMAND: Final[str] = "datacron backup configure"


@dataclass(frozen=True, slots=True)
class BackupHealth:
    """The state of one vault's regular backup."""

    state: BackupState
    status: BackupStatus | None = None
    # Entries missing from the newest archive; meaningful when ``state`` is incomplete.
    problems: int = 0

    @property
    def needs_attention(self) -> bool:
        """Whether a configured backup failed or is late."""
        status = self.status
        return status is not None and (status.late or status.last_error is not None)

    def report(self) -> dict[str, object]:
        """Return the content-free block of ``get_health``: no path, no vault value."""
        status = self.status
        if status is None:
            return {
                "configured": False,
                "last_success": None,
                "last_complete": None,
                "late": False,
                "last_error": UNREADABLE_KEY if self.state == "unreadable" else None,
            }
        return {
            "configured": True,
            "last_success": status.last_success,
            "last_complete": status.last_complete,
            "late": status.late,
            "last_error": status.last_error,
        }


def _powershell_quoted(path: Path | str) -> str:
    """Quote a folder so that PowerShell expands nothing in it."""
    escaped = str(path).replace("'", "''")
    return f"'{escaped}'"


def configure_command(vault: Path | str, memory: Path | str | None) -> str:
    """Return the command that configures the backup of one vault, ready to paste."""
    command = f"{_CONFIGURE_COMMAND} --vault {_powershell_quoted(vault)}"
    if memory is not None and str(memory) != str(vault):
        command += f" --memory-vault {_powershell_quoted(memory)}"
    return command


def find_profile(memory_base: Path) -> tuple[str, BackupProfile] | None:
    """Return the key and settings of the backup of a vault, when one is configured."""
    now = datetime.now(UTC)
    status = backup_status(memory_base, now=now)
    if status is None:
        return None
    for key, profile in read_profiles()[0].items():
        if status_of(profile, now).vault == status.vault:
            return key, profile
    return None


def _state(status: BackupStatus) -> BackupState:
    if status.last_error is not None:
        return "failed"
    # A run with problems moves the last success and leaves the last complete one.
    if status.last_success != status.last_complete:
        return "incomplete"
    if status.late:
        return "late"
    return "waiting" if status.last_success is None else "ok"


def _newest_problems(memory_base: Path) -> int:
    found = find_profile(memory_base)
    if found is None or not found[1].archives:
        return 0
    return max(found[1].archives, key=lambda record: record.sequence).problems


def read_backup_health(memory_base: Path) -> BackupHealth:
    """Judge the backup of the memory vault ``memory_base``; never raises."""
    try:
        status = backup_status(memory_base)
        if status is None:
            return BackupHealth("none")
        state = _state(status)
        problems = _newest_problems(memory_base) if state == "incomplete" else 0
    except _UNREADABLE:
        return BackupHealth("unreadable")
    return BackupHealth(state, status, problems)
