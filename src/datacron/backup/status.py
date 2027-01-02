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

import ast
import json
import re
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final, Literal

from datacron.backup import BackupError, printable
from datacron.backup.counted_copy import CountedCopy, read_counted_copy
from datacron.backup.counted_copy import lexical as _lexical
from datacron.backup.destinations import is_absent_winerror
from datacron.backup.settings import (
    DEFAULT_INTERVAL_HOURS,
    MAX_INTERVAL_HOURS,
    BackupProfile,
    EmptiedRecord,
    read_profiles,
)
from datacron.core.paths import strip_prefix_from_error
from datacron.i18n import t

__all__ = [
    "BEFORE_START_PARAM",
    "DAILY_LATE_DAYS",
    "BackupStatus",
    "WayOut",
    "backup_status",
    "describe_emptied",
    "describe_last_error",
    "failure_of",
    "forget_refusal",
    "is_absent_folder_error",
    "last_run_left_documents_out",
    "late_after_hours",
    "note_error",
    "profiles_of_documents",
    "reminder_chosen",
    "status_of",
    "way_out",
]

# Marks, in a stored error, a run that the configuration stopped before it began.
# It is not a word of the sentence, so no status shows it.
BEFORE_START_PARAM: Final[str] = "before_start"
# Under a refused start, the error of a backup that it hides until it is lifted.
_HIDDEN_ERROR_PARAM: Final[str] = "hidden_error"
_HIDDEN_PARAMS_PARAM: Final[str] = "hidden_params"
_HIDDEN_AT_PARAM: Final[str] = "hidden_at"
_PRIVATE_PARAMS: Final[tuple[str, ...]] = (
    BEFORE_START_PARAM,
    _HIDDEN_ERROR_PARAM,
    _HIDDEN_PARAMS_PARAM,
    _HIDDEN_AT_PARAM,
)

_IO_KEY: Final[str] = "backup.error.io"
_CONFIGURATION_KEY: Final[str] = "backup.error.configuration"
_UNEXPECTED_KEY: Final[str] = "backup.error.unexpected"
_ADVICE_KEY: Final[str] = "backup.advice.run_again"
# Refusals that running again cannot lift: their sentence already says what to do.
_NO_RETRY_KEYS: Final[frozenset[str]] = frozenset(
    {"backup.error.acknowledge_required", "backup.error.scope_not_acknowledged"}
)
# What lifts a refusal: a yes for the folder, another folder, or simply another run.
WayOut = Literal["accept", "destination", "retry"]
_ACCEPT_KEYS: Final[frozenset[str]] = frozenset(
    {"backup.error.acknowledge_required", "backup.error.scope_not_acknowledged"}
)
_OTHER_FOLDER_KEYS: Final[frozenset[str]] = frozenset(
    {"backup.error.inside_vault", "backup.error.outside_allowed_roots"}
)
_ABSENT_KEYS: Final[frozenset[str]] = frozenset(
    {"backup.error.destination_unavailable", "backup.error.destination_unmarked"}
)
_WINERROR: Final[re.Pattern[str]] = re.compile(r"\[WinError (-?\d+)\]")
_UNKNOWN_VALUE: Final[str] = "?"
# The day of an ISO 8601 timestamp.
_DATE_CHARS: Final[int] = 10
# Earlier builds stored the text of the exception: "<key> {params}", or a system message.
_STORED_KEY: Final[re.Pattern[str]] = re.compile(
    r"(backup\.error\.[a-z_]+)(?: (\{.*\}))?", re.DOTALL
)

# A backup is late once this many intervals passed without a complete one.
_LATE_INTERVALS: Final[int] = 2
# The days that rule gives a daily run, which is the default interval.
DAILY_LATE_DAYS: Final[int] = _LATE_INTERVALS * DEFAULT_INTERVAL_HOURS // 24
# Further ahead than this, the clock moved and the reference says nothing.
_CLOCK_TOLERANCE: Final[timedelta] = timedelta(hours=1)


@dataclass(frozen=True, slots=True)
class BackupStatus:
    """The health of one vault's regular backup."""

    vault: str
    last_success: str | None
    last_complete: str | None
    # A catalog key: render it with describe_last_error.
    last_error: str | None
    last_error_params: dict[str, str]
    last_error_at: str | None
    late: bool
    emptied: tuple[EmptiedRecord, ...] = ()
    # The emergency or locked copy that is why this backup is not late.
    covered_by: CountedCopy | None = None


def describe_emptied(status: BackupStatus, *, locale: str) -> list[str]:
    """Return one sentence for each folder found empty, in the language ``locale``."""
    return [
        t(
            "backup.notice.folder_emptied",
            locale=locale,
            path=printable(record.label),
            date=record.since[:_DATE_CHARS],
            files=record.files,
        )
        for record in status.emptied
    ]


def failure_of(exc: Exception) -> tuple[str, dict[str, str]]:
    """Return the catalog key and parameters that describe a failed backup."""
    if isinstance(exc, BackupError):
        return exc.key, {name: str(value) for name, value in exc.params.items()}
    if isinstance(exc, OSError):
        return _IO_KEY, {"detail": strip_prefix_from_error(exc)}
    if isinstance(exc, ValueError):
        return _CONFIGURATION_KEY, {"detail": strip_prefix_from_error(exc)}
    words = strip_prefix_from_error(exc)
    return _UNEXPECTED_KEY, {"detail": f"{type(exc).__name__}: {words}"}


def note_error(profile: BackupProfile, error: str, params: dict[str, str], at: str) -> None:
    """Make this the last error of ``profile``.

    A refused start takes the place of the error a backup met, and keeps it aside:
    only a successful backup settles that one.
    """
    hidden: dict[str, str] = {}
    held = profile.last_error_params
    if BEFORE_START_PARAM in params and profile.last_error is not None:
        if BEFORE_START_PARAM in held:
            hidden = {name: held[name] for name in _PRIVATE_PARAMS[1:] if name in held}
        else:
            hidden = {
                _HIDDEN_ERROR_PARAM: profile.last_error,
                _HIDDEN_PARAMS_PARAM: json.dumps(held),
                _HIDDEN_AT_PARAM: profile.last_error_at or "",
            }
    profile.last_error = error
    profile.last_error_params = {**params, **hidden}
    profile.last_error_at = at


def forget_refusal(profile: BackupProfile) -> None:
    """Lift the note of a refused start, and show again the error it had hidden."""
    held = profile.last_error_params
    if BEFORE_START_PARAM not in held:
        return
    try:
        params = json.loads(held.get(_HIDDEN_PARAMS_PARAM, "{}"))
    except (ValueError, RecursionError):
        params = {}
    profile.last_error = held.get(_HIDDEN_ERROR_PARAM)
    profile.last_error_params = (
        {str(name): str(value) for name, value in params.items()}
        if isinstance(params, dict)
        else {}
    )
    profile.last_error_at = held.get(_HIDDEN_AT_PARAM) or None


def _stored_error(profile: BackupProfile) -> tuple[str | None, dict[str, str]]:
    stored = profile.last_error
    if stored is None:
        return None, {}
    match = _STORED_KEY.fullmatch(stored)
    if match is None:
        return _IO_KEY, {"detail": stored}
    params = dict(profile.last_error_params)
    for private in _PRIVATE_PARAMS:
        params.pop(private, None)
    if match.group(2) is not None:
        try:
            old = ast.literal_eval(match.group(2))
        except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
            old = {}
        if isinstance(old, dict):
            params = {str(name): str(value) for name, value in old.items()}
    return match.group(1), params


def describe_last_error(status: BackupStatus, *, locale: str) -> str | None:
    """Return the last error as a sentence with advice, in the language ``locale``."""
    if status.last_error is None:
        return None
    params = {name: printable(value) for name, value in status.last_error_params.items()}
    try:
        template = t(status.last_error, locale=locale)
    except KeyError:  # a key another version of Datacron stored
        template = t(_IO_KEY, locale=locale)
        params = {"detail": printable(status.last_error)}
    sentence = template.format_map(defaultdict(lambda: _UNKNOWN_VALUE, params))
    if status.last_error in _NO_RETRY_KEYS:
        return sentence
    return f"{sentence} {t(_ADVICE_KEY, locale=locale)}"


def way_out(status: BackupStatus) -> WayOut:
    """Return what lifts the last error of ``status``."""
    if status.last_error in _ACCEPT_KEYS:
        return "accept"
    if status.last_error in _OTHER_FOLDER_KEYS:
        return "destination"
    return "retry"


def is_absent_folder_error(status: BackupStatus) -> bool:
    """Whether the last error only says that the folder, or its disk, was not there.

    The caller must also find that the folder is not there now: once it is back, the
    error is one like any other.
    """
    if status.last_error in _ABSENT_KEYS:
        return True
    if status.last_error != _IO_KEY:
        return False
    return any(
        is_absent_winerror(int(number))
        for number in _WINERROR.findall(status.last_error_params.get("detail", ""))
    )


def reminder_chosen(profile: BackupProfile) -> bool:
    """Whether the person chose the delay: a stored reminder, or their own interval."""
    return profile.reminder_days is not None or profile.interval_hours != DEFAULT_INTERVAL_HOURS


def late_after_hours(profile: BackupProfile) -> int | None:
    """Return the hours without a complete backup after which one is late; None for never.

    A stored reminder counts from the last complete backup, or from the last success
    while there is none. Before the first successful run, the rule of the interval
    still says that a folder was chosen and never used.
    """
    days = profile.reminder_days
    if days == 0:
        return None
    if days is not None and (profile.last_complete or profile.last_success) is not None:
        return days * 24
    hours = min(profile.interval_hours, MAX_INTERVAL_HOURS)  # an earlier build stored any
    return _LATE_INTERVALS * hours


def _recent_copy(profile: BackupProfile, key: str, now: datetime) -> CountedCopy | None:
    """Return the copy that is newer than the delay the person chose.

    Only with a chosen delay: a copy made by hand must not hide that a scheduled run
    stopped. Only after a first success: a folder chosen and never used stays said.
    """
    days = profile.reminder_days
    if days is None or days <= 0 or profile.last_success is None:
        return None
    copy = read_counted_copy(key, profile.vault_root)
    if copy is None:
        return None
    age = now - datetime.fromisoformat(copy.created)
    return copy if -_CLOCK_TOLERANCE <= age <= timedelta(days=days) else None


def status_of(profile: BackupProfile, now: datetime, *, key: str | None = None) -> BackupStatus:
    """Judge one profile.

    A backup never completed is measured from its configuration, or from its last
    success when the person chose the delay. With the ``key`` of the profile, a recent
    emergency or locked copy counts: the backup is then not late.
    """
    success = profile.last_success if reminder_chosen(profile) else None
    reference = profile.last_complete or success or profile.configured_at
    hours = late_after_hours(profile)
    age = None if reference is None else now - datetime.fromisoformat(reference)
    old = hours is not None and (age is None or age > timedelta(hours=hours))
    # A clock that moved: late too, but not because the backup is old.
    late = old or (hours is not None and age is not None and age < -_CLOCK_TOLERANCE)
    copy = _recent_copy(profile, key, now) if old and key is not None else None
    error, params = _stored_error(profile)
    return BackupStatus(
        vault=profile.memory_root or profile.vault_root,
        last_success=profile.last_success,
        last_complete=profile.last_complete,
        last_error=error,
        last_error_params=params,
        last_error_at=profile.last_error_at,
        late=late and copy is None,
        emptied=tuple(profile.emptied),
        covered_by=copy,
    )


def last_run_left_documents_out(profile: BackupProfile) -> bool | None:
    """Return whether the last successful run left files of the vaults out of its archive.

    ``None`` when no run has recorded it: the caller then judges from the settings.
    """
    count = profile.documents_left_out
    return None if count is None else count > 0


def profiles_of_documents(
    profiles: Mapping[str, BackupProfile], documents: Path, memory_base: Path
) -> list[tuple[str, BackupProfile]]:
    """Return the backups of the documents vault that save another memory vault.

    Empty when ``memory_base`` has its own backup. The newest configuration comes last.
    """
    wanted = _lexical(memory_base)
    if any(
        wanted in {_lexical(key), _lexical(profile.memory_root or profile.vault_root)}
        for key, profile in profiles.items()
    ):
        return []
    found = [
        (key, profile)
        for key, profile in profiles.items()
        if _lexical(profile.vault_root) == _lexical(documents)
    ]
    return sorted(found, key=lambda item: item[1].configured_at or "")


def backup_status(memory_base: Path, *, now: datetime | None = None) -> BackupStatus | None:
    """Return the backup health of a vault, or ``None`` when none is configured.

    Reads the machine settings file only: no lock, and neither the vault nor the
    destination is touched, so an absent drive or share cannot make it hang. An
    unreadable settings file raises :class:`~datacron.backup.BackupError`.
    """
    wanted = _lexical(memory_base)
    for key, profile in read_profiles()[0].items():
        if wanted in {_lexical(key), _lexical(profile.memory_root or profile.vault_root)}:
            return status_of(profile, now or datetime.now(UTC), key=key)
    return None
