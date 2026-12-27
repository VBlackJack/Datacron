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
"""Getting the notes back from a copy: the look, one job with its progress, a cancel.

Nothing is ever written in a folder in use, nor on a disk that can be unplugged and holds
the copy: the files go to a new folder, and the configured folders change only when the
page saves them.

Contract. Every route takes the session token; none is exclusive. The server sends codes
and facts, the page writes the sentences.

``POST /api/restore/look`` ``{"also"?: str}`` (``also``: what was typed in the path
field, a copy or a folder; quotes of "Copy as path" are removed). Answers within about
20 seconds, and works with no vault and with a damaged profile::

    {"blocked": "" | "read_only",
     "copies": [row],               # newest first
     "chosen": str | null,          # the "path" of the row chosen in advance
     "target": str,                 # the new folder, to fill the field with; may be ""
     "looking": bool,               # a place has not answered yet: offer to look again
     "also": null | {"path": str, "kind": "file" | "folder" | "missing", "failed"?: true},
     "confined": bool,              # no folder the organization allows can receive the notes
     "waiting": null | {"folder": str, "vault": str, "memory": str | null},
     "waiting_result": null | result,  # what that restore gave, when it was kept
     "waiting_date": iso str | null,  # when "waiting" was put into place
     "job": job | null}

``copies`` are every ZIP, whatever its name, of the "Datacron ..." folders at the top of
a disk, of the folders of the backups and of the folder typed; a ZIP that is no copy is
left out, and a copy kept online only is listed for the typed folder alone.

A typed path chooses only among what it names: nothing when it is missing, when it names
a copy that cannot be chosen (``also.failed``: a restore of this panel found it damaged),
or a folder without a copy that can be; a typed folder has one of its own copies chosen.
A copy that a restore of this panel found damaged is never chosen again.
``Datacron-files.zip`` beside ``Datacron-copy.zip`` holds only the files the copy could
not take: it is not listed, and typed by itself its state is ``"aside"``.

``target`` is ``Datacron``, ``Datacron 2``... of the home folder, or else of a folder the
organization allows; ``""`` when none can receive, or when it could not be told in time.

``waiting`` is the last finished restore that was never used (nothing was indexed there),
found in the home folder, an allowed one or where the last restore went, and not older
than the restore in use. The result of the last restore is kept beside the profile of
the panel, so that it can be said again after Datacron was closed.

row (only ``state`` "ok" can be chosen)::

    {"path": str, "folder": str, "name": str, "disk": str,   # "BACKUP (H:)" or ""
     "kind": "copy" | "backup" | "plain" | "other",
     "state": "ok" | "locked" | "newer" | "damaged" | "plain" | "aside" | "foreign" | "online",
     "failed": bool,                # a restore of this panel found it damaged
     "created": iso str | null, "size": int,
     "own_notes": bool | null,      # false: only what the assistants wrote
     "incomplete": bool, "missing": int,      # files that were not in it when made
     "with_history": bool | null, "layout": "single" | "dual" | null,
     "version": str,                # the Datacron that made it
     "installer": str | null,       # Datacron-Setup.exe beside it; null for a locked copy
     "explorer_opens": bool,        # false: needs 7-Zip or WinRAR
     "unreadable": bool,            # "damaged": the disk refused to read it
     "not_ours": true,              # only on a "damaged" locked copy that is not one of
                                    # Datacron, or was changed: never to be opened
     "plain_folders": [str]}        # "plain": the folders it holds at its top

A locked copy (known by the comment of its ZIP, or by its name) is never opened by the
look. Its row has ``state`` ``"locked"`` with ``sheet`` (the number of its sheet) and
``created`` from its label, both hints; the other facts are null or empty. ``newer`` for a
newer format (``sheet`` may be 0), ``damaged`` for a file with a name of ours whose
structure is not right, ``online`` with the sheet read from its name: those rows have
``sheet`` too. Locked copies only are also looked for in Downloads, on the desktop, at the
top of the OneDrive folders and of their ``Datacron ...`` folders, and at the top of each
removable disk; the online-only files with a name of ours are listed there. When no row is
``ok``, the newest ``locked`` one is chosen in advance.

``POST /api/restore/unlock`` ``{"archive": str, "words": str}``, answers within 20
seconds; reads the copy, writes nothing::

    {"ok": true, "row": row}        # state "ok" or "newer", read through the lock, with
                                    # "sheet" and "files" (the files a restore writes)
    | {"ok": false, "problem": "empty" | "unknown" | "missing" | "extra" | "order",
       "position": int, "count": int, "word": str, "near": str}
    | {"ok": false, "problem": "sheet", "sheet": int, "typed": int}
    | {"ok": false, "problem": "refused"}       # the numbers are the same
    | {"ok": false, "problem": "damaged" | "not_ours" | "newer" | "gone" | "online" | "slow"}

With "damaged", ``"unreadable": true`` is added when the disk, or another program, refused
to read the copy: nothing then says that the copy is damaged.

The words are tried on the file first; the numbers of the sheets are compared only when
the copy, or what is in it, is refused.

``POST /api/restore/start`` ``{"archive": str, "target": str, "words"?: str}`` -> job.
400 with ``code`` ``words`` (and the fields of the check) for a locked copy without words
or with words that cannot be those of a copy; 409 with ``code`` ``job_running`` while a
copy or a restore runs, ``locked_running`` while a locked copy is made; 403 in read-only
mode. All carry ``error``, the sentence. Everything else is told by the job. A locked copy
is first proved whole (``step`` ``checking``, ``done`` = ``total`` = 0), then restored
through the same open file. While a restore
runs, ``/api/emergency/start`` answers 409 with ``code`` ``restore_running``.

``GET /api/restore/progress`` -> job, or ``{"status": "none"}``.
``POST /api/restore/cancel`` ``{}`` -> job; ignored once ``can_stop`` is false.
``POST /api/restore/close`` ``{}`` -> ``{"status": "none"}``; a running job is kept.
``GET /api/state`` carries ``"restore": {"job": job | null}`` and
``readiness.note_files``: ``false`` when the folders in use hold no note file, ``true``
when they hold one, ``null`` when it cannot be told (no vault, a folder missing, a disk
that does not answer).

job::

    {"kind": "restore", "status": "running" | "done" | "failed" | "stopped",
     "step": "preparing" | "checking" | "writing" | "finishing",
     "done": int, "total": int,     # files begun in the two passes; 0 while preparing
     "can_stop": bool, "stopping": bool, "archive": str, "target": str}

A ``done`` job adds ``result``::

    {"folder": str, "vault": str, "memory": str | null, "files": int,
     "missing": {"count": int, "names": [str]},   # already missing from the copy
     "renamed": {"count": int, "names": [str]},   # restored under another name
     "too_long": int,               # in place, but too long for this Windows
     "aside": str | null,           # ZIP beside the copy with the files left out of it
     "own_notes": bool | null,      # false: only what the assistants wrote came back
     "date": str}                   # when the copy was made, "" when not known

"Use these notes" saves ``vault_path`` = ``vault`` and ``memory_vault_path`` = ``memory``
or ``""`` through ``/api/topology``, both folders in ``accept_settings``.

A ``failed`` or ``stopped`` job adds ``left``, a folder, only when a program held a file
and some of what was written is still in it.

A ``failed`` job adds ``reason`` and ``params``. No folder in use and no copy was changed,
whatever it is:

- ``gone``: ``{path}``, the copy is not there, or left on the way;
- ``online``: ``{path}``, the copy is kept online only and was not downloaded;
- ``room``: ``{folder, needed, free, filled}``, in bytes; ``filled``: the disk filled up
  on the way although ``free`` says there is room now, so give no figures;
- ``newer``: ``{path, date, version, current, installer | null, url}``; the copy is good;
  ``installer`` is always null for a locked copy;
- ``damaged``: ``{path, file ("" when unknown), explorer_opens, unreadable}``, with
  ``locked`` true for a locked copy; ``unreadable``: the disk, or another program, refused
  to read the copy;
- ``words``: ``{path}``, the words do not open this locked copy; nothing is marked;
- ``not_ours``: ``{path}``, not a locked copy of Datacron, or one that was changed;
- ``plain``: ``{path, target, folders}``, a plain ZIP of files; ``folders`` are what to
  type on the Vaults page once Windows has extracted it into ``target``;
- ``foreign``: ``{path}``, not a Datacron copy;
- ``target``: ``{path, allowed?, online?}``, this folder cannot receive the notes;
  ``allowed`` lists the folders of the organization that are on this computer and in no
  drive, when the refusal comes from its policy,
  ``confined`` says that it allows none that can receive them, and ``online`` is the full
  path of the folder of the drive that uploads what is put there;
- ``aside``: ``{path}``, only the files left out of the copy beside it;
- ``other``: ``{detail}``.
"""

from __future__ import annotations

import ast
import asyncio
import errno
import json
import lzma
import math
import os
import re
import shutil
import stat
import sys
import threading
import time
import zipfile
import zlib
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext, suppress
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from http import HTTPStatus
from pathlib import Path
from typing import Any, Final

from datacron import __version__
from datacron.backup import BackupError, printable
from datacron.backup.archive import (
    FORMAT_NAME,
    FORMAT_VERSION,
    MANIFEST_NAME,
    MAX_ENTRY_NAME_BYTES,
    SHORTENED_LIST_NAME,
    Opener,
    cloud_only,
    read_manifest,
)
from datacron.backup.destinations import (
    ASKED_LOOK_SECONDS,
    DiskInReach,
    Suggestion,
    account_root,
    begin_look,
    begin_onedrive_look,
    bounded_look,
    desktop_folder,
    disk_label,
    disks_in_reach,
    downloads_folder,
    is_network_path,
    on_disk_volume,
)
from datacron.backup.emergency import ARCHIVE_NAME, INSTALLER_NAME, PLAIN_NAME
from datacron.backup.layout import REASON_DAMAGED_JOURNAL
from datacron.backup.locked import (
    FORMAT_VERSION as LOCKED_FORMAT_VERSION,
)
from datacron.backup.locked import (
    LockedCopyError,
    LockedLabel,
    LockedView,
    is_locked_name,
    opened,
    read_label,
)
from datacron.backup.phrase import Phrase
from datacron.backup.restore import (
    ImportResult,
    check_target,
    import_archive,
    live_roots,
    temporary_folders,
)
from datacron.backup.runner import is_backup_name
from datacron.backup.settings import read_profiles
from datacron.backup.words import WordsError, read_words, sheet_number

# The modules of the panel import each other: taken as modules.
from datacron.companion import api, backups, emergency, locked
from datacron.companion.folders import CompanionRefusalError, clean_folder_text
from datacron.config_contract import read_companion_profile
from datacron.core.config import (
    INDEX_DB_FILENAME,
    INDEX_DIR_NAME,
    SIDECAR_DIR_NAME,
    VAULT_CONFIG_FILENAME,
    Settings,
    enforce_system_policy,
    get_settings,
)
from datacron.core.durability import ReadOnlyModeError
from datacron.core.logger import get_logger
from datacron.core.paths import (
    is_within,
    openable_path,
    strip_extended_length_prefix,
    strip_prefix_from_error,
)
from datacron.core.policy import load_system_policy
from datacron.core.vault import SKIPPED_FOLDERS
from datacron.i18n import t

__all__ = [
    "cancel_restore",
    "close_restore",
    "current_job",
    "get_restore_progress",
    "look_for_copies",
    "note_files",
    "start_restore",
    "unlock_copy",
]

_LOGGER = get_logger(__name__)

# One common limit for all the places looked at together.
_LOOK_SECONDS: Final[float] = 20.0
# The part of it given to the disks to say what they are: a silent one must leave the
# others the time to be read.
_DISKS_SHARE: Final[float] = 0.25
# How long "is the copy still there" waits after a failure. Before the job, a disk that
# sleeps has as long as for a look.
_THERE_SECONDS: Final[float] = 3.0
# Between two questions of a wait that can be cancelled.
_POLL_SECONDS: Final[float] = 0.2
# What a program still holds after a failure is waited for, then told.
_CLEAN_SECONDS: Final[float] = 5.0
# The page loads with this look: a disk that sleeps is not waited for.
_NOTES_SECONDS: Final[float] = 1.5
# A scanner or an indexer may hold one of the files just written.
_MOVE_SECONDS: Final[float] = 60.0
_CLUSTER_BYTES: Final[int] = 4096
_NAMES_SHOWN: Final[int] = 20
# How long the page waits for a locked copy to open.
_UNLOCK_SECONDS: Final[float] = 20.0
# What the last restore gave, beside the profile of the panel.
_RECORD_NAME: Final[str] = "companion-restore.json"
_PROPOSALS: Final[int] = 1000
_NEW_FOLDER: Final[str] = "Datacron"
_NEW_FOLDER_NAME: Final[re.Pattern[str]] = re.compile(rf"{_NEW_FOLDER}(?: [1-9]\d*)?")
# Where the emergency copy and the regular backups of a disk are, matched folded.
_COPY_FOLDER_PREFIX: Final[str] = "datacron "
# Folders of a drive that only a restore refuses, matched folded: what Google Drive names the
# one of the files it keeps on the computer, and the one of pCloud on a Mac.
_RESTORE_DRIVE_FOLDERS: Final[frozenset[str]] = frozenset({"my drive", "mon drive", "pcloud drive"})
_NOTES_NAME: Final[str] = "notes"
_MEMORY_NAME: Final[str] = "memory"
_NOTE_SUFFIX: Final[str] = ".md"
_ZIP_SUFFIX: Final[str] = ".zip"
_ZIP_SIGNATURE: Final[bytes] = b"PK\x03\x04"
_READ_BYTES: Final[int] = 1024 * 1024
_DOWNLOAD_ADDRESS: Final[str] = "https://github.com/VBlackJack/datacron/releases/latest"
_WINERROR_FULL: Final[frozenset[int]] = frozenset({39, 112})
# A device that is not ready, a bad sector, a sector not found, a device error and a
# damaged file system. Python reads through the C runtime, which often gives an errno only.
_WINERROR_BAD_READ: Final[frozenset[int]] = frozenset({21, 23, 27, 1117, 1392})
_ERRNO_BAD_READ: Final[frozenset[int]] = frozenset({errno.EACCES, errno.EINVAL, errno.EIO})
_ZIP_ERRORS: Final = (zipfile.BadZipFile, zlib.error, lzma.LZMAError, EOFError)
_UNREADABLE: Final = (*_ZIP_ERRORS, ValueError, RuntimeError, RecursionError)
# Refusals of a settings or journal file: a newer copy gives them too, and is good.
_MAY_BE_NEWER: Final[frozenset[str]] = frozenset(
    {
        "backup.error.config_invalid",
        "backup.error.identities_invalid",
        "backup.error.journal_invalid",
    }
)
_DAMAGED: Final[frozenset[str]] = backups._DAMAGED_KEYS | {
    "backup.error.journal_invalid",
    "backup.error.too_large",
    "backup.error.unsafe_name",
}
_TARGET_REFUSALS: Final[frozenset[str]] = frozenset(
    {
        "backup.error.link",
        "backup.error.outside_allowed_roots",
        "backup.error.target_in_vault",
        "backup.error.target_not_empty",
        "backup.error.target_trailing",
        "backup.error.target_unsafe",
        "backup.error.targets_overlap",
    }
)
# ``zipfile`` names the file as Python writes a string, with either quotes.
_FILE_IN_MESSAGE: Final[re.Pattern[str]] = re.compile(r"""for file ('.*'|".*")""")


# The copies a restore of this panel found damaged: they are not chosen again.
_DAMAGED_COPIES: set[tuple[str, int, int]] = set()
# The unlock still running on each copy: a disk that never answers holds one, not more.
_UNLOCKS: dict[str, threading.Thread] = {}
_UNLOCKS_LOCK = threading.Lock()


class _StoppedError(Exception):
    """The person asked to stop."""


class _FailedError(Exception):
    """A reason known before anything is read further."""

    def __init__(self, reason: str, **params: object) -> None:
        super().__init__(reason)
        self.reason = reason
        self.params = params


# What a copy is, without reading its files


def _is_file(path: Path) -> bool:
    try:
        return openable_path(path).is_file()
    except (OSError, ValueError):
        return False


def _expanded(text: str) -> Path | None:
    """Return the path typed, ``None`` when it names a person nobody knows."""
    try:
        return Path(text).expanduser()
    except RuntimeError:
        return None


def _allowed_roots() -> tuple[Path, ...]:
    """Return the folders the organization allows to write in; none means everywhere."""
    _, policy = load_system_policy()
    return () if policy is None else policy.allowed_write_roots


def _looks_zip(path: Path) -> bool:
    """Whether a file that does not open was meant to be a ZIP."""
    if path.suffix.casefold() == _ZIP_SUFFIX:
        return True
    try:
        with openable_path(path).open("rb") as stream:
            return stream.read(len(_ZIP_SIGNATURE)) == _ZIP_SIGNATURE
    except OSError:
        return True


def _readable(path: Path) -> bool:
    """Whether every byte of ``path`` can be read."""
    try:
        with openable_path(path).open("rb") as stream:
            while stream.read(_READ_BYTES):
                pass
    except OSError:
        return False
    return True


def _there(path: Path) -> bool:
    return (
        bounded_look(("restore_there", str(path)), partial(_is_file, path), seconds=_THERE_SECONDS)
        is True
    )


def _kind(name: str) -> str:
    if name == ARCHIVE_NAME:
        return "copy"
    if name == PLAIN_NAME:
        return "plain"
    return "backup" if is_backup_name(name) else "other"


def _label(path: Path) -> LockedLabel | None:
    """Return the label of a locked copy; ``None`` for none, or a file that cannot be read."""
    try:
        return read_label(openable_path(path))
    except (OSError, ValueError):
        return None


def _locked_state(path: Path, label: LockedLabel | None) -> str | None:
    """Say what the structure of a locked copy is, without its words.

    ``None``: not a locked copy, to be read as any other ZIP. ``unreadable``: the disk
    refused to read one that is. ``not_ours``: not one of Datacron, or one that was changed.
    """
    if label is None and is_locked_name(path.name) is None:
        return None
    if label is not None and label.version > LOCKED_FORMAT_VERSION:
        return "newer"
    state: str | None = "locked"
    try:
        # Empty words never open a copy that is in order: its structure is all that is told.
        with opened(openable_path(path), Phrase("")):
            pass
    except OSError:
        state = "unreadable"
    except LockedCopyError as exc:
        if exc.reason == "newer":
            state = "newer"
        elif exc.reason != "words":
            # A readable archive under a name of ours is what it holds, not a locked copy.
            broken = "not_ours" if exc.reason == "not_ours" else "damaged"
            state = None if label is None and _holds_manifest(path) else broken
    return state


def _holds_manifest(path: Path) -> bool:
    with suppress(OSError, *_UNREADABLE), zipfile.ZipFile(openable_path(path)) as archive:
        return MANIFEST_NAME in archive.namelist()
    return False


def _locked_row(
    row: dict[str, Any], state: str, label: LockedLabel | None, named: int | None
) -> dict[str, Any]:
    """Note what is known of a locked copy without its words."""
    row["state"] = state
    # Its version is not proved without the words: never a reason to run what is beside.
    row["installer"] = None
    row["sheet"] = label.sheet if label is not None else named or 0
    if label is not None and label.written is not None:
        with suppress(ValueError, OverflowError, OSError):
            row["created"] = label.written.astimezone().isoformat(timespec="seconds")
    row["explorer_opens"] = False
    return row


def _told_without_reading(path: Path, row: dict[str, Any], status: os.stat_result) -> bool:
    """Fill the row of a copy that is online only, or locked: its content is not read."""
    named = is_locked_name(path.name)
    if cloud_only(status):
        row["state"] = "online"
        if named is not None:
            row["sheet"], row["installer"] = named, None
        return True
    label = _label(path)
    state = _locked_state(path, label)
    if state is None or (state == "unreadable" and not _is_file(path)):
        return False
    if state == "unreadable":
        _locked_row(row, "damaged", label, named)
        row["unreadable"] = True
    elif state == "not_ours":
        _locked_row(row, "damaged", label, named)
        row["not_ours"] = True
    else:
        _locked_row(row, state, label, named)
    return True


def _opener_of(view: LockedView) -> Opener:
    """Give the open locked copy to whatever would open the archive by its path."""
    return lambda: nullcontext(view)


def _describe(
    path: Path, *, counted: bool = True, opener: Opener | None = None
) -> dict[str, Any] | None:
    """Return the row of one ZIP from its directory and the head of its manifest.

    ``None`` when it cannot be read at all. A file kept online only is not opened.
    ``counted`` also says whether it holds the person's own notes. ``opener`` gives the
    content of a locked copy that is open: the row then says what it holds.
    """
    try:
        status = os.stat(openable_path(path))
    except (OSError, ValueError):
        return None
    if not stat.S_ISREG(status.st_mode):
        return None
    row: dict[str, Any] = {
        "path": str(path),
        "folder": str(path.parent),
        "name": path.name,
        "disk": "",
        "kind": _kind(path.name),
        "state": "ok",
        "created": None,
        "size": status.st_size,
        "own_notes": None,
        "incomplete": False,
        "missing": 0,
        "with_history": None,
        "layout": None,
        "version": "",
        "installer": None,
        "explorer_opens": True,
        "unreadable": False,
        "plain_folders": [],
    }
    aside = path.name == PLAIN_NAME and _is_file(path.with_name(ARCHIVE_NAME))
    installer = path.with_name(INSTALLER_NAME)
    # A locked copy, by its name or once open, never names a program to run.
    if opener is None and is_locked_name(path.name) is None and _is_file(installer):
        row["installer"] = str(installer)
    if opener is None and _told_without_reading(path, row, status):
        return row
    # Until the directory has been listed, nothing says that Windows can open it.
    row["explorer_opens"] = False
    try:
        head = _directory(path, row, opener)
    except OSError:
        row["state"], row["unreadable"] = "damaged", True
        return row if _is_file(path) else None  # None: the disk left
    except _UNREADABLE as exc:
        # A BackupError is a method Datacron never writes: under another name, that is
        # a ZIP of the person, like a file that is no ZIP at all.
        other = row["kind"] == "other" and (
            isinstance(exc, BackupError) or (opener is None and not _looks_zip(path))
        )
        row["state"] = "foreign" if other else "damaged"
        return row
    if aside and row["state"] == "plain":
        row["state"] = "aside"
    elif row["state"] == "ok":
        _read_head(path, row, head, counted=counted, opener=opener)
    return row


def _broken(row: Mapping[str, Any]) -> str:
    """A file under another name that is no copy says nothing about a copy of Datacron."""
    return "foreign" if row["kind"] == "other" else "damaged"


def _directory(
    path: Path, row: dict[str, Any], opener: Opener | None = None
) -> dict[str, Any] | None:
    """Note what the directory of the ZIP says; return the head of its manifest."""
    with backups._zipped(openable_path(path), opener) as archive:
        names = archive.namelist()
        row["explorer_opens"] = all(
            len(name.encode("utf-8", "replace")) <= MAX_ENTRY_NAME_BYTES for name in names
        )
        if MANIFEST_NAME in names:
            with archive.open(MANIFEST_NAME) as member:
                return backups._manifest_head(member)
    if row["kind"] == "plain":
        row["state"] = "plain"
        tops = {name.split("/", 1)[0] for name in names if "/" in name}
        row["plain_folders"] = sorted(printable(top) for top in tops)
    else:
        row["state"] = _broken(row)
    return None


def _read_head(
    path: Path,
    row: dict[str, Any],
    head: dict[str, Any] | None,
    *,
    counted: bool,
    opener: Opener | None = None,
) -> None:
    if head is None or head.get("format") != FORMAT_NAME:
        row["state"] = _without_head(path, row, opener)
        return
    version = head.get("format_version")
    row["version"] = printable(str(head.get("datacron_version")))
    row["created"] = printable(str(head.get("created")))
    row["layout"] = printable(str(head.get("layout")))
    row["incomplete"] = head.get("incomplete") is True
    row["with_history"] = head.get("history_included") is True
    problems = head.get("problems")
    row["missing"] = sum(
        1
        for problem in (problems if isinstance(problems, list) else [])
        if isinstance(problem, dict) and problem.get("reason") != REASON_DAMAGED_JOURNAL
    )
    if type(version) is int and version > FORMAT_VERSION:
        row["state"] = "newer"
    elif counted:
        held = backups._held(path, opener=opener)
        row["own_notes"] = None if held is None else held.apart


def _without_head(path: Path, row: dict[str, Any], opener: Opener | None = None) -> str:
    """Return the state of a manifest whose head was not found: a later one may differ."""
    try:
        read_manifest(path, opener=opener)
    except BackupError as exc:
        if exc.key == "backup.error.newer_format":
            row["version"] = str(exc.params.get("datacron", ""))
            return "newer"
    except (OSError, *_UNREADABLE):
        pass
    return _broken(row)


def _identity(path: str) -> tuple[str, int, int] | None:
    """Name one content of a file: another copy under the same name is another one."""
    try:
        status = os.stat(openable_path(Path(path)))
    except (OSError, ValueError):
        return None
    return os.path.normcase(path), status.st_size, status.st_mtime_ns


def _instant(row: Mapping[str, Any]) -> float:
    try:
        return datetime.fromisoformat(str(row["created"])).astimezone().timestamp()
    except (ValueError, OverflowError, OSError):
        return 0.0


def _chosen(rows: Sequence[Mapping[str, Any]]) -> str | None:
    """Choose the newest copy that holds the person's own notes, complete or not.

    A copy that could not be put back is not chosen again.

    Between two of the same instant, the one with the previous versions. When none can be
    chosen, the newest locked copy, which its words may open.
    """
    usable = [row for row in rows if row["state"] == "ok" and not row.get("failed")]
    own = [row for row in usable if row["own_notes"] is not False] or usable
    if not own:
        own = [row for row in rows if row["state"] == "locked" and not row.get("failed")]
    if not own:
        return None
    best = max(own, key=lambda row: (_instant(row), bool(row["with_history"])))
    return str(best["path"])


# Where copies are


def _listing(folder: Path) -> list[os.DirEntry[str]]:
    try:
        with os.scandir(openable_path(folder)) as scan:
            return list(scan)
    except (OSError, ValueError):
        return []


def _in_folder(folder: Path, *, online: bool = False) -> list[dict[str, Any]]:
    """Return the copies of one folder, whatever their names.

    ``online`` keeps those that are kept online only.
    """
    rows = (
        _describe(folder / entry.name)
        for entry in _listing(folder)
        if entry.name.casefold().endswith(_ZIP_SUFFIX)
    )
    left_out = {"foreign", "aside"} if online else {"foreign", "aside", "online"}
    return [row for row in rows if row is not None and row["state"] not in left_out]


def _under(root: Path, *, online: bool = False) -> list[dict[str, Any]]:
    """Return the copies in the folders of Datacron at the top of ``root``."""
    rows: list[dict[str, Any]] = []
    for entry in _listing(root):
        if entry.name.casefold().startswith(_COPY_FOLDER_PREFIX):
            rows += _in_folder(root / entry.name, online=online)
    return rows


def _locked_entry(path: Path) -> dict[str, Any] | None:
    """Return the row of ``path`` when it is a locked copy; an online-only one by name."""
    named = is_locked_name(path.name)
    if named is None:
        try:
            status = os.stat(openable_path(path))
        except (OSError, ValueError):
            return None
        # Never opened when it is online only: that would download it.
        if cloud_only(status) or _label(path) is None:
            return None
    row = _describe(path, counted=False)
    return row if row is not None and "sheet" in row else None


def _locked_in(folder: Path, disk: str, *, datacron: bool) -> list[dict[str, Any]]:
    """Return the locked copies of ``folder``, and of its ``Datacron ...`` folders."""
    rows: list[dict[str, Any]] = []
    for entry in _listing(folder):
        name = entry.name.casefold()
        if name.endswith(_ZIP_SUFFIX):
            row = _locked_entry(folder / entry.name)
            if row is not None:
                rows.append({**row, "disk": disk})
        elif datacron and name.startswith(_COPY_FOLDER_PREFIX):
            rows += _locked_in(folder / entry.name, disk, datacron=False)
    return rows


def _locked_places(
    disks: Sequence[DiskInReach], accounts: Sequence[Suggestion], locale: str
) -> list[tuple[Path, str, bool]]:
    """Return where locked copies alone are looked for, with the name of their disk."""
    places = [(folder, "", False) for folder in (downloads_folder(), desktop_folder())]
    places += [(account.path, "", True) for account in accounts]
    places += [
        (disk.root, disk_label(disk.name, disk.letter, removable=True, locale=locale), False)
        for disk in disks
        if disk.removable
    ]
    return places


def _on_disk(disk: DiskInReach, locale: str) -> list[dict[str, Any]]:
    label = disk_label(disk.name, disk.letter, removable=disk.removable, locale=locale)
    return [{**row, "disk": label} for row in _under(disk.root)]


def _typed(text: str) -> tuple[str, list[dict[str, Any]]]:
    """Return what was typed, ``file``, ``folder`` or ``missing``, and its copies."""
    path = _expanded(text)
    if path is None or not path.is_absolute():
        return "missing", []
    if _is_file(path):
        row = _describe(path)
        return ("missing", []) if row is None else ("file", [row])
    try:
        folder = openable_path(path).is_dir()
    except (OSError, ValueError):
        folder = False
    if not folder:
        return "missing", []
    return "folder", _in_folder(path, online=True) + _under(path, online=True)


def _same(first: Path, second: Path) -> bool:
    return is_within(first, second) and is_within(second, first)


def _places() -> list[Path]:
    """Where a restore is proposed, and looked for again."""
    return list(dict.fromkeys((Path.home(), *_allowed_roots())))


def _used(host: Path) -> bool:
    """Whether notes of ``host`` were ever indexed: a restore leaves no index."""
    return _is_file(host / SIDECAR_DIR_NAME / INDEX_DIR_NAME / INDEX_DB_FILENAME)


def _recorded(record: Path) -> dict[str, Any] | None:
    """Return what the last restore gave, ``None`` when it was not kept whole."""
    try:
        result = json.loads(record.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(result, dict) or not isinstance(result.get("folder"), str):
        return None
    parts = (result.get("missing"), result.get("renamed"))
    whole = all(
        isinstance(part, dict)
        and isinstance(part.get("count"), int)
        and isinstance(part.get("names"), list)
        for part in parts
    )
    return result if whole else None


def _record(record: Path, result: Mapping[str, Any]) -> None:
    """Keep what a restore gave; failing to never fails the restore."""
    partial_record = record.with_name(f"{record.name}.partial")
    try:
        record.parent.mkdir(parents=True, exist_ok=True)
        partial_record.write_text(json.dumps(dict(result)), encoding="utf-8")
        partial_record.replace(record)
    except OSError as exc:
        _LOGGER.warning("The result of the restore was not kept: %s", type(exc).__name__)


def _waiting(
    in_use: Sequence[Path], record: Path
) -> tuple[tuple[float, dict[str, str | None], dict[str, Any] | None] | None]:
    """Find the last finished restore that was never used.

    One older than the restore in use is not given: it would bring old notes back.
    """
    found: list[tuple[float, dict[str, str | None]]] = []
    current = 0.0
    last = _recorded(record)
    folders = [
        place / entry.name
        for place in _places()
        for entry in _listing(place)
        if _NEW_FOLDER_NAME.fullmatch(entry.name)
    ]
    if last is not None and Path(last["folder"]) not in folders:
        folders.append(Path(last["folder"]))
    for folder in folders:
        notes, memory = folder / _NOTES_NAME, folder / _MEMORY_NAME
        # The memory is moved into place last: its settings file says all has arrived.
        for host in (memory, notes):
            config = host / SIDECAR_DIR_NAME / VAULT_CONFIG_FILENAME
            try:
                if not (_is_file(config) and notes.is_dir()):
                    continue
                # Changed by the final move; the files keep the dates of the copy.
                stamp = folder.stat().st_mtime
            except OSError:
                continue
            second = str(memory) if host == memory else None
            if any(_same(part, used) for part in (notes, host) for used in in_use):
                current = max(current, stamp)
            elif not (_used(notes) or _used(host)):
                row = {"folder": str(folder), "vault": str(notes), "memory": second}
                found.append((stamp, row))
            break
    later = [item for item in found if item[0] >= current]
    if not later:
        return (None,)
    stamp, row = max(later, key=lambda item: item[0])
    said = last if last is not None and last["folder"] == row["folder"] else None
    return ((stamp, row, said),)


def _dated(stamp: float) -> str:
    return datetime.fromtimestamp(stamp).astimezone().isoformat(timespec="seconds")


def _touches(folder: Path, in_use: Sequence[Path]) -> bool:
    return any(is_within(folder, used) or is_within(used, folder) for used in in_use)


def _confined(in_use: Sequence[Path]) -> bool:
    """Whether no folder the organization allows to write in can receive the notes.

    Each one is inside a folder in use, on no disk of this computer, or in a drive that
    would upload them.
    """
    roots = _allowed_roots()
    return bool(roots) and all(
        any(is_within(root, used) for used in in_use) or _cannot_receive(root) for root in roots
    )


def _proposal(in_use: Sequence[Path]) -> str:
    """Return the first free ``Datacron``, ``Datacron 2``... that can receive the notes."""
    for place in _places():
        for number in range(1, _PROPOSALS):
            folder = place / (_NEW_FOLDER if number == 1 else f"{_NEW_FOLDER} {number}")
            if os.path.lexists(folder) or _touches(folder, in_use):
                continue
            try:
                _checked_folder(str(folder), in_use)
            except _FailedError:
                break  # nothing can be made there
            return str(folder)
    return ""


# What the panel uses now


@dataclass(frozen=True, slots=True)
class _Context:
    locale: str
    settings: Settings
    # The folders of the profile of the panel.
    current: tuple[Path, ...]
    extras: tuple[Path, ...]
    # The profile cannot be read: which folders are in use is not all known.
    damaged: bool = False
    # Where the result of the last restore is kept.
    record: Path = Path(_RECORD_NAME)

    def in_use(self) -> list[Path]:
        """Every folder in use: those of the panel, and those of the computer."""
        return [*self.current, *self.extras, *live_roots()]


def _context(profile_path: Path | None) -> _Context:
    """Read the profile; a damaged one holds the defaults and blocks nothing here."""
    snapshot = read_companion_profile(profile_path)
    vault, settings = api._build_runtime_settings(snapshot.profile)
    current = () if vault is None else (vault, settings.memory_root)
    return _Context(
        api.companion_locale(profile_path),
        settings,
        tuple(folder for folder in current if folder is not None),
        tuple(settings.extra_read_vaults.values()),
        not snapshot.valid,
        Path(snapshot.config_path).with_name(_RECORD_NAME),
    )


def _known_folders() -> list[Path]:
    try:
        profiles = read_profiles()[0]
    except (BackupError, OSError):
        return []
    return sorted({Path(profile.destination) for profile in profiles.values()})


def _in_reach(seconds: float) -> tuple[list[DiskInReach], list[Suggestion], bool]:
    """Return the disks and the OneDrive folders, looked for together for one wait.

    The last value says whether one did not answer yet.
    """
    online = begin_onedrive_look()
    until = time.monotonic() + seconds
    disks, looking = disks_in_reach((), seconds=seconds)
    accounts, silent = online(max(0.0, until - time.monotonic()))
    return disks, accounts, looking or silent


def _look(context: _Context, typed: str) -> dict[str, Any]:
    deadline = time.monotonic() + _LOOK_SECONDS
    # Both resolve every folder in use, and one on a share may never answer.
    subject = (str(Path.home()), *map(str, context.current))

    def proposed() -> tuple[str, bool]:
        in_use = context.in_use()
        folder = _proposal(in_use)
        return folder, not folder and _confined(in_use)

    propose = begin_look(("restore_proposal", *subject), proposed)
    unused = begin_look(
        ("restore_waiting", *subject, str(context.record)),
        lambda: _waiting(context.in_use(), context.record),
    )
    disks, accounts, looking = _in_reach(_LOOK_SECONDS * _DISKS_SHARE)
    listed = {os.path.normcase(str(disk.root)) for disk in disks}
    looks: list[Callable[[float], list[dict[str, Any]] | None]] = [
        begin_look(("restore_disk", str(disk.root)), partial(_on_disk, disk, context.locale))
        for disk in disks
    ]
    looks += [
        begin_look(("restore_folder", str(folder)), partial(_in_folder, folder))
        for folder in _known_folders()
        # The look at its disk reads it already.
        if not (
            folder.name.casefold().startswith(_COPY_FOLDER_PREFIX)
            and os.path.normcase(str(folder.parent)) in listed
        )
    ]
    # Last: a row already found by another look is kept.
    looks += [
        begin_look(
            ("restore_locked", str(folder)), partial(_locked_in, folder, disk, datacron=datacron)
        )
        for folder, disk, datacron in _locked_places(disks, accounts, context.locale)
    ]
    named = begin_look(("restore_typed", typed), partial(_typed, typed)) if typed else None

    def left() -> float:
        return max(0.0, deadline - time.monotonic())

    also: dict[str, Any] | None = None
    rows: dict[str, dict[str, Any]] = {}
    if named is not None:
        answer = named(left())
        if answer is None:
            looking = True
        else:
            also = {"path": typed, "kind": answer[0]}
            rows.update({os.path.normcase(row["path"]): row for row in answer[1]})
    for wait in looks:
        found = wait(left())
        if found is None:
            looking = True
            continue
        for row in found:
            rows.setdefault(os.path.normcase(row["path"]), row)
    unused_found = unused(left())
    last = None if unused_found is None else unused_found[0]
    proposal = propose(left())
    if proposal is None:
        looking = True
    target, confined = proposal or ("", False)
    for row in rows.values():
        row["failed"] = _identity(row["path"]) in _DAMAGED_COPIES
    copies = sorted(rows.values(), key=_instant, reverse=True)
    chosen = _chosen(copies)
    if also is not None and also["kind"] == "missing":
        chosen = None
    elif also is not None and also["kind"] == "folder" and named is not None:
        answer = named(0.0)
        chosen = None if answer is None else _chosen(answer[1])
    elif also is not None:
        named_row = rows.get(os.path.normcase(str(_expanded(typed))))
        if named_row is not None and named_row.get("failed"):
            also["failed"] = True
        usable = (
            named_row is not None
            and named_row["state"] in {"ok", "locked"}
            and "failed" not in also
        )
        chosen = str(named_row["path"]) if named_row is not None and usable else None
    return {
        "blocked": "read_only" if context.settings.read_only else "",
        "copies": copies,
        "chosen": chosen,
        "target": target,
        "confined": confined,
        "looking": looking,
        "also": also,
        "waiting": None if last is None else last[1],
        "waiting_date": None if last is None else _dated(last[0]),
        "waiting_result": None if last is None else last[2],
        "job": current_job(),
    }


# No note yet


def _find_note(roots: Sequence[Path]) -> tuple[bool | None]:
    """Say whether a note file is in ``roots``; stop at the first one."""
    deadline = time.monotonic() + _NOTES_SECONDS
    unread = False
    pending = deque(roots)
    while pending:
        if time.monotonic() > deadline:
            return (None,)
        folder = pending.popleft()
        try:
            with os.scandir(openable_path(folder)) as scan:
                for entry in scan:
                    if entry.name in SKIPPED_FOLDERS or entry.name.startswith("."):
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(folder / entry.name)
                    elif entry.name.casefold().endswith(_NOTE_SUFFIX):
                        return (True,)
        except OSError:
            unread = True
    return (None if unread else False,)


def note_files(vault: Path, memory: Path | None) -> bool | None:
    """Say whether the folders in use hold a note file, ``None`` when it cannot be told."""
    roots = [vault] if memory is None else [vault, memory]
    found = bounded_look(
        ("note_files", *map(str, roots)), partial(_find_note, roots), seconds=_NOTES_SECONDS
    )
    return None if found is None else found[0]


# The job


def _numbers(version: str) -> tuple[int, ...]:
    """Return the numbers of a version, none when it cannot be read."""
    parts = version.split(".")
    return tuple(map(int, parts)) if all(part.isdecimal() for part in parts) else ()


def _later(version: str) -> bool:
    """Whether ``version`` is above the one running; an unreadable one is not."""
    return _numbers(version) > _numbers(__version__)


def _disk_full(failure: BaseException) -> bool:
    cause: BaseException | None = failure
    while cause is not None:
        if isinstance(cause, OSError) and (
            cause.errno == errno.ENOSPC or getattr(cause, "winerror", None) in _WINERROR_FULL
        ):
            return True
        cause = cause.__cause__ or cause.__context__
    return False


def _existing(folder: Path) -> Path:
    return next((path for path in (folder, *folder.parents) if path.exists()), folder)


def _unpacked(archive: Path, opener: Opener | None = None) -> tuple[int, int]:
    """Return the number of files of a copy, and the room they take once written."""
    with backups._zipped(openable_path(archive), opener) as content:
        sizes = [
            info.file_size
            for info in content.infolist()
            if info.filename not in {MANIFEST_NAME, SHORTENED_LIST_NAME}
        ]
    return len(sizes), sum(math.ceil(size / _CLUSTER_BYTES) * _CLUSTER_BYTES for size in sizes)


def _on_the_stick(archive: Path, folder: Path) -> bool:
    """Whether ``folder`` is on the disk of the copy, and that disk can be unplugged."""
    disks, _looking = disks_in_reach((), seconds=_THERE_SECONDS)
    return any(
        disk.removable and is_within(archive, disk.root) and is_within(folder, disk.root)
        for disk in disks
    )


def _beside_notes(folder: Path) -> bool:
    """Whether the folder that would hold ``folder`` already holds notes."""
    parent = _existing(folder.parent)
    # A disk, the home folder and what holds it have notes somewhere without being one.
    if parent == Path(parent.anchor) or is_within(Path.home(), parent):
        return False
    return _find_note([parent])[0] is True


def _off_disk(path: Path) -> bool:
    """Whether ``path`` is a network one, or on a letter that is no volume of a disk."""
    return sys.platform == "win32" and (is_network_path(path) or not on_disk_volume(path))


def _drive_of(folder: Path) -> Path | None:
    """Return the folder of the drive that uploads ``folder``, ``None`` when none is known."""
    root = account_root(folder)
    if root is not None:
        return root
    for index, part in enumerate(folder.parts):
        if part.casefold() in _RESTORE_DRIVE_FOLDERS:
            return Path(*folder.parts[: index + 1])
    return None


def _cannot_receive(root: Path) -> bool:
    """Whether an allowed folder is on no disk of this computer, or in a drive."""
    # The policy resolved it: a link is followed, and a folder not there may keep a prefix.
    folder = strip_extended_length_prefix(root)
    return _off_disk(folder) or _drive_of(folder) is not None


def _refuse_drive(folder: Path, refused: _FailedError) -> None:
    drive = _drive_of(folder)
    if drive is not None:
        refused.params["online"] = str(drive)
        raise refused


def _checked_folder(text: str, in_use: Sequence[Path]) -> Path:
    """Return the new folder, refused when it could touch a folder in use or be uploaded."""
    refused = _FailedError("target", path=text)
    path = _expanded(text)
    if not text or path is None or not path.is_absolute():
        raise refused
    # Before anything is read: a share may never answer, a cloud letter is no disk.
    if _off_disk(path):
        raise refused
    _refuse_drive(path, refused)
    try:
        resolved = check_target(path, in_use)
    except (BackupError, OSError, ValueError) as exc:
        if isinstance(exc, BackupError) and exc.key == "backup.error.outside_allowed_roots":
            refused.params["allowed"] = [
                str(root) for root in _allowed_roots() if not _cannot_receive(root)
            ]
        raise refused from exc
    # A folder in use that is gone leaves its parent empty, or absent.
    if _off_disk(resolved) or _touches(resolved, in_use):
        raise refused
    # A link can lead into such a drive.
    _refuse_drive(resolved, refused)
    return resolved


def _reserve(base: Path, created: list[Path]) -> Path:
    """Create the new folder and ``notes`` in it: from now on, its name is taken."""
    refused = _FailedError("target", path=str(base))
    notes = base / _NOTES_NAME
    try:
        missing = [path for path in (base, *base.parents) if not path.exists()]
        for path in reversed(missing):
            path.mkdir(exist_ok=True)
            created.append(path)
        notes.mkdir()
    except FileExistsError as exc:
        raise refused from exc
    except OSError as exc:
        # No right to write there, or a path too long for this Windows.
        if _disk_full(exc):
            raise
        raise refused from exc
    created.append(notes)
    return notes


def _sweep(base: Path) -> bool:
    """Remove what a failed restore extracted into ``base``; say whether some stays."""
    deadline = time.monotonic() + _CLEAN_SECONDS
    while left := temporary_folders(base):
        if time.monotonic() >= deadline:
            return True
        time.sleep(_POLL_SECONDS)
        for folder in left:
            shutil.rmtree(folder, ignore_errors=True)
    return False


def _give_back(created: list[Path]) -> None:
    """Remove the folders this job made and that stayed empty."""
    for folder in reversed(created):
        with suppress(OSError):
            folder.rmdir()


class _Job(threading.Thread):
    """One restore, in its own thread: closing or reloading the page does not stop it."""

    def __init__(
        self, context: _Context, archive: str, target: str, phrase: Phrase | None = None
    ) -> None:
        super().__init__(daemon=True)
        # The words of a locked copy, until the run ends and no longer.
        self.phrase = phrase
        # The open locked copy, and whether its words were accepted.
        self.opener: Opener | None = None
        self.accepted = False
        self.context = context
        self.archive = archive
        self.target = target
        self.status = "running"
        self.current = "preparing"
        self.done = self.total = self.needed = 0
        self.version = self.created = ""
        self.installer: str | None = None
        self.left = ""
        self.stop = threading.Event()
        self.final = False
        self.outcome: dict[str, Any] = {}

    def check(self) -> None:
        """Before each file of the two passes, and before each piece of a file."""
        if self.stop.is_set():
            raise _StoppedError

    def file(self) -> None:
        """Before each file of the two passes: what the progress counts."""
        self.check()
        self.done = min(self.done + 1, self.total)

    def writing(self) -> None:
        """The copy is checked: the files are written from now on."""
        self.current = "writing"

    def between(self) -> None:
        """Before the move into place, and between two of its tries."""
        if self.stop.is_set():
            raise _StoppedError
        self.current = "finishing"

    def run(self) -> None:
        status = "failed"
        try:
            emergency._keep_awake(True)
            self.outcome = {"result": self._restore()}
            status = "done"
        except _StoppedError:
            status = "stopped"
        except _FailedError as exc:
            self.outcome = {"reason": exc.reason, "params": exc.params}
            self._doubt_the_words()
        except Exception as exc:  # whatever it is, the person is told something true
            detail = strip_prefix_from_error(exc)
            _LOGGER.warning("The restore failed: %s", detail)
            # Told as it is, should naming it fail too.
            self.outcome = {"reason": "other", "params": {"detail": printable(detail)}}
            reason, params = self._reason(exc)
            self.outcome = {"reason": reason, "params": params}
            self._doubt_the_words()
        finally:
            self._mark_damaged()
            self.phrase = None
            emergency._keep_awake(False)
            self.status = status

    def _doubt_the_words(self) -> None:
        """Blame the words, not the copy, when their number is not that of its label.

        Once in 65,536 wrong words pass the short check of the format: the copy then looks
        damaged. Only the words of its sheet may say that it is, and mark it.
        """
        outcome = self.outcome
        if (
            not self.accepted
            or self.phrase is None
            or outcome.get("reason") != "damaged"
            or outcome["params"]["unreadable"]
        ):
            return
        archive = _expanded(self.archive)
        label = None if archive is None else _label(archive)
        if label is None or label.sheet != sheet_number(self.phrase):
            self.outcome = {"reason": "words", "params": {"path": self.archive}}

    def _mark_damaged(self) -> None:
        """Remember a copy whose content cannot be put back."""
        if self.outcome.get("reason") != "damaged" or self.outcome["params"]["unreadable"]:
            return
        archive = _expanded(self.archive)
        identity = None if archive is None else _identity(str(archive))
        if identity is not None:
            _DAMAGED_COPIES.add(identity)

    def _awake(self, archive: Path) -> bool:
        """Ask for the copy, giving a sleeping disk the time to start; a cancel ends it."""
        wait = begin_look(("restore_there", str(archive)), partial(_is_file, archive))
        deadline = time.monotonic() + ASKED_LOOK_SECONDS
        while (answer := wait(_POLL_SECONDS)) is None:
            if self.stop.is_set():
                raise _StoppedError
            if time.monotonic() >= deadline:
                return False
        return answer

    def _restore(self) -> dict[str, Any]:
        archive = _expanded(self.archive)
        if not self.archive or archive is None or not archive.is_absolute():
            raise _FailedError("gone", path=self.archive)
        if not self._awake(archive):
            raise _FailedError("gone", path=self.archive)
        row = self._described(archive)
        if row["state"] != "locked":
            return self._put_back(archive, row)
        phrase = self.phrase
        if phrase is None:
            raise _FailedError("words", path=self.archive)
        # Before the whole copy is read, which can take long.
        self._target_folder(self.context.in_use())
        self.current = "checking"
        with opened(openable_path(archive), phrase) as view:
            self.accepted = True
            view.prove(lambda _done: self.check())
            self.opener = _opener_of(view)
            try:
                return self._put_back(archive, self._described(archive))
            finally:
                self.opener = None

    def _described(self, archive: Path) -> dict[str, Any]:
        """Return the row of the copy, and keep what a refusal of it says."""
        row = _describe(archive, counted=False, opener=self.opener)
        if row is None:
            raise _FailedError("gone", path=self.archive)
        self.version, self.installer = row["version"], row["installer"]
        self.created = row["created"] or ""
        return row

    def _target_folder(self, in_use: Sequence[Path]) -> Path:
        """Return the folder typed, checked; a refusal also says when none is allowed."""
        try:
            return _checked_folder(self.target, in_use)
        except _FailedError as exc:
            if _confined(in_use):
                exc.params["confined"] = True
            raise

    def _put_back(self, archive: Path, row: Mapping[str, Any]) -> dict[str, Any]:
        """Restore one copy that is read from its file, or through its open lock."""
        self._refuse_state(row)
        count, self.needed = _unpacked(archive, self.opener)
        self.total = 2 * count
        in_use = self.context.in_use()
        base = self._target_folder(in_use)
        if _on_the_stick(archive, base) or (self.context.damaged and _beside_notes(base)):
            raise _FailedError("target", path=self.target)
        free = shutil.disk_usage(_existing(base)).free
        if self.needed > free:
            raise _FailedError(
                "room", folder=str(base), needed=self.needed, free=free, filled=False
            )
        if self.stop.is_set():
            raise _StoppedError
        created: list[Path] = []
        taken = False
        try:
            notes = _reserve(base, created)
            taken = True  # from here on, what is extracted in ``base`` is ours
            memory = base / _MEMORY_NAME if row["layout"] == "dual" else None
            self.current = "checking"
            result = import_archive(
                archive,
                notes,
                memory,
                enforce_system_policy(get_settings()),
                live_roots=in_use,
                check=self.check,
                on_file=self.file,
                on_write=self.writing,
                move_seconds=_MOVE_SECONDS,
                between_moves=self.between,
                opener=self.opener,
            )
        except BaseException:
            if taken and _sweep(base):
                self.left = str(base)
            _give_back(created)
            raise
        self.final = True
        done = _done(base, result, _aside(archive))
        held = backups._held(archive, read=True, opener=self.opener)
        done["own_notes"] = None if held is None else held.apart
        done["date"] = self.created
        _record(self.context.record, done)
        return done

    def _refuse_state(self, row: Mapping[str, Any]) -> None:
        """Say why a copy that cannot be put back cannot, before anything is written."""
        state = row["state"]
        if state == "ok":
            return
        if state == "newer":
            raise _FailedError("newer", **self._newer(self.version))
        if row.get("not_ours"):
            raise _FailedError("not_ours", path=self.archive)
        if state == "damaged":
            locked_copy = {"locked": True} if "sheet" in row or self.accepted else {}
            raise _FailedError(
                "damaged",
                path=self.archive,
                file="",
                explorer_opens=row["explorer_opens"],
                unreadable=row["unreadable"],
                **locked_copy,
            )
        if state == "plain":
            target = self.target or _proposal(self.context.in_use())
            raise _FailedError(
                "plain",
                path=self.archive,
                target=target,
                folders=[str(Path(target) / name) for name in row["plain_folders"]],
            )
        raise _FailedError(state, path=self.archive)

    def _newer(self, version: str) -> dict[str, Any]:
        return {
            "path": self.archive,
            "date": self.created,
            "version": version,
            "current": __version__,
            "installer": self.installer,
            "url": _DOWNLOAD_ADDRESS,
        }

    def _reason(self, failure: Exception) -> tuple[str, dict[str, Any]]:
        """Name a failure. The copy is looked for first: a disk that left reads as damage."""
        archive = _expanded(self.archive)
        key = failure.key if isinstance(failure, BackupError) else ""
        params: dict[str, Any]
        if archive is None or not _there(archive) or key == "backup.error.archive_missing":
            reason, params = "gone", {"path": self.archive}
        elif _disk_full(failure):
            reason, params = "room", self._room()
        elif isinstance(failure, LockedCopyError):
            reason, params = self._lock_reason(failure, archive)
        elif key == "backup.error.newer_format" and isinstance(failure, BackupError):
            reason, params = "newer", self._newer(str(failure.params.get("datacron", "")))
        elif key in _MAY_BE_NEWER and _later(self.version):
            reason, params = "newer", self._newer(self.version)
        elif key in _TARGET_REFUSALS:
            reason, params = "target", {"path": self.target}
        elif isinstance(failure, OSError) and self._refused_read(failure, archive):
            reason, params = "damaged", {**self._damage(archive, failure), "unreadable": True}
        elif key in _DAMAGED or isinstance(failure, _ZIP_ERRORS):
            reason, params = "damaged", self._damage(archive, failure)
        else:
            detail = (
                t(failure.key, locale=self.context.locale, **failure.params)
                if isinstance(failure, BackupError)
                else strip_prefix_from_error(failure)
            )
            reason, params = "other", {"detail": printable(detail)}
        if reason == "damaged" and self.accepted:
            params["locked"] = True
        return reason, params

    def _lock_reason(self, failure: LockedCopyError, archive: Path) -> tuple[str, dict[str, Any]]:
        if failure.reason == "damaged":
            return "damaged", {**self._damage(archive, failure), "locked": True}
        if failure.reason == "newer":
            return "newer", self._newer(self.version)
        return failure.reason, {"path": self.archive}

    def _refused_read(self, failure: OSError, archive: Path) -> bool:
        """Whether reading the copy is what failed, and not writing the notes."""
        if not (
            getattr(failure, "winerror", None) in _WINERROR_BAD_READ
            or failure.errno in _ERRNO_BAD_READ
        ):
            return False
        if failure.filename is not None:  # an opening: it names its file
            return os.path.normcase(str(failure.filename)) == os.path.normcase(str(archive))
        # The first pass only reads. Later, only the copy itself can tell.
        return self.current == "checking" or not _readable(archive)

    def _room(self) -> dict[str, Any]:
        base = Path(self.target).expanduser()
        try:
            free = shutil.disk_usage(_existing(base)).free
        except OSError:
            free = 0
        filled = free >= self.needed
        return {
            "folder": str(base),
            "needed": self.needed,
            "free": free,
            "filled": filled,
        }

    def _damage(self, archive: Path, failure: Exception) -> dict[str, Any]:
        params = failure.params if isinstance(failure, BackupError) else {}
        name = ""
        if getattr(failure, "key", "") == "backup.error.content_differs":
            name = str(params.get("path", ""))
        elif found := _FILE_IN_MESSAGE.search(str(params.get("detail", failure))):
            with suppress(ValueError, SyntaxError):
                name = str(ast.literal_eval(found.group(1)))
        row = _describe(archive, counted=False)
        return {
            "path": self.archive,
            "file": printable(name),
            "explorer_opens": row is not None and row["explorer_opens"],
            "unreadable": False,
        }

    def answer(self) -> dict[str, Any]:
        status = self.status
        running = status == "running"
        payload: dict[str, Any] = {
            "kind": "restore",
            "status": status,
            "step": self.current,
            "done": self.done,
            "total": self.total,
            "can_stop": running and not self.final,
            "stopping": running and not self.final and self.stop.is_set(),
            "archive": self.archive,
            "target": self.target,
        }
        if not running:
            payload.update(self.outcome)
            if self.left:
                payload["left"] = self.left
        return payload


def _aside(archive: Path) -> str | None:
    """Return the ZIP of the files an emergency copy could not take, when it is beside it."""
    if _kind(archive.name) != "copy":
        return None
    beside = archive.with_name(PLAIN_NAME)
    return str(beside) if _is_file(beside) else None


def _done(base: Path, result: ImportResult, aside: str | None) -> dict[str, Any]:
    missing = [
        printable(problem.path)
        for problem in result.manifest.problems
        if problem.reason != REASON_DAMAGED_JOURNAL
    ]
    return {
        "folder": str(base),
        "vault": str(result.vault_root),
        "memory": None if result.memory_root is None else str(result.memory_root),
        "files": len(result.manifest.files),
        "missing": {"count": len(missing), "names": missing[:_NAMES_SHOWN]},
        "renamed": {
            "count": len(result.renamed),
            "names": [printable(new) for _old, new in result.renamed[:_NAMES_SHOWN]],
        },
        "too_long": result.over_path_limit,
        "aside": aside,
    }


def _job() -> _Job | None:
    job = emergency._SLOT.restore
    return job if isinstance(job, _Job) else None


def current_job() -> dict[str, Any] | None:
    """Return the restore of this panel, running or ended and not yet closed."""
    job = _job()
    return None if job is None else job.answer()


def _text(payload: Mapping[str, Any], name: str) -> str:
    value = payload.get(name)
    return clean_folder_text(value) if isinstance(value, str) else ""


async def look_for_copies(
    payload: Mapping[str, Any], *, profile_path: Path | None = None
) -> dict[str, Any]:
    """Look for copies on the disks, in the folders of the backups and where typed."""
    context = _context(profile_path)
    return await asyncio.to_thread(_look, context, _text(payload, "also"))


# Opening a locked copy


def _refused_words(path: Path, phrase: Phrase) -> dict[str, Any]:
    """Say why the lock, or what it holds, refuses words of the right form."""
    label = _label(path)
    if label is None or not label.sheet:
        return {"ok": False, "problem": "refused"}
    typed = sheet_number(phrase)
    if typed != label.sheet:
        return {"ok": False, "problem": "sheet", "sheet": label.sheet, "typed": typed}
    return {"ok": False, "problem": "refused"}


_SLOW: Final[Mapping[str, object]] = {"ok": False, "problem": "slow"}


def _unlocked(path: Path, words: list[Phrase], locale: str) -> dict[str, Any]:
    """Open a locked copy and return its row, or the problem; nothing is written.

    ``words`` holds the phrase until the file has answered; emptied, nothing is tried.
    """
    accepted = False
    row: dict[str, Any] | None = None
    problem = ""
    unreadable = False
    try:
        if cloud_only(os.stat(openable_path(path))):
            problem = "online"
        else:
            # The disk answers here first, while the words can still be taken back.
            _label(path)
            try:
                phrase = words.pop()
            except IndexError:
                return dict(_SLOW)
            with opened(openable_path(path), phrase) as view:
                accepted = True
                row = _unlocked_row(path, view, locale)
    except LockedCopyError as exc:
        if exc.reason == "words":
            return _refused_words(path, phrase)
        problem = "" if accepted else exc.reason
    except FileNotFoundError:
        problem = "gone"
    except Exception as exc:  # whatever the content holds, the person is told something
        _LOGGER.warning("A locked copy could not be read: %s", type(exc).__name__)
        if not _is_file(path):
            problem = "gone"
        elif isinstance(exc, OSError):
            problem, unreadable = "damaged", True
        elif not accepted:
            problem = "damaged"
    if unreadable:
        return {"ok": False, "problem": problem, "unreadable": True}
    if problem:
        return {"ok": False, "problem": problem}
    return _judged_content(path, phrase, row)


def _judged_content(path: Path, phrase: Phrase, row: dict[str, Any] | None) -> dict[str, Any]:
    """Answer for what was read through the lock; ``row`` is ``None`` when it could not be."""
    if row is not None and row["state"] in {"ok", "newer"}:
        return {"ok": True, "row": row}
    if row is not None and row["state"] in {"foreign", "plain", "aside"}:
        return {"ok": False, "problem": "not_ours"}
    if row is not None and row["unreadable"]:
        return {"ok": False, "problem": "damaged", "unreadable": True}
    # Damage seen through the lock: wrong words look the same once in 65,536.
    refused = _refused_words(path, phrase)
    return refused if refused["problem"] == "sheet" else {"ok": False, "problem": "damaged"}


def _disk_of(path: Path, locale: str) -> str:
    """Name the disk of a copy as the look does; ``""`` when it is on none."""
    disks, _looking = disks_in_reach((), seconds=_THERE_SECONDS)
    return next(
        (
            disk_label(disk.name, disk.letter, removable=disk.removable, locale=locale)
            for disk in disks
            if is_within(path, disk.root)
        ),
        "",
    )


def _unlocked_row(path: Path, view: LockedView, locale: str) -> dict[str, Any] | None:
    opener = _opener_of(view)
    row = _describe(path, opener=opener)
    if row is None:
        return None
    label = _label(path)
    row["sheet"] = 0 if label is None else label.sheet
    row["failed"] = _identity(row["path"]) in _DAMAGED_COPIES
    row["disk"] = _disk_of(path, locale)
    if row["state"] in {"ok", "newer"}:
        row["files"] = _unpacked(path, opener)[0]
    return row


def _unlock(archive: str, phrase: Phrase, locale: str) -> dict[str, Any]:
    """Open in its own thread: a disk may never answer."""
    path = _expanded(archive)
    if not archive or path is None or not path.is_absolute():
        return {"ok": False, "problem": "gone"}
    answer: list[dict[str, Any]] = []
    words = [phrase]
    key = os.path.normcase(str(path))
    # Not a bounded look: the words must be neither its subject nor its value.
    thread = threading.Thread(
        target=lambda: answer.append(_unlocked(path, words, locale)), daemon=True
    )
    with _UNLOCKS_LOCK:
        running = _UNLOCKS.get(key)
        if running is not None and running.is_alive():
            return dict(_SLOW)
        thread.start()
        _UNLOCKS[key] = thread
    thread.join(_UNLOCK_SECONDS)
    words.clear()
    return answer[0] if answer else dict(_SLOW)


async def unlock_copy(
    payload: Mapping[str, Any], *, profile_path: Path | None = None
) -> dict[str, Any]:
    """Try the words on a locked copy and say what it holds."""
    value = payload.get("words")
    try:
        phrase = read_words(value if isinstance(value, str) else "")
    except WordsError as exc:
        return {"ok": False, **locked.word_fields(exc)}
    locale = api.companion_locale(profile_path)
    return await asyncio.to_thread(_unlock, _text(payload, "archive"), phrase, locale)


def _state_of(path: Path) -> str:
    """Say what a locked copy is, from its two ends; ``""`` for any other file."""
    try:
        if cloud_only(os.stat(openable_path(path))):
            return ""
    except (OSError, ValueError):
        return ""
    return _locked_state(path, _label(path)) or ""


def _refuse_bad_words(context: _Context, archive: str, words: str) -> Phrase | None:
    """Return the words typed; refuse a locked copy that has none that can be tried."""
    try:
        return read_words(words)
    except WordsError as exc:
        path = _expanded(archive)
        if not archive or path is None or not path.is_absolute():
            return None
        state = bounded_look(
            ("restore_locked_state", str(path)), partial(_state_of, path), seconds=_THERE_SECONDS
        )
        if state != "locked":
            return None
        raise CompanionRefusalError(
            t("companion.errors.locked_words", locale=context.locale),
            code="words",
            http_status=HTTPStatus.BAD_REQUEST,
            extra=locked.word_fields(exc),
        ) from None


def _start(context: _Context, archive: str, target: str, words: str) -> dict[str, Any]:
    phrase = _refuse_bad_words(context, archive, words)
    with emergency._SLOT.lock:
        running = emergency.busy()
        if running == "locked":
            raise CompanionRefusalError(
                t("companion.errors.locked_running", locale=context.locale),
                code="locked_running",
                http_status=HTTPStatus.CONFLICT,
            )
        if running:
            raise CompanionRefusalError(
                t("companion.errors.restore_job_running", locale=context.locale),
                code="job_running",
                http_status=HTTPStatus.CONFLICT,
            )
        job = _Job(context, archive, target, phrase)
        job.start()
        emergency._SLOT.restore = job
    return job.answer()


async def start_restore(
    payload: Mapping[str, Any], *, profile_path: Path | None = None
) -> dict[str, Any]:
    """Start the restore; the copy and the folder are judged by the job."""
    context = _context(profile_path)
    if context.settings.read_only:
        raise ReadOnlyModeError(t("companion.errors.read_only_policy", locale=context.locale))
    words = payload.get("words")
    return await asyncio.to_thread(
        _start,
        context,
        _text(payload, "archive"),
        _text(payload, "target"),
        words if isinstance(words, str) else "",
    )


async def get_restore_progress(
    _query: Mapping[str, Any] | None = None, *, profile_path: Path | None = None
) -> dict[str, Any]:
    """Say where the restore is."""
    return current_job() or {"status": "none"}


async def cancel_restore(
    _payload: Mapping[str, Any] | None = None, *, profile_path: Path | None = None
) -> dict[str, Any]:
    """Ask a running restore to stop. No question is asked."""
    job = _job()
    if job is not None and job.status == "running" and not job.final:
        job.stop.set()
    return await get_restore_progress()


async def close_restore(
    _payload: Mapping[str, Any] | None = None, *, profile_path: Path | None = None
) -> dict[str, Any]:
    """Forget an ended restore; a running one stays."""
    with emergency._SLOT.lock:
        job = _job()
        if job is not None and job.status != "running":
            emergency._SLOT.restore = None
    return await get_restore_progress()
