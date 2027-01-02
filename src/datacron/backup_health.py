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

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, Literal

from datacron.backup import BackupError, printable, shell_quoted, shows_as_is
from datacron.backup.layout import memories_that_replaced
from datacron.backup.settings import BackupProfile, read_profiles
from datacron.backup.status import (
    BackupStatus,
    backup_status,
    profiles_of_documents,
    reminder_chosen,
    status_of,
)
from datacron.i18n import t

__all__ = [
    "UNREADABLE_KEY",
    "BackupHealth",
    "BackupState",
    "find_profile",
    "former_backups",
    "moved_notice",
    "read_backup_health",
    "remove_command",
]

BackupState = Literal[
    "none", "moved", "unreadable", "failed", "incomplete", "late", "waiting", "ok"
]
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
    # Whether the person chose the delay after which this late backup is late.
    chosen: bool = False

    @property
    def needs_attention(self) -> bool:
        """Whether a configured backup failed, is late or saves another memory vault."""
        if self.state == "moved":
            return True
        status = self.status
        return status is not None and (status.late or status.last_error is not None)

    def report(self) -> dict[str, object]:
        """Return the content-free block of ``get_health``: no path, no vault value."""
        status = self.status
        if status is None or self.state == "moved":
            moved: dict[str, object] = {"other_memory_vault": True} if self.state == "moved" else {}
            return {
                **moved,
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


def configure_command(vault: Path | str, memory: Path | str | None) -> str | None:
    """Return the command that configures the backup of one vault, ready to paste.

    ``None`` when a folder name holds a character that cannot be shown as it is.
    """
    apart = memory is not None and str(memory) != str(vault)
    quoted = shell_quoted([vault, memory] if apart and memory is not None else [vault])
    command = f"{_CONFIGURE_COMMAND} --vault {quoted[0]}"
    if apart:
        command += f" --memory-vault {quoted[1]}"
    return command if shows_as_is(command) else None


def moved_notice(vault: Path, memory: Path | None) -> str | None:
    """Return the line to print when the regular backup saves an abandoned memory vault."""
    health = read_backup_health(memory or vault, vault)
    if health.state != "moved" or health.status is None:
        return None
    return t(
        "backup.notice.memory_moved",
        old=printable(health.status.vault),
        command=configure_command(vault, memory) or t("backup.notice.invisible_name"),
    )


def remove_command(profile: BackupProfile) -> str | None:
    """Return the command that removes one backup, ready to paste.

    ``None`` when a folder name holds a character that cannot be shown as it is.
    """
    vault, memory = shell_quoted([profile.vault_root, profile.memory_root or profile.vault_root])
    command = f"{_CONFIGURE_COMMAND} --remove --vault {vault} --memory-vault {memory}"
    return command if shows_as_is(command) else None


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


def former_backups(
    profiles: Mapping[str, BackupProfile], documents: Path, memory_base: Path
) -> list[tuple[str, BackupProfile]]:
    """Return the backups of ``documents`` whose memory vault was abandoned.

    Empty when ``memory_base`` has its own backup. One whose memory vault is still
    declared, or that nothing contradicts, is not one of them. The newest comes last.
    """
    return [
        (key, profile)
        for key, profile in profiles_of_documents(profiles, documents, memory_base)
        if memories_that_replaced(documents, Path(profile.memory_root or profile.vault_root))
    ]


def read_backup_health(memory_base: Path, documents: Path | None = None) -> BackupHealth:
    """Judge the backup of the memory vault ``memory_base``; never raises.

    With the ``documents`` vault given, a backup of it that saves another memory
    vault is told apart from no backup at all.
    """
    try:
        status = backup_status(memory_base)
        if status is None:
            if documents is not None:
                others = former_backups(read_profiles()[0], documents, memory_base)
                if others:
                    key, former = others[-1]
                    held = status_of(former, datetime.now(UTC), key=key)
                    return BackupHealth("moved", held)
            return BackupHealth("none")
        state = _state(status)
        problems = _newest_problems(memory_base) if state == "incomplete" else 0
        found = find_profile(memory_base) if status.late else None
    except _UNREADABLE:
        return BackupHealth("unreadable")
    chosen = found is not None and reminder_chosen(found[1])
    return BackupHealth(state, status, problems, chosen)
