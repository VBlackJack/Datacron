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
"""How the regular backup of a vault is doing, for any part of Datacron that asks."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final

from datacron.backup.settings import BackupProfile, read_profiles

__all__ = ["BackupStatus", "backup_status", "status_of"]

# A backup is late once this many intervals passed without a complete one.
_LATE_INTERVALS: Final[int] = 2


@dataclass(frozen=True, slots=True)
class BackupStatus:
    """The health of one vault's regular backup."""

    vault: str
    last_success: str | None
    last_complete: str | None
    last_error: str | None
    last_error_at: str | None
    late: bool


def status_of(profile: BackupProfile, now: datetime) -> BackupStatus:
    """Judge one profile. A backup never completed is measured from its configuration."""
    reference = profile.last_complete or profile.configured_at
    allowed = timedelta(hours=_LATE_INTERVALS * profile.interval_hours)
    late = reference is None or now - datetime.fromisoformat(reference) > allowed
    return BackupStatus(
        vault=profile.memory_root or profile.vault_root,
        last_success=profile.last_success,
        last_complete=profile.last_complete,
        last_error=profile.last_error,
        last_error_at=profile.last_error_at,
        late=late,
    )


def _lexical(path: str | Path) -> str:
    return os.path.normcase(os.path.abspath(os.path.expanduser(path)))


def backup_status(memory_base: Path, *, now: datetime | None = None) -> BackupStatus | None:
    """Return the backup health of a vault, or ``None`` when none is configured.

    Reads the machine settings file only: no lock, and neither the vault nor the
    destination is touched, so an absent drive or share cannot make it hang. An
    unreadable settings file raises :class:`~datacron.backup.BackupError`.
    """
    wanted = _lexical(memory_base)
    for key, profile in read_profiles()[0].items():
        if wanted in {_lexical(key), _lexical(profile.memory_root or profile.vault_root)}:
            return status_of(profile, now or datetime.now(UTC))
    return None
