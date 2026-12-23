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
_RUNNING: Final[str] = "running"
_ARCHIVE_MISSING_KEY: Final[str] = "backup.error.archive_missing"

# One look at a folder and one check of an archive at a time: a share that never
# answers holds one thread, however often the person asks again.
_LOOKING: dict[str, threading.Thread] = {}
_CHECKING: dict[str, threading.Thread] = {}


def _look_at(records: list[ArchiveRecord], found: dict[Path, str]) -> None:
    """Note what is at each archive of one folder, one answer at a time."""
    try:
        there = Path(records[0].directory).is_dir()
    except (OSError, ValueError):
        return
    for record in records:
        if not there:
            found[record.path] = _UNREACHABLE
            continue
        try:
            is_file = stat.S_ISREG(os.stat(record.path).st_mode)
        except FileNotFoundError:
            is_file = False
        except (OSError, ValueError):
            continue
        found[record.path] = _PRESENT if is_file else _MISSING


def _presence(records: list[ArchiveRecord]) -> dict[Path, str]:
    """Return what was seen of each archive; one not seen in time is absent."""
    folders: dict[str, list[ArchiveRecord]] = {}
    for record in records:
        folders.setdefault(record.directory, []).append(record)
    found: dict[Path, str] = {}
    started: list[threading.Thread] = []
    for directory, held in folders.items():
        earlier = _LOOKING.get(directory)
        if earlier is not None and earlier.is_alive():
            continue
        thread = threading.Thread(target=_look_at, args=(held, found), daemon=True)
        _LOOKING[directory] = thread
        thread.start()
        started.append(thread)
    deadline = time.monotonic() + _PRESENCE_SECONDS
    for thread in started:
        thread.join(max(0.0, deadline - time.monotonic()))
    return dict(found)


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
    return {
        "state": "listed",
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
        outcome.update(status="verified", files=len(manifest.files), incomplete=manifest.incomplete)


async def verify_companion_backup(
    payload: Mapping[str, Any],
    *,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Verify an archive of this vault's catalog, asked for by its name only."""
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
    records = [] if found is None else [r for r in found[1].archives if r.name == name]
    if not records:
        raise CompanionRefusalError(
            t("companion.errors.backup_unknown_archive", locale=locale), code="unknown_archive"
        )
    records.sort(key=lambda record: (record.kind != KIND_DESTINATION, -record.sequence))
    earlier = _CHECKING.get(records[0].name)
    if earlier is not None and earlier.is_alive():
        return {"status": _RUNNING}
    seen = await asyncio.to_thread(_presence, records)
    record = next((r for r in records if seen.get(r.path) == _PRESENT), None)
    if record is None:
        return {"status": seen.get(records[0].path, _UNKNOWN)}
    outcome: dict[str, Any] = {}
    thread = threading.Thread(target=_check, args=(record.path, locale, outcome), daemon=True)
    _CHECKING[record.name] = thread
    thread.start()
    await asyncio.to_thread(thread.join, _VERIFY_SECONDS)
    if thread.is_alive():
        return {"status": _RUNNING}
    # A thread that died of something unforeseen answers nothing: never read as verified.
    return outcome or {"status": "failed", "reason": t("companion.errors.internal", locale=locale)}
