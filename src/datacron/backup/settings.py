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
"""Machine-level backup settings and the catalog of the archives this computer wrote.

``backup.json`` sits beside ``companion.json`` and is keyed by memory vault: the
vault's own ``VAULT.yaml`` travels to other computers, and a client's environment
would keep the old folder forever.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from pathlib import Path
from typing import Any, Final, TypeVar

from datacron.backup import BackupError, make_private
from datacron.config_contract import ENV_COMPANION_CONFIG, HASH_ABSENT, companion_config_path
from datacron.core.config import DEFAULT_VAULT_LOCK_TIMEOUT_SECONDS
from datacron.core.durability import atomic_durable_write
from datacron.core.vault_writer import VaultLockBusyError, hold_sidecar_lock

__all__ = [
    "DEFAULT_INTERVAL_HOURS",
    "DEFAULT_REMINDER_DAYS",
    "ENV_BACKUP_CONFIG",
    "MAX_INTERVAL_HOURS",
    "REMINDER_DAYS",
    "ArchiveRecord",
    "BackupProfile",
    "EmptiedRecord",
    "backup_config_path",
    "forget_reminders",
    "hold_run_lock",
    "key_digest",
    "local_backups_dir",
    "profile_key",
    "read_profiles",
    "remove_profile",
    "set_aside_unreadable_settings",
    "update_profile",
]

ENV_BACKUP_CONFIG: Final[str] = "DATACRON_BACKUP_CONFIG"
DEFAULT_INTERVAL_HOURS: Final[int] = 24
# One year: anything longer is not a regular backup, and a huge value overflows dates.
MAX_INTERVAL_HOURS: Final[int] = 8760
# What a first choice made in the panel stores, and the days the panel offers.
DEFAULT_REMINDER_DAYS: Final[int] = 30
REMINDER_DAYS: Final[tuple[int, ...]] = (7, DEFAULT_REMINDER_DAYS, 90)
_MAX_REMINDER_DAYS: Final[int] = 365
_FILENAME: Final[str] = "backup.json"
_LOCAL_DIR_NAME: Final[str] = "backups"
_SETTINGS_LOCK_KEY: Final[str] = "backup-settings"
_RUN_LOCK_PREFIX: Final[str] = "backup-run:"
_FORMAT_VERSION: Final[int] = 1
# Beside "vaults", not inside a profile: the first version with backups refuses a
# profile that holds a key it does not know, and ignores what stands beside them.
_LEFT_OUT_KEY: Final[str] = "documents_left_out"
# The marks of the records stand there too, by archive name: that version builds a record
# from every key it holds.
_MARKS_KEY: Final[str] = "archive_destinations"
_MARKED_KIND: Final[str] = "destination"
_REMINDERS_KEY: Final[str] = "reminder_days"
_KEY_DIGEST_CHARS: Final[int] = 8
_ASIDE_STAMP: Final[str] = "%Y%m%dT%H%M%S%fZ"
_Row = TypeVar("_Row")


@dataclass(slots=True)
class ArchiveRecord:
    """One archive this computer wrote; rotation touches nothing else."""

    name: str
    directory: str
    size: int
    created: str
    set_id: str
    kind: str
    history: bool
    pending: bool
    verified: bool = True
    # Catalog insertion order: retention never trusts the clock to tell which is newer.
    sequence: int = 0
    complete: bool = True
    problems: int = 0
    # The mark of the destination it was written in; empty when nothing tells.
    destination_id: str = ""

    @property
    def path(self) -> Path:
        return Path(self.directory) / self.name


@dataclass(frozen=True, slots=True)
class EmptiedRecord:
    """A folder found empty that held files in an earlier complete archive."""

    folder: str
    label: str
    since: str
    files: int


@dataclass(slots=True)
class BackupProfile:
    """The regular backup of one memory vault."""

    vault_root: str
    memory_root: str | None
    destination: str
    with_history: bool = False
    synced: bool = False
    cleartext_acknowledged: bool = False
    interval_hours: int = DEFAULT_INTERVAL_HOURS
    write_folders: list[str] = field(default_factory=list)
    runbook_vault: str | None = None
    last_success: str | None = None
    last_complete: str | None = None
    # A catalog key and its parameters, never a rendered sentence.
    last_error: str | None = None
    last_error_params: dict[str, str] = field(default_factory=dict)
    last_error_at: str | None = None
    configured_at: str | None = None
    destination_id: str = ""
    held_folders: list[str] = field(default_factory=list)
    held_mounts: list[str] = field(default_factory=list)
    held_files: dict[str, int] = field(default_factory=dict)
    held_since: dict[str, str] = field(default_factory=dict)
    emptied: list[EmptiedRecord] = field(default_factory=list)
    archives: list[ArchiveRecord] = field(default_factory=list)
    # Take every file of the vault; follows the vault, not the destination.
    include_documents: bool = False
    # The synced destination was accepted knowing that git histories go with it.
    git_acknowledged: bool = False
    # Files the last successful run did not take; None when no run has recorded it.
    documents_left_out: int | None = None
    # Days without a complete backup before the person is reminded; 0 is never, and
    # None leaves the rule of the interval.
    reminder_days: int | None = None
    # No program sends the destination, the person said, though its name says so.
    declared_local: bool = False


def backup_config_path() -> Path:
    variable = ENV_BACKUP_CONFIG
    override = os.environ.get(variable, "").strip()
    try:
        if override:
            return Path(override).expanduser().resolve()
        variable = ENV_COMPANION_CONFIG
        override = os.environ.get(variable, "").strip()
        return companion_config_path().with_name(_FILENAME)
    except RuntimeError as exc:
        # With neither variable set, no setting is at fault and none is named.
        if not override:
            raise
        try:
            Path(override).expanduser()
        except RuntimeError:
            raise BackupError(
                "backup.error.home_unresolved", variable=variable, value=override
            ) from exc
        # Python 3.11 raises RuntimeError for a link loop too: the home is not at fault.
        raise BackupError("backup.error.configuration", detail=f"{variable}: {exc}") from exc


def profile_key(memory_base: Path) -> str:
    return os.path.normcase(str(memory_base.expanduser().resolve()))


def key_digest(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:_KEY_DIGEST_CHARS]


def local_backups_dir(key: str) -> Path:
    """Return the unsynced folder that keeps the complete archives of one vault."""
    return backup_config_path().parent / _LOCAL_DIR_NAME / key_digest(key)


def _known(kind: type[_Row], values: dict[str, Any]) -> _Row:
    """Build one row, ignoring the keys a newer version added."""
    names = {item.name for item in fields(kind)}  # type: ignore[arg-type]
    return kind(**{name: value for name, value in values.items() if name in names})


def _profile(value: dict[str, Any]) -> BackupProfile:
    rows = {
        "archives": [_known(ArchiveRecord, row) for row in value["archives"]],
        "emptied": [_known(EmptiedRecord, row) for row in value.get("emptied", [])],
    }
    return _known(BackupProfile, {**value, **rows})


def _stored(profile: BackupProfile) -> dict[str, Any]:
    """Render one profile. A false new setting is left out: older versions refuse the key."""
    value = asdict(profile)
    del value[_LEFT_OUT_KEY]
    del value[_REMINDERS_KEY]
    for name in ("include_documents", "git_acknowledged", "declared_local"):
        if not value[name]:
            del value[name]
    for row in value["archives"]:
        del row["destination_id"]
    return value


def _marks(profile: BackupProfile) -> dict[str, str]:
    """Return the mark each archive of a destination was written under, by its name."""
    return {
        record.name: record.destination_id
        for record in profile.archives
        if record.kind == _MARKED_KIND and record.destination_id
    }


def _read_marks(profiles: dict[str, BackupProfile], stored: object) -> None:
    """Give each record of a destination its mark; anything but a text means unknown."""
    vaults = stored if isinstance(stored, dict) else {}
    for key, profile in profiles.items():
        marks = vaults.get(key)
        marks = marks if isinstance(marks, dict) else {}
        for record in profile.archives:
            mark = marks.get(record.name) if record.kind == _MARKED_KIND else None
            record.destination_id = mark if isinstance(mark, str) else ""


def _read_left_out(profiles: dict[str, BackupProfile], stored: object) -> None:
    """Give each profile the count of its last run; anything but a count means unknown."""
    counts = stored if isinstance(stored, dict) else {}
    for key, profile in profiles.items():
        count = counts.get(key)
        profile.documents_left_out = count if type(count) is int and count >= 0 else None


def _read_reminders(profiles: dict[str, BackupProfile], stored: object) -> None:
    """Give each profile its reminder; anything but a number of days means none stored."""
    reminders = stored if isinstance(stored, dict) else {}
    for key, profile in profiles.items():
        days = reminders.get(key)
        usable = type(days) is int and 0 <= days <= _MAX_REMINDER_DAYS
        profile.reminder_days = days if usable else None


def _read(path: Path) -> tuple[dict[str, BackupProfile], str]:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return {}, HASH_ABSENT
    try:
        payload = json.loads(raw.decode("utf-8"))
        if payload["version"] != _FORMAT_VERSION:
            raise BackupError("backup.error.settings_invalid", path=str(path))
        profiles = {key: _profile(value) for key, value in payload["vaults"].items()}
        _read_left_out(profiles, payload.get(_LEFT_OUT_KEY))
        _read_marks(profiles, payload.get(_MARKS_KEY))
        _read_reminders(profiles, payload.get(_REMINDERS_KEY))
    except (UnicodeDecodeError, ValueError, KeyError, TypeError, AttributeError) as exc:
        if isinstance(exc, BackupError):
            raise
        raise BackupError("backup.error.settings_invalid", path=str(path)) from exc
    return profiles, hashlib.sha256(raw).hexdigest()


def read_profiles() -> tuple[dict[str, BackupProfile], str]:
    """Return every configured vault and the hash of the file they were read from."""
    return _read(backup_config_path())


def set_aside_unreadable_settings(now: datetime) -> Path | None:
    """Rename a settings file that cannot be read and return its new name."""
    path = backup_config_path()
    try:
        _read(path)
    except BackupError as exc:
        if exc.key != "backup.error.settings_invalid":
            raise
        aside = path.with_name(f"{path.name}.unreadable-{now.strftime(_ASIDE_STAMP)}")
        os.replace(path, aside)
        return aside
    return None


def update_profile(
    key: str,
    change: Callable[[BackupProfile | None], BackupProfile],
    *,
    expected_hash: str | None = None,
    replacing: Collection[str] = (),
) -> BackupProfile:
    """Read, change and atomically rewrite one profile under the settings lock.

    ``expected_hash`` refuses the write when the file changed since it was shown.
    The profiles named by ``replacing`` are removed in the same write.
    """

    def mutate(profiles: dict[str, BackupProfile]) -> None:
        profiles[key] = change(profiles.get(key))
        for old in replacing:
            if old != key:
                profiles.pop(old, None)

    return _rewrite(mutate, expected_hash)[key]


def remove_profile(key: str, *, expected_hash: str | None = None) -> None:
    """Forget one profile. The archives it lists stay where they are."""
    _rewrite(lambda profiles: profiles.pop(key, None), expected_hash)


def forget_reminders() -> None:
    """Forget the stored reminder of every vault; a file without one is not rewritten."""
    if all(profile.reminder_days is None for profile in read_profiles()[0].values()):
        return

    def mutate(profiles: dict[str, BackupProfile]) -> None:
        for profile in profiles.values():
            profile.reminder_days = None

    _rewrite(mutate, None)


def _rewrite(
    mutate: Callable[[dict[str, BackupProfile]], object], expected_hash: str | None
) -> dict[str, BackupProfile]:
    path = backup_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with hold_sidecar_lock(
            path.parent,
            anchor=path.parent,
            key=_SETTINGS_LOCK_KEY,
            timeout_seconds=DEFAULT_VAULT_LOCK_TIMEOUT_SECONDS,
        ):
            profiles, current_hash = _read(path)
            if expected_hash is not None and expected_hash != current_hash:
                raise BackupError("backup.error.settings_changed", path=str(path))
            mutate(profiles)
            payload = {
                "version": _FORMAT_VERSION,
                "vaults": {name: _stored(value) for name, value in profiles.items()},
            }
            counts = {
                name: value.documents_left_out
                for name, value in profiles.items()
                if value.documents_left_out is not None
            }
            if counts:
                payload[_LEFT_OUT_KEY] = counts
            marks = {name: found for name, value in profiles.items() if (found := _marks(value))}
            if marks:
                payload[_MARKS_KEY] = marks
            reminders = {
                name: value.reminder_days
                for name, value in profiles.items()
                if value.reminder_days is not None
            }
            if reminders:
                payload[_REMINDERS_KEY] = reminders
            rendered = json.dumps(payload, indent=2, sort_keys=True) + "\n"
            created = not path.exists()
            atomic_durable_write(path, rendered.encode("utf-8"))
            if created:
                make_private(path)
    except VaultLockBusyError as exc:
        raise BackupError("backup.error.settings_busy", path=str(path)) from exc
    return profiles


@contextmanager
def hold_run_lock(key: str) -> Iterator[None]:
    """Allow one backup run per vault at a time, through a lock file outside the vault.

    Raises :class:`VaultLockBusyError` at once when a run is already going.
    """
    folder = backup_config_path().parent
    folder.mkdir(parents=True, exist_ok=True)
    with hold_sidecar_lock(
        folder, anchor=folder, key=f"{_RUN_LOCK_PREFIX}{key}", timeout_seconds=0
    ):
        yield
