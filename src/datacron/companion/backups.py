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
"""The archives of the vault's backup, for the panel: list them and check the last one.

Nothing is configured, restored or deleted here, and no request names a path: the
catalog of this computer says where each archive is. The folders are looked at only
when the person asks for the list, and never waited for longer than a set time.
"""

from __future__ import annotations

import asyncio
import os
import stat
import threading
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from datacron.backup import BackupError, powershell_quoted, printable, shows_as_is
from datacron.backup.runner import KIND_DESTINATION, verify_named_archive
from datacron.backup.settings import ArchiveRecord, BackupProfile
from datacron.backup_health import find_profile, read_backup_health
from datacron.companion.api import (
    _build_runtime_settings,
    _require_valid_profile,
    _require_writable_companion,
    companion_locale,
)
from datacron.companion.folders import CompanionRefusalError
from datacron.config_contract import read_companion_profile
from datacron.i18n import t

__all__ = ["list_companion_backups", "verify_companion_backup"]

# How long a list waits for the folders, all together, before saying "unknown".
_PRESENCE_SECONDS: Final[float] = 3.0
# How long a request waits for a check; a longer one goes on and marks the catalog.
_VERIFY_SECONDS: Final[float] = 300.0
_PRESENT: Final[str] = "present"
_MISSING: Final[str] = "missing"
_UNREACHABLE: Final[str] = "unreachable"
_UNKNOWN: Final[str] = "unknown"
_DENIED: Final[str] = "denied"
_RUNNING: Final[str] = "running"
# Windows error numbers that reach Python as a refused access, and what each one is.
_WINERROR_ACCESS_DENIED: Final[int] = 5
_WINERROR_NOT_READY: Final[int] = 21
_ARCHIVE_MISSING_KEY: Final[str] = "backup.error.archive_missing"


class _Check(threading.Thread):
    """One verification of one copy, kept until a request has been told what it found."""

    # Set by the list once it has shown a finished result: the next check reads again.
    told = False
    ended = ""

    def __init__(self, record: ArchiveRecord, locale: str) -> None:
        super().__init__(daemon=True)
        self.record = record
        self.path = record.path
        self.locale = locale
        self.outcome: dict[str, Any] = {}
        self.copy = {
            "only_local": record.kind != KIND_DESTINATION,
            "folder": printable(record.directory),
        }

    def run(self) -> None:
        _check(self.path, self.locale, self.outcome)
        self.ended = datetime.now(UTC).isoformat(timespec="seconds")

    def passed(self) -> bool:
        """Whether this check has ended and found the archive sound."""
        return not self.is_alive() and self.outcome.get("status") == "verified"

    def answer(self, *, dated: bool = False) -> dict[str, Any]:
        """Return what is known now of this check; ``dated`` for one that is not just done."""
        if self.is_alive():
            return {"status": _RUNNING}
        # A thread that died of something unforeseen found nothing: never read as verified.
        outcome = self.outcome or {
            "status": "failed",
            "reason": t("companion.errors.internal", locale=self.locale),
        }
        when = {"checked_at": self.ended} if dated and self.ended else {}
        return {**outcome, **self.copy, **when}


# One look at a folder and one check of a backup at a time: a share that never
# answers holds one thread, however often the person asks again.
_LOOKING: dict[str, tuple[threading.Thread, dict[Path, str], frozenset[Path]]] = {}
# By set id: the two copies of one run have different names and are one backup.
_CHECKING: dict[str, _Check] = {}


def _refused(error: Exception) -> bool:
    """Whether the system answered that access is refused, rather than not at all."""
    return isinstance(error, PermissionError) and getattr(error, "winerror", None) in (
        None,
        _WINERROR_ACCESS_DENIED,
    )


def _look_at(records: list[ArchiveRecord], found: dict[Path, str]) -> None:
    """Note what is at each archive of one folder, one answer at a time."""
    try:
        there = stat.S_ISDIR(os.stat(records[0].directory).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        there = False
    except (OSError, ValueError) as exc:
        if _refused(exc):
            found.update({record.path: _DENIED for record in records})
            return
        if getattr(exc, "winerror", None) != _WINERROR_NOT_READY:
            return
        there = False
    for record in records:
        if not there:
            found[record.path] = _UNREACHABLE
            continue
        try:
            is_file = stat.S_ISREG(os.stat(record.path).st_mode)
        except FileNotFoundError:
            is_file = False
        except (OSError, ValueError) as exc:
            if _refused(exc):
                found[record.path] = _DENIED
            continue
        found[record.path] = _PRESENT if is_file else _MISSING


def _presence(records: list[ArchiveRecord]) -> dict[Path, str]:
    """Return what was seen of each archive; one not seen in time is absent."""
    folders: dict[str, list[ArchiveRecord]] = {}
    for record in records:
        folders.setdefault(record.directory, []).append(record)
    deadline = time.monotonic() + _PRESENCE_SECONDS
    looks = [_look(directory, held) for directory, held in folders.items()]
    seen: dict[Path, str] = {}
    for held, (thread, found, covered) in zip(folders.values(), looks, strict=True):
        thread.join(max(0.0, deadline - time.monotonic()))
        seen.update(dict(found))
        # A look joined from another request may have been started for fewer archives.
        rest = [record for record in held if record.path not in covered]
        if rest and not thread.is_alive():
            again, more, _covered = _look(rest[0].directory, rest)
            again.join(max(0.0, deadline - time.monotonic()))
            seen.update(dict(more))
    return seen


def _look(
    directory: str, records: list[ArchiveRecord]
) -> tuple[threading.Thread, dict[Path, str], frozenset[Path]]:
    """Return the look going at one folder, or start one for these archives."""
    look = _LOOKING.get(directory)
    # A look already going, from another window, is waited for and not doubled.
    if look is None or not look[0].is_alive():
        found: dict[Path, str] = {}
        thread = threading.Thread(target=_look_at, args=(records, found), daemon=True)
        look = (thread, found, frozenset(record.path for record in records))
        _LOOKING[directory] = look
        thread.start()
    return look


def _newest_copies(records: list[ArchiveRecord]) -> list[ArchiveRecord]:
    """Return the copies of the newest archive, the one of the backup folder first."""
    if not records:
        return []
    newest = max(records, key=lambda record: record.sequence)
    copies = [record for record in records if record.set_id == newest.set_id]
    return sorted(copies, key=lambda record: record.kind != KIND_DESTINATION)


def _restore(profile: BackupProfile, record: ArchiveRecord) -> dict[str, Any] | None:
    """Return what a restore command needs, or nothing when the path cannot be shown."""
    archive = str(record.path)
    if not shows_as_is(archive):
        return None
    return {
        "archive": powershell_quoted(archive),
        "separate_memory": bool(profile.memory_root) and profile.memory_root != profile.vault_root,
    }


async def list_companion_backups(
    _query: Mapping[str, Any] | None = None,
    *,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """List the archives of the catalog, newest first, and what is at each one now."""
    snapshot = read_companion_profile(profile_path)
    vault_root, settings = _build_runtime_settings(snapshot.profile)
    empty: dict[str, Any] = {"rows": [], "last": None, "restore": None}
    if vault_root is None:
        return {"state": "no_vault", **empty}
    base = settings.memory_root or vault_root
    state = read_backup_health(base, vault_root).state
    if state in ("none", "moved", "unreadable"):
        return {"state": state, **empty}
    found = find_profile(base)
    if found is None:
        return {"state": "none", **empty}
    profile = found[1]
    records = sorted(profile.archives, key=lambda record: record.sequence, reverse=True)
    seen = await asyncio.to_thread(_presence, records)
    copies = _newest_copies(records)
    usable = next((c for c in copies if seen.get(c.path) == _PRESENT), None)
    check = _CHECKING.get(copies[0].set_id) if copies else None
    return {
        "state": "listed",
        "check": _listed_check(check, seen),
        "last": copies[0].name if copies else None,
        "restore": _restore(profile, usable or copies[0]) if copies else None,
        "rows": [
            {
                "name": printable(record.name),
                "folder": printable(record.directory),
                "created": record.created,
                "size": record.size,
                "complete": record.complete,
                "problems": record.problems,
                "failed_check": not record.verified,
                "only_local": record.kind != KIND_DESTINATION,
                "history": record.history,
                "presence": seen.get(record.path, _UNKNOWN),
            }
            for record in records
        ],
    }


def _listed_check(check: _Check | None, seen: Mapping[Path, str]) -> dict[str, Any] | None:
    """Return what the list says of a check, and count a finished one as told."""
    if check is None:
        return None
    if check.is_alive():
        return check.answer()
    check.told = True
    # A success says nothing of an archive that is no longer where it was read.
    if check.passed() and seen.get(check.path) != _PRESENT:
        return None
    return check.answer(dated=True)


def _check(path: Path, locale: str, outcome: dict[str, Any]) -> None:
    """Verify one archive with the code of ``backup verify``, which records the result."""
    try:
        _path, manifest = verify_named_archive(str(path))
    except BackupError as exc:
        if exc.key == _ARCHIVE_MISSING_KEY:
            outcome["status"] = _MISSING
        else:
            outcome.update(status="failed", reason=t(exc.key, locale=locale, **exc.params))
    except OSError as exc:
        outcome.update(status="failed", reason=t("backup.error.io", locale=locale, detail=str(exc)))
    else:
        outcome.update(
            status="verified",
            files=len(manifest.files),
            incomplete=manifest.incomplete,
            history_included=manifest.history_included,
            missing_history=manifest.missing_history,
            emptied=len(manifest.emptied),
        )


async def verify_companion_backup(
    payload: Mapping[str, Any],
    *,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Verify a backup of this vault's catalog, asked for by the name of one of its copies."""
    locale = companion_locale(profile_path)
    snapshot = read_companion_profile(profile_path)
    vault_root, settings = _build_runtime_settings(snapshot.profile)
    _require_valid_profile(snapshot, locale)
    # A check writes its result in the catalog.
    _require_writable_companion(settings, locale)
    # The vault is not looked at: a copy matters most when its vault is gone.
    if vault_root is None:
        raise CompanionRefusalError(
            t("companion.errors.vault_required", locale=locale), code="vault_required"
        )
    found = find_profile(settings.memory_root or vault_root)
    name = payload.get("name")
    archives = [] if found is None else found[1].archives
    named = [record for record in archives if record.name == name]
    if not named:
        raise CompanionRefusalError(
            t("companion.errors.backup_unknown_archive", locale=locale), code="unknown_archive"
        )
    set_id = max(named, key=lambda record: record.sequence).set_id
    check = _CHECKING.get(set_id)
    if check is not None and not check.is_alive():
        gone = (
            check.passed()
            and (await asyncio.to_thread(_presence, [check.record])).get(check.path) != _PRESENT
        )
        if check.told or gone:
            _CHECKING.pop(set_id, None)
            check = None
    # A result that ended before this request is dated: it is not one just made.
    earlier = check is not None and not check.is_alive()
    if check is None:
        # The copy of the backup folder first; the local one when that one is not there.
        copies = _newest_copies([record for record in archives if record.set_id == set_id])
        seen = await asyncio.to_thread(_presence, copies)
        record = next((c for c in copies if seen.get(c.path) == _PRESENT), None)
        if record is None:
            return {"status": seen.get(copies[0].path, _UNKNOWN)}
        check = _CHECKING[set_id] = _Check(record, locale)
        check.start()
        await asyncio.to_thread(check.join, _VERIFY_SECONDS)
    out = check.answer(dated=earlier)
    # A finished result is told once; the next request reads the archive again.
    if out["status"] != _RUNNING:
        _CHECKING.pop(set_id, None)
    return out
