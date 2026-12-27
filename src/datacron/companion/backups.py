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
"""The archives of the vault's backup, for the panel: list them and check one.

Nothing is configured, restored or deleted here, and no request names a path: the
catalog of this computer says where each archive is. The folders are looked at only
when the person asks for the list, and never waited for longer than a set time.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
import threading
import time
import zipfile
import zlib
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from http import HTTPStatus
from pathlib import Path
from typing import IO, Any, Final, TypeAlias, TypeVar

from datacron.backup import BackupError, printable, shell_quoted, shows_as_is
from datacron.backup.archive import (
    MANIFEST_NAME,
    MAX_MANIFEST_BYTES,
    Opener,
    cloud_only,
    read_bounded,
    refuse_unknown_methods,
)
from datacron.backup.destinations import begin_look, marker_of, require_marked
from datacron.backup.layout import DOCS_ROLE, LAYOUT_SINGLE, MEMORY_ROLE
from datacron.backup.locked import LockedCopyError
from datacron.backup.runner import KIND_DESTINATION, KIND_LOCAL, verify_named_archive
from datacron.backup.settings import ArchiveRecord, BackupProfile
from datacron.backup_health import find_profile, read_backup_health

# The two modules import each other: the card of the state names a copy by the rule
# below. Each therefore takes the other as a module and reads it only when called.
from datacron.companion import api
from datacron.companion.folders import CompanionRefusalError
from datacron.config_contract import read_companion_profile
from datacron.core.config import (
    MEMORY_ROOT_SUBFOLDERS,
    RUNBOOK_MARKDOWN_SUFFIX,
    SIDECAR_DIR_NAME,
    get_settings,
)
from datacron.core.paths import strip_prefix_from_error
from datacron.core.vault import SKIPPED_FOLDERS
from datacron.i18n import SUPPORTED_LOCALES, t
from datacron.setup_wizard import DEFAULT_WRITE_SUBFOLDERS

__all__ = [
    "backing_up",
    "card_copy",
    "checking",
    "get_companion_backup_check",
    "list_companion_backups",
    "require_marked",
    "verify_companion_backup",
]

# How long a list waits for the folders, all together, before saying "unknown".
_PRESENCE_SECONDS: Final[float] = 3.0
# How long a request waits for a check; a longer one goes on, marks the catalog, and
# the page asks for its result: the panel is not held for the time a big archive takes.
_VERIFY_SECONDS: Final[float] = 5.0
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
# An archive this release cannot read, which does not make it a damaged one.
_NEWER_FORMAT_KEY: Final[str] = "backup.error.newer_format"
# Why a copy is not offered for a restore, beside the presence words above.
_INCOMPLETE: Final[str] = "incomplete"
_FAILED_CHECK: Final[str] = "failed_check"
# The card looks at the current folders only: a copy elsewhere was not looked at.
_UNSEEN: Final[str] = "unseen"
# Not in the folder, because another disk under the same path received it.
_OTHER_DISK: Final[str] = "other_disk"
# The manifest names the folders the assistants write in before it lists the files: only
# that head is read, never more than this.
_MANIFEST_FILES_MARK: Final[bytes] = b'\n "files": ['
_MANIFEST_HEAD_CHUNK: Final[int] = 64 * 1024
_MANIFEST_HEAD_BYTES: Final[int] = 8 * 1024**2
# The top folders the program creates itself: what they hold is no other note of the
# person. A folder the person opened to the assistants is theirs, and is counted.
_PROGRAM_FOLDERS: Final[dict[str, frozenset[str]]] = {
    MEMORY_ROLE: frozenset(name.casefold() for name in MEMORY_ROOT_SUBFOLDERS),
    DOCS_ROLE: frozenset(
        name.casefold()
        for name in (*MEMORY_ROOT_SUBFOLDERS, *DEFAULT_WRITE_SUBFOLDERS, SIDECAR_DIR_NAME)
    ),
}
# Refusals of an archive that was read and found wrong. Their own words send the person
# to another file of the same folder, which may hold none: the panel names the copy to
# use instead, and keeps the words of the check under the details.
_DAMAGED_KEYS: Final[frozenset[str]] = frozenset(
    {
        "backup.error.config_invalid",
        "backup.error.content_differs",
        "backup.error.corrupt",
        "backup.error.entries_differ",
        "backup.error.identities_invalid",
        "backup.error.invalid_manifest",
    }
)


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
        # The copy that is read: what is offered may have changed by the time it is told.
        self.copy = {
            "name": record.name,
            "date": record.created,
            "only_local": record.kind != KIND_DESTINATION,
            "folder": printable(record.directory),
        }

    def run(self) -> None:
        damaging = True
        try:
            damaging = _check(self.path, self.locale, self.outcome)
            # Counted in the copy just read, whatever the list could count.
            if self.outcome.get("status") == "verified":
                counted = _held(self.path, read=True)
                if counted is not None:
                    self.outcome["held"] = len(counted.paths)
        finally:
            status = self.outcome.get("status")
            # A read error marks nothing in the catalog, nor does a busy settings file:
            # the panel holds the failure until the same copy passes.
            if status == "verified":
                _FAILED.discard(self.path)
            elif status != _MISSING and damaging:
                _FAILED.add(self.path)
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
            "reason": t(
                "companion.errors.internal", locale=self.locale, folder=get_settings().log_dir
            ),
        }
        when = {"checked_at": self.ended} if dated and self.ended else {}
        return {**outcome, **self.copy, **when}


# One look at a folder and one check of a backup at a time: a share that never
# answers holds one thread, however often the person asks again.
_LOOKING: dict[str, tuple[threading.Thread, dict[Path, str], frozenset[Path]]] = {}
# By set id: the two copies of one run have different names and are one backup.
_CHECKING: dict[str, _Check] = {}
_STARTING = threading.Lock()
# The copies whose last check in this panel process did not pass, whatever stopped it.
_FAILED: set[Path] = set()
# The vaults, by profile key, whose backup this panel process is running.
_BACKING_UP: set[str] = set()


@dataclass(frozen=True)
class _Counted:
    """The person's other notes counted in one archive."""

    paths: frozenset[str]
    # Whether one of them is outside every folder the assistants write in: an archive
    # takes those folders with or without the other notes.
    apart: bool


# What was counted in each archive, with the size and the time of the file that was
# read; and the counts going on, one per folder like the looks.
_COUNTS: dict[Path, tuple[int, int, _Counted]] = {}
_COUNTING: dict[str, tuple[threading.Thread, dict[Path, _Counted], frozenset[Path]]] = {}
_Found = TypeVar("_Found")
# What is said of the person's notes in one archive; None when there is nothing to add.
_Notes: TypeAlias = dict[str, int | None] | None


def checking(records: list[ArchiveRecord]) -> bool:
    """Whether a check is reading one of these archives."""
    paths = {record.path for record in records}
    return any(check.is_alive() and check.path in paths for check in list(_CHECKING.values()))


@contextmanager
def backing_up(key: str, records: list[ArchiveRecord]) -> Iterator[bool]:
    """Hold new checks of one vault off while its backup runs.

    Yields False, and holds nothing, when a check is reading one of its archives.
    """
    with _STARTING:
        free = not checking(records)
        if free:
            _BACKING_UP.add(key)
    try:
        yield free
    finally:
        if free:
            _BACKING_UP.discard(key)


def _sound(record: ArchiveRecord) -> bool:
    """Whether no check of this copy, recorded or made by this panel, has failed."""
    return record.verified and record.path not in _FAILED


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


def _presence(records: list[ArchiveRecord], deadline: float | None = None) -> dict[Path, str]:
    """Return what was seen of each archive; one not seen in time is absent."""
    if deadline is None:
        deadline = time.monotonic() + _PRESENCE_SECONDS
    return _gather(_LOOKING, _look_at, records, deadline)


def _gather(
    going: dict[str, tuple[threading.Thread, dict[Path, _Found], frozenset[Path]]],
    work: Callable[[list[ArchiveRecord], dict[Path, _Found]], None],
    records: list[ArchiveRecord],
    deadline: float,
) -> dict[Path, _Found]:
    """Run ``work`` once per folder and return what it had found by the deadline."""
    folders: dict[str, list[ArchiveRecord]] = {}
    for record in records:
        folders.setdefault(record.directory, []).append(record)
    looks = [_look(going, work, directory, held) for directory, held in folders.items()]
    seen: dict[Path, _Found] = {}
    for held, (thread, found, covered) in zip(folders.values(), looks, strict=True):
        thread.join(max(0.0, deadline - time.monotonic()))
        seen.update(dict(found))
        # A look joined from another request may have been started for fewer archives.
        rest = [record for record in held if record.path not in covered]
        if rest and not thread.is_alive():
            again, more, _covered = _look(going, work, rest[0].directory, rest)
            again.join(max(0.0, deadline - time.monotonic()))
            seen.update(dict(more))
    return seen


def _look(
    going: dict[str, tuple[threading.Thread, dict[Path, _Found], frozenset[Path]]],
    work: Callable[[list[ArchiveRecord], dict[Path, _Found]], None],
    directory: str,
    records: list[ArchiveRecord],
) -> tuple[threading.Thread, dict[Path, _Found], frozenset[Path]]:
    """Return the look going at one folder, or start one for these archives."""
    look = going.get(directory)
    # A look already going, from another window, is waited for and not doubled.
    if look is None or not look[0].is_alive():
        found: dict[Path, _Found] = {}
        thread = threading.Thread(target=work, args=(records, found), daemon=True)
        look = (thread, found, frozenset(record.path for record in records))
        going[directory] = look
        thread.start()
    return look


def _manifest_head(member: IO[bytes]) -> dict[str, Any] | None:
    """Return what a manifest says before its list of files, without reading that list."""
    head = b""
    while len(head) < _MANIFEST_HEAD_BYTES:
        chunk = member.read(_MANIFEST_HEAD_CHUNK)
        if not chunk:
            break
        head += chunk
        end = head.find(_MANIFEST_FILES_MARK)
        if end >= 0:
            value = json.loads(head[:end].rstrip(b", \n") + b"}")
            return value if isinstance(value, dict) else None
    return None


def _documents_prefix(folders: list[dict[str, str]]) -> str:
    """Return where a documents vault kept inside the memory vault is, as the archive
    names it; empty when it is elsewhere.

    A run without the other notes then files the folders of that vault under the memory:
    the two default write folders, side by side, say where it is.
    """
    named = {f["path"].casefold() for f in folders if f["role"] == MEMORY_ROLE}
    defaults = [n.casefold() for n in DEFAULT_WRITE_SUBFOLDERS if n not in MEMORY_ROOT_SUBFOLDERS]
    for path in named:
        parent, separator, _name = path.rpartition("/")
        if separator and all(f"{parent}/{name}" in named for name in defaults):
            return f"{parent}/"
    return ""


@contextmanager
def _zipped(path: Path, opener: Opener | None) -> Iterator[zipfile.ZipFile]:
    """Open the archive at ``path``, or what ``opener`` gives of a locked copy."""
    if opener is None:
        with zipfile.ZipFile(path) as archive:
            refuse_unknown_methods(archive.infolist())
            yield archive
    else:
        with opener() as content, zipfile.ZipFile(content) as archive:
            refuse_unknown_methods(archive.infolist())
            yield archive


def _real_names(archive: zipfile.ZipFile) -> dict[str, str]:
    """Return the real name of every member stored under a shorter one.

    Only the rows of the files say it, so the whole manifest is read.
    """
    header = archive.getinfo(MANIFEST_NAME)
    rows = json.loads(read_bounded(archive, header, MAX_MANIFEST_BYTES))["files"]
    return {row["stored"]: f"{row['role']}/{row['path']}" for row in rows if "stored" in row}


def _other_notes(path: Path, opener: Opener | None = None) -> _Counted | None:
    """Count the person's other notes in the directory of an archive; None when not known.

    ``docs/`` holds the documents vault and ``memory/`` the memory vault, whose other
    files a run with the other notes also takes.
    """
    try:
        with _zipped(path, opener) as archive:
            names = archive.namelist()
            with archive.open(MANIFEST_NAME) as member:
                manifest = _manifest_head(member)
        if manifest is None:
            return None
        # Format 2 means that some names were shortened: count and compare the real ones.
        if manifest["format_version"] > 1:
            with _zipped(path, opener) as archive:
                real = _real_names(archive)
            names = [real.get(name, name) for name in names]
        # In a single vault one root serves both roles: the role of a folder says nothing.
        single = manifest["layout"] == LAYOUT_SINGLE
        named = [*manifest["write_folders"], manifest["runbook_vault"]]
        folders = [folder for folder in named if folder is not None]
        inside = "" if single else _documents_prefix(folders)
        written = tuple(
            f"{role}/{folder['path']}/".casefold()
            for folder in folders
            # "." is the whole vault: it sets no note apart from the others.
            if folder["path"] != "."
            for role in ((DOCS_ROLE, MEMORY_ROLE) if single else (folder["role"],))
        )
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        RuntimeError,
        NotImplementedError,
        EOFError,
        RecursionError,
        zipfile.BadZipFile,
        zlib.error,
        LockedCopyError,
    ):
        return None
    paths: set[str] = set()
    apart = False
    for name in names:
        folded = name.casefold()
        role, _separator, relative = folded.partition("/")
        if role == MEMORY_ROLE and inside and relative.startswith(inside):
            role, relative = DOCS_ROLE, relative[len(inside) :]
        program = _PROGRAM_FOLDERS.get(role)
        parts = relative.split("/")
        if (
            program is None
            or not relative.endswith(RUNBOOK_MARKDOWN_SUFFIX)
            or (len(parts) > 1 and parts[0] in program)
            or any(part.startswith(".") or part in SKIPPED_FOLDERS for part in parts)
        ):
            continue
        # Interned: the archives of one vault hold mostly the same names.
        paths.add(sys.intern(f"{role}/{relative}"))
        apart = apart or not folded.startswith(written)
    return _Counted(frozenset(paths), apart)


def _held(path: Path, *, read: bool = False, opener: Opener | None = None) -> _Counted | None:
    """Return the count of one archive, reading it only when the file has changed.

    ``read`` says the whole file has just been read: opening it downloads nothing. The
    count of a locked copy, read through ``opener``, is not kept.
    """
    if opener is not None:
        return _other_notes(path, opener)
    try:
        status = os.stat(path)
    except (OSError, ValueError):
        return None
    known = _COUNTS.get(path)
    if known is not None and known[:2] == (status.st_size, status.st_mtime_ns):
        return known[2]
    # Another file under the same name: what was counted no longer holds.
    _COUNTS.pop(path, None)
    if not read and cloud_only(status):
        return None
    counted = _other_notes(path)
    if counted is not None:
        _COUNTS[path] = (status.st_size, status.st_mtime_ns, counted)
    return counted


def _remembered(record: ArchiveRecord) -> _Counted | None:
    """Return the count already in memory for an archive; nothing is opened or looked at."""
    known = _COUNTS.get(record.path)
    return None if known is None or known[0] != record.size else known[2]


def _count_at(records: list[ArchiveRecord], found: dict[Path, _Counted]) -> None:
    """Count the archives of one folder, one answer at a time."""
    for record in records:
        counted = _held(record.path)
        if counted is not None:
            found[record.path] = counted


def _counts(
    records: list[ArchiveRecord], seen: Mapping[Path, str], deadline: float
) -> dict[Path, _Counted]:
    """Return the counts of the archives seen, as far as the time of the look allows."""
    present = [record for record in records if seen.get(record.path) == _PRESENT]
    held = _gather(_COUNTING, _count_at, present, deadline)
    for record in present:
        counted = _remembered(record)
        if counted is not None:
            held.setdefault(record.path, counted)
    return held


async def _look_and_count(
    records: list[ArchiveRecord], deadline: float
) -> tuple[dict[Path, str], dict[Path, _Counted]]:
    """Look at each folder and count its archives as soon as its own look ends.

    A folder that does not answer must not use the time of the ones that do.
    """

    async def one(
        folder: list[ArchiveRecord],
    ) -> tuple[dict[Path, str], dict[Path, _Counted]]:
        seen = await asyncio.to_thread(_presence, folder, deadline)
        # The copy offered and the one a check reads are counted first.
        choice = _choose(folder, seen)
        first = [choice.offered, choice.target] if choice else []
        ordered = [*(record for record in first if record is not None), *folder]
        once = list({record.path: record for record in ordered}.values())
        return seen, await asyncio.to_thread(_counts, once, seen, deadline)

    folders: dict[str, list[ArchiveRecord]] = {}
    for record in records:
        folders.setdefault(record.directory, []).append(record)
    seen: dict[Path, str] = {}
    held: dict[Path, _Counted] = {}
    for looked, counted in await asyncio.gather(*(one(folder) for folder in folders.values())):
        seen.update(looked)
        held.update(counted)
    return seen, held


def _runs(records: list[ArchiveRecord]) -> list[list[ArchiveRecord]]:
    """Group the copies by run, newest run first.

    Inside a run the copy with the change history comes first, then the one of the
    backup folder. Insertion order tells which run is newer, never the clock.
    """
    runs: dict[str, list[ArchiveRecord]] = {}
    for record in sorted(records, key=lambda item: item.sequence, reverse=True):
        runs.setdefault(record.set_id, []).append(record)
    return [
        sorted(run, key=lambda item: (not item.history, item.kind != KIND_DESTINATION))
        for run in runs.values()
    ]


def _usable(record: ArchiveRecord, seen: Mapping[Path, str]) -> bool:
    return record.complete and _sound(record) and seen.get(record.path) == _PRESENT


def _why_not(run: list[ArchiveRecord], seen: Mapping[Path, str]) -> tuple[str, ArchiveRecord]:
    """Say why no copy of a run can be offered for a restore, and which copy that is about."""
    complete = [record for record in run if record.complete]
    if not complete:
        return _INCOMPLETE, run[0]
    failed = next((record for record in complete if not _sound(record)), None)
    if failed is not None:
        return _FAILED_CHECK, failed
    return seen.get(complete[0].path, _UNKNOWN), complete[0]


@dataclass(frozen=True)
class _Choice:
    """The one rule for "which copy", for the card, the list, the check and the command.

    The copy offered for a restore is in the newest run that holds a complete copy,
    seen now, whose last check did not fail.
    """

    newest: list[ArchiveRecord]
    offered: ArchiveRecord | None
    # Why the newest run is not the one offered; None when it is.
    why: str | None
    # The copy a check reads: the offered one, else what is left to read again.
    target: ArchiveRecord


def _choose(records: list[ArchiveRecord], seen: Mapping[Path, str]) -> _Choice | None:
    runs = _runs(records)
    if not runs:
        return None
    ordered = [record for run in runs for record in run]
    offered = next((record for record in ordered if _usable(record, seen)), None)
    newest = runs[0]
    why = None
    if offered is None or offered.set_id != newest[0].set_id:
        why = _why_not(newest, seen)[0]
    present = [record for record in ordered if seen.get(record.path) == _PRESENT]
    target = offered or next(
        (record for record in present if record.complete),
        present[0] if present else newest[0],
    )
    return _Choice(newest, offered, why, target)


def _notes(
    profile: BackupProfile, record: ArchiveRecord, counted: _Counted | None, lacking: bool
) -> _Notes:
    """Say what is known of the person's own notes in one archive.

    What it holds is counted in the archive; what was left out is a fact recorded by the
    last run that succeeded, about its own archives, and none left out is not "unknown".
    The settings of today say nothing of either: they may have changed since it was
    written. ``lacking`` says that another backup holds notes that this one does not.
    """
    left_out = profile.documents_left_out if record.created == profile.last_success else None
    # Nothing was left out by its run, and it was not counted: there is nothing to add.
    if counted is None and left_out == 0:
        return None
    notes: dict[str, int | None] = {
        "held": None if counted is None else len(counted.paths),
        "left_out": left_out,
    }
    if lacking:
        notes["lacking"] = True
    return notes


def _holds_more(
    copy: ArchiveRecord,
    base: ArchiveRecord,
    seen: Mapping[Path, str],
    held: Mapping[Path, _Counted],
) -> bool:
    """Whether a copy that can be read holds notes that ``base`` does not."""
    counted = held.get(copy.path)
    return (
        counted is not None
        and _sound(copy)
        and seen.get(copy.path) in (_PRESENT, _UNSEEN)
        and not counted.paths <= held[base.path].paths
    )


def _lacking(
    records: list[ArchiveRecord],
    seen: Mapping[Path, str],
    held: Mapping[Path, _Counted],
    record: ArchiveRecord,
) -> bool:
    """Whether an archive with nothing of its own lacks notes that another one holds."""
    counted = held.get(record.path)
    return (
        counted is not None
        and not counted.apart
        and any(_holds_more(copy, record, seen, held) for copy in records)
    )


def _holding(
    records: list[ArchiveRecord],
    seen: Mapping[Path, str],
    held: Mapping[Path, _Counted],
    named: ArchiveRecord | None,
) -> dict[str, Any] | None:
    """Name a backup that holds notes the one in view lacks.

    Said when the newest backup, or the copy named, holds nothing but what the assistants
    write in. The two archives are compared name by name: a folder of the person's own
    that was opened to the assistants since is still in the newer one. The newest backup
    that holds more is named. An older one with notes outside the assistants' folders
    takes its place only when it holds more notes: one note renamed in such a folder
    must not hide the backup that holds all the others. Outside is judged against the
    folders of the archive's own day, so it alone does not say that a copy holds more.
    """
    runs = _runs(records)
    if not runs:
        return None
    newest = next((copy for copy in runs[0] if copy.path in held), None)
    about = [copy for copy in (named, newest) if copy is not None and copy.path in held]
    if all(held[copy.path].apart for copy in about):
        return None
    base = about[0]
    own = None if named is None else held.get(named.path)
    more: list[ArchiveRecord] = []
    for run in runs:
        # The sentences about the copy named already say what it holds.
        if named is not None and run[0].set_id == named.set_id and (own is None or own.apart):
            break
        more += [copy for copy in run if _holds_more(copy, base, seen, held)]
    if not more:
        return None
    copy = more[0]
    full = next((item for item in more if held[item.path].apart), None)
    if full is not None and len(held[full.path].paths) > len(held[copy.path].paths):
        copy = full
    holding: dict[str, Any] = {
        "date": copy.created,
        "folder": printable(copy.directory),
        "held": len(held[copy.path].paths),
    }
    if not copy.complete:
        holding["incomplete"] = True
    # With no copy named, the sentence says which backup it was compared with.
    if named is None:
        holding["compared"] = base.created
    return holding


def _named_copy(
    record: ArchiveRecord,
    records: list[ArchiveRecord],
    seen: Mapping[Path, str],
    *,
    offered: bool,
) -> dict[str, Any]:
    """Say what the card says of the copy it names, offered for a restore or not."""
    view: dict[str, Any] = {
        "date": record.created,
        "folder": printable(record.directory),
        "only_local": record.kind == KIND_LOCAL,
    }
    run = [item for item in records if item.set_id == record.set_id]
    if not offered:
        why = view["why"] = _why_not([item for item in run if item.complete], seen)[0]
        if why == _MISSING:
            view["missing"] = True
    elif not record.history:
        view["without_history"] = True
    else:
        # A synced destination takes an archive without the stored change history.
        light = next((c for c in run if not c.history and _usable(c, seen)), None)
        if light is not None:
            view["light_folder"] = printable(light.directory)
    return view


def _card_notes(
    profile: BackupProfile, record: ArchiveRecord, seen: Mapping[Path, str]
) -> dict[str, Any]:
    """Say what the card says of the notes, from counts in memory: no archive is opened."""
    held: dict[Path, _Counted] = {}
    for item in profile.archives:
        counted = _remembered(item)
        if counted is not None and seen.get(item.path) in (_PRESENT, _UNSEEN):
            held[item.path] = counted
    view: dict[str, Any] = {}
    lacking = _lacking(profile.archives, seen, held, record)
    notes = _notes(profile, record, held.get(record.path), lacking)
    # Of a copy that is not there, only what its run recorded is worth saying.
    there = seen.get(record.path) in (_PRESENT, _UNSEEN)
    if notes is not None and (there or notes["left_out"]):
        view["notes"] = notes
    holding = _holding(profile.archives, seen, held, record)
    if holding is not None:
        view["holding"] = holding
    return view


def _failed_copy(
    records: list[ArchiveRecord],
    newest: list[ArchiveRecord],
    last: ArchiveRecord,
    told: list[ArchiveRecord],
) -> dict[str, Any]:
    """Name a copy of the newest or last complete backup whose check failed."""
    failed = [item for item in newest if not _sound(item)]
    failed += [c for c in records if c.set_id == last.set_id and not _sound(c)]
    if not failed:
        return {}
    other = next((item for item in failed if item not in told), None)
    shown = other or failed[0]
    return {
        "check_failed": {
            "date": shown.created,
            "folder": printable(shown.directory),
            "said": other is None,
        }
    }


@dataclass(frozen=True)
class DestinationLook:
    """What one look at the destination found, for the card of a page load."""

    directory: str
    # None when no answer came in time.
    prepared: bool | None
    seen: dict[Path, str]
    # The mark the folder carries, when it has one that was read.
    mark: str | None = None

    @property
    def holds_archives(self) -> bool:
        """Whether a recorded archive was seen in the folder."""
        return _PRESENT in self.seen.values()


def _look_at_destination(
    folder: Path, identifier: str, records: list[ArchiveRecord]
) -> tuple[bool, dict[str, str], str | None]:
    """Read the mark of the destination, then what is at each of ``records``, by name."""
    mark = marker_of(folder)
    try:
        require_marked(folder, identifier)
        prepared = True
    except (OSError, ValueError):  # a refusal, a locked volume, a disk that went away
        prepared = False
    seen: dict[Path, str] = {}
    if records:
        _look_at(records, seen)
    return prepared, {path.name: what for path, what in seen.items()}, mark


def begin_destination_look(profile: BackupProfile) -> Callable[[float], DestinationLook]:
    """Start the one look at the destination; what is returned waits until a deadline.

    A look still running may have been started for other records: only the names it found
    are taken from it, and matched with the records of ``profile``.
    """
    records = [record for record in profile.archives if record.directory == profile.destination]
    wait = begin_look(
        ("card", profile.destination, profile.destination_id),
        partial(_look_at_destination, Path(profile.destination), profile.destination_id, records),
    )
    answer: list[DestinationLook] = []

    def look(deadline: float) -> DestinationLook:
        if not answer:  # the first answer stands for the whole page load
            found = wait(max(0.0, deadline - time.monotonic()))
            prepared, names, mark = (None, dict[str, str](), None) if found is None else found
            seen = {r.path: names[r.name] for r in records if r.name in names}
            answer.append(DestinationLook(profile.destination, prepared, seen, mark))
        return answer[0]

    return look


def card_deadline() -> float:
    """Return until when a page load waits for the folders of the card."""
    return time.monotonic() + _PRESENCE_SECONDS


def _card_seen(
    profile: BackupProfile,
    folders: set[str],
    ahead: Callable[[float], DestinationLook] | None,
    deadline: float,
) -> dict[Path, str]:
    """Look at ``folders``; the destination is already being looked at by ``ahead``."""
    done = None if ahead is None else profile.destination
    seen = _presence(
        [r for r in profile.archives if r.directory in folders and r.directory != done],
        deadline,
    )
    if ahead is not None:
        seen.update(ahead(deadline).seen)
    for record in profile.archives:
        if record.directory not in folders and record.directory != done:
            seen[record.path] = _UNSEEN
    return seen


def card_copy(
    profile: BackupProfile,
    known: str | None,
    looked: Mapping[Path, str] | None = None,
    *,
    ahead: Callable[[float], DestinationLook] | None = None,
    deadline: float | None = None,
) -> dict[str, Any] | None:
    """Say which complete copy the Home card can name, by the rule of the list.

    Nothing when no record proves it: an empty catalog, or a newest complete record
    older than ``known``, the last complete backup the settings remember. Only the
    folders of the newest run and of the newest complete one are looked at, for a
    set time: the page load tests no other disk. No archive is opened: the notes come
    from a count already in memory. ``looked`` is what a list has just seen, in place
    of a look of its own, and ``ahead`` the look already running at the destination,
    whose folder is then not looked at again.
    """
    complete = [record for record in profile.archives if record.complete]
    if not complete:
        return None
    last = max(complete, key=lambda record: record.sequence)
    try:
        if known and datetime.fromisoformat(last.created) < datetime.fromisoformat(known):
            return None
    except (TypeError, ValueError):
        return None
    newest = _runs(profile.archives)[0]
    folders = {record.directory for record in newest} | {
        record.directory for record in complete if record.set_id == last.set_id
    }
    mark = None
    if looked is not None:
        seen = dict(looked)
    else:
        deadline = deadline or card_deadline()
        seen = _card_seen(profile, folders, ahead, deadline)
        mark = None if ahead is None else ahead(deadline).mark
    _name_other_disk(profile, seen, mark)
    choice = _choose(profile.archives, seen)
    if choice is None:
        return None
    complete_runs = ([c for c in run if c.complete] for run in _runs(profile.archives))
    last_run = next(run for run in complete_runs if run)
    # With nothing to offer, the card names the copy that the reason is about.
    record = choice.offered or _why_not(last_run, seen)[1]
    view = _named_copy(record, profile.archives, seen, offered=choice.offered is not None)
    view.update(_card_notes(profile, record, seen))
    if choice.why is not None and record.set_id != newest[0].set_id:
        view["newer"] = {"date": newest[0].created, "why": choice.why}
    # The failed copies that a sentence of the card already names.
    told = [record] if view.get("why") == _FAILED_CHECK else []
    if record.set_id != last.set_id:
        # An older copy is never called the last one, and a complete run that no longer
        # fits is said even when a newer, incomplete one is named as passed over.
        view["older"] = True
        if last.set_id != newest[0].set_id:
            why, lost = _why_not(last_run, seen)
            view["lost"] = {
                "date": lost.created,
                "folder": printable(lost.directory),
                "why": why,
            }
            if why == _FAILED_CHECK:
                told.append(lost)
    view.update(_failed_copy(profile.archives, newest, last, told))
    return view


def _name_other_disk(
    profile: BackupProfile, seen: dict[Path, str], mark: str | None = None
) -> None:
    """Say that an archive missing from the folder is not of what is there, rather than lost.

    ``mark`` is the one the folder carries now, when it was read: with another one than
    the folder in use, what is missing there was not written in it either.
    """
    elsewhere = mark not in (None, profile.destination_id)
    for record in profile.archives:
        if (
            record.kind == KIND_DESTINATION
            and record.directory == profile.destination
            and (elsewhere or record.destination_id not in ("", profile.destination_id))
            and seen.get(record.path) == _MISSING
        ):
            seen[record.path] = _OTHER_DISK


def _restore(profile: BackupProfile, record: ArchiveRecord) -> dict[str, Any] | None:
    """Return what a restore command needs, or nothing when the path cannot be shown."""
    archive = str(record.path)
    if not shows_as_is(archive):
        return None
    return {
        "archive": shell_quoted([archive])[0],
        "separate_memory": bool(profile.memory_root) and profile.memory_root != profile.vault_root,
    }


async def list_companion_backups(
    _query: Mapping[str, Any] | None = None,
    *,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """List the archives of the catalog, newest first, and what is at each one now."""
    snapshot = read_companion_profile(profile_path)
    vault_root, settings = api._build_runtime_settings(snapshot.profile)
    empty: dict[str, Any] = {"rows": [], "last": None, "restore": None}
    if vault_root is None:
        return {"state": "no_vault", **empty}
    base = settings.memory_root or vault_root
    health = read_backup_health(base, vault_root)
    state = health.state
    if state in ("none", "moved", "unreadable"):
        return {"state": state, **empty}
    found = find_profile(base)
    if found is None:
        return {"state": "none", **empty}
    profile = found[1]
    records = sorted(profile.archives, key=lambda record: record.sequence, reverse=True)
    # One time limit for the look and the count together.
    deadline = time.monotonic() + _PRESENCE_SECONDS
    marked = begin_look(
        ("mark", profile.destination), partial(marker_of, Path(profile.destination))
    )
    seen, held = await _look_and_count(records, deadline)
    mark = await asyncio.to_thread(marked, max(0.0, deadline - time.monotonic()))
    _name_other_disk(profile, seen, mark)
    choice = _choose(records, seen)
    offered = choice.offered if choice else None
    card = None
    if health.status is not None:
        card = card_copy(profile, health.status.last_complete, seen)
    check = None
    older_target = None
    if choice is not None:
        check = _going(records) or (
            _CHECKING.get(choice.target.set_id) or _CHECKING.get(choice.newest[0].set_id)
        )
        if choice.target.set_id != choice.newest[0].set_id:
            older_target = {"date": choice.target.created}
    notes = {
        record.path: _notes(
            profile, record, held.get(record.path), _lacking(records, seen, held, record)
        )
        for record in records
    }
    newer = None
    if choice is not None and choice.why is not None:
        newer = {"date": choice.newest[0].created, "why": choice.why}
    return {
        "state": "listed",
        "check": _listed_check(check, seen, notes),
        "last": choice.target.name if choice else None,
        "offered": None if offered is None else _offered(offered, notes),
        "newer": newer,
        "older_target": older_target,
        "holding": _holding(records, seen, held, offered),
        # The card again, now that the archives are counted.
        "card": card,
        # The copy being read, so that a page can follow a check it did not start.
        "running": check.record.name if check is not None and check.is_alive() else None,
        "older": bool(choice) and len(_runs(records)) > 1,
        "restore": None if offered is None else _restore(profile, offered),
        "rows": [
            {
                "name": printable(record.name),
                "set": record.set_id,
                "folder": printable(record.directory),
                "created": record.created,
                "size": record.size,
                "complete": record.complete,
                "problems": record.problems,
                "failed_check": not _sound(record),
                "only_local": record.kind != KIND_DESTINATION,
                "history": record.history,
                "presence": seen.get(record.path, _UNKNOWN),
                "notes": notes[record.path],
                "offered": record is offered,
            }
            for record in records
        ],
    }


def _going(records: list[ArchiveRecord]) -> _Check | None:
    """Return a check still reading one of these backups, whichever is offered now."""
    for record in records:
        check = _CHECKING.get(record.set_id)
        if check is not None and check.is_alive():
            return check
    return None


def _offered(record: ArchiveRecord, notes: Mapping[Path, _Notes]) -> dict[str, Any]:
    return {
        "name": record.name,
        "date": record.created,
        "folder": printable(record.directory),
        "history": record.history,
        "notes": notes[record.path],
    }


def _listed_check(
    check: _Check | None,
    seen: Mapping[Path, str],
    notes: Mapping[Path, _Notes],
) -> dict[str, Any] | None:
    """Return what the list says of a check, and count a finished one as told."""
    if check is None:
        return None
    if check.is_alive():
        return check.answer()
    check.told = True
    # A success says nothing of an archive that is no longer where it was read.
    if check.passed() and seen.get(check.path) != _PRESENT:
        return None
    return {**check.answer(dated=True), "notes": notes.get(check.path)}


def _failure(key: str, params: Mapping[str, object], locale: str) -> dict[str, Any]:
    """Describe a failed check in every language: the person may switch after it."""
    damaged = key in _DAMAGED_KEYS
    reasons = {
        code: t("companion.backups.damaged", locale=code)
        if damaged
        else t(key, locale=code, **params)
        for code in SUPPORTED_LOCALES
    }
    failure: dict[str, Any] = {"status": "failed", "reason": reasons[locale], "reasons": reasons}
    if damaged:
        failure["detail"] = t(key, locale=locale, **params)
    return failure


def _check(path: Path, locale: str, outcome: dict[str, Any]) -> bool:
    """Verify one archive with the code of ``backup verify``, which records the result.

    Return False when a failure says nothing against the archive itself.
    """
    try:
        _path, manifest = verify_named_archive(str(path))
    except BackupError as exc:
        if exc.key == _ARCHIVE_MISSING_KEY:
            outcome["status"] = _MISSING
        else:
            outcome.update(_failure(exc.key, exc.params, locale))
        return exc.key != _NEWER_FORMAT_KEY
    except OSError as exc:
        detail = strip_prefix_from_error(exc)
        outcome.update(_failure("backup.error.io", {"detail": detail}, locale))
    else:
        outcome.update(
            status="verified",
            files=len(manifest.files),
            incomplete=manifest.incomplete,
            history_included=manifest.history_included,
            missing_history=manifest.missing_history,
            emptied=len(manifest.emptied),
        )
    return True


async def verify_companion_backup(
    payload: Mapping[str, Any],
    *,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Verify a backup of this vault's catalog, asked for by the name of one of its copies."""
    locale = api.companion_locale(profile_path)
    snapshot = read_companion_profile(profile_path)
    vault_root, settings = api._build_runtime_settings(snapshot.profile)
    api._require_valid_profile(snapshot, locale)
    # A check writes its result in the catalog.
    api._require_writable_companion(settings, locale)
    # The vault is not looked at: a copy matters most when its vault is gone.
    if vault_root is None:
        raise CompanionRefusalError(
            t("companion.errors.vault_required", locale=locale), code="vault_required"
        )
    found = find_profile(settings.memory_root or vault_root)
    name = payload.get("name")
    archives = [] if found is None else found[1].archives
    named = [record for record in archives if record.name == name]
    if found is None or not named:
        raise CompanionRefusalError(
            t("companion.errors.backup_unknown_archive", locale=locale), code="unknown_archive"
        )
    asked = max(named, key=lambda record: record.sequence)
    set_id = asked.set_id
    check = _CHECKING.get(set_id)
    if check is not None and not check.is_alive():
        gone = (
            check.passed()
            and (await asyncio.to_thread(_presence, [check.record])).get(check.path) != _PRESENT
        )
        # A result about the other copy of the run does not answer for the one asked for,
        # and a press on a row reads the archive: the list may never have shown the result.
        only = payload.get("only") is True
        if only or check.told or gone or check.record.name != asked.name:
            _CHECKING.pop(set_id, None)
            check = None
    # A result that ended before this request is dated: it is not one just made.
    earlier = check is not None and not check.is_alive()
    if check is None:
        # The copy asked for, which is the one the page names; another copy of the same
        # backup only when that one is not there.
        run = _runs([record for record in archives if record.set_id == set_id])[0]
        # A row of the list asks for its own copy alone: another one would leave its mark.
        others = [] if payload.get("only") is True else [r for r in run if r is not asked]
        copies = [asked, *others]
        seen = await asyncio.to_thread(_presence, copies)
        record = next((c for c in copies if seen.get(c.path) == _PRESENT), None)
        if record is None:
            return {"status": seen.get(asked.path, _UNKNOWN)}
        check, started = _start(found[0], set_id, record, locale)
        if check is None:
            raise CompanionRefusalError(
                t("companion.errors.backup_running", locale=locale),
                code="busy",
                http_status=HTTPStatus.CONFLICT,
            )
        if started:
            await asyncio.to_thread(check.join, _VERIFY_SECONDS)
    out = check.answer(dated=earlier)
    # A finished result is told once; the next request reads the archive again.
    if out["status"] != _RUNNING:
        _CHECKING.pop(set_id, None)
    return out


def _start(key: str, set_id: str, record: ArchiveRecord, locale: str) -> tuple[_Check | None, bool]:
    """Start the check of one backup, unless another request has just started it.

    None while the vault is being backed up: that run may remove the archive read.
    """
    with _STARTING:
        check = _CHECKING.get(set_id)
        if check is not None:
            return check, False
        if key in _BACKING_UP:
            return None, False
        check = _CHECKING[set_id] = _Check(record, locale)
        check.start()
    return check, True


async def get_companion_backup_check(
    query: Mapping[str, Any] | None = None,
    *,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Say how the check of one archive of the catalog is doing; no folder is looked at."""
    snapshot = read_companion_profile(profile_path)
    vault_root, settings = api._build_runtime_settings(snapshot.profile)
    found = None if vault_root is None else find_profile(settings.memory_root or vault_root)
    name = (query or {}).get("name")
    named = [r for r in (found[1].archives if found else []) if r.name == name]
    check = _CHECKING.get(named[0].set_id) if named else None
    if check is None:
        return {"status": "none"}
    if check.is_alive():
        return check.answer()
    check.told = True
    return check.answer()
