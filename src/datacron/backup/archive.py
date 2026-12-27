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
"""The archive format: a consistent copy of a live vault, written and verified as a ZIP.

A backup is taken while clients keep writing. Everything is listed and copied without a
lock, again and again until nothing moves; the writer locks are then held only long
enough to catch up on the managed folders, the journal, the recovery state and the files
those name. What vanishes without a trace of why keeps the copy already taken. An
archive is published only after it was reopened and proven restorable by the very checks
``import`` applies.
"""

from __future__ import annotations

import hashlib
import json
import lzma
import os
import re
import shutil
import stat
import tempfile
import time
import unicodedata
import zipfile
import zlib
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager, suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path, PurePosixPath
from typing import IO, Final
from uuid import uuid4

import yaml

from datacron import __version__
from datacron.backup import BackupError, Notice, printable
from datacron.backup.device import (
    FLUSH_EVERY_BYTES,
    device_digest,
    flush_file,
)
from datacron.backup.layout import (
    DOCS_ROLE,
    LAYOUT_DUAL,
    LAYOUT_SINGLE,
    MEMORY_ROLE,
    REASON_CHANGING,
    REASON_DAMAGED_HISTORY,
    REASON_DAMAGED_JOURNAL,
    REASON_EMPTIED_MEMORY,
    REASON_EMPTY_FOLDER,
    REASON_LEFT_BY_MIGRATION,
    REASON_LINK,
    REASON_MISSING_FOLDER,
    REASON_PENDING_OUTSIDE,
    REASON_UNREADABLE,
    REASON_UNSAFE_NAME,
    REASONS,
    Listed,
    TakenFile,
    VaultSources,
    count_documents_left_out,
    is_listed_under_locks,
    iter_history,
    iter_locked_files,
    iter_taken_files,
    still_listed,
)
from datacron.backup.leftovers import (
    new_temporary_folder,
    remove_leftovers,
    remove_temporary_folder,
    remove_temporary_folders,
    temporary_folder,
)
from datacron.backup.locked import LockedView, is_locked_name, read_label
from datacron.backup.rotation import INCOMPLETE_KEPT
from datacron.core.config import (
    DEFAULT_HISTORY_RETENTION_DAYS,
    DEFAULT_VAULT_LOCK_TIMEOUT_SECONDS,
    HISTORY_DIR_NAME,
    MEMORY_ROOT_SUBFOLDERS,
    OPLOG_DIR_NAME,
    SIDECAR_DIR_NAME,
    VAULT_CONFIG_FILENAME,
    load_vault_config,
)
from datacron.core.durability import (
    durable_flush_directory,
    is_os_metadata_file,
    read_bytes_with_windows_retry,
    replace_with_windows_retry,
)
from datacron.core.error_text import describe_config_error
from datacron.core.operation_log import OperationJournal, OperationLogError
from datacron.core.paths import (
    extended_length_path,
    is_link_stat,
    openable_path,
    read_ulid_mappings,
    strip_extended_length_prefix,
    strip_prefix_from_error,
)
from datacron.core.vault import MIGRATED_ULID_SIDECAR_FILENAME, ULID_SIDECAR_FILENAME
from datacron.core.vault_writer import VaultLockBusyError, hold_sidecar_lock
from datacron.i18n import t
from datacron.migration import TOMBSTONE_PREFIX, holds_notes

__all__ = [
    "FORMAT_NAME",
    "FORMAT_VERSION",
    "MANIFEST_NAME",
    "MAX_ENTRY_NAME_BYTES",
    "MAX_MANIFEST_BYTES",
    "SHORTENED_LIST_NAME",
    "ArchiveEntry",
    "Manifest",
    "Opener",
    "Problem",
    "Snapshot",
    "Watch",
    "archive_readable",
    "cloud_only",
    "extract_archive",
    "git_repositories",
    "holds_git",
    "publish_file",
    "publish_partial",
    "read_bounded",
    "read_manifest",
    "refuse_unknown_methods",
    "refused_for_length_alone",
    "remove_partial_copies",
    "repositories_in",
    "shortened_list",
    "shortened_names",
    "snapshot_vault",
    "validate_entry_path",
    "verify_archive",
    "write_archive",
]

FORMAT_NAME: Final[str] = "datacron-backup"
# The highest format read. An archive is written in format 2 only when it holds a
# shortened name; otherwise in format 1, which earlier releases read.
FORMAT_VERSION: Final[int] = 2
_PLAIN_FORMAT_VERSION: Final[int] = 1
_SHORTENED_FORMAT_VERSION: Final[int] = 2
MANIFEST_NAME: Final[str] = "manifest.json"
# The longest entry name, in UTF-8 bytes, that the Windows shell shows: past it, a
# double click on the archive says that the folder is not valid.
MAX_ENTRY_NAME_BYTES: Final[int] = 259
# At the root of an archive that holds shortened names, for a person to read.
SHORTENED_LIST_NAME: Final[str] = "NOMS-RACCOURCIS_SHORTENED-NAMES.txt"
_SHORTENED_LIST_LOCALES: Final[tuple[str, ...]] = ("fr", "en")
_SHORT_DIGEST_CHARS: Final[int] = 8
_MAX_KEPT_SUFFIX_BYTES: Final[int] = 16
_PARTIAL_SUFFIX: Final[str] = ".partial"
# The only two methods Datacron writes. zipfile expands a block of any other one
# whole, whatever size was asked for.
_READABLE_METHODS: Final[frozenset[int]] = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})
# A manifest folder that is the root of its vault.
_ROOT_FOLDER: Final[str] = "."
# The day of an ISO 8601 timestamp.
_DATE_CHARS: Final[int] = 10

# Ceilings an archive must stay within, applied when it is written and when it is read.
MAX_ENTRIES: Final[int] = 1_000_000
MAX_TOTAL_BYTES: Final[int] = 64 * 1024**3
MAX_MANIFEST_BYTES: Final[int] = 256 * 1024**2
MAX_COMPRESSION_RATIO: Final[int] = 200
# Files below this size cannot do harm however well they compress.
RATIO_CHECK_MIN_BYTES: Final[int] = 1024**2
_MAX_NAME_PART_BYTES: Final[int] = 255
_CHUNK_BYTES: Final[int] = 1024 * 1024
# Above this size a file is streamed instead of being held in memory at once.
_STREAM_ABOVE_BYTES: Final[int] = 8 * 1024**2
_RATIO_PROBE_MIN_BYTES: Final[int] = 1024
_STABLE_READ_ATTEMPTS: Final[int] = 5
_STABLE_READ_PAUSE_SECONDS: Final[float] = 0.05
# Modification times are kept inside what a ZIP date can hold: 1980 to 2107.
_MIN_MTIME_NS: Final[int] = 315_619_200 * 10**9
_MAX_MTIME_NS: Final[int] = 4_354_732_800 * 10**9
# How long the writer locks may be held. A writer gives up after its own five seconds.
LOCKED_BUDGET_SECONDS: Final[float] = 2.0
LOCKED_ATTEMPTS: Final[int] = 3
# The last attempt may hold longer, still under what a writer waits.
LOCKED_LAST_FACTOR: Final[float] = 1.5
# Longer than the pause of a waiting writer between two tries, so that it gets in.
LOCKED_PAUSE_SECONDS: Final[float] = 0.25
# For a copy that someone waits for: how long one try for the writer locks lasts.
_LOCK_TRY_SECONDS: Final[float] = 0.5
# Listings made without the locks before what still moves is said to keep changing.
UNLOCKED_PASSES: Final[int] = 4
# Journal records this much older than the snapshot name nothing left to copy again.
JOURNAL_MARGIN: Final[timedelta] = timedelta(hours=1)
_ZIP_ENCRYPTED_FLAG: Final[int] = 0x1
# One journal record; the journal itself may grow as large as the vault needs.
MAX_JOURNAL_LINE_BYTES: Final[int] = 16 * 1024**2
# A cloud placeholder: opening it would download the whole archive.
_CLOUD_ONLY_ATTRIBUTES: Final[int] = 0x1000 | 0x40000 | 0x400000
# macOS: the name is here, the content is only online. Windows has attributes instead.
_SF_DATALESS: Final[int] = 0x40000000
_MAX_LISTED: Final[int] = 10
# Fed to the compression probe at a time, so that it can stop early.
_PROBE_SLICE_BYTES: Final[int] = 64 * 1024

# What makes a folder a git repository, and what git refuses to open one without.
_GIT_DIR: Final[str] = ".git"
_GIT_HEAD: Final[str] = "HEAD"
_GIT_CONFIG: Final[str] = "config"
_GIT_REQUIRED_FOLDERS: Final[tuple[str, ...]] = ("refs", "objects")
# The files that say history is kept elsewhere, and how much of one is read.
_GIT_POINTER: Final[str] = "gitdir:"
_GIT_ALTERNATES: Final[tuple[str, ...]] = ("objects", "info", "alternates")
_GIT_POINTER_MAX_BYTES: Final[int] = 64 * 1024

_WINDOWS_FORBIDDEN_CHARS: Final[frozenset[str]] = frozenset('<>:"\\|?*')
_WINDOWS_RESERVED_NAMES: Final[frozenset[str]] = frozenset(
    {"con", "prn", "aux", "nul", "conin$", "conout$"}
    | {f"{prefix}{digit}" for prefix in ("com", "lpt") for digit in "0123456789\u00b9\u00b2\u00b3"}
)

_OPLOG_PREFIX: Final[str] = f"{SIDECAR_DIR_NAME}/{OPLOG_DIR_NAME}/"
_JOURNAL_PATH: Final[str] = f"{_OPLOG_PREFIX}operations.jsonl"
_HISTORY_PREFIX: Final[str] = f"{SIDECAR_DIR_NAME}/{HISTORY_DIR_NAME}/"
_CONFIG_PATH: Final[str] = f"{SIDECAR_DIR_NAME}/{VAULT_CONFIG_FILENAME}"
_ULID_PATHS: Final[tuple[str, ...]] = (
    f"{SIDECAR_DIR_NAME}/{ULID_SIDECAR_FILENAME}",
    f"{SIDECAR_DIR_NAME}/{MIGRATED_ULID_SIDECAR_FILENAME}",
)
# Never skipped: without one of these an archive cannot be restored faithfully.
_ESSENTIAL_PATHS: Final[tuple[str, ...]] = (_CONFIG_PATH, _JOURNAL_PATH, *_ULID_PATHS)
_PENDING_PREFIXES: Final[tuple[str, ...]] = (
    f"{_OPLOG_PREFIX}pending/",
    f"{_OPLOG_PREFIX}batches/pending/",
    f"{_OPLOG_PREFIX}batches/stage/",
)
# The receipts of operations and batches not finished yet, and what they name notes by.
_RECEIPT_PREFIXES: Final[tuple[str, ...]] = _PENDING_PREFIXES[:2]
_RECEIPT_PATH_KEYS: Final[frozenset[str]] = frozenset(
    {"rel_path", "source_rel_path", "target_rel_path"}
)
_SHA256: Final[re.Pattern[str]] = re.compile(r"[0-9a-f]{64}")
# Read only while the writer locks are held: an open handle on a pending or staged
# file makes the writer's own replace fail, and these are the state being committed.
_LOCKED_ONLY: Final[tuple[str, ...]] = (
    *_PENDING_PREFIXES,
    _JOURNAL_PATH,
    *_ULID_PATHS,
    _CONFIG_PATH,
)

PhaseHook = Callable[[str], None]


def _nothing_packed(_done: int, _total: int) -> None:
    """Follow nothing."""


def _nothing(_value: int) -> None:
    """Nobody follows the progress."""


@dataclass(slots=True)
class Watch:
    """A copy that someone waits for: told the progress, able to stop it.

    Given, it also changes two rules. The writer locks are tried in short holds for
    ``lock_wait_seconds`` in all, after which the last pass is made without them; and the
    file written at the target is read back from the disk and flushed.
    """

    # Raises to stop. Never called while the writer locks are held.
    check: Callable[[], None]
    # The exact size of the archive, before its first byte goes to the target.
    on_send: Callable[[int], None] = _nothing
    on_sent: Callable[[int], None] = _nothing
    on_read: Callable[[int], None] = _nothing
    # The bytes of the files written into the archive so far, and their sum. Never
    # called while the writer locks are held.
    on_pack: Callable[[int, int], None] = _nothing_packed
    # The number of files gathered so far.
    on_file: Callable[[int], None] = _nothing
    lock_wait_seconds: float = 10.0
    # Set on the way: the last pass was made without the writer locks.
    unlocked: bool = False
    # Set on the way: what was compared had been read from the disk itself.
    from_disk: bool = False


@dataclass(frozen=True, slots=True)
class ArchiveEntry:
    """One file of an archive, as the manifest describes it."""

    role: str
    path: str
    size: int
    sha256: str
    mtime_ns: int
    # The shorter name of the member inside the archive; empty when it is ``name``.
    stored: str = ""

    @property
    def name(self) -> str:
        return f"{self.role}/{self.path}"

    @property
    def member(self) -> str:
        return self.stored or self.name


@dataclass(frozen=True, slots=True)
class Problem:
    """One file or folder an archive could not hold, and why."""

    role: str
    path: str
    reason: str


@dataclass(frozen=True, slots=True)
class Emptied:
    """A folder that gave files to the last complete archive and is now empty."""

    role: str
    path: str
    files: int
    # When the last complete archive that held those files was made.
    since: str

    @property
    def label(self) -> str:
        return f"{self.role}/{self.path}"

    @property
    def notice(self) -> Notice:
        return Notice(
            "backup.notice.folder_emptied",
            {"path": self.label, "date": self.since[:_DATE_CHARS], "files": self.files},
        )


@dataclass(frozen=True, slots=True)
class Manifest:
    """The description every archive carries, readable without Datacron."""

    format_version: int
    datacron_version: str
    created: str
    set_id: str
    layout: str
    history_included: bool
    pending_operation: bool
    journal_torn_tail: bool
    missing_history: int
    write_folders: tuple[tuple[str, str], ...]
    runbook_vault: tuple[str, str] | None
    files: tuple[ArchiveEntry, ...]
    problems: tuple[Problem, ...] = ()
    emptied: tuple[Emptied, ...] = ()

    @property
    def incomplete(self) -> bool:
        return bool(self.problems)

    def to_bytes(self) -> bytes:
        payload = {
            "format": FORMAT_NAME,
            "format_version": self.format_version,
            "datacron_version": self.datacron_version,
            "created": self.created,
            "set_id": self.set_id,
            "layout": self.layout,
            "history_included": self.history_included,
            "pending_operation": self.pending_operation,
            "journal_torn_tail": self.journal_torn_tail,
            "missing_history": self.missing_history,
            "incomplete": self.incomplete,
            "problems": [
                {"role": item.role, "path": item.path, "reason": item.reason}
                for item in self.problems
            ],
            "emptied": [
                {"role": i.role, "path": i.path, "files": i.files, "since": i.since}
                for i in self.emptied
            ],
            "write_folders": [{"role": role, "path": path} for role, path in self.write_folders],
            "runbook_vault": None
            if self.runbook_vault is None
            else {"role": self.runbook_vault[0], "path": self.runbook_vault[1]},
            "files": [
                {
                    "role": entry.role,
                    "path": entry.path,
                    **({"stored": entry.stored} if entry.stored else {}),
                    "size": entry.size,
                    "sha256": entry.sha256,
                    "mtime_ns": entry.mtime_ns,
                }
                for entry in self.files
            ],
        }
        return (json.dumps(payload, indent=1) + "\n").encode("ascii")


@dataclass(slots=True)
class _Staged:
    entry: ArchiveEntry
    offset: int
    source: Path
    source_size: int
    source_mtime_ns: int


@dataclass(slots=True)
class Snapshot:
    """A consistent copy of a vault, held in a local staging folder."""

    sources: VaultSources
    created: datetime
    set_id: str
    spool: Path
    # The real clock, as journal records use it; ``created`` may be given.
    began: datetime = field(default_factory=lambda: datetime.now(UTC))
    # What still moved at the last listing made without the locks.
    unsettled: dict[tuple[str, str], str] = field(default_factory=dict)
    # Copies kept although their file was no longer found.
    kept: dict[tuple[str, str], _Staged] = field(default_factory=dict)
    # Where the temporary copy ended when a file was first found gone.
    gone_at: dict[tuple[str, str], int] = field(default_factory=dict)
    # The vault roots that vanished or emptied during the run.
    lost: dict[tuple[str, str], str] = field(default_factory=dict)
    files: dict[tuple[str, str], _Staged] = field(default_factory=dict)
    problems: dict[tuple[str, str], str] = field(default_factory=dict)
    held_folders: tuple[Path, ...] = ()
    held_mounts: tuple[Path, ...] = ()
    held_files: dict[str, int] = field(default_factory=dict)
    held_since: dict[str, str] = field(default_factory=dict)
    # Dates of the archives that last held a folder now found empty or missing.
    lacking: set[str] = field(default_factory=set)
    emptied: list[Emptied] = field(default_factory=list)
    emptied_folders: list[Path] = field(default_factory=list)
    pending_operation: bool = False
    notices: list[Notice] = field(default_factory=list)
    documents_left_out: int = 0
    # False when the count could not be made: the zero above then says nothing.
    documents_counted: bool = True
    locked_seconds: float = 0.0
    # One handle for every read: opening a file is what costs under an antivirus.
    reader: IO[bytes] | None = None

    def chunks(self, item: _Staged) -> Iterator[bytes]:
        """Yield the staged bytes of one file."""
        if self.reader is None:
            # Unbuffered: the spool is read between two copies, which rewrite its end.
            self.reader = self.spool.open("rb", buffering=0)
        offset, left = item.offset, item.entry.size
        while left:
            self.reader.seek(offset)
            chunk = self.reader.read(min(left, _CHUNK_BYTES))
            if not chunk:
                return
            offset += len(chunk)
            left -= len(chunk)
            yield chunk

    def close(self) -> None:
        if self.reader is not None:
            self.reader.close()
            self.reader = None

    def read(self, item: _Staged) -> bytes:
        return b"".join(self.chunks(item))

    def listed_problems(self) -> tuple[Problem, ...]:
        return tuple(
            Problem(role, path, reason) for (role, path), reason in sorted(self.problems.items())
        )


def _is_foreign_part(part: str) -> bool:
    """Whether Windows cannot hold this file or folder name, its length apart."""
    stem = part.split(".", 1)[0].rstrip(" ").casefold()
    return (
        not part
        or part in {".", ".."}
        or part.endswith((".", " "))
        or stem in _WINDOWS_RESERVED_NAMES
        or any(char in _WINDOWS_FORBIDDEN_CHARS for char in part)
        or any(unicodedata.category(char) in {"Cc", "Cs"} for char in part)
    )


def _is_over_long_part(part: str) -> bool:
    return len(part.encode("utf-8", "surrogatepass")) > _MAX_NAME_PART_BYTES


def refused_for_length_alone(path: str) -> bool:
    """Whether a shorter name would be enough for ``validate_entry_path`` to accept it."""
    parts = path.split("/")
    return any(map(_is_over_long_part, parts)) and not any(map(_is_foreign_part, parts))


def validate_entry_path(path: str) -> None:
    """Refuse a relative path that could escape a target or not exist on every system."""
    for part in path.split("/"):
        if _is_foreign_part(part) or _is_over_long_part(part):
            raise BackupError("backup.error.unsafe_name", path=ascii(path)[1:-1])


def _validate_inventory(entries: tuple[ArchiveEntry, ...]) -> None:
    """Refuse a name that is unsafe or listed twice, and a file that is also a folder.

    Names that differ only by case or Unicode form are legitimate: an import onto a
    filesystem that cannot hold both gives the second a suffix.
    """
    files: set[tuple[str, str]] = set()
    folders: set[tuple[str, str]] = set()
    members: set[str] = set()
    for entry in entries:
        if entry.role not in {MEMORY_ROLE, DOCS_ROLE}:
            raise BackupError("backup.error.invalid_manifest", detail=ascii(entry.role))
        validate_entry_path(entry.path)
        parts = entry.path.split("/")
        if entry.role == DOCS_ROLE and parts[0].casefold() == SIDECAR_DIR_NAME:
            raise BackupError("backup.error.unsafe_name", path=entry.name)
        folders.update((entry.role, "/".join(parts[:depth])) for depth in range(1, len(parts)))
        if (entry.role, entry.path) in files:
            raise BackupError("backup.error.name_collision", path=entry.name)
        files.add((entry.role, entry.path))
        if entry.member in members:
            raise BackupError("backup.error.invalid_manifest", detail="stored")
        members.add(entry.member)
    clashes = files & folders
    if clashes:
        raise BackupError("backup.error.name_collision", path=min(clashes)[1])


def git_repositories(entries: tuple[ArchiveEntry, ...]) -> tuple[tuple[str, str], ...]:
    """Return ``(role, folder)`` of every git repository among these entries."""
    return repositories_in((entry.role, entry.path) for entry in entries)


def repositories_in(names: Iterable[tuple[str, str]]) -> tuple[tuple[str, str], ...]:
    """Return ``(role, folder)`` of every git repository: a ``HEAD`` beside a ``config``."""
    names = set(names)
    found: set[tuple[str, str]] = set()
    for role, path in names:
        file = PurePosixPath(path)
        if file.name == _GIT_HEAD and (role, file.with_name(_GIT_CONFIG).as_posix()) in names:
            found.add((role, file.parent.as_posix()))
    return tuple(sorted(found))


def holds_git(names: Iterable[tuple[str, str]]) -> bool:
    """Return whether git data is among these ``(role, path)`` names, even in part.

    Wider than :func:`repositories_in`, which needs ``HEAD`` and ``config``.
    """
    names = tuple(names)
    below = any(_GIT_DIR in path.casefold().split("/") for _role, path in names)
    return below or bool(repositories_in(names))


def _file_chunks(path: Path, size: int) -> Iterator[bytes]:
    if size <= _STREAM_ABOVE_BYTES:
        yield read_bytes_with_windows_retry(path)
        return
    with path.open("rb") as stream:
        while chunk := stream.read(_CHUNK_BYTES):
            yield chunk


def _no_check() -> None:
    """Nobody is waiting: read on."""


@contextmanager
def _writing_spool() -> Iterator[None]:
    """Tell a failure of the temporary copy from one of the file being read."""
    try:
        yield
    except OSError as exc:
        detail = strip_prefix_from_error(exc)
        raise BackupError("backup.error.io", detail=detail) from exc


def _stable_read(
    path: Path, sink: IO[bytes], check: Callable[[], None] = _no_check
) -> tuple[int, str, os.stat_result] | None:
    """Append to ``sink`` the bytes of a file that did not change while read.

    Return their size, hash and the status of the file, or ``None`` if it vanished.
    Raises :class:`BlockingIOError` when it keeps changing.
    """
    with _writing_spool():
        start = sink.seek(0, os.SEEK_END)
    source = openable_path(path)
    for _attempt in range(_STABLE_READ_ATTEMPTS):
        with _writing_spool():
            sink.seek(start)
            sink.truncate()
        digest = hashlib.sha256()
        size = 0
        try:
            before = os.stat(source)
            for chunk in _file_chunks(source, before.st_size):
                check()
                with _writing_spool():
                    sink.write(chunk)
                digest.update(chunk)
                size += len(chunk)
            after = os.stat(source)
        except FileNotFoundError:
            return None
        unchanged = (before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns)
        if unchanged and size == after.st_size:
            return size, digest.hexdigest(), after
        time.sleep(_STABLE_READ_PAUSE_SECONDS)
    with _writing_spool():
        sink.seek(start)
        sink.truncate()
    raise BlockingIOError(str(path))


def _is_essential(role: str, relative: str) -> bool:
    """Return whether ``relative`` is, or contains, a file no archive may lack."""
    return role == MEMORY_ROLE and any(
        path == relative or path.startswith(f"{relative}/") for path in _ESSENTIAL_PATHS
    )


class _Stager:
    """Append source files to one spool file, kept beside no name of the vault."""

    def __init__(self, sink: IO[bytes], snapshot: Snapshot, watch: Watch | None) -> None:
        self._sink = sink
        self._snapshot = snapshot
        # Called between chunks, so that one large file cannot keep the writer locks.
        self.check: Callable[[], None] = _no_check if watch is None else watch.check
        # What stops the whole run, outside the writer locks.
        self.base_check = self.check
        self.on_file: Callable[[int], None] = _nothing if watch is None else watch.on_file

    def report(self, role: str, relative: str, reason: str) -> None:
        """Label one entry left aside; refuse when the archive cannot do without it."""
        if _is_essential(role, relative):
            raise BackupError("backup.error.essential_unreadable", path=relative, reason=reason)
        self.drop((role, relative))
        self._snapshot.problems[(role, relative)] = reason

    def position(self) -> int:
        """Return where the next copy will be staged."""
        with _writing_spool():
            return self._sink.seek(0, os.SEEK_END)

    def drop(self, key: tuple[str, str]) -> None:
        self._snapshot.files.pop(key, None)

    def copy(self, role: str, relative: str, source: Path, listed: Listed | None = None) -> bool:
        """Take one file, or label why it could not be taken; return whether it was taken.

        With ``listed``, no writer can be replacing the file: one that cannot be
        found while its folder still lists it is labelled, not taken for deleted.
        Raises :class:`BlockingIOError` when it keeps changing.
        """
        key = (role, relative)
        try:
            validate_entry_path(relative)
        except BackupError:
            self.report(role, relative, REASON_UNSAFE_NAME)
            return False
        with _writing_spool():
            offset = self._sink.seek(0, os.SEEK_END)
        try:
            read = _stable_read(source, self._sink, self.check)
        except BlockingIOError:
            self.drop(key)
            raise
        except OSError:
            self.report(role, relative, REASON_UNREADABLE)
            return False
        self._snapshot.problems.pop(key, None)
        if read is None:
            # A copy taken earlier stays: the next listing decides what became of it.
            if listed is not None and still_listed(source, listed):
                self.report(role, relative, REASON_UNREADABLE)
            return False
        size, digest, source_stat = read
        with _writing_spool():
            self._sink.flush()
        mtime_ns = min(max(source_stat.st_mtime_ns, _MIN_MTIME_NS), _MAX_MTIME_NS)
        entry = ArchiveEntry(role, relative, size, digest, mtime_ns)
        self._snapshot.files[key] = _Staged(
            entry, offset, source, source_stat.st_size, source_stat.st_mtime_ns
        )
        self.on_file(len(self._snapshot.files))
        return True

    def copy_blob(self, relative: str, source: Path, listed: Listed | None = None) -> None:
        try:
            self.copy(MEMORY_ROLE, relative, source, listed)
        except BlockingIOError:
            self.report(MEMORY_ROLE, relative, REASON_CHANGING)
            return
        held = self._snapshot.files.get((MEMORY_ROLE, relative))
        if held is not None and held.entry.sha256 != source.name:
            # A damaged blob is left out, so that the rest stays restorable.
            self.report(MEMORY_ROLE, relative, REASON_DAMAGED_HISTORY)
            notice = Notice("backup.notice.corrupt_history", {"name": source.name})
            if notice not in self._snapshot.notices:
                self._snapshot.notices.append(notice)


@contextmanager
def _writer_locks(sources: VaultSources, timeout_seconds: float) -> Iterator[None]:
    """Hold the writer's mutation then oplog locks, in the order the writer takes them."""
    sidecar, anchor = sources.sidecar, sources.memory_base
    # The lock files may lie over the path limit of Windows under a deep vault. A lock
    # is named by 64 characters; a short path stays plain, and so do its errors.
    longest = sidecar / "locks" / f"{'0' * 64}.lock"
    if openable_path(longest) != longest:
        sidecar, anchor = extended_length_path(sidecar), extended_length_path(anchor)
    try:
        with (
            hold_sidecar_lock(
                sidecar,
                anchor=anchor,
                key="mutation",
                timeout_seconds=timeout_seconds,
            ),
            hold_sidecar_lock(
                sidecar,
                anchor=anchor,
                key="oplog",
                timeout_seconds=timeout_seconds,
            ),
        ):
            yield
    except VaultLockBusyError as exc:
        raise BackupError("backup.error.lock_busy", path=str(sources.memory_base)) from exc
    except OSError as exc:
        strip_prefix_from_error(exc)
        raise


class _OverBudgetError(Exception):
    """The locked pass took too long: release the writer and start it again."""


class _MovedByHandError(Exception):
    """A managed file moved by hand: find it again without holding the writer."""


def _strings_under(value: object, key: str) -> Iterator[tuple[str, str]]:
    """Yield every ``(key, string)`` of a parsed receipt, however deep."""
    if isinstance(value, dict):
        for name, item in value.items():
            yield from _strings_under(item, name)
    elif isinstance(value, list):
        for item in value:
            yield from _strings_under(item, key)
    elif isinstance(value, str):
        yield key, value


def _pending_needs(snapshot: Snapshot) -> tuple[set[str], set[str]]:
    """Return the history blobs and the note paths the pending receipts name.

    Recovery needs those blobs, so even an archive without history keeps them. Every
    hash a receipt holds counts, whichever field carries it: batches and single
    operations alike.
    """
    blobs: set[str] = set()
    paths: set[str] = set()
    for key, item in snapshot.files.items():
        if not key[1].startswith(_RECEIPT_PREFIXES):
            continue
        try:
            payload = json.loads(snapshot.read(item).decode("utf-8"))
            found = list(_strings_under(payload, ""))
        except (ValueError, RecursionError):
            continue  # recovery refuses such a receipt, whatever it names
        blobs.update(value for _name, value in found if _SHA256.fullmatch(value))
        paths.update(value for name, value in found if name in _RECEIPT_PATH_KEYS)
    return blobs, paths


def _covered(sources: VaultSources) -> list[Path]:
    """Return the folders whose files the archive takes."""
    covered = [*sources.tracked, sources.sidecar]
    if sources.takes_everything:
        covered.extend((sources.vault_root, sources.memory_base))
    return covered


def _place(sources: VaultSources, relative: str) -> tuple[str, Path]:
    """Return the role and root of a path as receipts and the journal name it."""
    reserved = {os.path.normcase(name) for name in (*MEMORY_ROOT_SUBFOLDERS, SIDECAR_DIR_NAME)}
    if os.path.normcase(relative.split("/", 1)[0]) in reserved:
        return MEMORY_ROLE, sources.memory_base
    return DOCS_ROLE, sources.vault_root


def _check_pending_reach(sources: VaultSources, snapshot: Snapshot) -> None:
    """Report the notes a pending operation touches that this archive does not cover.

    Restored elsewhere, the vault could not finish the operation.
    """
    covered = _covered(sources)
    for relative in sorted(_pending_needs(snapshot)[1]):
        role, root = _place(sources, relative)
        target = root / relative
        if not any(target.is_relative_to(folder) for folder in covered):
            snapshot.problems[(role, relative)] = REASON_PENDING_OUTSIDE


def _check_tombstones(sources: VaultSources, snapshot: Snapshot) -> None:
    """Report the folders where a memory migration left notes: they are not archived."""
    roots = {MEMORY_ROLE: sources.memory_base}
    if sources.memory_root is not None:
        roots[DOCS_ROLE] = sources.vault_root
    for role, root in roots.items():
        # Searched in the long form: a plain path over the limit finds nothing, silently.
        sidecar = extended_length_path(root / SIDECAR_DIR_NAME)
        for folder in sorted(sidecar.glob(f"{TOMBSTONE_PREFIX}*")):
            try:
                left = folder.is_dir() and holds_notes(folder)
            except OSError:
                left = True
            if left:
                relative = f"{SIDECAR_DIR_NAME}/{folder.name}"
                snapshot.problems[(role, relative)] = REASON_LEFT_BY_MIGRATION


def _needs_copy(
    snapshot: Snapshot, key: tuple[str, str], status: os.stat_result, *, locked: bool
) -> bool:
    if key[1].startswith(_LOCKED_ONLY):
        return locked
    held = snapshot.files.get(key)
    if held is not None:
        return (status.st_size, status.st_mtime_ns) != (held.source_size, held.source_mtime_ns)
    # Under the lock, what already failed without it is not retried: the writer waits.
    return not (locked and key in snapshot.problems)


def _looked_at_without_locks(key: tuple[str, str], *, lost: set[str]) -> bool:
    return key[0] not in lost and not key[1].startswith(_HISTORY_PREFIX)


def _looked_at_under_locks(key: tuple[str, str], *, lost: set[str]) -> bool:
    return is_listed_under_locks(*key) and _looked_at_without_locks(key, lost=lost)


@dataclass(slots=True)
class _Listing:
    """What one listing found: the entries there, those labelled, those to copy."""

    present: set[tuple[str, str]] = field(default_factory=set)
    odd: set[tuple[str, str]] = field(default_factory=set)
    changed: list[tuple[str, str, Path]] = field(default_factory=list)


def _list(
    files: Callable[[Callable[[str, str, str], None]], Iterator[TakenFile]],
    stager: _Stager,
    snapshot: Snapshot,
    *,
    locked: bool,
) -> _Listing:
    found = _Listing()

    def report(role: str, relative: str, reason: str) -> None:
        stager.report(role, relative, reason)
        found.odd.add((role, relative))

    for role, relative, source, status in files(report):
        stager.check()
        found.present.add((role, relative))
        snapshot.kept.pop((role, relative), None)
        snapshot.gone_at.pop((role, relative), None)
        if _needs_copy(snapshot, (role, relative), status, locked=locked):
            found.changed.append((role, relative, source))
    return found


def _below_labelled(key: tuple[str, str], labelled: set[tuple[str, str]]) -> bool:
    """Whether a folder above this entry could not be listed, so nothing is known."""
    role, parts = key[0], key[1].split("/")
    return any(
        (role, "/".join(parts[:depth]) or _ROOT_FOLDER) in labelled for depth in range(len(parts))
    )


def _gone(
    snapshot: Snapshot, found: _Listing, looked: Callable[[tuple[str, str]], bool]
) -> set[tuple[str, str]]:
    """Return the files held that a listing of their folder no longer found."""
    return {
        key
        for key in snapshot.files
        if key not in found.present and looked(key) and not _below_labelled(key, found.odd)
    }


def _forget_labels(
    snapshot: Snapshot, found: _Listing, looked: Callable[[tuple[str, str]], bool]
) -> None:
    """Drop the labels of entries that are gone from the folders listed."""
    for key, reason in list(snapshot.problems.items()):
        gone = key not in found.present and key not in found.odd
        if not (gone and looked(key)) or reason == REASON_DAMAGED_JOURNAL:
            continue
        if not _below_labelled(key, found.odd):
            del snapshot.problems[key]


def _holds_nothing(folder: Path) -> bool:
    try:
        with os.scandir(openable_path(folder)) as scan:
            return next(scan, None) is None
    except OSError:
        return False  # the listing says it could not be read


def _lost_roots(
    sources: VaultSources, snapshot: Snapshot, present: set[tuple[str, str]] | None
) -> set[str]:
    """Return the roles whose vault root vanished, and remember it for the archive.

    What was copied from them stays: nothing says those files were deleted.
    ``present`` is what a full listing found, when one was made.
    """
    lost: set[str] = set()
    for role, root in ((DOCS_ROLE, sources.vault_root), (MEMORY_ROLE, sources.memory_base)):
        reason = None
        if not openable_path(root).is_dir():
            reason = REASON_MISSING_FOLDER
        elif sources.takes_everything and any(
            key[0] == role and not key[1].startswith(_HISTORY_PREFIX) for key in snapshot.files
        ):
            listed_none = present is not None and not any(key[0] == role for key in present)
            if listed_none or _holds_nothing(root):
                reason = REASON_EMPTY_FOLDER
        if reason is not None:
            lost.add(role)
            # A single vault has one root: it is named once.
            named = DOCS_ROLE if sources.memory_root is None else role
            snapshot.lost.setdefault((named, _ROOT_FOLDER), reason)
    return lost


def _repository_of(key: tuple[str, str], repositories: Collection[tuple[str, str]]) -> str | None:
    """Return the innermost git repository that holds this entry, or None."""
    role, relative = key
    parts = relative.split("/")
    for depth in range(len(parts) - 1, -1, -1):
        folder = "/".join(parts[:depth]) or _ROOT_FOLDER
        if (role, folder) in repositories or (depth and parts[depth - 1] == _GIT_DIR):
            return folder
    return None


def _keep(snapshot: Snapshot, keys: set[tuple[str, str]]) -> None:
    """Remember the copies kept although their file was not found."""
    snapshot.kept.update({key: snapshot.files[key] for key in keys if key in snapshot.files})


def _folded_parts(key: tuple[str, str]) -> tuple[str, ...]:
    return (key[0], *(os.path.normcase(part) for part in key[1].split("/")))


def _drop_superseded(snapshot: Snapshot) -> None:
    """Drop a kept copy that a restored vault could not hold beside what was taken.

    The same bytes copied after the file was found gone mean it moved: two copies of
    one note would break the index. A file cannot also be a folder.
    """
    kept = {key: item for key, item in snapshot.kept.items() if snapshot.files.get(key) is item}
    if not kept:
        return
    newest: dict[str, int] = {}
    files: set[tuple[str, ...]] = set()
    folders: set[tuple[str, ...]] = set()
    for key, item in snapshot.files.items():
        # The sidecar holds copies of notes by design: history blobs and batch stages.
        if key in kept or key[1].startswith(f"{SIDECAR_DIR_NAME}/"):
            continue
        newest[item.entry.sha256] = max(item.offset, newest.get(item.entry.sha256, 0))
        parts = _folded_parts(key)
        files.add(parts)
        folders.update(parts[:depth] for depth in range(2, len(parts)))
    for key, item in kept.items():
        parts = _folded_parts(key)
        # Empty files are all alike, and take no room in the temporary copy.
        since = snapshot.gone_at.get(key) if item.entry.size else None
        moved = since is not None and newest.get(item.entry.sha256, -1) >= since
        above = any(parts[:depth] in files for depth in range(2, len(parts)))
        if moved or above or parts in folders:
            del snapshot.files[key]


def _note_unsettled(
    snapshot: Snapshot,
    before: tuple[ArchiveEntry, ...],
    touched: set[tuple[str, str]],
    missed: set[tuple[str, str]],
) -> None:
    """Keep what the last listing allowed still found moving."""
    entries = (*before, *(item.entry for item in snapshot.files.values()))
    repositories = set(git_repositories(entries))
    for key in touched:
        folder = _repository_of(key, repositories)
        if folder is not None:
            snapshot.unsettled[(key[0], folder)] = REASON_CHANGING
    snapshot.unsettled.update(dict.fromkeys(missed, REASON_CHANGING))


def _settle(sources: VaultSources, stager: _Stager, snapshot: Snapshot) -> None:
    """List, copy and list again without the locks, until nothing is left to do."""
    stager.check = stager.base_check
    snapshot.unsettled.clear()
    for number in range(1, UNLOCKED_PASSES + 1):
        since = stager.position()
        found = _list(partial(iter_taken_files, sources), stager, snapshot, locked=False)
        lost = _lost_roots(sources, snapshot, found.present)
        looked = partial(_looked_at_without_locks, lost=lost)
        gone = _gone(snapshot, found, looked)
        # What already failed is no reason for one more listing.
        work = {(role, path) for role, path, _source in found.changed} - set(snapshot.problems)
        if not work and not gone:
            _forget_labels(snapshot, found, looked)
            return
        last = number == UNLOCKED_PASSES
        before = tuple(item.entry for item in snapshot.files.values()) if last else ()
        listed: Listed = {}
        missed: set[tuple[str, str]] = set()
        for role, relative, source in found.changed:
            key = (role, relative)
            try:
                taken = stager.copy(role, relative, source, listed)
            except BlockingIOError:
                missed.add(key)
                continue
            if not taken and key not in snapshot.problems:
                missed.add(key)  # it vanished while it was being copied
        for key in gone | missed:
            snapshot.gone_at.setdefault(key, since)
        # At the last listing, what is gone may have moved where it was already listed.
        if last:
            _keep(snapshot, gone | missed)
        else:
            for key in gone:
                stager.drop(key)
        _forget_labels(snapshot, found, looked)
        if last:
            _note_unsettled(snapshot, before, work | gone, missed)


def _journal_paths(snapshot: Snapshot, check: Callable[[], None]) -> set[str]:
    """Return the paths named by the journal records written since the snapshot began."""
    item = snapshot.files.get((MEMORY_ROLE, _JOURNAL_PATH))
    if item is None:
        return set()
    data = snapshot.read(item)
    cutoff = snapshot.began - JOURNAL_MARGIN
    paths: set[str] = set()
    end = len(data)
    # From the end: timestamps increase with position, so the first older record ends it.
    while end > 0:
        check()
        start = data.rfind(b"\n", 0, end - 1) + 1
        line, end = data[start:end], start
        try:
            record = json.loads(line)
            if datetime.fromisoformat(record["timestamp"]) < cutoff:
                break
            found = list(_strings_under(record, ""))
        except (ValueError, TypeError, KeyError, RecursionError):
            continue  # a torn or damaged record names nothing that can be relied on
        paths.update(value for name, value in found if name in _RECEIPT_PATH_KEYS)
    return paths


def _link_on_the_way(
    root: Path, relative: str, plain: set[Path]
) -> tuple[str | None, os.stat_result]:
    """Return the first link from ``root`` to ``relative``, and the status of the last part.

    ``plain`` holds the folders already seen not to be links: each is looked at once.
    """
    *folders, name = relative.split("/")
    current = root
    for depth, part in enumerate(folders, start=1):
        current /= part
        if current in plain:
            continue
        status = os.lstat(openable_path(current))
        if is_link_stat(status):
            return "/".join(folders[:depth]), status
        plain.add(current)
    status = os.lstat(openable_path(current / name))
    return (relative if is_link_stat(status) else None), status


def _is_there(path: Path) -> bool:
    """Whether the disk holds something under this name; a name it cannot hold is not there."""
    try:
        os.lstat(openable_path(path))
    except (OSError, ValueError):
        return False
    return True


def _copy_named(
    sources: VaultSources,
    stager: _Stager,
    snapshot: Snapshot,
    listed: Listed,
    names: set[str],
    lost: set[str],
) -> None:
    """Copy again the files that receipts and recent journal records name.

    They are the only files outside the managed folders looked at while the writer waits.
    """
    if not names:
        return
    spelled: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for key in (*snapshot.files, *snapshot.problems):
        spelled.setdefault((key[0], os.path.normcase(key[1])), []).append(key)
    covered = _covered(sources)
    plain: set[Path] = set()
    for name in sorted(names):
        stager.check()
        role, root = _place(sources, name)
        if role in lost or is_listed_under_locks(role, name):
            continue
        target = root / name
        taken = any(target.is_relative_to(folder) for folder in covered)
        try:
            validate_entry_path(name)
        except BackupError:
            # A note renamed or deleted since it was written is nothing to report.
            if taken and _is_there(target):
                stager.report(role, name, REASON_UNSAFE_NAME)
            continue
        if taken:
            same = spelled.get((role, os.path.normcase(name)), [])
            _copy_one_named(stager, snapshot, listed, (role, name), root, same, plain)


def _copy_one_named(
    stager: _Stager,
    snapshot: Snapshot,
    listed: Listed,
    named: tuple[str, str],
    root: Path,
    same: list[tuple[str, str]],
    plain: set[Path],
) -> None:
    """Bring the archive up to date with one named path.

    ``same`` holds the entries already known under any spelling of it.
    """

    def forget(keys: list[tuple[str, str]]) -> None:
        for key in keys:
            stager.drop(key)
            snapshot.problems.pop(key, None)

    role, name = named
    try:
        link, status = _link_on_the_way(root, name, plain)
        # Held under this very name and unchanged: nothing to open, the writer waits.
        unchanged = same == [named] and not _needs_copy(snapshot, named, status, locked=False)
        if link is None and unchanged:
            return
        real = strip_extended_length_prefix(Path(os.path.realpath(openable_path(root / name))))
    except FileNotFoundError:
        if still_listed(root / name, listed):
            stager.report(role, name, REASON_UNREADABLE)
        else:
            forget(same)
        return
    except OSError:
        stager.report(role, name, REASON_UNREADABLE)
        return
    # A vault given in the extended form keeps it: compare the two without.
    plain_root = strip_extended_length_prefix(root)
    if link is not None or not real.is_relative_to(plain_root):
        stager.report(role, link or name, REASON_LINK)
        return
    if not stat.S_ISREG(status.st_mode) or is_os_metadata_file(real):
        return
    # The spelling of the disk: Windows ignores case, and there is one entry per file.
    relative = real.relative_to(plain_root).as_posix()
    if is_listed_under_locks(role, relative):
        return
    forget([key for key in same if key != (role, relative)])
    snapshot.kept.pop((role, relative), None)
    if _needs_copy(snapshot, (role, relative), status, locked=False):
        try:
            stager.copy(role, relative, root / relative, listed)
        except BlockingIOError:
            stager.report(role, relative, REASON_CHANGING)


def _copy_history(
    sources: VaultSources,
    stager: _Stager,
    snapshot: Snapshot,
    listed: Listed | None,
    wanted: set[str] | None = None,
) -> None:
    """Copy the history blobs not staged yet; only ``wanted`` ones when given."""
    for _role, relative, source in iter_history(sources):
        if wanted is not None and source.name not in wanted:
            continue
        stager.check()
        key = (MEMORY_ROLE, relative)
        if key not in snapshot.files and key not in snapshot.problems:
            stager.copy_blob(relative, source, listed)


def _catch_up(
    sources: VaultSources,
    stager: _Stager,
    snapshot: Snapshot,
    *,
    history: bool,
    deadline: float,
    last: bool,
    check: Callable[[], None] = _no_check,
) -> None:
    """With the writer locks held, copy what is being committed and what just moved.

    Only the managed folders are listed, so that this stays short whatever the size
    of the vault. Stops as soon as the deadline is past. Unless this is the ``last``
    hold, stops too on a managed file that left without Datacron naming it.
    """
    listed: Listed = {}

    def check_budget() -> None:
        check()  # Only given when no writer lock is held.
        if time.monotonic() > deadline:
            raise _OverBudgetError

    stager.check = check_budget
    since = stager.position()
    found = _list(partial(iter_locked_files, sources), stager, snapshot, locked=True)
    lost = _lost_roots(sources, snapshot, None)
    looked = partial(_looked_at_under_locks, lost=lost)
    vanished: set[tuple[str, str]] = set()
    for role, relative, source in found.changed:
        check_budget()
        try:
            taken = stager.copy(role, relative, source, listed)
        except BlockingIOError:
            stager.report(role, relative, REASON_CHANGING)
            continue
        if not taken and (role, relative) not in snapshot.problems:
            vanished.add((role, relative))
    gone = _gone(snapshot, found, looked)
    for key in gone | vanished:
        snapshot.gone_at.setdefault(key, since)
    names = _pending_needs(snapshot)[1] | _journal_paths(snapshot, check_budget)
    # Neither Datacron nor the listing says why: moved or deleted by hand, maybe anywhere.
    named = {os.path.normcase(name) for name in names}
    unexplained = {
        key
        for key in gone | vanished
        if key[1].split("/", 1)[0] in MEMORY_ROOT_SUBFOLDERS
        and os.path.normcase(key[1]) not in named
    }
    if unexplained and not last:
        raise _MovedByHandError
    _keep(snapshot, unexplained)
    for key in gone - unexplained:
        stager.drop(key)
    _forget_labels(snapshot, found, looked)
    snapshot.pending_operation = any(
        relative.startswith(_PENDING_PREFIXES)
        and not is_os_metadata_file(sources.memory_base / relative)
        for _role, relative in found.present
    )
    _copy_named(sources, stager, snapshot, listed, names, lost)
    # Without history, only the blobs a pending receipt names, read under the lock.
    wanted = None if history else _pending_needs(snapshot)[0]
    if history or snapshot.pending_operation:
        _copy_history(sources, stager, snapshot, listed, wanted)


def _expected_roots(sources: VaultSources) -> dict[str, tuple[str, Path]]:
    """Return the vault roots that must give documents: both of a dual vault taken whole.

    A single vault has one root, which holds the memory too: it is judged like any
    folder, on every file under it.
    """
    if not sources.takes_everything or sources.memory_root is None:
        return {}
    both = ((MEMORY_ROLE, sources.memory_base), (DOCS_ROLE, sources.vault_root))
    return {os.path.normcase(root): (role, root) for role, root in both}


def _judge_root(snapshot: Snapshot, role: str, root: Path, *, held: bool) -> None:
    """Label a root that gave no file and is missing or gave some before: never a notice."""
    if not openable_path(root).is_dir():
        snapshot.problems.setdefault((role, _ROOT_FOLDER), REASON_MISSING_FOLDER)
    elif held:
        snapshot.problems.setdefault((role, _ROOT_FOLDER), REASON_EMPTY_FOLDER)


def _check_folders(sources: VaultSources, snapshot: Snapshot) -> None:
    """Judge every expected folder that gave no file, and remember those that did.

    An emptied folder is a loss when it was a mount point and is one no longer, or
    when the memory vault reserves it. Any other may be emptied by its owner: it is
    named, and remembered until it holds files again.
    """
    given: Counter[str] = Counter()
    for item in snapshot.files.values():
        given.update(os.path.normcase(parent) for parent in item.source.parents)
    roots = _expected_roots(sources)
    for name, (role, _root) in roots.items():
        given[name] = sum(1 for key in snapshot.files if key[0] == role)
    given = +given
    expected = [*sources.tracked, *(root for _role, root in roots.values())]
    now = snapshot.created.isoformat(timespec="seconds")
    with_files = [folder for folder in dict.fromkeys(expected) if os.path.normcase(folder) in given]
    mounts = [folder for folder in with_files if os.path.ismount(folder)]
    files = {str(folder): given[os.path.normcase(folder)] for folder in with_files}
    since = dict.fromkeys(files, now)

    held = {os.path.normcase(folder) for folder in sources.held}
    mounted = {os.path.normcase(folder) for folder in sources.held_mounts}
    tracked = {os.path.normcase(folder) for folder in sources.tracked}
    reserved = {os.path.normcase(sources.memory_base / name) for name in MEMORY_ROOT_SUBFOLDERS}
    judged = (*sources.required, *sources.held, *(root for _role, root in roots.values()))
    wanted = tracked | set(roots) | {os.path.normcase(folder) for folder in sources.required}
    for folder in dict.fromkeys(judged):
        key = os.path.normcase(folder)
        if key in given:
            continue
        # A folder no longer wanted but gone is still reported as missing.
        if key in held and (key in wanted or not openable_path(folder).is_dir()):
            snapshot.lacking.update(
                then for name, then in sources.held_since.items() if os.path.normcase(name) == key
            )
        if key in roots:
            _judge_root(snapshot, *roots[key], held=key in held)
            continue
        role, relative = _relative_folder(sources, folder) or (DOCS_ROLE, str(folder))
        if not openable_path(folder).is_dir():
            snapshot.problems.setdefault((role, relative), REASON_MISSING_FOLDER)
        elif key in mounted and not os.path.ismount(folder):
            snapshot.problems.setdefault((role, relative), REASON_EMPTY_FOLDER)
        elif key in held and key in reserved:
            snapshot.problems.setdefault((role, relative), REASON_EMPTIED_MEMORY)
        elif key in held and key in tracked:
            stored = str(folder)
            count = sources.held_files.get(stored, 0)
            then = sources.held_since.get(stored, "")
            emptied = Emptied(role, relative, count, then)
            snapshot.emptied.append(emptied)
            snapshot.emptied_folders.append(folder)
            snapshot.notices.append(emptied.notice)
            # Still expected to hold files: said again until it does, or leaves.
            with_files.append(folder)
            files[stored], since[stored] = count, then
            if key in mounted:
                mounts.append(folder)
    snapshot.held_folders = tuple(with_files)
    snapshot.held_mounts = tuple(mounts)
    snapshot.held_files = files
    snapshot.held_since = since


def _locked_phase(
    sources: VaultSources,
    stager: _Stager,
    snapshot: Snapshot,
    *,
    history: bool,
    timeout_seconds: float,
    phase: PhaseHook,
) -> None:
    """Catch up on what moved while the writer waits, in short holds."""
    held = "locked"
    # Two counts: a file moved by hand never uses up an attempt of the budget.
    too_slow = moves = 0
    while True:
        budget = LOCKED_BUDGET_SECONDS
        if too_slow == LOCKED_ATTEMPTS - 1:
            budget *= LOCKED_LAST_FACTOR
        try:
            with _writer_locks(sources, timeout_seconds):
                started = time.monotonic()
                phase(held)
                _catch_up(
                    sources,
                    stager,
                    snapshot,
                    history=history,
                    deadline=started + budget,
                    last=moves == LOCKED_ATTEMPTS - 1,
                )
                snapshot.locked_seconds = time.monotonic() - started
            return
        except _OverBudgetError:
            phase("released")
            too_slow += 1
            if too_slow == LOCKED_ATTEMPTS:
                raise BackupError("backup.error.vault_too_busy", seconds=budget) from None
        except _MovedByHandError:
            phase("released")
            moves += 1
            held = "relocked"  # named apart: this hold follows a move by hand
        time.sleep(LOCKED_PAUSE_SECONDS)
        _settle(sources, stager, snapshot)
        if history:
            _copy_history(sources, stager, snapshot, None)


def _waited_phase(
    sources: VaultSources,
    stager: _Stager,
    snapshot: Snapshot,
    *,
    history: bool,
    watch: Watch,
    phase: PhaseHook,
) -> None:
    """:func:`_locked_phase` for a copy that cannot wait: never give up, and stay stoppable.

    When the locks stay held, or nothing settles under them, the last pass is made
    without them; the archive is verified as usual, and ``watch.unlocked`` says so.
    """
    deadline = time.monotonic() + watch.lock_wait_seconds
    held = "locked"
    too_slow = moves = 0
    while True:
        watch.check()
        try:
            with _writer_locks(sources, _LOCK_TRY_SECONDS):
                started = time.monotonic()
                phase(held)
                _catch_up(
                    sources,
                    stager,
                    snapshot,
                    history=history,
                    deadline=started + LOCKED_BUDGET_SECONDS,
                    last=moves == LOCKED_ATTEMPTS - 1,
                )
                snapshot.locked_seconds = time.monotonic() - started
            return
        except BackupError as exc:
            if exc.key != "backup.error.lock_busy":
                raise
            if time.monotonic() >= deadline:
                break
        except _OverBudgetError:
            phase("released")
            too_slow += 1
            if too_slow == LOCKED_ATTEMPTS:
                break
        except _MovedByHandError:
            phase("released")
            moves += 1
            held = "relocked"
        time.sleep(LOCKED_PAUSE_SECONDS)
        _settle(sources, stager, snapshot)
        if history:
            _copy_history(sources, stager, snapshot, None)
    watch.unlocked = True
    _catch_up(
        sources,
        stager,
        snapshot,
        history=history,
        deadline=float("inf"),
        last=True,
        check=watch.check,
    )


def _check_git_elsewhere(snapshot: Snapshot) -> None:
    """Say which repositories keep history outside what this archive holds."""
    pointers: list[tuple[_Staged, Path, str]] = []
    for (_role, relative), item in sorted(snapshot.files.items()):
        parts = tuple(relative.split("/"))
        if item.entry.size > _GIT_POINTER_MAX_BYTES:
            continue
        if parts[-1] == _GIT_DIR:
            text = snapshot.read(item).decode("utf-8", "replace").strip()
            if text.startswith(_GIT_POINTER):
                pointers.append((item, item.source.parent, text[len(_GIT_POINTER) :].strip()))
        elif parts[-len(_GIT_ALTERNATES) :] == _GIT_ALTERNATES:
            # Each line names an object folder, relative to this repository's own.
            objects = item.source.parent.parent
            for line in snapshot.read(item).decode("utf-8", "replace").split("\n"):
                if line.strip() and not line.startswith("#"):
                    pointers.append((item, objects, line.strip()))
    if not pointers:
        return
    held = {
        os.path.normcase(folder)
        for item in snapshot.files.values()
        for folder in item.source.parents
    }
    for item, base, value in pointers:
        if os.path.normcase(os.path.realpath(base / value)) in held:
            continue
        notice = Notice("backup.notice.git_elsewhere", {"path": item.entry.name})
        if notice not in snapshot.notices:
            snapshot.notices.append(notice)


@contextmanager
def snapshot_vault(
    sources: VaultSources,
    *,
    include_history: bool = True,
    lock_timeout_seconds: float = DEFAULT_VAULT_LOCK_TIMEOUT_SECONDS,
    now: datetime | None = None,
    on_phase: PhaseHook | None = None,
    watch: Watch | None = None,
) -> Iterator[Snapshot]:
    """Copy a live vault into a staging folder that is removed on exit.

    ``on_phase`` is told ``reading``, ``history``, ``copied``, ``locked`` and ``released``;
    a hold taken again after a file moved by hand is ``relocked``.
    """

    def phase(name: str) -> None:
        if on_phase is not None:
            on_phase(name)

    remove_temporary_folders(Path(tempfile.gettempdir()))
    staging = new_temporary_folder()
    sink: IO[bytes] | None = None
    try:
        spool = staging / "spool"
        snapshot = Snapshot(sources, now or datetime.now(UTC), uuid4().hex, spool)
        sink = spool.open("x+b")
        stager = _Stager(sink, snapshot, watch)
        phase("reading")
        if include_history:
            for _role, relative, source in iter_history(sources):
                stager.copy_blob(relative, source)
        phase("history")
        _settle(sources, stager, snapshot)
        phase("copied")
        # A copy someone waits for has its own way with the writer locks.
        hold = (
            partial(_locked_phase, timeout_seconds=lock_timeout_seconds)
            if watch is None
            else partial(_waited_phase, watch=watch)
        )
        hold(sources, stager, snapshot, history=include_history, phase=phase)
        phase("released")
        for key, reason in snapshot.unsettled.items():
            if key not in snapshot.files:
                snapshot.problems.setdefault(key, reason)
        snapshot.problems.update(snapshot.lost)
        _drop_superseded(snapshot)
        _check_folders(sources, snapshot)
        _check_pending_reach(sources, snapshot)
        _check_tombstones(sources, snapshot)
        _check_git_elsewhere(snapshot)
        try:
            snapshot.documents_left_out = count_documents_left_out(sources, set(snapshot.files))
        except OSError:
            snapshot.documents_left_out = 0  # a courtesy count never fails a run
            snapshot.documents_counted = False
        if snapshot.pending_operation:
            kept: dict[str, object] = {"count": INCOMPLETE_KEPT}
            snapshot.notices.append(Notice("backup.notice.pending_operation", kept))
        with _writing_spool():
            sink.close()
        try:
            yield snapshot
        finally:
            snapshot.close()
    finally:
        if sink is not None:
            with suppress(OSError):  # it must not hide what stopped the run
                sink.close()
        remove_temporary_folder(staging)


def _journal_records(data: bytes, work: Path) -> tuple[list[tuple[str | None, bool]], bool]:
    """Return ``(before_hash, history_stored)`` per record and whether the tail is torn."""
    oplog = work / SIDECAR_DIR_NAME / OPLOG_DIR_NAME
    oplog.mkdir(parents=True, exist_ok=True)
    # A last record without its newline is an interrupted write even when it parses.
    unterminated = bool(data) and not data.endswith(b"\n")
    attempts = [(data, unterminated)]
    if unterminated:
        attempts.append((data[: data.rfind(b"\n") + 1], True))
    start = 0
    while start < len(data):
        end = data.find(b"\n", start)
        end = len(data) if end < 0 else end
        if end - start > MAX_JOURNAL_LINE_BYTES:
            detail = f"a record is longer than {MAX_JOURNAL_LINE_BYTES} bytes"
            raise BackupError("backup.error.journal_invalid", detail=detail)
        start = end + 1
    failure: Exception | None = None
    for payload, torn in attempts:
        (oplog / "operations.jsonl").write_bytes(payload)
        journal = OperationJournal(
            work, retention_days=DEFAULT_HISTORY_RETENTION_DAYS, history_mode="full"
        )
        try:
            records = journal.read_records(allow_migration=False)
        except (OperationLogError, RecursionError, ValueError, TypeError, KeyError) as exc:
            failure = failure or exc
            continue
        return [(record.before_hash, record.history_stored) for record in records], torn
    raise BackupError("backup.error.journal_invalid", detail=str(failure)) from failure


def _memory_paths(entries: tuple[ArchiveEntry, ...]) -> frozenset[str]:
    return frozenset(entry.path for entry in entries if entry.role == MEMORY_ROLE)


def _check_sidecar(
    files: Mapping[str, Callable[[], bytes]], present: Collection[str], work: Path
) -> tuple[int, bool, str | None]:
    """Load the configuration, identities and journal.

    ``files`` maps memory-relative sidecar paths to readers of their bytes, and
    ``present`` lists the memory paths the archive holds. Return the
    missing history, whether the tail is torn, and why the journal cannot be read.
    """
    config = work / VAULT_CONFIG_FILENAME
    if _CONFIG_PATH not in files:
        raise BackupError("backup.error.config_invalid", detail=_CONFIG_PATH)
    config.write_bytes(files[_CONFIG_PATH]())
    try:
        load_vault_config(config)
    except Exception as exc:  # any loader failure makes the archive unusable
        # A YAML error quotes the faulty line, which belongs to the person.
        detail = (
            describe_config_error(exc)
            if isinstance(exc, (ValueError, yaml.YAMLError))
            else str(exc)
        )
        raise BackupError("backup.error.config_invalid", detail=detail) from exc
    for path in _ULID_PATHS:
        if path in files:
            identities = work / ULID_SIDECAR_FILENAME
            identities.write_bytes(files[path]())
            try:
                read_ulid_mappings(identities)
            except (ValueError, RecursionError) as exc:
                raise BackupError("backup.error.identities_invalid", detail=str(exc)) from exc
    journal = files[_JOURNAL_PATH]() if _JOURNAL_PATH in files else b""
    try:
        records, torn = _journal_records(journal, work)
    except BackupError as exc:
        return 0, False, str(exc.params.get("detail"))
    wanted = {before for before, stored in records if stored and before is not None}
    missing = sum(1 for digest in wanted if f"{_HISTORY_PREFIX}{digest}" not in present)
    return missing, torn, None


def _relative_folder(sources: VaultSources, folder: Path) -> tuple[str, str] | None:
    """Describe a folder by role and relative path, so an import can name it again."""
    for role, root in ((MEMORY_ROLE, sources.memory_base), (DOCS_ROLE, sources.vault_root)):
        if folder.is_relative_to(root):
            return role, folder.relative_to(root).as_posix()
    return None


def shortened_names(names: Iterable[str]) -> dict[str, str]:
    """Return a shorter name for every name the Windows shell cannot show, by real name.

    The mark is taken from the real name, so that a short name keeps meaning the same
    file from one archive to the next.
    """
    names = tuple(names)
    taken: set[str] = set()
    for name in names:
        parts = name.split("/")
        taken.update(_folded("/".join(parts[:depth])) for depth in range(1, len(parts) + 1))
    short: dict[str, str] = {}
    for name in sorted(names):
        if len(name.encode("utf-8", "surrogatepass")) <= MAX_ENTRY_NAME_BYTES:
            continue
        digest = hashlib.sha256(name.encode("utf-8", "surrogatepass")).hexdigest()
        suffix = PurePosixPath(name).suffix
        if len(suffix.encode("utf-8", "surrogatepass")) > _MAX_KEPT_SUFFIX_BYTES:
            suffix = ""
        for chars in range(_SHORT_DIGEST_CHARS, len(digest) + 1):
            candidate = _cut_name(name.removesuffix(suffix), digest[:chars], suffix)
            if _folded(candidate) not in taken:
                break
        else:
            raise BackupError("backup.error.name_collision", path=name)
        taken.add(_folded(candidate))
        short[name] = candidate
    return short


def _cut_name(stem: str, mark: str, suffix: str) -> str:
    """Cut ``stem`` on a whole character so that the marked name fits the limit."""
    room = MAX_ENTRY_NAME_BYTES - len(f" ({mark}){suffix}".encode())
    head = stem.encode("utf-8", "surrogatepass")[:room].decode("utf-8", "ignore").rstrip(" .")
    # Cut right after a folder: the mark is the whole name of the file.
    space = "" if head.endswith("/") else " "
    return f"{head}{space}({mark}){suffix}"


def shortened_list(short: Mapping[str, str], intro: str = "backup.shortened_list.intro") -> bytes:
    """Return the text that gives the real name of every short one, in both languages.

    A real name that is not valid text is written with its escapes.
    """
    lines: list[str] = []
    for locale in _SHORTENED_LIST_LOCALES:
        lines += [t(intro, locale=locale), ""]
        for real, stored in sorted(short.items(), key=lambda pair: pair[1]):
            lines += [
                t("backup.shortened_list.stored", locale=locale, name=stored),
                t("backup.shortened_list.real", locale=locale, name=real),
                "",
            ]
    return "\r\n".join(lines).encode("utf-8-sig", "backslashreplace")


def _zip_info(entry: ArchiveEntry) -> zipfile.ZipInfo:
    moment = time.localtime(entry.mtime_ns / 1e9)
    date_time = (
        moment.tm_year,
        moment.tm_mon,
        moment.tm_mday,
        moment.tm_hour,
        moment.tm_min,
        moment.tm_sec,
    )
    info = zipfile.ZipInfo(entry.member, date_time=date_time)
    info.external_attr = (stat.S_IFREG | 0o600) << 16
    return info


def _compression(snapshot: Snapshot, item: _Staged, check: Callable[[], None] = _no_check) -> int:
    """Store a file that compresses past the ceiling, so that an import accepts it."""
    size = item.entry.size
    if size < _RATIO_PROBE_MIN_BYTES:
        return zipfile.ZIP_DEFLATED
    probe = zlib.compressobj()
    packed = 0
    for chunk in snapshot.chunks(item):
        check()
        view = memoryview(chunk)
        for start in range(0, len(view), _PROBE_SLICE_BYTES):
            packed += len(probe.compress(view[start : start + _PROBE_SLICE_BYTES]))
            # The packed size only grows: once it rules the ceiling out, stop there.
            if size <= packed * MAX_COMPRESSION_RATIO // 2:
                return zipfile.ZIP_DEFLATED
    packed += len(probe.flush())
    stored = size > packed * MAX_COMPRESSION_RATIO // 2
    return zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED


def _write_shortened_list(archive: zipfile.ZipFile, text: bytes, created: datetime) -> None:
    info = zipfile.ZipInfo(SHORTENED_LIST_NAME, date_time=created.astimezone().timetuple()[:6])
    info.external_attr = (stat.S_IFREG | 0o600) << 16
    # Stored when it compresses past the ceiling, so that an import accepts it.
    bloated = len(text) > len(zlib.compress(text)) * MAX_COMPRESSION_RATIO // 2
    info.compress_type = zipfile.ZIP_STORED if bloated else zipfile.ZIP_DEFLATED
    archive.writestr(info, text)


def write_archive(
    snapshot: Snapshot,
    target: Path,
    *,
    include_history: bool,
    on_phase: PhaseHook | None = None,
    watch: Watch | None = None,
) -> Manifest:
    """Write the snapshot as a ZIP at ``target`` and prove it restorable before returning.

    ``on_phase`` is told ``writing`` and ``checking``.
    """
    if on_phase is not None:
        on_phase("writing")
    needed = {f"{_HISTORY_PREFIX}{digest}" for digest in _pending_needs(snapshot)[0]}
    staged = [
        item
        for key, item in sorted(snapshot.files.items())
        if include_history or not key[1].startswith(_HISTORY_PREFIX) or key[1] in needed
    ]
    entries = tuple(item.entry for item in staged)
    _validate_inventory(entries)
    view = {
        item.entry.path: _reader(snapshot.read(item))
        for item in staged
        if _is_checked_sidecar(item.entry)
    }
    with temporary_folder() as work:
        missing, torn, damaged = _check_sidecar(view, _memory_paths(entries), work)
    if damaged is not None:
        snapshot.problems[(MEMORY_ROLE, _JOURNAL_PATH)] = REASON_DAMAGED_JOURNAL
    notice = Notice("backup.notice.journal_torn")
    if torn and notice not in snapshot.notices:
        snapshot.notices.append(notice)
    sources = snapshot.sources
    folders = [_relative_folder(sources, folder) for folder in sources.write_folders]
    # Each archive of a snapshot has its own names: the staged entries stay as they are.
    short = shortened_names(entry.name for entry in entries)
    entries = tuple(replace(entry, stored=short.get(entry.name, "")) for entry in entries)
    manifest = Manifest(
        format_version=_SHORTENED_FORMAT_VERSION if short else _PLAIN_FORMAT_VERSION,
        datacron_version=__version__,
        created=snapshot.created.isoformat(timespec="seconds"),
        set_id=snapshot.set_id,
        layout=sources.layout,
        history_included=include_history,
        pending_operation=snapshot.pending_operation or torn,
        journal_torn_tail=torn,
        missing_history=missing,
        write_folders=tuple(folder for folder in folders if folder is not None),
        runbook_vault=None
        if sources.runbook_vault is None
        else _relative_folder(sources, sources.runbook_vault),
        files=entries,
        problems=snapshot.listed_problems(),
        emptied=tuple(snapshot.emptied),
    )
    check = _no_check if watch is None else watch.check
    packed = _nothing_packed if watch is None else watch.on_pack
    done, total = 0, sum(entry.size for entry in entries)
    packed(done, total)
    with zipfile.ZipFile(target, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        for item, entry in zip(staged, entries, strict=True):
            check()
            info = _zip_info(entry)
            info.compress_type = _compression(snapshot, item, check)
            info.file_size = item.entry.size
            with archive.open(info, "w") as member:
                for chunk in snapshot.chunks(item):
                    # Between chunks too: one large file must not hold a cancel back.
                    check()
                    member.write(chunk)
                    done += len(chunk)
                    packed(done, total)
        text = shortened_list(short) if short else b""
        # The list only helps a person: past what a reader accepts, it is left out, and
        # the manifest keeps the real names.
        if text and len(text) <= MAX_MANIFEST_BYTES:
            _write_shortened_list(archive, text, snapshot.created)
        archive.writestr(MANIFEST_NAME, manifest.to_bytes())
    if on_phase is not None:
        on_phase("checking")
    verify_archive(target, check=check)
    return manifest


def _require(condition: bool, detail: str) -> None:
    if not condition:
        raise BackupError("backup.error.invalid_manifest", detail=detail)


def _folder(value: object) -> tuple[str, str]:
    if not isinstance(value, dict):
        raise BackupError("backup.error.invalid_manifest", detail="folder")
    role, path = value.get("role"), value.get("path")
    _require(role in {MEMORY_ROLE, DOCS_ROLE} and isinstance(path, str), "folder")
    if path != _ROOT_FOLDER:
        validate_entry_path(str(path))
    return str(role), str(path)


def _stored_name(row: Mapping[str, object], role: str, version: int) -> str:
    """Return the short name a row gives its member, or nothing."""
    if "stored" not in row:
        return ""
    stored = row["stored"]
    _require(version >= _SHORTENED_FORMAT_VERSION and isinstance(stored, str), "stored")
    name = str(stored)
    _require(name.startswith(f"{role}/"), "stored")
    validate_entry_path(name)
    _require(len(name.encode("utf-8")) <= MAX_ENTRY_NAME_BYTES, "stored")
    return name


def _entry(row: object, version: int) -> ArchiveEntry:
    if not isinstance(row, dict):
        raise BackupError("backup.error.invalid_manifest", detail="files")
    role, path, size = row.get("role"), row.get("path"), row.get("size")
    digest, mtime_ns = row.get("sha256"), row.get("mtime_ns")
    if not (
        isinstance(role, str)
        and isinstance(path, str)
        and type(size) is int
        and size >= 0
        and isinstance(digest, str)
        and type(mtime_ns) is int
        and _MIN_MTIME_NS <= mtime_ns <= _MAX_MTIME_NS
    ):
        raise BackupError("backup.error.invalid_manifest", detail="files")
    return ArchiveEntry(role, path, size, digest, mtime_ns, _stored_name(row, role, version))


def _problem(row: object) -> Problem:
    if not isinstance(row, dict):
        raise BackupError("backup.error.invalid_manifest", detail="problems")
    role, path, reason = row.get("role"), row.get("path"), row.get("reason")
    if not (isinstance(role, str) and isinstance(path, str) and reason in REASONS):
        raise BackupError("backup.error.invalid_manifest", detail="problems")
    return Problem(role, path, str(reason))


def _emptied(row: object) -> Emptied:
    if not isinstance(row, dict):
        raise BackupError("backup.error.invalid_manifest", detail="emptied")
    role, path = row.get("role"), row.get("path")
    files, since = row.get("files"), row.get("since")
    if not (
        isinstance(role, str)
        and isinstance(path, str)
        and type(files) is int
        and isinstance(since, str)
    ):
        raise BackupError("backup.error.invalid_manifest", detail="emptied")
    return Emptied(role, path, files, since)


def _parse_manifest(raw: bytes) -> Manifest:
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise BackupError("backup.error.invalid_manifest", detail=str(exc)) from exc
    if not isinstance(payload, dict) or payload.get("format") != FORMAT_NAME:
        raise BackupError("backup.error.invalid_manifest", detail="format")
    version = payload.get("format_version")
    if type(version) is not int or version < 1:
        raise BackupError("backup.error.invalid_manifest", detail="format_version")
    if version > FORMAT_VERSION:
        raise BackupError(
            "backup.error.newer_format",
            version=version,
            datacron=printable(str(payload.get("datacron_version"))),
        )
    rows, layout = payload.get("files"), payload.get("layout")
    folders, runbooks = payload.get("write_folders"), payload.get("runbook_vault")
    missing = payload.get("missing_history")
    problems, emptied = payload.get("problems", []), payload.get("emptied", [])
    if not (
        isinstance(rows, list)
        and layout in {LAYOUT_SINGLE, LAYOUT_DUAL}
        and isinstance(folders, list)
        and type(missing) is int
        and isinstance(problems, list)
        and isinstance(emptied, list)
    ):
        raise BackupError("backup.error.invalid_manifest", detail="layout")
    return Manifest(
        format_version=version,
        datacron_version=printable(str(payload.get("datacron_version"))),
        created=printable(str(payload.get("created"))),
        set_id=printable(str(payload.get("set_id"))),
        layout=str(layout),
        history_included=payload.get("history_included") is True,
        pending_operation=payload.get("pending_operation") is True,
        journal_torn_tail=payload.get("journal_torn_tail") is True,
        missing_history=missing,
        write_folders=tuple(_folder(folder) for folder in folders),
        runbook_vault=None if runbooks is None else _folder(runbooks),
        files=tuple(_entry(row, version) for row in rows),
        problems=tuple(_problem(row) for row in problems),
        emptied=tuple(_emptied(row) for row in emptied),
    )


def _bloated(size: int, packed: int) -> bool:
    return size >= RATIO_CHECK_MIN_BYTES and size > max(packed, 1) * MAX_COMPRESSION_RATIO


def refuse_unknown_methods(infos: Iterable[zipfile.ZipInfo]) -> None:
    """Refuse an archive holding a member Datacron did not write that way; open nothing."""
    if any(info.compress_type not in _READABLE_METHODS for info in infos):
        raise BackupError("backup.error.invalid_manifest", detail="compression method")


def read_bounded(archive: zipfile.ZipFile, info: zipfile.ZipInfo, limit: int) -> bytes:
    """Read one member, expanding no more than its directory claims, nor ``limit``."""
    with archive.open(info) as member:
        return member.read(min(limit, info.file_size) + 1)


def _read_members(archive: zipfile.ZipFile) -> Manifest:
    """Check the member list against the manifest before any member is extracted."""
    infos = archive.infolist()
    # The manifest, and the list of shortened names, are no file of the vaults.
    listed = any(info.filename == SHORTENED_LIST_NAME for info in infos)
    if len(infos) > MAX_ENTRIES + 1 + listed:
        raise BackupError("backup.error.too_large", detail=str(len(infos)))
    refuse_unknown_methods(infos)
    members = {info.filename: info for info in infos}
    _require(len(members) == len(infos), "duplicate entry")
    header = members.pop(MANIFEST_NAME, None)
    if header is None:
        raise BackupError("backup.error.invalid_manifest", detail=MANIFEST_NAME)
    if header.file_size > MAX_MANIFEST_BYTES or _bloated(header.file_size, header.compress_size):
        raise BackupError("backup.error.too_large", detail=MANIFEST_NAME)
    unpacked = sum(info.file_size for info in members.values())
    if unpacked > MAX_TOTAL_BYTES or _bloated(
        unpacked, sum(info.compress_size for info in members.values())
    ):
        raise BackupError("backup.error.too_large", detail=str(unpacked))
    if header.flag_bits & _ZIP_ENCRYPTED_FLAG:
        raise BackupError("backup.error.invalid_manifest", detail="encrypted")
    manifest = _parse_manifest(read_bounded(archive, header, MAX_MANIFEST_BYTES))
    _validate_inventory(manifest.files)
    expected = {entry.member: entry for entry in manifest.files}
    if manifest.format_version >= _SHORTENED_FORMAT_VERSION:
        text = members.pop(SHORTENED_LIST_NAME, None)
        if text is not None:
            _check_header(text, SHORTENED_LIST_NAME)
            if text.file_size > MAX_MANIFEST_BYTES or _bloated(text.file_size, text.compress_size):
                raise BackupError("backup.error.too_large", detail=SHORTENED_LIST_NAME)
    differing = sorted(set(members) ^ set(expected))
    if differing:
        names = [expected[m].name if m in expected else m for m in differing[:_MAX_LISTED]]
        raise BackupError("backup.error.entries_differ", names=ascii(names)[1:-1])
    for member, info in members.items():
        entry = expected[member]
        _check_header(info, entry.name)
        if info.file_size != entry.size:
            raise BackupError("backup.error.content_differs", path=entry.name)
        if _bloated(entry.size, info.compress_size):
            raise BackupError("backup.error.too_large", detail=printable(entry.name))
    return manifest


def _check_header(info: zipfile.ZipInfo, name: str) -> None:
    """Refuse a member that is not a plain, readable file."""
    refuse_unknown_methods((info,))
    mode = info.external_attr >> 16
    if info.is_dir() or stat.S_ISLNK(mode) or info.flag_bits & _ZIP_ENCRYPTED_FLAG:
        raise BackupError("backup.error.unsafe_name", path=ascii(name)[1:-1])


def _is_checked_sidecar(entry: ArchiveEntry) -> bool:
    """Only the configuration, identities and journal are ever held in memory."""
    return entry.role == MEMORY_ROLE and entry.path in _ESSENTIAL_PATHS


def _copy_member(
    archive: zipfile.ZipFile,
    entry: ArchiveEntry,
    stream: IO[bytes] | None,
    check: Callable[[], None] = _no_check,
) -> bytes:
    """Stream one member, verifying size and hash, into ``stream`` when given.

    Return the bytes of a file that is checked afterwards, else nothing.
    """
    digest = hashlib.sha256()
    size = 0
    kept = bytearray()
    is_blob = entry.path.startswith(_HISTORY_PREFIX)
    keep = _is_checked_sidecar(entry)
    try:
        with archive.open(entry.member) as source:
            while chunk := source.read(_CHUNK_BYTES):
                check()
                size += len(chunk)
                if size > entry.size:
                    break
                digest.update(chunk)
                if keep:
                    kept.extend(chunk)
                if stream is not None:
                    stream.write(chunk)
    except zipfile.BadZipFile as exc:
        if not entry.stored:
            raise
        # zipfile names the member, and the person only knows the real name.
        renamed = str(exc).replace(repr(entry.member), repr(entry.name))
        raise zipfile.BadZipFile(renamed) from exc
    if size != entry.size or digest.hexdigest() != entry.sha256:
        raise BackupError("backup.error.content_differs", path=entry.name)
    if is_blob and entry.path != f"{_HISTORY_PREFIX}{entry.sha256}":
        raise BackupError("backup.error.content_differs", path=entry.name)
    return bytes(kept)


def _suffixed(path: Path, number: int) -> Path:
    return path.with_name(f"{path.stem} ({number}){path.suffix}")


def _folded(name: str) -> str:
    """Return what a disk blind to case and Unicode form makes of ``name``."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFD", name).casefold())


def _merged_with(made: Mapping[str, Path], wanted: str, taken: Path) -> str | None:
    """Return the folder of this import that the disk holds as one with ``taken``."""
    for name in made:
        if _folded(name) == _folded(wanted):
            return name
    if not taken.exists():
        return None
    return next((name for name, folder in made.items() if os.path.samefile(folder, taken)), None)


def _free_folder(
    root: Path, parts: list[str], made: dict[str, Path], merged: list[tuple[str, str]]
) -> Path:
    """Create the folders of one entry, stepping aside from a file holding a name.

    Two folders the disk holds as one stay merged, and the pair is added to
    ``merged``. ``made`` holds the folders this import created under ``root``.
    """
    folder = root
    for depth, part in enumerate(parts, start=1):
        wanted = "/".join(parts[:depth])
        if wanted in made:
            folder = made[wanted]
            continue
        candidate, number = folder / part, 1
        while True:
            try:
                candidate.mkdir()
            except FileExistsError:
                other = _merged_with(made, wanted, candidate)
                if other is None:
                    number += 1
                    candidate = _suffixed(folder / part, number)
                    continue
                merged.append((wanted, other))
                candidate = made[other]
            break
        folder = made[wanted] = candidate
    return folder


def _create(
    root: Path, relative: str, made: dict[str, Path], merged: list[tuple[str, str]]
) -> tuple[Path, IO[bytes]]:
    """Open a new file for ``relative``; a name the filesystem holds already gets a suffix."""
    *parents, name = relative.split("/")
    wanted = _free_folder(root, parents, made, merged) / name
    candidate, number = wanted, 1
    while True:
        try:
            return candidate, candidate.open("xb")
        except OSError as exc:
            if not isinstance(exc, FileExistsError) and not os.path.lexists(candidate):
                raise
            number += 1
            candidate = _suffixed(wanted, number)


# Gives an already open archive, used in place of opening its path. What reads it
# neither closes it nor counts on its position: one file serves several readings.
Opener = Callable[[], AbstractContextManager["IO[bytes] | LockedView"]]


def _holds_manifest(path: Path) -> bool:
    try:
        with zipfile.ZipFile(path) as archive:
            return MANIFEST_NAME in archive.namelist()
    except (OSError, ValueError, RuntimeError, EOFError, zipfile.BadZipFile):
        return False


def _is_locked_copy(path: Path) -> bool:
    target = openable_path(path)
    try:
        label = read_label(target)
    except OSError:
        label = None
    if label is not None:
        return True
    # A name alone does not make a lock: a readable archive can carry it.
    return is_locked_name(path.name) is not None and not _holds_manifest(target)


@contextmanager
def _unlocked_only(path: Path) -> Iterator[None]:
    """Say that a locked copy is one: it is refused here, and it is not damaged."""
    try:
        yield
    except (
        BackupError,
        zipfile.BadZipFile,
        zlib.error,
        EOFError,
        RuntimeError,
        UnicodeDecodeError,  # zipfile, on a damaged entry name
    ) as exc:
        if not _is_locked_copy(path):
            raise
        raise BackupError("backup.error.locked_copy", path=str(path)) from exc


@contextmanager
def _zip_of(path: Path, opener: Opener | None) -> Iterator[zipfile.ZipFile]:
    if opener is None:
        with _unlocked_only(path), zipfile.ZipFile(openable_path(path)) as archive:
            yield archive
    else:
        with opener() as stream, zipfile.ZipFile(stream) as archive:
            yield archive


@contextmanager
def _opened(path: Path, opener: Opener | None = None) -> Iterator[zipfile.ZipFile]:
    """Open an archive, turning every way a damaged ZIP fails into one refusal."""
    try:
        with _zip_of(path, opener) as archive:
            yield archive
    except FileNotFoundError as exc:
        raise BackupError("backup.error.archive_missing", path=str(path)) from exc
    except (
        zipfile.BadZipFile,
        zlib.error,
        lzma.LZMAError,
        EOFError,
        RuntimeError,
        UnicodeDecodeError,
    ) as exc:
        raise BackupError("backup.error.corrupt", path=str(path), detail=str(exc)) from exc


def _reader(content: bytes) -> Callable[[], bytes]:
    return lambda: content


def _verify_members(
    archive: zipfile.ZipFile,
    manifest: Manifest,
    roots: Mapping[str, Path] | None,
    check: Callable[[], None] = _no_check,
    on_file: Callable[[], None] = _no_check,
) -> tuple[dict[ArchiveEntry, Path], list[tuple[str, str]], list[tuple[str, str]]]:
    """Check every member, writing it under ``roots`` when given.

    Return where each file landed, ``(name, restored name)`` for the files renamed,
    and ``(folder, other folder)`` for the folders the disk merged.
    """
    sidecar: dict[str, Callable[[], bytes]] = {}
    written: dict[ArchiveEntry, Path] = {}
    renamed: list[tuple[str, str]] = []
    merged: list[tuple[str, str]] = []
    if SHORTENED_LIST_NAME in archive.namelist():
        # Read only for its checksum: it is for a person, and is never restored.
        with archive.open(SHORTENED_LIST_NAME) as text:
            while text.read(_CHUNK_BYTES):
                pass
    # Both roles share one folder in a single vault, hence one record per folder.
    made: dict[Path, dict[str, Path]] = {}
    for entry in manifest.files:
        check()
        on_file()
        if roots is None:
            content = _copy_member(archive, entry, None, check)
        else:
            root = roots[entry.role]
            pairs: list[tuple[str, str]] = []
            target, stream = _create(root, entry.path, made.setdefault(root, {}), pairs)
            merged.extend((f"{entry.role}/{a}", f"{entry.role}/{b}") for a, b in pairs)
            with stream:
                content = _copy_member(archive, entry, stream, check)
            written[entry] = target
            landed = target.relative_to(roots[entry.role]).as_posix()
            if landed != entry.path:
                renamed.append((entry.name, f"{entry.role}/{landed}"))
        if _is_checked_sidecar(entry):
            sidecar[entry.path] = _reader(content)
    with temporary_folder() as work:
        _missing, _torn, damaged = _check_sidecar(sidecar, _memory_paths(manifest.files), work)
    labelled = Problem(MEMORY_ROLE, _JOURNAL_PATH, REASON_DAMAGED_JOURNAL) in manifest.problems
    if damaged is not None and not labelled:
        raise BackupError("backup.error.journal_invalid", detail=damaged)
    return written, renamed, merged


def cloud_only(status: os.stat_result) -> bool:
    """Whether opening this file would download it from a cloud folder."""
    return bool(
        getattr(status, "st_file_attributes", 0) & _CLOUD_ONLY_ATTRIBUTES
        or getattr(status, "st_flags", 0) & _SF_DATALESS
    )


def archive_readable(path: Path) -> bool | None:
    """Return whether the directory of an archive opens, without checking its files.

    ``None`` when it cannot be told without downloading it, or it is not there.
    """
    try:
        status = os.stat(path)
    except OSError:
        return None
    if cloud_only(status):
        return None
    try:
        with zipfile.ZipFile(path):
            return True
    except (OSError, ValueError, RuntimeError, EOFError, zipfile.BadZipFile, zlib.error):
        return False


def verify_archive(
    path: Path,
    *,
    check: Callable[[], None] = _no_check,
    on_file: Callable[[], None] = _no_check,
    opener: Opener | None = None,
) -> Manifest:
    """Prove every file, name, hash, and the journal, configuration and identities.

    ``check`` is called before each file and each of its chunks, and may raise to stop.
    ``on_file`` is called once per file, before it is read: it is what counts them.
    ``opener``, when given, is read in place of ``path``, which only names the archive.
    """
    with _opened(path, opener) as archive:
        manifest = _read_members(archive)
        _verify_members(archive, manifest, None, check, on_file)
    return manifest


def read_manifest(path: Path, *, opener: Opener | None = None) -> tuple[Manifest, tuple[str, ...]]:
    """Return what the manifest says and the entry names, without reading the files."""
    with _opened(path, opener) as archive:
        return _read_members(archive), tuple(archive.namelist())


def _make_git_folders(
    entries: tuple[ArchiveEntry, ...], written: Mapping[ArchiveEntry, Path]
) -> None:
    """Create the folders an archive cannot hold empty and git will not open without."""
    repositories = set(git_repositories(entries))
    for entry, target in written.items():
        folder = PurePosixPath(entry.path).parent.as_posix()
        if target.name == _GIT_HEAD and (entry.role, folder) in repositories:
            for name in _GIT_REQUIRED_FOLDERS:
                if not os.path.lexists(target.parent / name):
                    (target.parent / name).mkdir()


def extract_archive(
    path: Path,
    roots: Mapping[str, Path],
    *,
    check: Callable[[], None] = _no_check,
    on_file: Callable[[], None] = _no_check,
    opener: Opener | None = None,
) -> tuple[Manifest, list[tuple[str, str]], list[tuple[str, str]]]:
    """Verify and write every file under the folder of its role, restoring its mtime.

    ``roots`` are empty folders the caller created: every file is opened exclusively.
    Return the manifest, the files that had to be renamed and the folders merged.
    ``check`` is called before each file and each of its chunks, and may raise to stop.
    ``on_file`` is called once per file, before it is written.
    """
    with _opened(path, opener) as archive:
        manifest = _read_members(archive)
        written, renamed, merged = _verify_members(archive, manifest, roots, check, on_file)
    _make_git_folders(manifest.files, written)
    for entry, target in written.items():
        os.utime(target, ns=(entry.mtime_ns, entry.mtime_ns))
    return manifest, renamed, merged


def _file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def _partial_name(target: str) -> re.Pattern[str]:
    """Match the temporary names of the files whose name matches ``target``."""
    return re.compile(rf"\.{target}\.[0-9a-f]{{32}}{re.escape(_PARTIAL_SUFFIX)}")


def remove_partial_copies(folder: Path, target: str) -> None:
    """Delete the stale half-written copies of the archives matching ``target``."""
    remove_leftovers(folder, _partial_name(target))


def publish_partial(partial: Path, target: Path, digest: str, watch: Watch) -> None:
    """Give a written and flushed file its final name, proven on the disk.

    It is read back from the disk and compared with ``digest``, renamed, then flushed
    again under its final name. A flush that fails is a failed copy: nothing is left.
    """
    read, watch.from_disk = device_digest(partial, watch.on_read)
    if read != digest:
        raise BackupError("backup.error.content_differs", path=str(target))
    replace_with_windows_retry(partial, target)
    try:
        flush_file(target)
    except OSError:
        with suppress(OSError):  # it must not hide what failed
            target.unlink()
        raise
    durable_flush_directory(target.parent)


def _send(local: Path, partial: Path, watch: Watch) -> str:
    """Copy ``local`` to ``partial``, flushing on the way; return the digest of what was read."""
    digest = hashlib.sha256()
    total = flushed = 0
    with local.open("rb") as source, partial.open("xb") as stream:
        while chunk := source.read(_CHUNK_BYTES):
            stream.write(chunk)
            digest.update(chunk)
            total += len(chunk)
            if total - flushed >= FLUSH_EVERY_BYTES:
                stream.flush()
                os.fsync(stream.fileno())
                flushed = total
                watch.on_sent(total)
                watch.check()
        stream.flush()
        os.fsync(stream.fileno())
    watch.on_sent(total)
    watch.check()
    return digest.hexdigest()


def publish_file(local: Path, target: Path, *, watch: Watch | None = None) -> int:
    """Copy a verified archive to ``target`` through a temporary name; return its size.

    The temporary name does not end in ``.zip``, so an interrupted copy is never
    mistaken for a backup, and an existing file is never replaced.
    """
    if os.path.lexists(target):
        raise BackupError("backup.error.output_exists", path=str(target))
    remove_leftovers(target.parent, _partial_name(re.escape(target.name)))
    partial = target.with_name(f".{target.name}.{uuid4().hex}{_PARTIAL_SUFFIX}")
    if watch is not None:
        watch.on_send(local.stat().st_size)
        try:
            publish_partial(partial, target, _send(local, partial, watch), watch)
        finally:
            with suppress(OSError):  # a disk that is gone must not hide the first failure
                partial.unlink(missing_ok=True)
        return target.stat().st_size
    try:
        shutil.copyfile(local, partial)
        with partial.open("rb+") as stream:
            os.fsync(stream.fileno())
        if _file_digest(partial) != _file_digest(local):
            raise BackupError("backup.error.content_differs", path=str(target))
        replace_with_windows_retry(partial, target)
    finally:
        partial.unlink(missing_ok=True)
    return target.stat().st_size
